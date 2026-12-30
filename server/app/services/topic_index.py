"""公开内容的精确话题筛选。仅索引最新版本，保留原始话题的大小写用于展示。"""

from itertools import batched

from sqlalchemy import delete, select

from app.models import ContentBrief, ContentTopic, ContentVersion, RawContent


def topic_names(*groups) -> dict[str, str]:
    names = {}
    for values in groups:
        if not isinstance(values, (list, tuple)):
            continue
        for item in values:
            if isinstance(item, str) and 0 < len(name := item.strip()) <= 64:
                names.setdefault(name.casefold(), name)
    return names


def track_topic_changes(session):
    ids = set()
    for action, changes in (("new", session.new), ("changed", session.dirty), ("deleted", session.deleted)):
        for item in changes:
            if isinstance(item, ContentBrief):
                if item.raw_content_id is not None:
                    ids.add(item.raw_content_id)
            elif isinstance(item, ContentVersion):
                # 绝大部分首版没有话题，不增加读写。
                if action == "new" and item.version == 1:
                    extra = (item.normalized_json or {}).get("extra")
                    if not isinstance(extra, dict) or not extra.get("topics"):
                        continue
                if item.raw_content_id is not None:
                    ids.add(item.raw_content_id)
            elif action == "deleted" and isinstance(item, RawContent):
                if item.id is not None:
                    ids.add(item.id)
    session.info["changed_topics"] = ids


def refresh_topics(session, _context):
    # after_flush_postexec 时最新版本指针已经同步，不依赖两个 after_flush 监听器的注册顺序。
    ids = session.info.pop("changed_topics", None)
    if ids:
        rebuild_topics(session.connection(), ids)


def rebuild_topics(connection, ids):
    table = ContentTopic.__table__
    raw, version, brief = RawContent.__table__, ContentVersion.__table__, ContentBrief.__table__
    clean_ids = sorted({rid for rid in ids if rid is not None})
    is_mysql = connection.dialect.name == "mysql"
    for group in batched(clean_ids, 512):
        if is_mysql:
            # 按主键顺序锁父行，避免 ingest 与 brief_content 并发重建话题互相覆写或撞主键。
            connection.execute(select(raw.c.id).where(raw.c.id.in_(group)).order_by(raw.c.id).with_for_update()).all()
        rows = connection.execute(
            select(raw.c.id, version.c.normalized_json[("extra", "topics")], brief.c.tags)
            .select_from(raw.join(version, version.c.id == raw.c.latest_version_id).outerjoin(
                brief, (brief.c.raw_content_id == raw.c.id) & (brief.c.content_version == version.c.version)
            ))
            .where(raw.c.id.in_(group))
        )
        index = [
            {"raw_content_id": raw_id, "topic_key": key}
            for raw_id, native, tags in rows for key in topic_names(native, tags)
        ]
        connection.execute(delete(table).where(table.c.raw_content_id.in_(group)))
        if index:
            connection.execute(table.insert(), index)


def backfill_topics(connection):
    raw = RawContent.__table__
    last_id = 0
    while True:
        ids = connection.scalars(select(raw.c.id).where(raw.c.id > last_id).order_by(raw.c.id).limit(512)).all()
        if not ids:
            break
        rebuild_topics(connection, ids)
        last_id = ids[-1]
