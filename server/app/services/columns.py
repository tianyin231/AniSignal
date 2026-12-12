"""专栏只索引当前可见内容；相同版本中的公告、事件和各自的修订仍独立。"""

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.communities import COMMUNITIES, is_all_community
from app.models import ContentSchedule, ContentVersion, Event, Evidence, RawContent, Source
from app.release_tags import highlight_kind, prefer_localized, release_name
from app.services.calendar import schedule_entry, schedule_topic
from app.services.content_diff import load_revision_summaries
from app.services.hidden_communities import Blocks
from app.services.redeem_codes import public_redeem_codes
from app.services.urls import safe_link, safe_media_url


_PUBLISHED = func.coalesce(RawContent.published_at, RawContent.collected_at)
_OFFICIAL = Source.identity == "official"
_WEB = ("web_page", "rss")
_SOURCE = or_(RawContent.platform.in_(_WEB),
              and_(RawContent.platform == "github", RawContent.content_type == "release"))
_WATCH_MODE = ContentVersion.normalized_json["extra"]["watch_mode"].as_string()
# 游戏分区可把官方 RSS、官网列表作为版本依据。通用单页的修订只在来源专栏展示。
_GAME = and_(
    ContentVersion.release_tag.is_not(None),
    RawContent.platform != "github",
    or_(RawContent.platform.notin_(_WEB),
        and_(_OFFICIAL, or_(RawContent.platform == "rss", _WATCH_MODE == "list_watch"))),
)


async def content_column(
    session: AsyncSession, raw: RawContent, version: ContentVersion | None, source: Source | None,
) -> str | None:
    """社区文章也可返回已有专栏，但不能靠它单独创建版本。"""
    meta = COMMUNITIES.get(raw.community)
    if not meta or not meta.active or meta.domain == "news" or not version or not source:
        return None
    if raw.platform in _WEB or (raw.platform == "github" and raw.content_type == "release"):
        return f"{raw.community}:s{source.id}"
    if meta.domain != "game" or raw.platform == "github" or not version.release_tag:
        return None
    if source.identity != "official" and not await session.scalar(
        _visible(RawContent.id).where(RawContent.community == raw.community, _GAME, _OFFICIAL,
                                      ContentVersion.release_tag == version.release_tag).limit(1)
    ):
        return None
    return f"{raw.community}:v{version.release_tag}"


def _visible(*fields):
    return (
        select(*fields).select_from(RawContent)
        .join(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
        .join(Source, Source.id == RawContent.source_id)
        .where(RawContent.hidden.is_(False))
    )


async def has_source_columns(session: AsyncSession, community: str) -> bool:
    return bool(await session.scalar(_visible(RawContent.id).where(RawContent.community == community, _SOURCE).limit(1)))


async def _catalog(session: AsyncSession, community: str, blocks: Blocks) -> list[dict]:
    scope = [
        key for key, meta in COMMUNITIES.items()
        if meta.active and meta.domain != "news"
        and (key not in blocks.communities if is_all_community(community) else key == community)
    ]
    games = [key for key in scope if COMMUNITIES[key].domain == "game"]
    allowed = blocks.platform_conditions(RawContent.platform, RawContent.community)
    official_count = func.count(case((_OFFICIAL, 1)))
    stats = (func.count(), func.min(_PUBLISHED), func.max(_PUBLISHED))
    # 社区猜测不能单独生成版本；游戏目录按官方最近发布时间排序，旧版攻略不会挤到首位。
    versions = await session.execute(
        _visible(RawContent.community, ContentVersion.release_tag, official_count, *stats)
        .where(RawContent.community.in_(games), _GAME, *allowed)
        .group_by(RawContent.community, ContentVersion.release_tag)
        .having(official_count > 0)
        .order_by(func.max(case((_OFFICIAL, _PUBLISHED))).desc(), func.max(RawContent.id).desc())
    )
    catalog = [
        dict(key=f"{key}:v{tag}", community=key, kind="version", name=tag, official=official,
             count=count, first_at=first, last_at=last)
        for key, tag, official, count, first, last in versions
    ]
    # 按采集来源而非域名分组，同站不同列表、不同仓库互不串栏。趋势榜单不算发版。
    sources = await session.execute(
        _visible(RawContent.community, Source.id, RawContent.platform, Source.name, Source.external_id,
                 func.min(case((_WATCH_MODE == "page_watch", func.substr(ContentVersion.title, 1, 160)))), *stats)
        .where(RawContent.community.in_(scope), _SOURCE, *allowed)
        .group_by(RawContent.community, Source.id, RawContent.platform, Source.name, Source.external_id)
        .order_by(func.max(_PUBLISHED).desc(), func.max(RawContent.id).desc())
    )
    for key, sid, platform, name, external, title, count, first, last in sources:
        if platform == "github":
            name = external
        elif platform == "web_page" and count == 1 and title:
            name = title
        catalog.append(dict(key=f"{key}:s{sid}", community=key, kind="source", name=name or "未命名来源",
                            source_id=sid, platform=platform, count=count, first_at=first, last_at=last))
    return catalog


async def _version_features(session: AsyncSession, catalog: list[dict], current: dict, blocks: Blocks) -> list[dict]:
    """同一批可见官方标题补全目录名称和当前版重点，不随时间线筛选、翻页变化。"""
    editions = {(c["community"], c["name"]): c for c in catalog if c["kind"] == "version"}
    selected = and_(RawContent.community == current["community"], ContentVersion.release_tag == current["name"])
    # 往期只查可能带版本名的标题。封面只取当前版本首图，不加载正文和整份解析数据。
    quoted = [ContentVersion.title.contains(mark) for mark in ('「', '『', '“', '"')]
    rows = await session.execute(
        _visible(RawContent.id, RawContent.community, ContentVersion.release_tag, RawContent.platform,
                 func.substr(ContentVersion.title, 1, 512).label("title"),
                 case((selected, ContentVersion.normalized_json["media"][0].as_string())).label("cover"))
        .where(_GAME, _OFFICIAL, RawContent.community.in_({key for key, _ in editions}),
               *blocks.platform_conditions(RawContent.platform, RawContent.community), or_(selected, *quoted))
        .order_by(_PUBLISHED.desc(), RawContent.id.desc())
    )
    picks = {}
    for row in rows:
        entry = editions.get((row.community, row.release_tag))
        if not entry or not row.title:
            continue
        name = release_name(row.title, row.release_tag)
        if name and prefer_localized(entry.get("subtitle"), name):
            entry["subtitle"] = name
        if entry is not current:
            continue
        kind = highlight_kind(row.title, name)
        if kind and prefer_localized(picks.get(kind, {}).get("title"), row.title):
            picks[kind] = dict(kind=kind, id=row.id, title=row.title, platform=row.platform,
                               cover=safe_media_url(row.cover))
    return [picks[k] for k in ("update", "preview", "trailer", "events") if k in picks][:3]


async def _schedules(session: AsyncSession, community: str, ids) -> list[dict]:
    """只取本版公告直接关联的日程，历史版本不受日历滚动窗口限制。"""
    rows = await session.scalars(
        select(ContentSchedule)
        .where(ContentSchedule.community == community, ContentSchedule.raw_content_id.in_(ids))
        .order_by(ContentSchedule.start_at, ContentSchedule.id)
    )
    entries = {}
    for row in rows:
        if row.end_at and row.end_at < row.start_at:
            continue
        key = (row.start_at, schedule_topic(row.title, row.kind))
        if key not in entries or (row.end_at and not entries[key]["end_at"]):
            entries[key] = schedule_entry(row, None)
    return list(entries.values())


async def _timeline(session: AsyncSession, conditions: list, *, order: str, limit: int, offset: int) -> list[dict]:
    extra = ContentVersion.normalized_json["extra"]
    rows = (await session.execute(
        _visible(RawContent.id, RawContent.community, RawContent.platform, RawContent.content_type,
                 RawContent.url, _PUBLISHED.label("at"), Source.identity, Source.name,
                 ContentVersion.title, ContentVersion.version,
                 _WATCH_MODE.label("watch_mode"),
                 extra["tag_name"].as_string().label("tag_name"))
        .where(*conditions)
        .order_by(*((_PUBLISHED, RawContent.id) if order == "asc" else (_PUBLISHED.desc(), RawContent.id.desc())))
        .limit(limit).offset(offset)
    )).all()
    if not rows:
        return []
    multiple = {r.id: r.platform for r in rows if r.version > 1}
    revisions = await load_revision_summaries(session, list(multiple), platforms=multiple)
    events = dict((await session.execute(
        select(Evidence.raw_content_id, func.min(Event.id))
        .join(Event, Event.id == Evidence.event_id)
        .where(Evidence.raw_content_id.in_([r.id for r in rows]), Evidence.role != "excluded",
               Event.is_active.is_(True), Event.community == rows[0].community, Event.category != "ai_news")
        .group_by(Evidence.raw_content_id)
    )).all())
    return [
        dict(id=r.id, title=r.title or "未命名内容", at=r.at, platform=r.platform, content_type=r.content_type,
             official=r.identity == "official", source=r.name, url=safe_link(r.url), event_id=events.get(r.id),
             watch_mode=r.watch_mode, tag_name=r.tag_name,
             revisions=revisions[r.id].revision_count if r.id in revisions else 0,
             last_revision_at=revisions[r.id].last_revision_at if r.id in revisions else None,
             has_source_revision=bool(r.id in revisions and revisions[r.id].has_source_revision))
        for r in rows
    ]


async def column_archive(
    session: AsyncSession, community: str, blocks: Blocks, *, column: str | None,
    channel: str, order: str, offset: int, limit: int, q: str,
) -> dict | None:
    catalog = await _catalog(session, community, blocks)
    current = next((item for item in catalog if not column or item["key"] == column), None)
    if not current:
        return None if column else {"columns": [], "current": None, "items": [], "total": 0,
                                    "schedules": [], "codes": [], "highlights": []}

    key = current["community"]
    conditions = [RawContent.community == key, *blocks.platform_conditions(RawContent.platform, RawContent.community)]
    total = current["count"]
    schedules, codes, highlights = [], [], []
    if current["kind"] == "version":
        highlights = await _version_features(session, catalog, current, blocks)
        conditions.extend([_GAME, ContentVersion.release_tag == current["name"]])
        ids = _visible(RawContent.id).where(*conditions)
        schedules = await _schedules(session, key, ids.where(_OFFICIAL))
        codes = await public_redeem_codes(session, RawContent.id.in_(ids))
        if channel != "all":
            conditions.append(_OFFICIAL if channel == "official" else ~_OFFICIAL)
            total = current["official"] if channel == "official" else total - current["official"]
    else:
        conditions.extend([_SOURCE, RawContent.source_id == current["source_id"]])
    if q:
        conditions.append(func.lower(ContentVersion.title).contains(q.lower(), autoescape=True))
        total = await session.scalar(_visible(func.count()).where(*conditions))
    items = await _timeline(session, conditions, order=order, offset=offset, limit=limit)
    return {"columns": catalog, "current": current["key"], "items": items, "total": total,
            "schedules": schedules, "codes": codes, "highlights": highlights}
