"""公开主题流总览、GitHub Trending 刊物与 Steam 实时在线趋势接口。"""

from collections import Counter
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.public import (
    COMMUNITY_AGGREGATE_QUERY,
    MAX_PUBLIC_OFFSET,
    PUBLIC_CACHE_SECONDS,
    _excerpt,
    _latest_metrics,
    _merge_topics,
    public_view_key,
    visibility_key,
)
from app.clock import utcnow
from app.communities import COMMUNITIES, CommunityOrAllSlug, CommunitySlug
from app.db import get_session
from app.models import CollectTarget, ContentTopic, ContentVersion, RawContent, Source
from app.services.columns import column_archive, has_source_columns
from app.services.hidden_communities import request_blocks
from app.services.public_cache import CACHE_PREFIX, cached_dict
from app.services.urls import public_target_name, safe_link, safe_media_url

router = APIRouter(prefix="/api")

_STEAM_CACHE_HOURS = frozenset({24, 72, 168, 720})


@router.get("/columns")
async def columns(
    request: Request,
    community: CommunityOrAllSlug = COMMUNITY_AGGREGATE_QUERY,
    column: str | None = Query(default=None, min_length=1, max_length=48),
    q: str = Query(default="", max_length=100),
    channel: Literal["all", "official", "community"] = "all",
    topic: Literal["all", "update", "preview", "pool", "activity", "issue", "revision"] = "all",
    quiet: bool = False,
    order: Literal["asc", "desc"] = "desc",
    limit: int = Query(default=30, ge=1, le=60),
    offset: int = Query(default=0, ge=0, le=MAX_PUBLIC_OFFSET),
    session: AsyncSession = Depends(get_session),
):
    blocks = request_blocks(request)
    cache = getattr(request.app.state, "redis", None)
    cache_key = None
    catalog_cache_key = None
    if cache is not None and not blocks:
        # 隐藏记录有独立索引。可见范围变化时立即绕开旧缓存，包括目录及关联公告。
        visibility = await visibility_key(session)
        catalog_cache_key = f"{visibility}:{community}"
        if not q.strip() and limit in (30, 60) and offset in range(0, limit * 5, limit):
            cache_key = (
                f"{CACHE_PREFIX}columns:{visibility}:{community}:{column or ''}:"
                f"{channel}:{topic}:{quiet}:{order}:{limit}:{offset}"
            )

    async def _load():
        archive = await column_archive(
            session, community, blocks.scoped(community), column=column,
            channel=channel, topic=topic, quiet=quiet, order=order, offset=offset, limit=limit, q=q.strip(),
            catalog_cache_key=catalog_cache_key,
        )
        if archive is None:
            raise HTTPException(404, "专栏不存在或当前不可见")
        return archive

    return await cached_dict(cache, cache_key, PUBLIC_CACHE_SECONDS, _load)


@router.get("/feeds/overview")
async def feed_overview(
    request: Request,
    community: CommunitySlug = Query(...),
    session: AsyncSession = Depends(get_session),
):
    """独立主题流信号台总览（小黑盒 / 开源 / 自建 feed 分区）：头图焦点、近期热门、话题分布与来源健康。"""
    from app.models import ContentBrief
    from app.services.content_brief import load_briefs_map
    from app.services.xiaoheihe import XIAOHEIHE_KEY, xiaoheihe_source_status

    cache = getattr(request.app.state, "redis", None)
    from app.services import settings
    from app.services.classify import HIDDEN_CATEGORIES

    blocks = request_blocks(request).scoped(community)
    hidden = settings.hidden_platforms(await settings.get_media_visibility(session))
    cache_key = await public_view_key(session, cache, f"feed-overview:v3:{community}") if not blocks and not hidden else None
    visible = [
        RawContent.community == community, RawContent.visible, RawContent.latest_version_id.is_not(None),
        RawContent.latest_category.notin_(HIDDEN_CATEGORIES) | RawContent.latest_category.is_(None),
        *blocks.platform_conditions(RawContent.platform, RawContent.community),
    ]
    if hidden:
        visible.append(RawContent.platform.notin_(hidden))

    async def _load() -> dict:
        now = utcnow()
        pub_ts = func.coalesce(RawContent.published_at, RawContent.collected_at)
        total_count, recent_24h, updated_at = (await session.execute(
            select(
                func.count(),
                func.count(case((RawContent.collected_at >= now - timedelta(hours=24), 1))),
                func.max(func.coalesce(RawContent.last_revision_at, RawContent.collected_at)),
            ).where(*visible)
        )).one()
        brief_count = await session.scalar(
            select(func.count(ContentBrief.raw_content_id))
            .join(RawContent, RawContent.id == ContentBrief.raw_content_id)
            .join(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
            .where(*visible, ContentBrief.content_version == ContentVersion.version)
        ) or 0

        ids = list(
            await session.scalars(
                select(RawContent.id)
                .where(*visible)
                .order_by(pub_ts.desc(), RawContent.id.desc())
                .limit(120)
            )
        )
        # 大正文的原始 JSON 和解析输入均不参与评分，只取展示字段及两个 JSON 子项。
        rows = (await session.execute(
            select(
                RawContent.id, RawContent.platform, RawContent.content_type, RawContent.external_id,
                RawContent.url, RawContent.published_at, RawContent.collected_at, Source.name.label("source_name"),
                ContentVersion.title, ContentVersion.text,
                ContentVersion.normalized_json["media"].label("media"),
                ContentVersion.normalized_json["extra"]["topics"].label("topics"),
            )
            .join(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
            .outerjoin(Source, Source.id == RawContent.source_id)
            .where(RawContent.id.in_(ids))
        )).all() if ids else []

        metrics_map = await _latest_metrics(session, ids)
        briefs_map = await load_briefs_map(session, ids)

        topic_counter: Counter[str] = Counter()
        display_names = {}
        scored: list[tuple[int, dict]] = []
        by_id = {row.id: row for row in rows}
        for raw in (by_id[rid] for rid in ids if rid in by_id):
            raw_media = raw.media or []
            media = [m for m in raw_media if isinstance(m, str)] if isinstance(raw_media, list) else []
            brief = briefs_map.get(raw.id)
            item_topics = _merge_topics({"topics": raw.topics}, brief, limit=12)
            for t in item_topics:
                display_names.setdefault(t.casefold(), t)
                topic_counter[t.casefold()] += 1

            m = metrics_map.get(raw.id) or {}
            if raw.content_type == "repo":
                score = int(m.get("view") or 0) * 10 + int(m.get("like") or 0)
            else:
                score = int(m.get("like") or 0) * 3 + int(m.get("reply") or 0) * 2 + int(m.get("view") or 0)
            scored.append(
                (
                    score,
                    {
                        "id": raw.id,
                        "platform": raw.platform,
                        "content_type": raw.content_type,
                        "title": raw.title or raw.external_id,
                        "excerpt": _excerpt(raw.text or ""),
                        "brief": brief,
                        "cover": safe_media_url(media[0]) if media else None,
                        "media_count": len(media),
                        "source_name": raw.source_name,
                        "published_at": raw.published_at,
                        "collected_at": raw.collected_at,
                        "metrics": m or None,
                        "topics": item_topics[:4],
                        "url": safe_link(raw.url),
                    },
                )
            )

        # 分数相同时沿用上面的发布时间顺序，倒序导入旧帖不会挤掉新帖。
        hot_sorted = sorted(scored, key=lambda pair: pair[0], reverse=True)
        hot_items = [item for _, item in hot_sorted[:5]]

        # 头图焦点：优先带封面的高互动内容，其次带 AI 解读的热门内容，最后取首条
        lead = (
            next((item for _, item in hot_sorted if item.get("cover")), None)
            or next((item for _, item in hot_sorted if item.get("brief")), None)
            or (hot_items[0] if hot_items else None)
        )

        target_rows = (await session.execute(
            select(
                CollectTarget.display_name, CollectTarget.target_value, CollectTarget.platform,
                CollectTarget.target_type, CollectTarget.last_success_at, CollectTarget.last_change_at,
                CollectTarget.consecutive_failures, CollectTarget.last_error,
            )
            .where(CollectTarget.community == community, CollectTarget.enabled.is_(True))
            .order_by(CollectTarget.id.asc())
        )).all()
        sources = [
            {
                "name": public_target_name(t.display_name, t.target_value),
                "platform": t.platform,
                "target_type": t.target_type,
                "last_success_at": t.last_success_at,
                "last_change_at": t.last_change_at,
                "consecutive_failures": t.consecutive_failures,
            }
            for t in target_rows
        ]

        if community == XIAOHEIHE_KEY:
            st = await xiaoheihe_source_status(session, target_rows, updated_at)
            checked_at, stale = st.checked_at, st.stale
        else:
            checked_at = max((t.last_success_at for t in target_rows if t.last_success_at), default=None)
            stale = bool(target_rows and all(t.last_error for t in target_rows))

        # 热门顺序取近期 120 条，数量则与点开话题后的全部可见历史一致。
        top = sorted(topic_counter, key=lambda key: (-topic_counter[key], key))[:14]
        counts = dict((await session.execute(
            select(ContentTopic.topic_key, func.count())
            .join(RawContent, RawContent.id == ContentTopic.raw_content_id)
            .where(*visible, ContentTopic.topic_key.in_(top)).group_by(ContentTopic.topic_key)
        )).all()) if top else {}
        topics = [{"name": display_names[key], "count": counts[key]} for key in top if key in counts]

        meta = COMMUNITIES.get(community)
        return {
            "community": community,
            "has_source_columns": bool(meta and meta.active and meta.domain == "feed"
                                       and await has_source_columns(session, community)),
            "total_count": total_count,
            "recent_24h_count": recent_24h,
            "brief_count": brief_count,
            "ai_summary": bool(meta and meta.ai_summary),
            "updated_at": updated_at,
            "checked_at": checked_at,
            "stale": stale,
            "lead": lead,
            "hot_items": hot_items,
            "topics": topics,
            "sources": sources,
        }

    return await cached_dict(cache, cache_key, PUBLIC_CACHE_SECONDS, _load)


@router.get("/git-trending/editions")
async def git_trending_editions(
    request: Request,
    community: CommunitySlug = Query(...),
    period: str | None = Query(default=None, pattern="^(|daily|weekly|monthly)$"),
    period_key: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=30, ge=1, le=90),
    session: AsyncSession = Depends(get_session),
):
    """GitHub Trending 分期刊物（日刊 / 周刊 / 月刊）：返回跨期去重与上榜打标后的完整榜单及往期目录。"""
    from app.services.git_trending import get_trending_editions_view

    clean_period = period or None
    clean_key = (period_key or "").strip() or None
    cache = getattr(request.app.state, "redis", None)
    cache_key = (
        await public_view_key(session, cache, f"git-trending:{community}:{clean_period or 'auto'}:{clean_key or 'latest'}:{limit}")
    )
    return await cached_dict(
        cache,
        cache_key,
        PUBLIC_CACHE_SECONDS,
        lambda: get_trending_editions_view(
            session,
            community=community,
            period=clean_period,
            period_key=clean_key,
            limit=limit,
        ),
    )


@router.get("/steam/pulse")
async def steam_pulse(
    request: Request,
    community: CommunityOrAllSlug = COMMUNITY_AGGREGATE_QUERY,
    hours: int = Query(default=168, ge=24, le=720),
    session: AsyncSession = Depends(get_session),
):
    """分区或聚合首页（all）的 Steam 实时在线人数与好评率趋势；未接入 Steam 时返回空列表。"""
    from app.services.steam import get_steam_pulse

    blocks = request_blocks(request).scoped(community)
    if "steam" in blocks.raw_platforms("game"):
        return {"community": community, "hours": hours, "apps": []}
    cache = getattr(request.app.state, "redis", None)
    cache_key = (
        await public_view_key(session, cache, f"steam-pulse:{community}:{hours}")
        if (not blocks and hours in _STEAM_CACHE_HOURS)
        else None
    )
    return await cached_dict(
        cache,
        cache_key,
        PUBLIC_CACHE_SECONDS,
        lambda: get_steam_pulse(
            session,
            community,
            hours=hours,
            exclude_communities=blocks.communities,
        ),
    )
