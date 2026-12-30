"""Admin 内容与事件复核 API：内容检索/编辑/隐藏/重审与事件编辑/锁定/拆分/合并/重算。"""

import asyncio
from collections import defaultdict
import json
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import and_, delete, false, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.api.deps import get_queue, require_admin
from app.clock import utcnow
from app.communities import COMMUNITY_OPTIONAL_QUERY_DEP, COMMUNITY_SYNC_DEP, DEFAULT_COMMUNITY, get_community
from app.db import get_session
from app.models.collect_target import CollectTarget
from app.models.content import ContentReview, ContentVersion, RawContent, SubtitleCache
from app.models.event import Event, EventRevision, Evidence
from app.models.news_archive import NewsArchive
from app.models.source import Source
from app.schemas.api import (
    ContentItemOut,
    ContentListOut,
    EventListOut,
    EventMergeRequest,
    EventOut,
    EventSplitRequest,
    EventUpdate,
    XiaoheiheShareCreate,
)
from app.services.content_preview import latest_metrics
from app.services.public_cache import invalidate_official_links_cache
from app.services.subtitle_cache import save_subtitles, subtitle_times
from app.services.views import events_to_out

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin), COMMUNITY_SYNC_DEP])


# ---------- 内容浏览 ----------


@router.post("/contents/xiaoheihe")
async def add_xiaoheihe_share(body: XiaoheiheShareCreate, session: AsyncSession = Depends(get_session)):
    from app.parsers.xiaoheihe import parse_share
    from app.services.ingest import ingest_items

    meta = get_community(body.community)
    if meta.domain != "feed":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请选择主题流分区")
    raw = body.model_dump(exclude={"community"})
    try:
        post = parse_share(raw)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请填写小黑盒公开帖子链接") from exc
    raw["url"] = post.url
    stats = await ingest_items(session, "xiaoheihe_share", [raw], body.community, skip_existing=True)
    stored = await session.scalar(select(RawContent).where(
        RawContent.platform == post.platform, RawContent.external_id == post.external_id,
    ))
    if stored is None:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "收录失败")
    if stored.community != body.community:
        raise HTTPException(status.HTTP_409_CONFLICT, "该帖子已收录到其他分区")
    return {"id": stored.id, "created": bool(stats.items_new)}


async def _core_terms(session: AsyncSession, community: str | None) -> dict[str, set[str]]:
    targets = select(CollectTarget.community, CollectTarget.target_type, CollectTarget.target_value,
                     CollectTarget.display_name, CollectTarget.co_terms).where(CollectTarget.tier == "core")
    if community:
        targets = targets.where(CollectTarget.community == community)
    grouped = defaultdict(set)
    for scope, kind, value, label, terms in await session.execute(targets):
        if kind == "keyword_search":
            grouped[scope].add(value)
        if label:
            grouped[scope].add(label)
        grouped[scope].update(term for term in terms or [] if term)
    return grouped


def _tier_condition(dialect: str, tier: str, terms_by_scope: dict[str, set[str]]):
    keywords = RawContent.matched_keywords
    size = func.json_array_length(keywords) if dialect == "sqlite" else func.json_length(keywords)
    if tier == "none":
        return func.coalesce(size, 0) == 0

    matches = []
    for scope, terms in terms_by_scope.items():
        if not terms:
            continue
        if dialect == "sqlite":
            values = func.json_each(keywords).table_valued("value")
            hit = select(1).select_from(values).where(values.c.value.in_(terms)).exists()
        else:
            hit = func.json_overlaps(keywords, json.dumps(sorted(terms), ensure_ascii=False)) == 1
        matches.append(and_(RawContent.community == scope, hit))
    core = or_(false(), *matches)
    if tier == "core":
        return core
    if tier == "general":
        return and_(size > 0, ~core)
    raise HTTPException(422, "不支持的收录策略")


@router.get("/contents", response_model=ContentListOut)
async def list_contents(
    platform: str | None = Query(default=None),
    community: str | None = COMMUNITY_OPTIONAL_QUERY_DEP,
    hidden: bool | None = Query(default=None),
    manual: bool | None = None,
    review: str | None = Query(default=None, description="violation / irrelevant / ok"),
    q: str | None = Query(default=None, description="标题关键词"),
    tier: str | None = Query(default=None, description="core / general / none（来源分级）"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    conditions = []
    if platform:
        conditions.append(RawContent.platform == platform)
    if community:
        conditions.append(RawContent.community == community)
    if hidden is not None:
        conditions.append(RawContent.hidden.is_(hidden))
    if manual is not None:
        conditions.append(RawContent.manual_hidden.is_not(None) if manual else RawContent.manual_hidden.is_(None))
    if q:
        conditions.append(
            RawContent.id.in_(
                select(ContentVersion.raw_content_id).where(
                    ContentVersion.title.like(f"%{q}%")
                )
            )
        )
    if review == "violation":
        conditions.append(ContentReview.violation.is_(True))
    elif review == "irrelevant":
        conditions.append(ContentReview.relevant.is_(False))
    elif review == "ok":
        conditions.append(
            ContentReview.violation.is_(False) & ContentReview.relevant.is_(True)
        )

    core_terms = await _core_terms(session, community) if tier != "none" else {}
    if tier is not None:
        conditions.append(_tier_condition(session.get_bind().dialect.name, tier, core_terms))

    # 只对已筛选的 ID 排序和分页，大字段按页读取。
    base = select(RawContent.id).where(*conditions)
    if review in ("ok", "irrelevant", "violation"):
        base = base.join(ContentReview, ContentReview.raw_content_id == RawContent.id)
    page_ids = list(await session.scalars(
        base.order_by(RawContent.collected_at.desc(), RawContent.id.desc()).limit(limit).offset(offset)
    ))
    if len(page_ids) < limit and (page_ids or not offset):
        total = offset + len(page_ids)
    else:
        total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    fetched = {
        row[0].id: row
        for row in (
            await session.execute(
                select(RawContent, Source.name)
                .join(Source, RawContent.source_id == Source.id, isouter=True)
                .where(RawContent.id.in_(page_ids))
            )
        ).all()
    } if page_ids else {}
    rows = [fetched[cid] for cid in page_ids if cid in fetched]
    page_items = []
    for raw, name in rows:
        keywords = raw.matched_keywords or []
        scope_terms = core_terms.get(raw.community, set())
        content_tier = "core" if any(k in scope_terms for k in keywords) else "general" if keywords else "none"
        page_items.append((raw, name, content_tier))
    content_ids = [raw.id for raw, _, _ in page_items]

    reviews: dict[int, ContentReview] = {}
    if content_ids:
        review_rows = await session.execute(
            select(ContentReview)
            .options(
                defer(ContentReview.links),
                defer(ContentReview.fulfillment),
                defer(ContentReview.news),
            )
            .where(ContentReview.raw_content_id.in_(content_ids))
        )
        reviews = {row.raw_content_id: row for row in review_rows.scalars()}

    latest_versions: dict[int, ContentVersion] = {}
    if content_ids:
        version_ids = [raw.latest_version_id for raw, _, _ in page_items if raw.latest_version_id]
        latest_versions = {row.raw_content_id: row for row in await session.scalars(
            select(ContentVersion).options(defer(ContentVersion.text), defer(ContentVersion.normalized_json))
            .where(ContentVersion.id.in_(version_ids))
        )}
    metrics_by_id = await latest_metrics(session, content_ids)

    matched_keyword_map = {raw.id: (raw.matched_keywords or [])[:8] for raw, _, _ in page_items}
    fetched = await subtitle_times(session, [
        raw.id for raw, _, _ in page_items if raw.platform == "bilibili" and raw.content_type == "video"
    ])
    items = [
        ContentItemOut(
            id=raw.id,
            subtitle_fetched_at=fetched.get(raw.id),
            platform=raw.platform,
            content_type=raw.content_type,
            external_id=raw.external_id,
            community=getattr(raw, "community", None) or DEFAULT_COMMUNITY,
            url=raw.url,
            published_at=raw.published_at,
            collected_at=raw.collected_at,
            source_name=name,
            title=latest_versions[raw.id].title if raw.id in latest_versions else None,
            version=latest_versions[raw.id].version if raw.id in latest_versions else None,
            latest_metrics=metrics_by_id.get(raw.id),
            hidden=raw.hidden,
            manual_hidden=raw.manual_hidden,
            raw_only=raw.raw_only,
            tier=content_tier,
            matched_keywords=matched_keyword_map.get(raw.id, []),
            review=(
                {
                    "relevant": review.relevant,
                    "promotional": review.promotional,
                    "violation": review.violation,
                    "quality_score": review.quality_score,
                    "reason": review.reason,
                    "updated_at": review.updated_at,
                }
                if (review := reviews.get(raw.id))
                else None
            ),
        )
        for raw, name, content_tier in page_items
    ]

    return ContentListOut(items=items, total=total)


async def _get_content_or_404(session: AsyncSession, content_id: int, *, lock: bool = False) -> RawContent:
    raw = await session.get(RawContent, content_id, populate_existing=lock, with_for_update=lock)
    if raw is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "content not found")
    return raw


@router.patch("/contents/{content_id}/visibility")
async def set_content_visibility(
    content_id: int,
    body: dict,
    session: AsyncSession = Depends(get_session),
):
    """人工决定优先于普通审核。显式恢复自动审核时沿用当前状态，直到下一次审核。"""
    if not isinstance(body.get("hidden"), bool) and not ("hidden" in body and body["hidden"] is None):
        raise HTTPException(422, "请指定下架、恢复展示或恢复自动审核")
    raw = await _get_content_or_404(session, content_id, lock=True)
    from app.communities import get_community
    from app.services.events import refresh_content_fulfillment
    from app.services.fulfillment import capture_content_fulfillment

    manual = body["hidden"]
    changed = manual is not None and (manual != raw.hidden or raw.raw_only)
    snapshots = await capture_content_fulfillment(session, content_id) if changed else []
    raw.manual_hidden = manual
    if changed:
        raw.raw_only = False
        raw.hidden = manual
    if get_community(raw.community).domain == "news":
        session.add(
            NewsArchive(
                kind="visibility",
                key=f"{time.time_ns():020d}-{uuid.uuid4().hex[:8]}",
                raw_content_id=raw.id,
                payload={"hidden": manual, "reason": "admin_contents"},
                created_at=utcnow(),
            )
        )
    if changed:
        await refresh_content_fulfillment(session, snapshots, reaggregate=not raw.hidden)
    await session.commit()
    if changed:
        invalidate_official_links_cache()
    return {"id": raw.id, "hidden": raw.hidden, "manual_hidden": raw.manual_hidden}


@router.delete("/contents/{content_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_content(
    content_id: int,
    session: AsyncSession = Depends(get_session),
):
    """彻底删除内容（版本/指标/审核/证据随 FK 级联清除；事件本身保留）。"""
    raw = await _get_content_or_404(session, content_id)
    from app.services.events import refresh_content_fulfillment
    from app.services.fulfillment import capture_content_fulfillment

    snapshots = await capture_content_fulfillment(session, content_id)
    # 本地 SQLite 可能未开启外键级联。
    await session.execute(delete(SubtitleCache).where(SubtitleCache.raw_content_id == content_id))
    await session.delete(raw)
    await session.flush()
    await refresh_content_fulfillment(session, snapshots)
    await session.commit()
    invalidate_official_links_cache()


@router.get("/contents/{content_id}/detail")
async def content_edit_detail(
    content_id: int,
    session: AsyncSession = Depends(get_session),
):
    """编辑表单数据：最新版本的标题与正文。"""
    raw = await _get_content_or_404(session, content_id)
    version = await session.scalar(
        select(ContentVersion)
        .where(ContentVersion.raw_content_id == content_id)
        .order_by(ContentVersion.version.desc())
        .limit(1)
    )
    return {
        "id": raw.id,
        "hidden": raw.hidden,
        "title": version.title if version else None,
        "text": version.text if version else None,
        "version": version.version if version else None,
    }


@router.post("/contents/{content_id}/subtitles")
async def content_subtitles(
    content_id: int,
    page: int = Query(1, ge=1),
    refresh: bool = False,
    session: AsyncSession = Depends(get_session),
):
    """按需读取已收录视频的指定分 P 并缓存，不修改原文或版本记录；缓存可供公开详情只读展示。"""
    from app.collectors.bilibili_subtitles import BilibiliSubtitles
    from app.services.bilibili_session import load_credentials
    from app.services.collect_errors import CollectorError
    from app.services.collector_proxy import fetch_with_fallback

    raw = await _get_content_or_404(session, content_id)
    if raw.platform != "bilibili" or raw.content_type != "video":
        raise HTTPException(400, "仅支持哔哩哔哩视频")
    if not refresh:
        cached = await session.get(SubtitleCache, (content_id, page))
        if cached and cached.payload["bvid"] == raw.external_id:
            return {**cached.payload, "cache_hit": True, "fetched_at": cached.fetched_at}
    _, cookies = await load_credentials(session)
    if not cookies:
        return {"status": "login_required"}
    collector = BilibiliSubtitles(cookies)
    try:
        async with asyncio.timeout(30):
            result = await fetch_with_fallback(
                collector, session, "bilibili", lambda: collector.fetch(raw.external_id, page)
            )
    except ValueError as exc:
        raise HTTPException(400, "视频编号无效") from exc
    except (CollectorError, TimeoutError):
        raise HTTPException(502, "暂时无法获取字幕，请稍后重试") from None
    if result["status"] == "invalid_page":
        raise HTTPException(404, "该分 P 不存在")
    if result["status"] == "ready":
        await save_subtitles(session, content_id, result, refresh=refresh)
        await session.commit()
        # 提交后在新快照读取，确保 MySQL REPEATABLE READ 下能看到并发先写入的字幕和时间。
        saved = await session.get(SubtitleCache, (content_id, page), populate_existing=True)
        if saved is None:
            return {**result, "cache_hit": False, "fetched_at": utcnow()}
        return {**saved.payload, "cache_hit": False, "fetched_at": saved.fetched_at}
    return result


@router.patch("/contents/{content_id}")
async def edit_content(
    content_id: int,
    body: dict,
    session: AsyncSession = Depends(get_session),
):
    """人工修订标题/正文：按设计原则产生新版本，不改写既有版本与原始数据。"""
    title = str(body.get("title") or "").strip() or None
    text = str(body.get("text") or "").strip() or None
    if title is None and text is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "标题与正文不能同时为空")
    await _get_content_or_404(session, content_id, lock=True)
    latest_version = await session.scalar(
        select(ContentVersion)
        .where(ContentVersion.raw_content_id == content_id)
        .order_by(ContentVersion.version.desc())
        .limit(1)
        .with_for_update()
    )
    if body.get("base_version") is not None and (
        not latest_version or body["base_version"] != latest_version.version
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "编辑期间已有新版本，请保留修改并重新打开核对")
    if latest_version is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "该内容暂无可编辑的解析版本")
    from app.services.fulfillment import capture_content_fulfillment
    from app.services.events import run_aggregation

    snapshots = await capture_content_fulfillment(session, content_id)
    title = title if title is not None else latest_version.title
    text = text if text is not None else latest_version.text
    parser = latest_version.parser_version.partition("+admin")[0][:10]
    new_version = ContentVersion(
        raw_content_id=content_id,
        version=latest_version.version + 1,
        title=title,
        text=text,
        normalized_json={**(latest_version.normalized_json or {}), "title": title, "text": text},
        parser_version=f"{parser}+admin",
        category=latest_version.category,
    )
    session.add(new_version)
    await run_aggregation(session, product_snapshots=snapshots)
    await session.commit()
    invalidate_official_links_cache()
    return {"id": content_id, "version": new_version.version}


@router.post("/contents/{content_id}/review")
async def rereview_content(
    content_id: int,
    session: AsyncSession = Depends(get_session),
    queue=Depends(get_queue),
):
    """强制重跑，队列、预算或模型异常时仍保留既有判定及人工决定。"""
    raw = await _get_content_or_404(session, content_id)
    if raw.platform == "xiaoheihe" or get_community(raw.community).domain == "feed" or not raw.latest_version_id:
        raise HTTPException(422, "该内容不参与初审")
    try:
        job_id = await queue.enqueue_review([content_id], force=True)
    except Exception as exc:
        raise HTTPException(503, "审核队列暂不可用，请稍后重试") from exc
    if job_id is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "未新增审核任务，可能正在处理中，请稍后重试")
    return {"id": content_id, "status": "queued"}


# ---------- 事件复核 ----------


@router.get("/events", response_model=EventListOut)
async def list_events(
    q: str | None = Query(default=None, max_length=100),
    category: str | None = Query(default=None),
    community: str | None = COMMUNITY_OPTIONAL_QUERY_DEP,
    include_inactive: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    conditions = []
    if not include_inactive:
        conditions.append(Event.is_active.is_(True))
    if term := (q or "").strip():
        if term.startswith("#") and term[1:].isdecimal() and len(term) <= 11:
            conditions.append(Event.id == int(term[1:]))
        else:
            conditions.append(Event.title.icontains(term, autoescape=True))
    if category:
        conditions.append(Event.category == category)
    if community:
        conditions.append(Event.community == community)
    total = await session.scalar(select(func.count(Event.id)).where(*conditions)) or 0
    events = list(
        (
            await session.execute(
                select(Event)
                .where(*conditions)
                .order_by(Event.last_updated_at.desc(), Event.id.desc())
                .limit(limit)
                .offset(offset)
            )
        ).scalars()
    )
    items = await events_to_out(session, events, include_detail=True)
    return EventListOut(items=items, total=total)


@router.put("/events/{event_id}", response_model=EventOut)
async def update_event(
    event_id: int,
    body: EventUpdate,
    session: AsyncSession = Depends(get_session),
):
    event = await session.get(Event, event_id)
    if event is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "event not found")
    from app.services.fulfillment import build_fulfillment_snapshot, sync_product_signals

    before = await build_fulfillment_snapshot(session, event.product_id) if event.product_id else None
    changes: list[str] = []
    for field, value in body.model_dump(exclude_unset=True).items():
        if getattr(event, field) != value:
            setattr(event, field, value)
            changes.append(field)
    if changes:
        if "summary" in changes:
            from app.clock import utcnow

            event.summary_status = "manual" if event.summary else None
            event.summary_updated_at = utcnow() if event.summary else None
        event.manual_locked = True  # 人工编辑后锁定，引擎不再覆盖（§12）
        session.add(
            EventRevision(
                event_id=event.id, actor="admin", note=f"人工编辑字段：{', '.join(changes)}"
            )
        )
        if event.product_id:
            await sync_product_signals(session, event.product_id, before=before)
    await session.commit()
    await session.refresh(event)
    return (await events_to_out(session, [event], include_detail=True))[0]


@router.post("/events/{event_id}/lock", response_model=EventOut)
async def set_lock(
    event_id: int,
    locked: bool = Query(...),
    session: AsyncSession = Depends(get_session),
):
    event = await session.get(Event, event_id)
    if event is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "event not found")
    event.manual_locked = locked
    session.add(
        EventRevision(
            event_id=event.id,
            actor="admin",
            note="人工锁定，引擎暂停改动" if locked else "解除锁定，恢复引擎维护",
        )
    )
    await session.commit()
    await session.refresh(event)
    return (await events_to_out(session, [event], include_detail=True))[0]


@router.post("/events/{event_id}/split", response_model=EventOut)
async def split_event_endpoint(
    event_id: int,
    body: EventSplitRequest,
    session: AsyncSession = Depends(get_session),
):
    from app.services.events import split_event

    try:
        event = await split_event(session, event_id, body.content_ids)
    except ValueError as exc:
        if str(exc) in {"event_not_found", "evidence_not_found"}:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    if event.category == "ai_news":
        from app.models import NewsGrouping
        from sqlalchemy import update
        await session.execute(update(NewsGrouping).where(NewsGrouping.raw_content_id.in_(body.content_ids))
            .values(event_id=event.id, story_id=event.id))
    await session.commit()
    await session.refresh(event)
    return (await events_to_out(session, [event], include_detail=True))[0]


@router.delete("/events/{event_id}/evidences/{content_id}")
async def remove_event_evidence(
    event_id: int,
    content_id: int,
    session: AsyncSession = Depends(get_session),
):
    from app.services.events import exclude_evidence

    try:
        remaining, deactivated = await exclude_evidence(session, event_id, content_id)
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    await session.commit()
    return {
        "removed": True,
        "remaining_evidences": remaining,
        "deactivated": deactivated,
    }


@router.post("/events/{event_id}/summarize")
async def regenerate_event_summary(
    event_id: int,
    session: AsyncSession = Depends(get_session),
):
    from app.services.ai import summarize_event

    result = await summarize_event(session, event_id, force=True)
    if result.get("status") == "failed":
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, result.get("reason", "AI 摘要失败"))
    if result.get("status") == "skipped":
        code = (
            status.HTTP_404_NOT_FOUND
            if result.get("reason") == "event_not_found"
            else status.HTTP_409_CONFLICT
        )
        raise HTTPException(code, result.get("reason", "摘要任务已跳过"))
    return result


@router.post("/events/merge")
async def merge_events(
    body: EventMergeRequest, session: AsyncSession = Depends(get_session)
):
    if body.source_id == body.target_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "cannot merge into itself")
    # 同时有人合并或重复点击时，按一致顺序锁住两个事件，再核对状态。
    events = {event.id: event for event in await session.scalars(
        select(Event).where(Event.id.in_([body.source_id, body.target_id])).order_by(Event.id)
        .with_for_update().execution_options(populate_existing=True)
    )}
    source, target = events.get(body.source_id), events.get(body.target_id)
    if source is None or target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "event not found")
    if source.community != target.community:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "只能合并同一分区的事件")
    if (source.category == "ai_news") != (target.category == "ai_news"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "资讯事件只能与资讯事件合并")
    if source.product_id != target.product_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "商品事件只能与同一商品的事件合并")
    if not source.is_active or not target.is_active:
        raise HTTPException(status.HTTP_409_CONFLICT, "事件已停用，请刷新后重试")

    existing = set(
        await session.scalars(
            select(Evidence.raw_content_id).where(Evidence.event_id == target.id)
        )
    )
    moved = 0
    for evidence in list(
        (
            await session.execute(
                select(Evidence).where(Evidence.event_id == source.id, Evidence.role != "excluded")
            )
        ).scalars()
    ):
        if evidence.raw_content_id in existing:
            await session.delete(evidence)
            continue
        evidence.event_id = target.id
        moved += 1
    source.is_active = False
    source.manual_locked = True
    target.manual_locked = True
    if source.category == "ai_news":
        from app.models import NewsGrouping
        from sqlalchemy import update
        target_story = await session.scalar(select(NewsGrouping.story_id).where(NewsGrouping.event_id == target.id).limit(1)) or target.id
        await session.execute(update(NewsGrouping).where(NewsGrouping.event_id == source.id)
            .values(event_id=target.id, story_id=target_story))
        await session.execute(update(NewsGrouping).where(NewsGrouping.story_id == source.id).values(story_id=target_story))
    session.add(
        EventRevision(
            event_id=target.id,
            actor="admin",
            note=f"合并事件 #{source.id}（迁入 {moved} 条证据）",
        )
    )
    if target.product_id:
        from app.services.fulfillment import sync_product_signals

        await sync_product_signals(session, target.product_id)
    await session.commit()
    return {"merged": True, "moved_evidences": moved, "deactivated": source.id}


@router.post("/events/recompute")
async def recompute_events(session: AsyncSession = Depends(get_session)):
    from app.services.events import run_aggregation

    stats = await run_aggregation(session)
    await session.commit()
    return {
        "events_created": stats.events_created,
        "evidences_added": stats.evidences_added,
        "evidences_removed": stats.evidences_removed,
        "events_deactivated": stats.events_deactivated,
        "revisions_written": stats.revisions_written,
        "stage_advances": stats.stage_advances,
        "skipped_locked": stats.skipped_locked,
    }
