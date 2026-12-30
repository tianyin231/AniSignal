"""Admin 内容与事件复核 API：内容检索/编辑/隐藏/重审与事件编辑/锁定/拆分/合并/重算。"""

import asyncio
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.api.deps import get_queue, require_admin
from app.clock import utcnow
from app.communities import COMMUNITY_OPTIONAL_QUERY_DEP, COMMUNITY_SYNC_DEP, DEFAULT_COMMUNITY, get_community
from app.db import get_session
from app.models.collect_target import CollectTarget
from app.models.content import ContentReview, ContentVersion, MetricSnapshot, RawContent, SubtitleCache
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


@router.get("/contents", response_model=ContentListOut)
async def list_contents(
    platform: str | None = Query(default=None),
    community: str | None = COMMUNITY_OPTIONAL_QUERY_DEP,
    hidden: bool | None = Query(default=None),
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

    core_terms: set[str] = set()
    core_rows = await session.scalars(
        select(CollectTarget).where(CollectTarget.tier == "core")
    )
    for target in core_rows:
        if target.target_type == "keyword_search" and target.target_value:
            core_terms.add(target.target_value)
        if target.display_name:
            core_terms.add(target.display_name)
        for term in target.co_terms or []:
            if term:
                core_terms.add(term)

    # 分级筛选时全量扫描后 Python 过滤分页（SQL offset 会漏掉窗口外的匹配行）；
    # 两阶段先查 ID 再水合，避免 RawContent.raw_json 撑爆 MySQL sort_buffer
    page_ids = list(
        await session.scalars(
            select(RawContent.id)
            .join(Source, RawContent.source_id == Source.id, isouter=True)
            .join(ContentReview, ContentReview.raw_content_id == RawContent.id, isouter=True)
            .where(*conditions)
            .order_by(RawContent.collected_at.desc(), RawContent.id.desc())
            .limit(2000 if tier is not None else limit)
            .offset(0 if tier is not None else offset)
        )
    )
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
    all_items = []
    content_tiers: dict[int, str] = {}
    for raw, name in rows:
        keywords = raw.matched_keywords or []
        content_tier = (
            "core"
            if any(str(k) in core_terms for k in keywords)
            else "general"
            if keywords
            else "none"
        )
        if tier is not None and content_tier != tier:
            continue
        all_items.append((raw, name, content_tier))
        content_tiers[raw.id] = content_tier
    if tier is not None:
        total = len(all_items)
        page_items = all_items[offset:offset + limit]
    else:
        page_items = all_items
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
    latest_metrics: dict[int, dict] = {}
    if content_ids:
        version_rows = await session.execute(
            select(ContentVersion)
            .options(defer(ContentVersion.text), defer(ContentVersion.normalized_json))
            .where(ContentVersion.raw_content_id.in_(content_ids))
            .order_by(ContentVersion.raw_content_id, ContentVersion.version.desc())
        )
        for version in version_rows.scalars():
            latest_versions.setdefault(version.raw_content_id, version)
        snapshot_rows = await session.execute(
            select(MetricSnapshot)
            .where(MetricSnapshot.raw_content_id.in_(content_ids))
            .order_by(MetricSnapshot.raw_content_id, MetricSnapshot.id.desc())
        )
        for snapshot in snapshot_rows.scalars():
            latest_metrics.setdefault(snapshot.raw_content_id, snapshot.metrics)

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
            latest_metrics=latest_metrics.get(raw.id),
            hidden=raw.hidden,
            tier=content_tiers[raw.id],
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

    if tier is None:
        total = await session.scalar(
            select(func.count(RawContent.id))
            .join(ContentReview, ContentReview.raw_content_id == RawContent.id, isouter=True)
            .where(*conditions)
        ) or 0
    return ContentListOut(items=items, total=total)


async def _get_content_or_404(session: AsyncSession, content_id: int) -> RawContent:
    raw = await session.get(RawContent, content_id)
    if raw is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "content not found")
    return raw


@router.patch("/contents/{content_id}/visibility")
async def set_content_visibility(
    content_id: int,
    body: dict,
    session: AsyncSession = Depends(get_session),
):
    """人工下架/恢复：公开侧立即排除 hidden 内容，AI 不会再自动改动人工状态。"""
    raw = await _get_content_or_404(session, content_id)
    from app.services.events import refresh_content_fulfillment
    from app.services.fulfillment import capture_content_fulfillment

    snapshots = await capture_content_fulfillment(session, content_id)
    from app.communities import get_community

    raw.hidden = bool(body.get("hidden"))
    if get_community(raw.community).domain == "news":
        session.add(
            NewsArchive(
                kind="visibility",
                key=f"{time.time_ns():020d}-{uuid.uuid4().hex[:8]}",
                raw_content_id=raw.id,
                payload={"hidden": raw.hidden, "reason": "admin_contents"},
                created_at=utcnow(),
            )
        )
    await refresh_content_fulfillment(session, snapshots, reaggregate=not raw.hidden)
    await session.commit()
    from app.services.public_cache import bump_visibility_version

    await bump_visibility_version()
    invalidate_official_links_cache()
    return {"id": raw.id, "hidden": raw.hidden}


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
    from app.services.public_cache import bump_visibility_version

    await bump_visibility_version()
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
    raw = await _get_content_or_404(session, content_id)
    latest_version = await session.scalar(
        select(ContentVersion)
        .where(ContentVersion.raw_content_id == content_id)
        .order_by(ContentVersion.version.desc())
        .limit(1)
    )
    if latest_version is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "该内容暂无可编辑的解析版本")
    from app.services.fulfillment import capture_content_fulfillment
    from app.services.events import run_aggregation

    snapshots = await capture_content_fulfillment(session, content_id)
    new_version = ContentVersion(
        raw_content_id=content_id,
        version=latest_version.version + 1,
        title=title if title is not None else latest_version.title,
        text=text if text is not None else latest_version.text,
        normalized_json=latest_version.normalized_json,
        parser_version=f"{latest_version.parser_version}+admin",
        category=latest_version.category,
    )
    session.add(new_version)
    await run_aggregation(session, product_snapshots=snapshots)
    await session.commit()
    from app.services.public_cache import bump_visibility_version

    await bump_visibility_version()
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
                .order_by(Event.last_updated_at.desc())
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
    source = await session.get(Event, body.source_id)
    target = await session.get(Event, body.target_id)
    if source is None or target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "event not found")
    if (source.category == "ai_news" or target.category == "ai_news") and (
        source.category != target.category or source.community != target.community
    ):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "资讯事件只能在同一分区内合并")

    existing = set(
        await session.scalars(
            select(Evidence.raw_content_id).where(Evidence.event_id == target.id)
        )
    )
    moved = 0
    for evidence in list(
        (await session.execute(select(Evidence).where(Evidence.event_id == source.id))).scalars()
    ):
        if evidence.raw_content_id in existing:
            await session.delete(evidence)
            continue
        evidence.event_id = target.id
        moved += 1
    source.is_active = False
    source.manual_locked = True
    if source.category == "ai_news":
        from app.models import NewsGrouping
        from sqlalchemy import update
        target_story = await session.scalar(select(NewsGrouping.story_id).where(NewsGrouping.event_id == target.id).limit(1)) or target.id
        await session.execute(update(NewsGrouping).where(NewsGrouping.event_id == source.id)
            .values(event_id=target.id, story_id=target_story))
        await session.execute(update(NewsGrouping).where(NewsGrouping.story_id == source.id).values(story_id=target_story))
        target.manual_locked = True
    session.add(
        EventRevision(
            event_id=target.id,
            actor="admin",
            note=f"合并事件 #{source.id}（迁入 {moved} 条证据）",
        )
    )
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
