"""资讯的事件身份与编辑价值。关系思路参考 AIHOT，使用本项目的 Event/Evidence。"""

import logging
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import delete, or_, select, update
from sqlalchemy.orm import defer

from app.clock import utcnow
from app.communities import news_community_keys
from app.models import ContentReview, ContentVersion, Event, EventRevision, Evidence, NewsGrouping, RawContent, Source
from app.services.ai_news import GROUP_PROMPT, GROUP_VERSION, approved_news_query, news_review_identity
from app.services.editorial_calls import EditorialDeferred, blocked_ref_ids, call_json, fingerprint, get_policy
from app.services.news_profiles import (
    AI_SCORE_PROMPT as SCORE_PROMPT,  # noqa: F401
    AI_SCORE_VERSION as SCORE_VERSION,  # noqa: F401
    get_news_profile,
)
from app.services.publication import publication_at, publication_column

logger = logging.getLogger(__name__)


@dataclass
class NewsRecord:
    raw: RawContent
    version: ContentVersion
    source: Source | None
    review: ContentReview
    grouping: NewsGrouping | None
    event: Event | None
    input_hash: str = field(init=False)
    input_version: int = field(init=False)

    def __post_init__(self):
        self.input_hash, self.input_version = self.raw.content_hash, self.version.version

    @property
    def news(self):
        return self.review.news

    @property
    def published_at(self):
        # 无来源时间的 RSS 按发现时间排队；对外 published_at 仍保留未知。
        return publication_at(self.raw) or self.raw.collected_at

    @property
    def current(self):
        return bool(self.grouping and self.grouping.content_hash == self.raw.content_hash
            and self.grouping.content_version == self.version.version
            and self.grouping.prompt_version in {GROUP_VERSION, "aihot-import-v1"}
            and self.grouping.review_key == fingerprint(news_review_identity(self.news)))

    def material(self):
        return {"id": self.raw.id, "title": self.version.title, "text": (self.version.text or "")[:4000],
            "headline": self.news["headline"], "summary": self.news["summary"], "kind": self.news["kind"],
            "published_at": publication_at(self.raw), "version": self.input_version, "content_hash": self.input_hash}


async def load_news_records(
    session,
    *,
    since=None,
    until=None,
    content_ids=None,
    include_archived=False,
    load_body=True,
    load_source_raw=True,
    community: str | Sequence[str] | None = "ai",
) -> list[NewsRecord]:
    id_query = await approved_news_query(
        session, include_archived=include_archived, only_ids=True, community=community
    )
    if since:
        id_query = id_query.where(publication_column(fallback=True) >= since)
    if until:
        id_query = id_query.where(publication_column(fallback=True) < until)
    if content_ids is not None:
        id_query = id_query.where(RawContent.id.in_(content_ids))
    ordered_ids = list(
        await session.scalars(
            id_query.order_by(publication_column(fallback=True), RawContent.id)
        )
    )
    if not ordered_ids:
        return []
    query = (
        (
            await approved_news_query(
                session,
                include_archived=include_archived,
                load_source_raw=load_source_raw,
                community=community,
            )
        )
        .add_columns(NewsGrouping, Event)
        .outerjoin(NewsGrouping, NewsGrouping.raw_content_id == RawContent.id)
        .outerjoin(Event, Event.id == NewsGrouping.event_id)
        .where(RawContent.id.in_(ordered_ids))
    )
    if not load_body:
        query = query.options(defer(ContentVersion.text, raiseload=True))
    fetched = {
        row[0].id: row
        for row in (
            await session.execute(query.execution_options(populate_existing=True))
        ).all()
    }
    return [NewsRecord(*fetched[cid]) for cid in ordered_ids if cid in fetched]


def _tokens(text: str) -> set[str]:
    latin = set(re.findall(r"[a-z][a-z0-9_.-]+|\d+(?:\.\d+)+", text.casefold()))
    chinese = re.findall(r"[\u4e00-\u9fff]+", text)
    return latin | {part[i:i + 2] for part in chinese for i in range(len(part) - 1)}


def representative(records: list[NewsRecord]) -> NewsRecord:
    return min(records, key=lambda r: (
        0 if first_party(r) else 1,
        0 if r.news["kind"] == "report" else 1,
        -r.review.quality_score, r.published_at, r.raw.id))


def first_party(record: NewsRecord) -> bool:
    source = record.source
    return bool(source and (source.editorial_tier == "first_party"
        or (not source.editorial_tier and source.identity == "official")))


def recall(current: NewsRecord, records: list[NewsRecord]) -> list[NewsRecord]:
    by_event = {}
    for row in records:
        if (row.raw.id == current.raw.id or row.raw.community != current.raw.community
                or not row.current or not row.event or not row.event.is_active
                or row.event.manual_locked or row.grouping.relation == "ROUNDUP"):
            continue
        if abs(row.published_at - current.published_at) > timedelta(days=14):
            continue
        by_event.setdefault(row.event.id, []).append(row)
    tokens = _tokens(current.news["headline"] + " " + current.news["summary"])
    ranked = []
    for rows in by_event.values():
        row = representative(rows)
        other = _tokens(row.news["headline"] + " " + row.news["summary"])
        similarity = len(tokens & other) / math.sqrt(max(1, len(tokens) * len(other)))
        if similarity >= 0.12:
            ranked.append((similarity, row))
    return [row for _, row in sorted(ranked, key=lambda pair: (-pair[0], pair[1].raw.id))[:8]]


def parse_relation(value: dict, candidates: list[NewsRecord]) -> dict:
    relation = value.get("relation")
    if relation not in {"SAME_OCCURRENCE", "SAME_STORY", "UNRELATED", "ROUNDUP"}:
        raise ValueError("归组关系无效")
    if relation == "UNRELATED" and re.search(
        r"(?<!不)应(?:当|该)?(?:归为|判为)\s*[：:\"“*]*SAME_OCCURREN(?:CE|ANCE)",
        str(value.get("reason") or ""), re.IGNORECASE,
    ):
        raise ValueError("归组结论与理由矛盾，保留已有事件关系")
    allowed = {row.raw.id for row in candidates}
    candidate_id = value.get("candidate_id")
    confidence = value.get("confidence")
    if isinstance(confidence, bool) or not isinstance(confidence, (float, int)) or not 0 <= confidence <= 1:
        raise ValueError("归组置信度无效")
    if relation in {"SAME_OCCURRENCE", "SAME_STORY"} and (type(candidate_id) is not int or candidate_id not in allowed):
        raise ValueError("归组引用不在候选中")
    related = value.get("related_ids", [])
    if not isinstance(related, list) or any(type(rid) is not int or rid not in allowed for rid in related):
        raise ValueError("综合稿引用无效")
    if relation != "UNRELATED" and confidence < 0.9:
        relation, candidate_id, related = "UNRELATED", None, []
    return {"relation": relation, "candidate_id": candidate_id, "related_ids": list(dict.fromkeys(related)),
        "reason": str(value.get("reason") or "未提供依据")[:500]}


async def _apply_grouping(session, record: NewsRecord, choice: dict, candidates: list[NewsRecord]):
    # 模型调用期间正文或审核可能变化，只有输入版本仍有效才能挂证据。
    original = (record.input_hash, record.input_version)
    raw = await session.get(RawContent, record.raw.id, populate_existing=True, with_for_update=True)
    if raw is None:
        await session.rollback()
        return False
    review = await session.get(ContentReview, record.raw.id, populate_existing=True)
    latest = await session.scalar(select(ContentVersion.version).where(ContentVersion.raw_content_id == raw.id)
        .order_by(ContentVersion.version.desc()).limit(1))
    if (raw.hidden or (raw.content_hash, latest) != original or not review or not review.news
            or review.news.get("content_hash") != original[0] or review.news.get("content_version") != original[1]):
        await session.rollback()
        return False
    grouping = await session.get(NewsGrouping, raw.id)
    if grouping and grouping.event_id:
        previous = await session.get(Event, grouping.event_id)
        if previous and previous.manual_locked:
            grouping.content_hash, grouping.content_version = original
            grouping.review_key, grouping.prompt_version = fingerprint(news_review_identity(record.news)), GROUP_VERSION
            grouping.updated_at = utcnow()
            await session.commit()
            return True
    candidate = next((row for row in candidates if row.raw.id == choice["candidate_id"]), None)
    if candidate:
        # 重新核对被引用资料，防止模型调用期间撤稿、修订或人工锁定。
        fresh = await session.get(RawContent, candidate.raw.id, populate_existing=True)
        if fresh is None:
            await session.rollback()
            return False
        candidate_review = await session.get(ContentReview, candidate.raw.id, populate_existing=True)
        current_event = await session.get(Event, candidate.event.id, populate_existing=True)
        candidate_version = await session.scalar(select(ContentVersion.version).where(ContentVersion.raw_content_id == fresh.id)
            .order_by(ContentVersion.version.desc()).limit(1))
        if (not fresh or fresh.hidden or fresh.content_hash != candidate.grouping.content_hash
                or candidate_version != candidate.grouping.content_version or not candidate_review or not candidate_review.news
                or candidate_review.news.get("content_version") != candidate_version
                or not current_event or not current_event.is_active or current_event.manual_locked):
            await session.rollback()
            return False
    relation = choice["relation"]
    if candidate and relation == "SAME_OCCURRENCE" and record.news["kind"] != candidate.news["kind"]:
        relation = "SAME_STORY"
    # 人工排除的证据不自动挂回；人工锁定事件的关联也不会被删除。
    excluded = await session.scalar(select(Evidence.id).join(Event).where(
        Evidence.raw_content_id == raw.id, Event.category == "ai_news", Evidence.role == "excluded").limit(1))
    if excluded:
        await session.rollback()
        return False
    editable_events = select(Event.id).where(Event.category == "ai_news", Event.manual_locked.is_(False))
    await session.execute(delete(Evidence).where(Evidence.raw_content_id == raw.id,
        Evidence.event_id.in_(editable_events), Evidence.role.in_(["support", "roundup"])))
    event, story_id, related_ids = None, None, []
    if relation == "SAME_OCCURRENCE":
        event, story_id = candidate.event, candidate.grouping.story_id or candidate.event.id
    elif relation != "ROUNDUP":
        event = Event(title=record.news["headline"], community=record.raw.community, category="ai_news",
            identity=record.source.identity if record.source else "unknown", summary=record.news["summary"],
            summary_status="ai", status_label="待核实", confidence="low", first_seen_at=publication_at(raw),
            last_updated_at=publication_at(raw))
        session.add(event)
        await session.flush()
        story_id = candidate.grouping.story_id or candidate.event.id if relation == "SAME_STORY" else event.id
    else:
        related_ids = sorted({row.event.id for row in candidates if row.raw.id in choice["related_ids"]})
        session.add_all(Evidence(event_id=eid, raw_content_id=raw.id, role="roundup") for eid in related_ids)
    if event:
        session.add(Evidence(event_id=event.id, raw_content_id=raw.id, role="support"))
        session.add(EventRevision(event_id=event.id, actor="engine", note=f"资讯归组：{relation}；内容 #{raw.id} v{latest}"))
    if grouping is None:
        grouping = NewsGrouping(raw_content_id=raw.id)
        session.add(grouping)
    grouping.event_id, grouping.story_id = event.id if event else None, story_id
    grouping.content_hash, grouping.content_version = original
    grouping.review_key = fingerprint(news_review_identity(record.news))
    grouping.relation, grouping.related_event_ids = relation, related_ids
    grouping.reason, grouping.prompt_version, grouping.updated_at = choice["reason"], GROUP_VERSION, utcnow()
    await session.commit()
    return True


async def _probe_pending_group_ids(
    session, *, since, until, community: str | Sequence[str] | None
) -> list[int]:
    """轻量探测待归组条目：在 SQL 层跳过已稳定归组的历史记录，空闲轮次零正文拉取。"""
    base = await approved_news_query(session, only_ids=True, community=community)
    stmt = (
        base.with_only_columns(
            RawContent.id,
            RawContent.content_hash,
            ContentVersion.version,
            ContentReview.news,
            NewsGrouping.content_hash,
            NewsGrouping.content_version,
            NewsGrouping.prompt_version,
            NewsGrouping.review_key,
        )
        .outerjoin(NewsGrouping, NewsGrouping.raw_content_id == RawContent.id)
        .where(
            publication_column(fallback=True) >= since,
            publication_column(fallback=True) < until,
            or_(
                NewsGrouping.raw_content_id.is_(None),
                NewsGrouping.content_hash != RawContent.content_hash,
                NewsGrouping.content_version != ContentVersion.version,
                NewsGrouping.prompt_version.is_(None),
                NewsGrouping.prompt_version.notin_((GROUP_VERSION, "aihot-import-v1")),
                ContentReview.updated_at >= NewsGrouping.updated_at,
            ),
        )
        .order_by(publication_column(fallback=True), RawContent.id)
    )
    pending_ids: list[int] = []
    for rid, raw_hash, ver, news, grp_hash, grp_ver, grp_prompt, grp_review_key in (
        await session.execute(stmt)
    ).all():
        current = bool(
            grp_hash == raw_hash
            and grp_ver == ver
            and grp_prompt in {GROUP_VERSION, "aihot-import-v1"}
            and grp_review_key == fingerprint(news_review_identity(news))
        )
        if not current:
            pending_ids.append(rid)
    return pending_ids


async def _probe_pending_score_ids(
    session, *, since, until, community: str | Sequence[str] | None
) -> list[int]:
    """轻量探测待评分条目：在 SQL 层过滤已完成当前版本双轮评分的记录，空闲轮次零正文拉取。"""
    if isinstance(community, str):
        comm_keys: tuple[str, ...] = (community,)
    elif community is None:
        comm_keys = news_community_keys() or ("ai",)
    else:
        comm_keys = tuple(dict.fromkeys(community))
    expected_versions = tuple({get_news_profile(key).score_version for key in comm_keys})
    base = await approved_news_query(session, only_ids=True, community=community)
    score_ver_col = ContentReview.news["selection"]["prompt_version"].as_string()
    stmt = (
        base.with_only_columns(
            RawContent.id,
            RawContent.community,
            RawContent.content_hash,
            ContentVersion.version,
            ContentReview.news,
            NewsGrouping.content_hash,
            NewsGrouping.content_version,
            NewsGrouping.prompt_version,
            NewsGrouping.review_key,
        )
        .join(NewsGrouping, NewsGrouping.raw_content_id == RawContent.id)
        .where(
            publication_column(fallback=True) >= since,
            publication_column(fallback=True) < until,
            NewsGrouping.relation != "ROUNDUP",
            NewsGrouping.content_hash == RawContent.content_hash,
            NewsGrouping.content_version == ContentVersion.version,
            NewsGrouping.prompt_version.in_((GROUP_VERSION, "aihot-import-v1")),
            or_(score_ver_col.is_(None), score_ver_col.notin_(expected_versions)),
        )
        .order_by(publication_column(fallback=True), RawContent.id)
    )
    pending_ids: list[int] = []
    for rid, comm, raw_hash, ver, news, grp_hash, grp_ver, grp_prompt, grp_review_key in (
        await session.execute(stmt)
    ).all():
        if not isinstance(news, dict) or news.get("imported_publication"):
            continue
        if (news.get("selection") or {}).get("prompt_version") == get_news_profile(comm).score_version:
            continue
        if (
            grp_hash == raw_hash
            and grp_ver == ver
            and grp_prompt in {GROUP_VERSION, "aihot-import-v1"}
            and grp_review_key == fingerprint(news_review_identity(news))
        ):
            pending_ids.append(rid)
    return pending_ids


async def group_pending_news(session, *, limit=20, now=None, community: str | Sequence[str] | None = None) -> dict:
    now = now or utcnow()
    stats = {"grouped": 0, "deferred": 0}
    if not (await get_policy(session))["enabled"]:
        return stats
    since, until = now - timedelta(days=30), now + timedelta(seconds=1)
    pending_ids = await _probe_pending_group_ids(session, since=since, until=until, community=community)
    if not pending_ids:
        return stats
    # 召回池只需标题/摘要/归组元数据，禁止拉取 30 天全文（~7 MB/次）；仅对真正待送审与召回到的少量条目按需水合正文。
    records = await load_news_records(
        session, since=since, until=until, load_body=False, load_source_raw=False, community=community
    )
    record_index = {row.raw.id: idx for idx, row in enumerate(records)}
    pending = [records[record_index[rid]] for rid in pending_ids if rid in record_index and not records[record_index[rid]].current]
    if not pending:
        return stats
    recalled_by_id: dict[int, list[NewsRecord]] = {}
    body_ids: set[int] = set()
    for row in pending:
        candidates = [] if row.event and row.event.manual_locked else recall(row, records)
        recalled_by_id[row.raw.id] = candidates
        if candidates:
            body_ids.add(row.raw.id)
            body_ids.update(c.raw.id for c in candidates)
    hydrated_map = {
        row.raw.id: row
        for row in (
            await load_news_records(
                session, content_ids=sorted(body_ids), load_body=True, load_source_raw=False, community=community
            )
        )
    } if body_ids else {}
    candidate_payloads: list[tuple[int, dict, int]] = []
    for row in pending:
        candidates = recalled_by_id.get(row.raw.id) or []
        if candidates and row.raw.id in hydrated_map:
            hydrated_cands = [hydrated_map[c.raw.id] for c in candidates if c.raw.id in hydrated_map]
            if hydrated_cands:
                candidate_payloads.append(
                    (
                        row.raw.id,
                        {
                            "current": hydrated_map[row.raw.id].material(),
                            "candidates": [c.material() for c in hydrated_cands],
                        },
                        0,
                    )
                )
    blocked = await blocked_ref_ids(session, task="news_group", system=GROUP_PROMPT, items=candidate_payloads)
    ids = [row.raw.id for row in pending if row.raw.id not in blocked][-limit:]
    for content_id in ids:
        idx = record_index.get(content_id)
        if idx is None or records[idx].current:
            continue
        meta_record = records[idx]
        meta_candidates = [] if meta_record.event and meta_record.event.manual_locked else recall(meta_record, records)
        needed = [content_id, *(c.raw.id for c in meta_candidates)]
        fresh_map = {
            row.raw.id: row
            for row in await load_news_records(
                session, content_ids=needed, load_body=True, load_source_raw=False, community=community
            )
        }
        record = fresh_map.get(content_id)
        if record is None or record.current:
            continue
        candidates = [fresh_map[c.raw.id] for c in meta_candidates if c.raw.id in fresh_map]
        choice = {"relation": "UNRELATED", "candidate_id": None, "related_ids": [], "reason": "没有近期相似事件"}
        try:
            if candidates:
                choice = await call_json(session, task="news_group", ref_id=content_id, system=GROUP_PROMPT,
                    payload={"current": record.material(), "candidates": [row.material() for row in candidates]},
                    validate=lambda value: parse_relation(value, candidates))
            if await _apply_grouping(session, record, choice, candidates):
                stats["grouped"] += 1
                # 只刷新本条在内存召回池中的元数据，不再整轮重载 30 天全量记录。
                updated = await load_news_records(
                    session, content_ids=[content_id], load_body=False, load_source_raw=False, community=community
                )
                if updated:
                    records[idx] = updated[0]
            else:
                stats["deferred"] += 1
        except (EditorialDeferred, ValueError, TypeError) as exc:
            await session.rollback()
            stats["deferred"] += 1
            logger.info("news grouping deferred content=%s: %s", content_id, exc)
    return stats


async def score_pending_news(session, *, limit=20, now=None, community: str | Sequence[str] | None = None) -> dict:
    policy = await get_policy(session)
    stats = {"scored": 0, "deferred": 0}
    if not policy["enabled"] or not policy["score_enabled"]:
        return stats
    now = now or utcnow()
    pending_ids = await _probe_pending_score_ids(
        session, since=now - timedelta(days=30), until=now, community=community
    )
    if not pending_ids:
        return stats
    pending = await load_news_records(
        session, content_ids=pending_ids, load_body=True, load_source_raw=False, community=community
    )
    pending = [
        r for r in pending if r.current and r.grouping.relation != "ROUNDUP"
        and not r.news.get("imported_publication")
        and (r.news.get("selection") or {}).get("prompt_version") != get_news_profile(r.raw.community).score_version
    ]
    if not pending:
        return stats
    by_prompt: dict[str, list[tuple[int, dict, int]]] = {}
    for record in pending:
        prompt = get_news_profile(record.raw.community).score_prompt
        by_prompt.setdefault(prompt, []).extend((record.raw.id, record.material(), round_id) for round_id in (1, 2))
    blocked: set[int] = set()
    for prompt, items in by_prompt.items():
        blocked.update(await blocked_ref_ids(session, task="news_score", system=prompt, items=items))
    ids = [r.raw.id for r in pending if r.raw.id not in blocked][-limit:]
    for content_id in ids:
        fresh = await load_news_records(
            session, content_ids=[content_id], load_body=True, load_source_raw=False, community=community
        )
        if not fresh or not fresh[0].current:
            continue
        record = fresh[0]
        profile = get_news_profile(record.raw.community)
        snapshot = (record.input_hash, record.input_version)
        try:
            scores = []
            for round_id in (1, 2):
                value = await call_json(session, task="news_score", ref_id=record.raw.id, system=profile.score_prompt,
                    payload=record.material(), round_id=round_id, validate=parse_score)
                score = value.get("score")
                if type(score) is not int or not 0 <= score <= 100:
                    raise ValueError("评分需要 0 到 100 的整数")
                scores.append(score)
            review = await session.get(ContentReview, record.raw.id, populate_existing=True)
            raw = await session.get(RawContent, record.raw.id, populate_existing=True)
            latest = await session.scalar(select(ContentVersion.version).where(ContentVersion.raw_content_id == content_id)
                .order_by(ContentVersion.version.desc()).limit(1))
            if (not raw or raw.hidden or raw.content_hash != snapshot[0] or latest != snapshot[1]
                    or not review or not review.news or (review.news.get("content_hash"), review.news.get("content_version")) != snapshot):
                stats["deferred"] += 1
                continue
            # 仅写评分字段时不推进 ContentReview.updated_at（评分时间已记在 selection.scored_at），
            # 用显式 UPDATE 避免 ORM onupdate 覆盖时间戳，防止已评分记录反复落入归组探针。
            prev_updated_at = review.updated_at
            updated_news = {**review.news, "selection": {"scores": scores, "score": sum(scores) // 2,
                "prompt_version": profile.score_version, "scored_at": utcnow().isoformat()}}
            await session.execute(
                update(ContentReview)
                .where(ContentReview.raw_content_id == content_id)
                .values(news=updated_news, updated_at=prev_updated_at)
            )
            await session.commit()
            stats["scored"] += 1
        except (EditorialDeferred, ValueError, TypeError) as exc:
            await session.rollback()
            stats["deferred"] += 1
            logger.info("news scoring deferred content=%s: %s", content_id, exc)
    return stats


def parse_score(value):
    score = value.get("score")
    if type(score) is not int or not 0 <= score <= 100:
        raise ValueError("评分需要 0 到 100 的整数")
    return {"score": score}
