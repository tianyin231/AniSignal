"""小黑盒主题流：能力探测、状态汇总与热帖兼容刷新。"""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.collectors.base import CollectorError
from app.collectors.xiaoheihe import XiaoheiheCollector
from app.communities import COMMUNITIES
from app.models import CollectTarget, ContentVersion, CustomFeedSource, RawContent
from app.models.enums import Platform
from app.schemas.api import ContentFeedStatus
from app.schemas.content import NormalizedContent
from app.services.collector_proxy import fetch_with_fallback
from app.services.ingest import ingest_items
from app.services.settings import get_effective_xiaoheihe, xiaoheihe_public_view

XIAOHEIHE_KEY = Platform.XIAOHEIHE.value
XIAOHEIHE_KIND = "hot_posts"
XIAOHEIHE_ACCOUNT_KIND = "xhh_account"
XIAOHEIHE_KEYWORD_KIND = "xhh_keyword"
XIAOHEIHE_TARGET = "hot"
XIAOHEIHE_INTERVAL_MINUTES = 120
XIAOHEIHE_LIMIT = 30


async def xiaoheihe_capabilities(session: AsyncSession | None) -> dict:
    return xiaoheihe_public_view(await get_effective_xiaoheihe(session))


async def xiaoheihe_hot_configured(session: AsyncSession | None) -> bool:
    meta = COMMUNITIES.get(XIAOHEIHE_KEY)
    if not (meta and meta.active):
        return False
    return bool((await xiaoheihe_capabilities(session))["hot_enabled"])


async def get_xiaoheihe_source(session: AsyncSession) -> CustomFeedSource | None:
    return await session.scalar(select(CustomFeedSource).where(
        CustomFeedSource.platform == XIAOHEIHE_KEY,
        CustomFeedSource.kind == XIAOHEIHE_KIND,
        CustomFeedSource.target_value == XIAOHEIHE_TARGET,
    ))


async def xiaoheihe_feed_status(session: AsyncSession) -> ContentFeedStatus:
    targets = list((await session.execute(select(
        CollectTarget.last_success_at, CollectTarget.last_error,
    ).where(
        CollectTarget.community == XIAOHEIHE_KEY,
        CollectTarget.enabled.is_(True),
    ))).all())
    updated_at = await session.scalar(select(func.max(
        func.coalesce(RawContent.last_revision_at, RawContent.collected_at)
    )).where(
        RawContent.community == XIAOHEIHE_KEY,
        RawContent.platform == XIAOHEIHE_KEY,
        RawContent.visible,
    ))
    return await xiaoheihe_source_status(session, targets, updated_at)


async def xiaoheihe_source_status(session: AsyncSession, targets, updated_at) -> ContentFeedStatus:
    """热帖可能由共享源刷新。复用调用方的可见内容时间和已启用采集目标。"""
    caps = await xiaoheihe_capabilities(session)
    source = await get_xiaoheihe_source(session) if caps["hot_enabled"] else None
    automatic = bool(caps["hot_enabled"] or targets)
    candidates = [t.last_success_at for t in targets if t.last_success_at is not None]
    if source and source.last_success_at is not None:
        candidates.append(source.last_success_at)
    checked_at = max(candidates, default=None)
    stale = bool((source and source.last_error) or (targets and all(t.last_error for t in targets)))
    return ContentFeedStatus(automatic=automatic, checked_at=checked_at, updated_at=updated_at, stale=stale)


async def refresh_xiaoheihe_items(session: AsyncSession) -> list[NormalizedContent]:
    cfg = await get_effective_xiaoheihe(session)
    if not (cfg["bridge_url"] or cfg["feed_url"]):
        raise CollectorError("未配置小黑盒热帖采集源，请先在管理端站点设置中配置网关或公开 RSS 地址")

    collector = XiaoheiheCollector()
    collector.configure(cfg)
    result = await fetch_with_fallback(
        collector, session, XIAOHEIHE_KEY, lambda: collector.fetch("hot_posts", XIAOHEIHE_TARGET, XIAOHEIHE_LIMIT),
    )
    from app.parsers.xiaoheihe import parse_post

    posts: dict[str, dict] = {}
    for raw in result.items:
        try:
            post = parse_post(raw)
        except ValueError:
            continue
        posts[post.external_id] = raw
    if not posts:
        raise CollectorError("小黑盒热帖源本轮没有返回可用的公开原帖")

    other_partitions = set(await session.scalars(select(RawContent.external_id).where(
        RawContent.platform == XIAOHEIHE_KEY,
        RawContent.community != XIAOHEIHE_KEY,
        RawContent.external_id.in_(posts),
    )))
    batch = [raw for key, raw in posts.items() if key not in other_partitions]
    if batch:
        stats = await ingest_items(session, "xiaoheihe_posts", batch, XIAOHEIHE_KEY)
        if len(stats.errors) == len(batch):
            raise CollectorError("小黑盒热帖源本轮收录失败")

    versions = await session.scalars(select(ContentVersion.normalized_json)
        .join(RawContent, RawContent.latest_version_id == ContentVersion.id)
        .where(RawContent.platform == XIAOHEIHE_KEY, RawContent.community == XIAOHEIHE_KEY,
               RawContent.visible)
        .order_by(func.coalesce(RawContent.published_at, RawContent.collected_at).desc(), RawContent.id.desc())
        .limit(XIAOHEIHE_LIMIT))
    return [NormalizedContent.model_validate(version) for version in versions]
