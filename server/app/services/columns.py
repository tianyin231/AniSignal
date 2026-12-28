"""专栏只索引当前可见内容；相同版本中的公告、事件和各自的修订仍独立。"""

import re
from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, timedelta
from itertools import batched
from statistics import median

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import utcnow
from app.communities import COMMUNITIES, is_all_community
from app.models import ContentSchedule, ContentVersion, Event, Evidence, RawContent, Source
from app.release_tags import highlight_kind, prefer_localized, release_name, release_tag
from app.services.calendar import duplicate_commissions, schedule_entry, schedule_topic
from app.services.content_diff import load_revision_summaries
from app.services.content_preview import excerpt, latest_metrics
from app.services.hidden_communities import Blocks
from app.services.public_cache import columns_catalog_cache as _CATALOG_CACHE
from app.services.redeem_codes import public_redeem_codes
from app.services.urls import safe_link, safe_media_url


_PUBLISHED = func.coalesce(RawContent.published_at, RawContent.collected_at)
_OFFICIAL = Source.identity == "official"
_WEB = ("web_page", "rss")
_SOURCE = or_(RawContent.platform.in_(_WEB),
              and_(RawContent.platform == "github", RawContent.content_type == "release"))
_WATCH_MODE = ContentVersion.normalized_json["extra"]["watch_mode"].as_string()
_EDITION = re.compile(r"[1-9]\d?\.\d{1,3}")
_SPECULATION = re.compile(r"猜测|预测|爆料|泄露|泄密|内鬼|愚人节|代肝|价格表|全角色盘点|模型分享|rumou?r|leaks?", re.I)
# SQLite 与 MySQL 共用同一版号、标题条件，目录计数、翻页及关联信息保持一致。
# 游戏分区可把官方 RSS、官网列表作为版本依据。通用单页的修订只在来源专栏展示。
_GAME_SOURCE = and_(
    RawContent.platform != "github",
    ~func.lower(func.coalesce(ContentVersion.title, "")).regexp_match(_SPECULATION.pattern),
    or_(RawContent.platform.notin_(_WEB),
        and_(_OFFICIAL, or_(RawContent.platform == "rss", _WATCH_MODE == "list_watch"))),
)


_GAME = and_(_GAME_SOURCE, ContentVersion.release_tag.is_not(None))
_NOISE = re.compile(r"抽奖|中奖|获奖名单|开奖|giveaway|raffle|^\s*(?:\[[^\]]+\]\s*)+$|^[^\w]+$", re.I)
_DEFAULT_EDITION_DAYS = 42
_MIN_EDITION_DAYS = 21
_MAX_EDITION_DAYS = 70
_HTML_TAG = re.compile(r"<[^>]+>")
_CN_LAUNCH_GUARD = re.compile(r"上线|开启|发布|前瞻|直播|预下载|预安装")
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


def _parse_declared_utc(
    year: str, month: str, day: str, hour: str | None, minute: str | None, tz_token: str | None,
) -> datetime | None:
    try:
        dt = datetime(int(year), int(month), int(day), int(hour) if hour else 6, int(minute) if minute else 0)
    except ValueError:
        return None
    offset = 8
    if tz_token:
        raw_offset = tz_token.upper().removeprefix("UTC")
        offset = int(raw_offset) if raw_offset else 0
    return dt - timedelta(hours=offset)


def _extract_declared_end(text: str | None, tag: str, launch_at: datetime) -> datetime | None:
    """从官方更新公告正文提取明文声明的版本结束时刻或持续天数，只接受合理区间内的结果。"""
    if not text:
        return None
    plain = re.sub(r"\s+", " ", _HTML_TAG.sub(" ", text)).strip()
    if not plain:
        return None
    escaped = re.escape(tag)
    low = launch_at + timedelta(days=_MIN_EDITION_DAYS)
    high = launch_at + timedelta(days=_MAX_EDITION_DAYS)

    # 1) 英文官方公告明文结束日期（如 "Version 3.4 will run for 42 days, ending on 2027/01/13 06:00 (UTC+8)"）
    en_date = re.search(
        rf"version\s+{escaped}\b[^.\n]{{0,90}}?(?:ending\s+on|ends?\s+on|ends?\s+at)\s+"
        r"(\d{4})[/-](\d{1,2})[/-](\d{1,2})(?:\s+(\d{1,2}):(\d{2}))?(?:\s*\((UTC(?:[+-]\d{1,2})?)\))?",
        plain, re.I,
    )
    if en_date:
        dt = _parse_declared_utc(*en_date.groups())
        if dt and low <= dt <= high:
            return dt

    # 2) 中文官方公告明文结束日期（如 "3.4版本持续至2027/01/13 06:00" / "4.0版本将于2027年2月2日06:00结束"）
    cn_before = re.search(
        rf"(?:{escaped}\s*版本|本版本|当前版本)[^。\n]{{0,35}}?(?:持续至|结束时间[：:\s]*)\s*"
        r"(\d{4})[年/-](\d{1,2})[月/-](\d{1,2})日?(?:\s*(\d{1,2}):(\d{2}))?"
        r"(?:\s*[（(](UTC(?:[+-]\d{1,2})?)[）)])?",
        plain, re.I,
    )
    if cn_before:
        dt = _parse_declared_utc(*cn_before.groups())
        if dt and low <= dt <= high:
            return dt

    cn_after = re.search(
        rf"(?:{escaped}\s*版本|本版本|当前版本)([^。\n]{{0,35}}?)(?:将于|至)\s*"
        r"(\d{4})[年/-](\d{1,2})[月/-](\d{1,2})日?(?:\s*(\d{1,2}):(\d{2}))?"
        r"(?:\s*[（(](UTC(?:[+-]\d{1,2})?)[）)])?[^。\n]{0,12}?(?:结束|截止|为止|维护前)",
        plain, re.I,
    )
    if cn_after and not _CN_LAUNCH_GUARD.search(cn_after.group(1)):
        dt = _parse_declared_utc(*cn_after.groups()[1:])
        if dt and low <= dt <= high:
            return dt

    # 3) 官方公告明文持续天数（如 "Version 3.4 will run for 42 days" / "4.0版本持续42天"）
    days_match = re.search(
        rf"version\s+{escaped}\b[^.\n]{{0,50}}?(?:will\s+run\s+for|runs?\s+for|lasts?\s+(?:for\s+)?|duration\s*(?:is|of)?\s*)(\d{{2}})\s*days?\b",
        plain, re.I,
    ) or re.search(
        rf"(?:{escaped}\s*版本|本版本|当前版本)[^。\n]{{0,25}}?(?:持续(?:时间)?(?:共|为|约)?|共持续)\s*(\d{{2}})\s*天",
        plain, re.I,
    )
    if days_match:
        days = int(days_match.group(1))
        if _MIN_EDITION_DAYS <= days <= _MAX_EDITION_DAYS:
            return launch_at + timedelta(days=days)
    return None


def _edition(game, tag, official, now, launches):
    # 只用标题明确标注版号的发版信号定锚。缺失时回退到官方最密集的一周。
    signals = [(r.at, highlight_kind(r.title, release_name(r.title, tag))) for r in official
               if release_tag(r.title) == tag and not _NOISE.search(r.title)]
    core = [at for at, kind in signals if kind in ("preview", "trailer", "update")]
    updates = [at for at, kind in signals if kind == "update"]
    anchor = _cluster_start(core, 28) if core else _cluster_start([r.at for r in official], 7)
    start = anchor - timedelta(days=14 if core else 3)
    # query_end 为后台归集帖子的宽松上界；面向访客的 end_at 在后续步骤按真实官宣或历史周期单独计算。
    query_end = anchor + timedelta(days=70 if core else 21)
    launch = next((at for at in launches if start <= at < query_end), None)
    if not launch:
        launch = next((at for at in updates if start <= at < query_end), None)
    if not core or now >= query_end:
        status = "archived"
    elif launch and launch <= now:
        status = "active"
    else:
        status = "upcoming"
    return dict(key=f"{game}:v{tag}", community=game, kind="version", name=tag,
                status=status, sparse=not core, start_at=start, end_at=None,
                end_estimated=False, query_end=query_end, end_confirmed_by_launch=False,
                anchor=anchor, launch_at=launch, established=bool(core))


def _finalize(entry, rows, following):
    # 明确写明版号的预热允许与上版重叠。无版号福利与日程按相邻官方锚点互斥分配。
    if following:
        archived = following["status"] != "upcoming" or entry["status"] == "upcoming"
        if following["launch_at"]:
            cutoff = min(entry["query_end"], following["launch_at"])
            entry["query_end"] = cutoff
            entry["end_at"] = cutoff
            entry["end_estimated"] = False
            entry["end_confirmed_by_launch"] = True
        elif archived:
            cutoff = min(entry["query_end"], following["anchor"])
            entry["query_end"] = cutoff
            entry["end_at"] = cutoff
            entry["end_estimated"] = False
        if archived:
            entry["status"] = "archived"
    official = [r for r in rows if entry["start_at"] <= r.at < entry["query_end"]]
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


async def _resolve_open_ends(session: AsyncSession, catalog: list[dict], groups: dict) -> None:
    """为下版尚未官宣的进行中/预热版本解析真实结束日，缺失时按同游戏历史中位数周期估算。"""
    pending = [
        e for e in catalog
        if e["established"] and e["launch_at"] and e["end_at"] is None and e["status"] in ("active", "upcoming")
    ]
    if not pending:
        return

    update_ids_by_key: dict[str, list[int]] = {}
    all_ids: list[int] = []
    for entry in pending:
        rows = groups[entry["community"], entry["name"]]
        ids = [
            r.id for r in rows
            if entry["start_at"] <= r.at < entry["query_end"]
            and release_tag(r.title) == entry["name"]
            and not _NOISE.search(r.title)
            and highlight_kind(r.title, release_name(r.title, entry["name"])) == "update"
        ]
        if ids:
            update_ids_by_key[entry["key"]] = ids
            all_ids.extend(ids)

    texts: dict[int, str] = {}
    if all_ids:
        text_rows = await session.execute(
            select(RawContent.id, ContentVersion.text)
            .join(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
            .where(RawContent.id.in_(all_ids))
        )
        texts = {rid: text for rid, text in text_rows if text}

    # 仅使用“由下版真实上线时间封口”的历史主版本作为时长样本，避免前瞻日期把周期拉短。
    spans_by_game: dict[str, list[float]] = defaultdict(list)
    for entry in catalog:
        if (entry["status"] == "archived" and entry["established"] and entry["end_confirmed_by_launch"]
                and entry["launch_at"] and entry["end_at"]):
            days = (entry["end_at"] - entry["launch_at"]).total_seconds() / 86400.0
            if _MIN_EDITION_DAYS <= days <= _MAX_EDITION_DAYS:
                spans_by_game[entry["community"]].append(days)

    for entry in pending:
        declared = None
        for rid in update_ids_by_key.get(entry["key"], ()):
            declared = _extract_declared_end(texts.get(rid), entry["name"], entry["launch_at"])
            if declared is not None:
                break
        if declared is not None:
            entry["end_at"] = declared
            entry["end_estimated"] = False
            continue
        samples = spans_by_game.get(entry["community"])
        est_days = round(median(samples)) if samples else _DEFAULT_EDITION_DAYS
        entry["end_at"] = entry["launch_at"] + timedelta(days=est_days)
        entry["end_estimated"] = True


async def _editions(session, games, allowed):
    groups = defaultdict(list)
    # 目录只投影时间、归属和官方短标题，正文、媒体及指标留到选定版本。
    rows = await session.execute(
        _visible(RawContent.id, RawContent.community, ContentVersion.release_tag, _PUBLISHED.label("at"),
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
        if later and entry["established"] and entry["query_end"] < later["anchor"]:
            later["window_start"] = max(later["start_at"], entry["query_end"])
        entry["window_start"] = entry["anchor"]
        entry["window_end"] = min(later["anchor"], entry["query_end"]) if later else entry["query_end"]
        if entry["established"]:
            following[game] = entry
        catalog.append(entry)
    for first in following.values():
        first["window_start"] = first["start_at"]
    await _resolve_open_ends(session, catalog, groups)
    # 社区记录仅在已建立的版号与窗口内聚合计数，不将历年社区帖子载入内存。
    if catalog:
        windows = [and_(RawContent.community == e["community"], ContentVersion.release_tag == e["name"],
                        _PUBLISHED >= e["start_at"], _PUBLISHED < e["query_end"]) for e in catalog]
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
        if not row.official or _NOISE.search(row.title or ""):
            continue
        kind = None
        if row.title and release_tag(row.title) == current["name"]:
            kind = highlight_kind(row.title, release_name(row.title, current["name"]))
        elif current.get("subtitle") and re.search(r"》\s*PV", row.title or "", re.I):
            kind = highlight_kind(row.title, current["subtitle"])
        media = _media(row)
        if media["cover"]:
            video = row.content_type == "video"
            rank = 0 if kind == "trailer" else 1 if video else 2 if kind == "preview" else 3
            infographic = bool(re.search(r"长图|回顾图|信息图|infographic", row.title or "", re.I))
            score = (rank + 3 * infographic, not video, media["media_count"] > 1,
                     not re.search(r"[一-鿿]", row.title or ""))
            covers.append((score, dict(cover=media["cover"], platform=row.platform)))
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
    preferred = []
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


_SCHEDULE_THEMES = {
    "annual": r"年度篇章|chapter of the year",
    "phase1": r"上半|第一期|其一|phase\s*(?:1|i|one)\b|first half",
    "phase2": r"下半|第二期|其二|phase\s*(?:2|ii|two)\b|second half",
    "rerun": r"返场|复刻|rerun",
    "double": r"双倍|double(?:d)?\s+(?:drop|reward)|drop rate doubled",
    "login": r"签到|log[ -]?in event",
    "combat": r"战斗活动|combat event",
    "commission": r"限时委托|commission event",
    "limited": r"限时活动|limited[- ]time event",
    "wish": r"祈愿|event wish",
    "warp": r"跃迁|event warp",
    "banner": r"卡池|banner",
}


def _schedule_key(row, tag):
    day = (row.start_at + timedelta(hours=8)).date()
    if row.kind in ("maintenance", "activity") and _launch_topic(row.title, tag):
        return day, "maintenance", "launch"
    if row.kind in ("pool", "activity"):
        # 纯标题没有可靠翻译，只有完整起止时间相同且两种语言一一对应时才配对。
        title = re.sub(r"^(?:version\s*[\d.]+|[\d.]+版本)\s*", "", row.title, flags=re.I)
        title = re.sub(r"^(?:the )?event (?:wish|warp)\s*|(?:活动祈愿|活动跃迁|祈愿|限时活动)$", "", title, flags=re.I)
        return day, row.kind, schedule_topic(title, row.kind) or row.kind
    return day, row.kind, schedule_topic(row.title, row.kind)


def _merge_schedule(item, previous):
    if not prefer_localized(previous["title"], item["title"]):
        item, previous = previous, item
    if not item["end_at"] and previous["end_at"]:
        item.update(start_at=previous["start_at"], end_at=previous["end_at"], all_day=previous["all_day"])
    if previous["kind"] == "maintenance":
        item["kind"] = "maintenance"
    return item


def _pair_translations(entries):
    # 先合并同名记录，再在同日同类型中配对译名。主题含糊时只接受唯一的完整时间段。
    groups = defaultdict(list)
    for key, item in entries.items():
        if item["kind"] not in ("pool", "activity"):
            continue
        theme = next((k for k, pattern in _SCHEDULE_THEMES.items() if re.search(pattern, item["title"], re.I)), None)
        if theme or item["end_at"]:
            groups[key[:2], theme or (item["start_at"], item["end_at"])].append(key)
    for keys in groups.values():
        if len(keys) != 2:
            continue
        a, b = keys
        first, second = entries[a], entries[b]
        if first["end_at"] and second["end_at"] and abs(first["end_at"] - second["end_at"]) > timedelta(days=1):
            continue
        if re.search(r"[一-鿿]", second["title"]):
            a, b = b, a
        if re.search(r"[一-鿿]", entries[a]["title"]) and not re.search(r"[一-鿿]", entries[b]["title"]):
            entries[a] = _merge_schedule(entries.pop(b), entries[a])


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
        key = _schedule_key(row, tag)
        item = schedule_entry(row, None)
        entries[key] = _merge_schedule(item, entries[key]) if key in entries else item
    duplicates = duplicate_commissions(entries.values())
    entries = {key: item for key, item in entries.items() if item["id"] not in duplicates}
    _pair_translations(entries)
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
    summaries = {}
    if events:
        for eid, title, conclusion, summary in await session.execute(
            select(Event.id, Event.title, Event.conclusion, Event.summary).where(Event.id.in_(set(events.values())))
        ):
            summaries[eid] = _event_text(conclusion, title) or _event_text(summary, title)
    return [
        dict(**_media(r), metrics=metrics.get(r.id), topic=_topic(r.title or ""),
             low_signal=bool(_NOISE.search(r.title or "")), event_summary=summaries.get(events.get(r.id)),
             id=r.id, title=(r.title or "").strip() or "未命名内容", at=r.at, platform=r.platform, content_type=r.content_type,
             official=r.identity == "official", source=r.name, url=safe_link(r.url), event_id=events.get(r.id),
             watch_mode=r.watch_mode, tag_name=r.tag_name,
             revisions=revisions[r.id].revision_count if r.id in revisions else 0,
             last_revision_at=revisions[r.id].last_revision_at if r.id in revisions else None,
             has_source_revision=bool(r.id in revisions and revisions[r.id].has_source_revision))
        for r in rows
    ]


def _event_text(value, title):
    value = (value or "").strip()
    normalized = value.rstrip("。")
    if not normalized or normalized in {title.rstrip("。"), "官方版本/活动信息", "官方发布新公告", "官方公告"}:
        return None
    if normalized.endswith(("具体内容以原文为准", "结论以证据原文为准")):
        return None
    return value


async def _events(session, game, ids, revised):
    evidence = (
        select(Evidence.event_id, func.count().label("sources"), func.max(case((Evidence.raw_content_id.in_(revised), 1), else_=0)).label("changed"))
        .where(Evidence.raw_content_id.in_(ids), Evidence.role != "excluded")
        .group_by(Evidence.event_id).subquery()
    )
    rows = await session.execute(
        select(Event, evidence.c.changed, evidence.c.sources).join(evidence, evidence.c.event_id == Event.id)
        .where(Event.community == game, Event.is_active.is_(True), Event.category != "ai_news")
        .order_by(evidence.c.changed.desc(), Event.importance.desc(), evidence.c.sources.desc(),
                  Event.last_updated_at.desc(), Event.id.desc())
    )
    events = []
    for event, changed, sources in rows:
        if not event.title.strip() or _NOISE.search(event.title) or _SPECULATION.search(event.title):
            continue
        if not changed and re.search(r"角色头像|头像分享|话题动态|壁纸分享|表情包|avatar|wallpaper", event.title, re.I):
            continue
        summary = None if event.summary_status == "fallback" else _event_text(event.summary, event.title)
        conclusion = _event_text(event.conclusion, event.title)
        facts = [fact for fact in event.facts or [] if isinstance(fact, dict) and fact.get("value")
                 and fact.get("label") not in {"类目", "首见时间", "证据数", "来源平台"}]
        if not (changed or summary or conclusion or (sources >= 2 and (facts or _topic(event.title) != "other"))):
            continue
        events.append(dict(id=event.id, title=event.title, category=event.category, summary=summary,
                           conclusion=conclusion, facts=facts, status_label=_event_text(event.status_label, event.title),
                           has_source_revision=bool(changed)))
        if len(events) == 4:
            break
    return events


async def _version_data(session, current, scope, result, channel, topic, quiet):
    game = current["community"]
    rows = (await session.execute(
        _visible(RawContent.id, RawContent.platform, RawContent.content_type, _PUBLISHED.label("at"),
                 _OFFICIAL.label("official"), ContentVersion.version, func.substr(ContentVersion.title, 1, 512).label("title"),
                 case((_OFFICIAL, ContentVersion.normalized_json["media"])).label("media"),
                 case((_OFFICIAL, func.substr(ContentVersion.text, 1, 500))).label("body"))
        .where(*scope, _GAME, ContentVersion.release_tag == current["name"],
               _PUBLISHED >= current["start_at"], _PUBLISHED < current["query_end"])
        .order_by(_PUBLISHED.desc(), RawContent.id.desc())
    )).all()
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


def clear_catalog_cache() -> None:
    """清空进程内专栏目录缓存（供单测或维护脚本调用）。"""
    _CATALOG_CACHE.clear()


async def _cached_catalog(
    session: AsyncSession, community: str, blocks: Blocks, *, cache_key: str | None = None
) -> list[dict]:
    if not cache_key or blocks:
        return await _catalog(session, community, blocks)
    bind_key = (id(session.get_bind()), cache_key)
    hit = _CATALOG_CACHE.get(bind_key)
    if hit is not None:
        return [dict(entry) for entry in hit]
    catalog = await _catalog(session, community, blocks)
    _CATALOG_CACHE.set(bind_key, [dict(entry) for entry in catalog])
    return catalog


async def column_archive(
    session: AsyncSession, community: str, blocks: Blocks, *, column: str | None,
    channel: str, order: str, offset: int, limit: int, q: str, topic: str = "all", quiet: bool = False,
    catalog_cache_key: str | None = None,
) -> dict | None:
    catalog = await _cached_catalog(session, community, blocks, cache_key=catalog_cache_key)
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
        for internal in ("established", "anchor", "window_start", "window_end", "query_end", "end_confirmed_by_launch"):
            entry.pop(internal, None)
    return result
