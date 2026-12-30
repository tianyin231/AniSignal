"""原文修订索引。版本创建、删除与历史回填共用详情页的实质差异判定。"""

from itertools import batched

from sqlalchemy import bindparam, inspect, select
from sqlalchemy.orm.attributes import set_committed_value

from app.models import ContentVersion, RawContent
from app.services.content_diff import group_version_inputs, summarize_versions, version_inputs_query


def rebuild_revision_index(connection, content_ids):
    """只写可重算的投影，不修改原始快照或观测时间。每批限制正文读取量。"""
    raw = RawContent.__table__
    write = (
        raw.update().where(raw.c.id == bindparam("rid"))
        .values(revision_count=bindparam("n"), has_source_revision=bindparam("source"),
                last_revision_at=bindparam("last"), last_seen_at=raw.c.last_seen_at)
    )
    summaries = {}
    for ids in batched(sorted(set(content_ids)), 64):
        platforms = dict(connection.execute(select(raw.c.id, raw.c.platform).where(raw.c.id.in_(ids))).all())
        histories = group_version_inputs(connection.execute(version_inputs_query(ids)))
        changes = []
        for rid, platform in platforms.items():
            summary = summarize_versions(histories.get(rid, []), platform=platform)
            summaries[rid] = summary
            changes.append(dict(rid=rid, n=summary.revision_count, source=summary.has_source_revision,
                                last=summary.last_revision_at))
        if changes:
            connection.execute(write, changes)
    return summaries


def sync_revision_index(session, _flush_context):
    # 单版本内容占绝大多数，新增首版沿用零值；删除、孤儿移除与版本变更均同步重算。
    ids: set[int] = set()
    for v in session.new:
        if isinstance(v, ContentVersion) and v.version > 1 and v.raw_content_id is not None:
            ids.add(v.raw_content_id)
    for group in (session.deleted, session.dirty):
        for v in group:
            if not isinstance(v, ContentVersion):
                continue
            if v.raw_content_id is not None:
                ids.add(v.raw_content_id)
            else:
                for prev in inspect(v).attrs.raw_content_id.history.deleted:
                    if prev is not None:
                        ids.add(prev)
    ids.difference_update(
        item.id for item in session.deleted if isinstance(item, RawContent) and item.id is not None
    )
    refresh_revision_index(session, ids)


def refresh_revision_index(session, ids):
    """普通 flush 和保留任务的批量删除都同步当前事务及已加载对象。"""
    if not ids:
        return
    summaries = rebuild_revision_index(session.connection(), ids)
    for rid, summary in summaries.items():
        raw = session.identity_map.get((RawContent, (rid,), None))
        if raw is not None:
            for field in ("revision_count", "has_source_revision", "last_revision_at"):
                set_committed_value(raw, field, getattr(summary, field))


def backfill_revision_index(connection):
    """游标分批升级存量多版本内容，失败后重跑不累计、不产生新版本。"""
    versions = ContentVersion.__table__
    last_id = 0
    while True:
        ids = connection.scalars(
            select(versions.c.raw_content_id)
            .where(versions.c.version > 1, versions.c.raw_content_id > last_id)
            .distinct().order_by(versions.c.raw_content_id).limit(512)
        ).all()
        if not ids:
            break
        rebuild_revision_index(connection, ids)
        last_id = ids[-1]

    # 旧库只对快讯保存了人工可见性历史，不从其他内容的 hidden 值猜测操作者。
    from app.models import NewsArchive

    archive = NewsArchive.__table__
    raw = RawContent.__table__
    decisions = connection.execute(
        select(archive.c.raw_content_id, archive.c.payload)
        .where(archive.c.kind == "visibility", archive.c.raw_content_id.is_not(None))
        .order_by(archive.c.created_at, archive.c.key)
    )
    latest = {rid: (payload or {}).get("hidden") for rid, payload in decisions}
    for rid, hidden in latest.items():
        if isinstance(hidden, bool):
            connection.execute(
                raw.update().where(raw.c.id == rid, raw.c.hidden == hidden, raw.c.manual_hidden.is_(None))
                .values(manual_hidden=hidden, last_seen_at=raw.c.last_seen_at)
            )
