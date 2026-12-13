"""专栏只索引当前可见内容；相同版本中的公告、事件和各自的修订仍独立。"""

import re
from bisect import bisect_right
from collections import defaultdict
from datetime import timedelta
from itertools import batched

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import utcnow
from app.communities import COMMUNITIES, is_all_community
from app.models import ContentSchedule, ContentVersion, Event, Evidence, RawContent, Source
from app.release_tags import highlight_kind, prefer_localized, release_name, release_tag
from app.services.calendar import schedule_entry, schedule_topic
from app.services.content_diff import load_revision_summaries
from app.services.content_preview import excerpt, latest_metrics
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
_GAME_SOURCE = and_(
    RawContent.platform != "github",
    or_(RawContent.platform.notin_(_WEB),
        and_(_OFFICIAL, or_(RawContent.platform == "rss", _WATCH_MODE == "list_watch"))),
)


_GAME = and_(_GAME_SOURCE, ContentVersion.release_tag.is_not(None))
_EDITION = re.compile(r"[1-9]\d?\.\d{1,3}")
_SPECULATION = re.compile(r"猜测|预测|爆料|愚人节|代肝|价格表|全角色盘点|模型分享|rumou?r|leaks?", re.I)
_NOISE = re.compile(r"抽奖|中奖|获奖名单|开奖|giveaway|raffle|^\s*(?:\[[^\]]+\]\s*)+$|^[^\w]+$", re.I)
_TOPICS = {
    "issue": r"修复|修正|已知问题|补偿|hotfix|known issues",
    "preview": r"前瞻|特别节目|直播|预告|(?:版本|》)\s*PV|special program|preview|livestream|trailer",
    "pool": r"卡池|祈愿|跃迁|唤取|招募|寻访|调频|banner",
    "activity": r"活动|签到|限时|events?\b",
    "update": r"更新|维护|停机|maintenance|patch notes|update\b",
}


def _topic(title):
    return next((key for key, pattern in _TOPICS.items() if re.search(pattern, title, re.I)), "other")


async def content_column(
    session: AsyncSession, raw: RawContent, version: ContentVersion | None, source: Source | None,
) -> str | None:
    """社区文章也可返回已有专栏，但不能靠它单独创建版本。"""
    meta = COMMUNITIES.get(raw.community)
    if not meta or not meta.active or meta.domain == "news" or not version or not source:
        return None
    if raw.platform in _WEB or (raw.platform == "github" and raw.content_type == "release"):
        return f"{raw.community}:s{source.id}"
    if (meta.domain != "game" or raw.platform == "github" or not _EDITION.fullmatch(version.release_tag or "")
            or _SPECULATION.search(version.title or "")):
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
    stats = (func.count(), func.min(_PUBLISHED), func.max(_PUBLISHED))
    catalog = await _editions(session, games, allowed)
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


def _cluster_start(dates, days):
    # 取最密集发布期的首条，避免单条提前数月的联动消息或事后回顾改变整版窗口。
    span = timedelta(days=days)
    return dates[max(range(len(dates)), key=lambda i: bisect_right(dates, dates[i] + span) - i)]


def _edition(game, tag, rows, now, launches):
    # 只用标题明确标注版号的发版信号定锚。缺失时回退到官方最密集的一周。
    official = [r for r in rows if not _SPECULATION.search(r.title or "")]
    if not official:
        return None
    signals = [(r.at, highlight_kind(r.title, release_name(r.title, tag))) for r in official
               if release_tag(r.title) == tag and not _NOISE.search(r.title)]
    core = [at for at, kind in signals if kind in ("preview", "trailer", "update")]
    updates = [at for at, kind in signals if kind == "update"]
    anchor = _cluster_start(core, 28) if core else _cluster_start([r.at for r in official], 7)
    start = anchor - timedelta(days=14 if core else 3)
    end = anchor + timedelta(days=70 if core else 21)
    launch = next((at for at in launches if start <= at < end), None)
    if not launch:
        launch = next((at for at in updates if start <= at < end), None)
    if not core or now >= end:
        status = "archived"
    elif launch and launch <= now:
        status = "active"
    else:
        status = "upcoming"
    return dict(key=f"{game}:v{tag}", community=game, kind="version", name=tag,
                status=status, sparse=not core, start_at=start, end_at=end,
                anchor=anchor, launch_at=launch, established=bool(core))


def _finalize(entry, rows, following):
    # 明确写明版号的预热允许与上版重叠。无版号福利与日程按相邻官方锚点互斥分配。
    if following:
        archived = following["status"] != "upcoming" or entry["status"] == "upcoming"
        if following["launch_at"] or archived:
            entry["end_at"] = min(entry["end_at"], following["launch_at"] or following["anchor"])
        if archived:
            entry["status"] = "archived"
    official = [r for r in rows if entry["start_at"] <= r.at < entry["end_at"] and not _SPECULATION.search(r.title or "")]
    if not official:
        return False
    entry.update(first_at=official[0].at, last_at=official[-1].at, official=len(official),
                 count=len(official))
    entry["sparse"] |= len(official) < 3
    for r in reversed(official):
        name = release_name(r.title or "", entry["name"])
        if name and prefer_localized(entry.get("subtitle"), name):
            entry["subtitle"] = name
    return True


async def _editions(session, games, allowed):
    groups = defaultdict(list)
    # 目录只投影时间、归属和官方短标题，正文、媒体及指标留到选定版本。
    rows = await session.execute(
        _visible(RawContent.community, ContentVersion.release_tag, _PUBLISHED.label("at"),
                 func.substr(ContentVersion.title, 1, 512).label("title"))
        .where(RawContent.community.in_(games), _GAME, _OFFICIAL, *allowed).order_by(_PUBLISHED, RawContent.id)
    )
    for row in rows:
        if _EDITION.fullmatch(row.release_tag):
            groups[row.community, row.release_tag].append(row)
    # 维护时间比公告发帖时间更接近上线节点，排除预下载和其他版本的日程。
    launches = defaultdict(list)
    schedules = await session.execute(
        _visible(RawContent.community, ContentVersion.release_tag, ContentSchedule.start_at, ContentSchedule.title)
        .join(ContentSchedule, ContentSchedule.raw_content_id == RawContent.id)
        .where(RawContent.community.in_(games), _GAME, _OFFICIAL, *allowed,
               ContentSchedule.community == RawContent.community, ContentSchedule.kind == "maintenance")
        .order_by(ContentSchedule.start_at)
    )
    for game, tag, at, title in schedules:
        if _launch_topic(title, tag):
            launches[game, tag].append(at)
    now = utcnow()
    entries = [entry for (game, tag), group in groups.items()
               if (entry := _edition(game, tag, group, now, launches[game, tag]))]
    following = {}
    catalog = []
    for entry in sorted(entries, key=lambda e: e["anchor"], reverse=True):
        game = entry["community"]
        later = following.get(game)
        if not _finalize(entry, groups[game, entry["name"]], later):
            continue
        if later and entry["established"] and entry["end_at"] < later["anchor"]:
            later["window_start"] = max(later["start_at"], entry["end_at"])
        entry["window_start"] = entry["anchor"]
        entry["window_end"] = min(later["anchor"], entry["end_at"]) if later else entry["end_at"]
        if entry["established"]:
            following[game] = entry
        catalog.append(entry)
    for first in following.values():
        first["window_start"] = first["start_at"]
    # 社区记录仅在已建立的版号与窗口内聚合计数，不将历年社区帖子载入内存。
    if catalog:
        windows = [and_(RawContent.community == e["community"], ContentVersion.release_tag == e["name"],
                        _PUBLISHED >= e["start_at"], _PUBLISHED < e["end_at"]) for e in catalog]
        indexed = {(e["community"], e["name"]): e for e in catalog}
        for batch in batched(windows, 150):
            counts = await session.execute(
                _visible(RawContent.community, ContentVersion.release_tag, func.count())
                .where(_GAME, ~_OFFICIAL, *allowed, or_(*batch))
                .group_by(RawContent.community, ContentVersion.release_tag)
            )
            for game, tag, count in counts:
                indexed[game, tag]["count"] += count
    return sorted(catalog, key=lambda e: (e["sparse"], {"active": 0, "upcoming": 1, "archived": 2}[e["status"]],
                                          not e["established"]))


def _media(row):
    media = row.media if isinstance(row.media, list) else []
    cover = next((url for value in media if isinstance(value, str) and (url := safe_media_url(value))), None)
    return dict(cover=cover, media_count=len(media), excerpt=excerpt(row.body))


def _features(rows, current):
    picks, covers = {}, []
    for row in rows:
        if not row.official or not row.title or _NOISE.search(row.title):
            continue
        kind = None
        if release_tag(row.title) == current["name"]:
            kind = highlight_kind(row.title, release_name(row.title, current["name"]))
        elif current.get("subtitle") and re.search(r"》\s*PV", row.title, re.I):
            kind = highlight_kind(row.title, current["subtitle"])
        media = _media(row)
        if media["cover"]:
            rank = {"trailer": 0, "preview": 1, "update": 2}.get(kind, 3 if row.content_type == "video" else 4)
            covers.append((rank, dict(cover=media["cover"], platform=row.platform)))
        if not kind:
            continue
        post = dict(kind=kind, id=row.id, title=row.title, at=row.at, platform=row.platform,
                    cover_platform=row.platform, **media)
        previous = picks.get(kind)
        if previous and not prefer_localized(previous["title"], row.title):
            post, previous = previous, post
        if not post["cover"] and previous:
            post.update(cover=previous["cover"], cover_platform=previous["cover_platform"])
        picks[kind] = post
    preferred = [dict(cover=picks[k]["cover"], platform=picks[k]["cover_platform"])
                 for k in ("trailer", "preview", "update") if k in picks and picks[k]["cover"]]
    for _, candidate in sorted(covers, key=lambda p: p[0]):
        if candidate not in preferred:
            preferred.append(candidate)
        if len(preferred) == 8:
            break
    current["covers"] = preferred
    return [picks[k] for k in ("update", "preview", "trailer", "events") if k in picks]


def _launch_topic(title, tag):
    if re.search(r"预下载|预安装|卡池|活动|祈愿|招募|签到|预售|pre[- ]?(?:install|download)", title, re.I):
        return False
    return (bool(re.search(rf"(?<![\d.]){re.escape(tag)}(?![\d.])", title))
            and bool(re.search(r"版本.*(?:上线|开启|更新|维护)|version.*(?:launch|release|update)", title, re.I)))


async def _schedules(session, community, ids, tag):
    rows = await session.scalars(
        select(ContentSchedule)
        .where(ContentSchedule.community == community, ContentSchedule.raw_content_id.in_(ids))
        .order_by(ContentSchedule.start_at, ContentSchedule.id)
    )
    entries = {}
    for row in rows:
        if row.kind == "raffle" or _NOISE.search(row.title) or (row.end_at and row.end_at < row.start_at):
            continue
        topic = schedule_topic(row.title, row.kind)
        if row.kind in ("maintenance", "activity") and _launch_topic(row.title, tag):
            topic = "launch"
        key = ((row.start_at + timedelta(hours=8)).date(), "maintenance" if topic == "launch" else row.kind, topic)
        item = schedule_entry(row, None)
        previous = entries.get(key)
        if previous:
            if not prefer_localized(previous["title"], item["title"]):
                item, previous = previous, item
            if not item["end_at"] and previous["end_at"]:
                item.update(start_at=previous["start_at"], end_at=previous["end_at"], all_day=previous["all_day"])
            if previous["kind"] == "maintenance":
                item["kind"] = "maintenance"
        entries[key] = item
    now = utcnow()

    def priority(item):
        start, end = item["start_at"], item["end_at"]
        if item["all_day"]:
            end = (end or start) + timedelta(hours=8)
            end = end.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(hours=16)
        phase = 1 if start > now else 0 if end and end > now and item["kind"] != "deadline" else 2
        return phase, item["kind"] not in ("maintenance", "broadcast", "pool"), start if phase < 2 else now - start

    return sorted(entries.values(), key=priority)


async def _timeline(session, conditions, *, order, limit, offset, revisions=None):
    extra = ContentVersion.normalized_json["extra"]
    rows = (await session.execute(
        _visible(RawContent.id, RawContent.community, RawContent.platform, RawContent.content_type,
                 RawContent.url, _PUBLISHED.label("at"), Source.identity, Source.name,
                 ContentVersion.title, ContentVersion.version,
                 ContentVersion.normalized_json["media"].label("media"), func.substr(ContentVersion.text, 1, 500).label("body"),
                 _WATCH_MODE.label("watch_mode"),
                 extra["tag_name"].as_string().label("tag_name"))
        .where(*conditions)
        .order_by(*((_PUBLISHED, RawContent.id) if order == "asc" else (_PUBLISHED.desc(), RawContent.id.desc())))
        .limit(limit).offset(offset)
    )).all()
    if not rows:
        return []
    multiple = {r.id: r.platform for r in rows if r.version > 1}
    if revisions is None:
        revisions = await load_revision_summaries(session, list(multiple), platforms=multiple)
    metrics = await latest_metrics(session, [r.id for r in rows])
    events = dict((await session.execute(
        select(Evidence.raw_content_id, func.min(Event.id))
        .join(Event, Event.id == Evidence.event_id)
        .where(Evidence.raw_content_id.in_([r.id for r in rows]), Evidence.role != "excluded",
               Event.is_active.is_(True), Event.community == rows[0].community, Event.category != "ai_news")
        .group_by(Evidence.raw_content_id)
    )).all())
    summaries = dict((await session.execute(
        select(Event.id, func.coalesce(Event.conclusion, Event.summary)).where(Event.id.in_(set(events.values())))
    )).all()) if events else {}
    return [
        dict(**_media(r), metrics=metrics.get(r.id), topic=_topic(r.title or ""),
             low_signal=bool(_NOISE.search(r.title or "")), event_summary=summaries.get(events.get(r.id)),
             id=r.id, title=r.title or "未命名内容", at=r.at, platform=r.platform, content_type=r.content_type,
             official=r.identity == "official", source=r.name, url=safe_link(r.url), event_id=events.get(r.id),
             watch_mode=r.watch_mode, tag_name=r.tag_name,
             revisions=revisions[r.id].revision_count if r.id in revisions else 0,
             last_revision_at=revisions[r.id].last_revision_at if r.id in revisions else None,
             has_source_revision=bool(r.id in revisions and revisions[r.id].has_source_revision))
        for r in rows
    ]


async def _events(session, game, ids, revised):
    evidence = (
        select(Evidence.event_id, func.max(case((Evidence.raw_content_id.in_(revised), 1), else_=0)).label("changed"))
        .where(Evidence.raw_content_id.in_(ids), Evidence.role != "excluded")
        .group_by(Evidence.event_id).subquery()
    )
    rows = await session.execute(
        select(Event, evidence.c.changed).join(evidence, evidence.c.event_id == Event.id)
        .where(Event.community == game, Event.is_active.is_(True), Event.category != "ai_news")
        .order_by(Event.importance.desc(), evidence.c.changed.desc(), Event.last_updated_at.desc(), Event.id.desc())
        .limit(4)
    )
    return [dict(id=e.id, title=e.title, category=e.category, summary=e.summary, conclusion=e.conclusion,
                 facts=e.facts or [], status_label=e.status_label, has_source_revision=bool(changed))
            for e, changed in rows if not _NOISE.search(e.title)]


async def _version_data(session, current, scope, result, channel, topic, quiet):
    game = current["community"]
    rows = (await session.execute(
        _visible(RawContent.id, RawContent.platform, RawContent.content_type, _PUBLISHED.label("at"),
                 _OFFICIAL.label("official"), ContentVersion.version, func.substr(ContentVersion.title, 1, 512).label("title"),
                 case((_OFFICIAL, ContentVersion.normalized_json["media"])).label("media"),
                 case((_OFFICIAL, func.substr(ContentVersion.text, 1, 500))).label("body"))
        .where(*scope, _GAME, ContentVersion.release_tag == current["name"],
               _PUBLISHED >= current["start_at"], _PUBLISHED < current["end_at"])
        .order_by(_PUBLISHED.desc(), RawContent.id.desc())
    )).all()
    rows = [r for r in rows if not (r.official and _SPECULATION.search(r.title or ""))]
    multiple = {r.id: r.platform for r in rows if r.version > 1}
    revisions = await load_revision_summaries(session, list(multiple), platforms=multiple)
    revised = {k for k, v in revisions.items() if v.has_source_revision}
    result["highlights"] = _features(rows, current)
    result["events"] = await _events(session, game, [r.id for r in rows if r.official and not _NOISE.search(r.title or "")], revised)
    current["revision_count"] = len(revised)
    current["activity_count"] = sum(_topic(r.title or "") in ("pool", "activity") for r in rows
                                    if r.official and not _NOISE.search(r.title or ""))
    association = RawContent.id.in_([r.id for r in rows])
    if current["established"]:
        association = or_(association, and_(ContentVersion.release_tag.is_(None),
                          _PUBLISHED >= current["window_start"], _PUBLISHED < current["window_end"]))
    ids = _visible(RawContent.id).where(*scope, _GAME_SOURCE, association)
    result["schedules"] = await _schedules(session, game, ids.where(_OFFICIAL), current["name"])
    result["codes"] = await public_redeem_codes(session, RawContent.id.in_(ids),
                                                include_expired=current["status"] == "archived")
    return _matching_ids(rows, channel, topic, quiet, revised), revisions


def _matching_ids(rows, channel, topic, quiet, revised):
    matches = []
    for row in rows:
        title = row.title or ""
        if channel != "all" and row.official != (channel == "official"):
            continue
        if quiet and _NOISE.search(title) and row.id not in revised:
            continue
        if topic == "revision" and row.id not in revised:
            continue
        if topic not in ("all", "revision") and topic != _topic(title):
            continue
        matches.append(row.id)
    return matches


async def column_archive(
    session: AsyncSession, community: str, blocks: Blocks, *, column: str | None,
    channel: str, order: str, offset: int, limit: int, q: str, topic: str = "all", quiet: bool = False,
) -> dict | None:
    catalog = await _catalog(session, community, blocks)
    current = next((item for item in catalog if not column or item["key"] == column), None)
    result = dict(columns=catalog, current=None, items=[], total=0, schedules=[], codes=[], highlights=[], events=[])
    if not current:
        return None if column else result
    result.update(current=current["key"], total=current["count"])
    conditions = [RawContent.community == current["community"], *blocks.platform_conditions(RawContent.platform, RawContent.community)]
    revisions = None
    if current["kind"] == "version":
        matches, revisions = await _version_data(session, current, conditions, result, channel, topic, quiet)
        conditions.append(RawContent.id.in_(matches))
        result["total"] = len(matches)
    else:
        conditions.extend([_SOURCE, RawContent.source_id == current["source_id"]])
    if q:
        conditions.append(func.lower(ContentVersion.title).contains(q.lower(), autoescape=True))
        result["total"] = await session.scalar(_visible(func.count()).where(*conditions))
    result["items"] = await _timeline(session, conditions, order=order, offset=offset, limit=limit, revisions=revisions)
    for entry in catalog:
        for internal in ("established", "anchor", "window_start", "window_end"):
            entry.pop(internal, None)
    return result
