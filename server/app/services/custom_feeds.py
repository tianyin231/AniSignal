"""定制监控采集：用户自建的 UID / 关键词抓取源。

与主内容库完全隔离——条目进 custom_feed_items，不进 raw_contents/事件引擎；
新消息推送直接复用投递行 SMTP（send_admin_email），每个监控每天至多推送一次。
"""

import asyncio
import json
import logging
from dataclasses import dataclass, field
from datetime import timedelta, timezone
from itertools import batched

from sqlalchemy import delete, func, or_, select, tuple_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import to_naive_utc, utcnow
from app.collectors.base import CollectorDeferred, CollectorError, platform_slot
from app.collectors.bilibili import BilibiliCollector
from app.collectors.github import GithubCollector
from app.collectors.nikke import NikkeCollector, parse_notice
from app.collectors.rss import RssCollector
from app.collectors.steam import SteamCollector
from app.collectors.web_page import (
    WebPageCollector,
    build_list_watch_items,
    build_page_watch_item,
    enrich_list_items,
    fetch_webpage_bytes,
    web_rule_signature,
)
from app.collectors.x import XCollector
from app.collectors.xiaoheihe import XIAOHEIHE_MIN_INTERVAL_SECONDS, XiaoheiheCollector
from app.collectors.youtube_api import YoutubeApiCollector
from app.communities import ensure_communities_synced
from app.custom_presets import CUSTOM_PRESETS, custom_preset
from app.parsers.rss import parse_item as parse_rss_feed_item
from app.parsers.github import parse_github_item
from app.parsers.steam import parse_notice as parse_steam_notice
from app.parsers.web_page import parse_page as parse_web_page
from app.parsers.x import parse_post
from app.parsers.xiaoheihe import parse_post as parse_xiaoheihe_post
from app.parsers.youtube import parse_rss_item
from app.models import CustomFeed, CustomFeedItem, CustomFeedSource, CustomSourceItem, CustomCollectRun, NotificationDelivery, User
from app.parsers.bilibili import parse_dynamic, parse_video
from app.services.content_diff import SubstantiveVersion, compute_version_diff, extract_media_urls, readable_text, readable_title
from app.services.notifications import beijing_today
from app.services.collect_errors import YOUTUBE_RSS_RETRY_MAX_MINUTES, is_youtube_rss_transient
from app.services.collector_proxy import fetch_with_fallback
from app.services.custom_policy import claim_collection_budget, shared_source
from app.services.revision_notifications import diff_change_summary
from app.services.settings import get_effective_xiaoheihe
from app.services.web_parser import WebParseError, normalize_web_config
from app.services.xiaoheihe import (
    XIAOHEIHE_ACCOUNT_KIND,
    XIAOHEIHE_INTERVAL_MINUTES,
    XIAOHEIHE_KEY,
    XIAOHEIHE_KEYWORD_KIND,
    XIAOHEIHE_KIND,
    XIAOHEIHE_TARGET,
    get_xiaoheihe_source,
    refresh_xiaoheihe_items,
    xiaoheihe_hot_configured,
)
from app.schemas.content import NormalizedContent
from app.schemas.ids import web_id
from app.services.web_snapshots import page_snapshots, pending_pages

logger = logging.getLogger(__name__)

SWEEP_BATCH = 20
PUSH_MAX_ITEMS = 5
STEAM_APP_KIND = "steam_app"
WEB_PAGE_KEY = "web_page"
PAGE_WATCH_KIND = "page_watch"
LIST_WATCH_KIND = "list_watch"
GITHUB_KEY = "github"
GH_RELEASES_KIND = "gh_releases"
CUSTOM_SPECS = {
    ("bilibili", "uid"),
    ("bilibili", "keyword"),
    ("rss", "feed"),
    ("youtube", "channel_rss"),
    ("steam", STEAM_APP_KIND),
    (WEB_PAGE_KEY, PAGE_WATCH_KIND),
    (WEB_PAGE_KEY, LIST_WATCH_KIND),
    (GITHUB_KEY, GH_RELEASES_KIND),
    (XIAOHEIHE_KEY, XIAOHEIHE_KIND),
    (XIAOHEIHE_KEY, XIAOHEIHE_ACCOUNT_KIND),
    (XIAOHEIHE_KEY, XIAOHEIHE_KEYWORD_KIND),
}
CUSTOM_KINDS = {k for _, k in CUSTOM_SPECS}
CUSTOM_PLATFORMS = {p for p, _ in CUSTOM_SPECS}
_WEB_FILTER_KEYS = ("selector", "exclude_selector", "link_pattern", "ignore_patterns")
_CUSTOM_WEB_CACHE_TTL = 7 * 24 * 3600


def extract_web_filter_config(filters: dict | None) -> dict:
    if not isinstance(filters, dict):
        return {}
    raw = {k: filters[k] for k in _WEB_FILTER_KEYS if filters.get(k)}
    return normalize_web_config(raw) if raw else {}


def _collector(platform: str):
    if platform == "bilibili":
        return BilibiliCollector()
    if platform == "rss":
        return RssCollector()
    if platform == WEB_PAGE_KEY:
        return WebPageCollector()
    if platform == GITHUB_KEY:
        return GithubCollector()
    if platform == "game_official":
        return NikkeCollector()
    if platform == "youtube":
        return YoutubeApiCollector()
    if platform == "steam":
        return SteamCollector()
    if platform == "x":
        return XCollector()
    if platform == XIAOHEIHE_KEY:
        return XiaoheiheCollector()
    raise ValueError(f"unsupported custom platform: {platform}")


def _as_substantive(title: str, text: str, media: list, parsed_at, version: int) -> SubstantiveVersion:
    urls, keys = extract_media_urls(media)
    return SubstantiveVersion(
        version=version,
        parsed_at=parsed_at,
        origin="source",
        title=readable_title(title),
        text=readable_text(text),
        media=urls,
        media_keys=keys,
        truncated=False,
    )


def _http_key(source) -> str:
    platform = "git" if source.platform == GITHUB_KEY else "web"
    return f"anisignal:custom-{platform}-cache:{source.id}"


async def _load_custom_cache(redis, source) -> dict:
    if redis is None or not hasattr(redis, "get"):
        return {}
    try:
        raw = await redis.get(_http_key(source))
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8", errors="ignore")
        cached = json.loads(raw) if isinstance(raw, str) and raw else {}
        ids = cached.get("ids") if isinstance(cached, dict) else None
        return cached if isinstance(ids, list) and ids and all(isinstance(i, str) for i in ids) else {}
    except Exception:  # noqa: BLE001
        return {}


async def _save_custom_cache(redis, source, payload: dict) -> None:
    if redis is None or not hasattr(redis, "set"):
        return
    try:
        await redis.set(
            _http_key(source),
            json.dumps(payload, ensure_ascii=False),
            ex=_CUSTOM_WEB_CACHE_TTL,
        )
    except Exception:  # noqa: BLE001
        pass


@dataclass
class _SourcePoll:
    attempted: set[str] = field(default_factory=set)
    untested_feeds: set[int] = field(default_factory=set)
    parsed: set[str] = field(default_factory=set)
    unchanged: set[str] = field(default_factory=set)
    cache: dict | None = None


WEB_RULE_ERROR = "网页未能按当前规则提取，请检查内容区域或排除规则"


async def _fetch_web_page_custom_items(
    source: CustomFeedSource, feeds: list[CustomFeed], redis, session: AsyncSession | None, poll: _SourcePoll,
) -> list[NormalizedContent]:
    """共享一次 HTTP 抓取。仅在对应规则已成功入库时使用条件请求。"""
    rule_map: dict[str, dict] = {}
    for feed in feeds:
        try:
            cfg = extract_web_filter_config(feed.filters)
            rule_map.setdefault(web_rule_signature(cfg), cfg)
        except WebParseError:
            continue
    if not feeds:
        rule_map["default"] = {}
    if not rule_map:
        raise CollectorError(WEB_RULE_ERROR)
    poll.attempted.update(rule_map)

    latest_by_sig = {}
    existing_by_ext = {}
    if session is not None:
        if source.kind == PAGE_WATCH_KIND:
            for sig in rule_map:
                stmt = page_snapshots(source.id, sig).order_by(CustomSourceItem.id.desc()).limit(1)
                if row := await session.scalar(stmt):
                    latest_by_sig[sig] = row
        else:
            existing_by_ext = {row.external_id: row for row in await session.scalars(
                select(CustomSourceItem).where(CustomSourceItem.source_id == source.id)
            )}

    single_sig = next(iter(rule_map)) if len(rule_map) == 1 else None
    cached_http = await _load_custom_cache(redis, source) if single_sig else {}
    cached_ids = cached_http.get("ids") or []
    latest = latest_by_sig.get(single_sig)
    use_cache = bool(
        single_sig and cached_ids
        and cached_http.get("url") == source.target_value
        and cached_http.get("sig") == single_sig
        and (cached_ids == [latest.external_id] if latest else all(key in existing_by_ext for key in cached_ids))
    )
    etag = cached_http.get("etag") if use_cache else None
    last_modified = cached_http.get("last_modified") if use_cache else None

    collector = WebPageCollector()

    async def fetch():
        async with platform_slot(redis, WEB_PAGE_KEY, 5.0):
            return await fetch_webpage_bytes(
                source.target_value,
                proxy_url=collector.proxy_url,
                etag=etag,
                last_modified=last_modified,
            )

    fetched = await fetch_with_fallback(collector, session, WEB_PAGE_KEY, fetch)
    now = utcnow()
    if fetched.not_modified:
        if not use_cache:
            raise CollectorError("页面没有可用的历史快照，请稍后重试")
        for key in cached_ids:
            (latest or existing_by_ext[key]).collected_at = now
        poll.parsed.add(single_sig)
        if latest:
            poll.unchanged.add(latest.external_id)
        return []

    now_iso = now.replace(tzinfo=timezone.utc).isoformat()
    results: list[NormalizedContent] = []
    if source.kind == PAGE_WATCH_KIND:
        for sig, web_cfg in rule_map.items():
            try:
                raw = await asyncio.to_thread(
                    build_page_watch_item,
                    fetched,
                    source_url=source.target_value,
                    web_cfg=web_cfg,
                )
            except WebParseError:
                continue
            poll.parsed.add(sig)

            prev_row = latest_by_sig.get(sig)
            raw_title = raw.get("title") or source.target_value
            raw["page_title"] = raw_title
            if prev_row is None:
                raw["id"] = f"pw:{sig}:init:{source.id}:{raw['text_hash'][:16]}"
                raw["title"] = f"[初始快照] {raw_title}"[:240]
                raw["published"] = now_iso
                raw["change_label"] = "初始快照"
                raw["change_lines"] = []
                results.append(parse_web_page(raw))
                continue

            prev_norm = NormalizedContent.model_validate(prev_row.normalized)
            prev_extra = prev_norm.extra or {}
            prev_ver = _as_substantive(
                prev_extra.get("page_title") or prev_norm.title or "",
                prev_norm.text or "",
                prev_norm.media or [],
                prev_row.collected_at,
                1,
            )
            curr_ver = _as_substantive(
                raw_title,
                raw.get("text") or "",
                raw.get("media") or [],
                now,
                2,
            )
            diff = compute_version_diff(prev_ver, curr_ver)
            stats = diff.get("stats") or {}
            has_change = bool(
                stats.get("title_changed")
                or stats.get("added_lines")
                or stats.get("removed_lines")
                or stats.get("media_added")
                or stats.get("media_removed")
            )
            if not has_change:
                prev_row.collected_at = now
                poll.unchanged.add(prev_row.external_id)
                continue

            change_label, change_lines = diff_change_summary(diff, max_lines=4)
            # 同一段文字在多轮往返变化中可以反复出现，按前序快照区分每次变化。
            sequence = web_id(f"{source.id}:{prev_row.external_id}:{raw['text_hash']}:{now_iso}")
            raw["id"] = f"pw:{sig}:{sequence[:32]}"
            raw["title"] = f"[页面变更 · {change_label}] {raw_title}"[:240]
            raw["published"] = now_iso
            raw["change_label"] = change_label
            raw["change_lines"] = change_lines
            results.append(parse_web_page(raw))
    else:
        for sig, web_cfg in rule_map.items():
            try:
                raw_items, _meta = await asyncio.to_thread(
                    build_list_watch_items,
                    fetched,
                    source_url=source.target_value,
                    web_cfg=web_cfg,
                    limit=20,
                )
            except WebParseError:
                continue
            poll.parsed.add(sig)
            for item in raw_items:
                if sig != "default":
                    item["id"] = f"{sig[:8]}:{item['id'][:52]}"
            await enrich_list_items(
                raw_items,
                existing={item["id"]: existing_by_ext[item["id"]].normalized for item in raw_items
                          if item["id"] in existing_by_ext},
                proxy_url=collector.proxy_url,
                max_fetch=5,
            )
            for item in raw_items:
                if not item.get("published"):
                    item["published"] = now_iso
                results.append(parse_web_page(item))

    if poll.parsed and single_sig and (fetched.etag or fetched.last_modified):
        ids = [n.external_id for n in results] or ([latest.external_id] if latest else [])
        poll.cache = {"url": source.target_value, "sig": single_sig, "ids": ids,
                      "etag": fetched.etag, "last_modified": fetched.last_modified}
    else:
        poll.cache = {}
    return results


async def _fetch_github_custom_items(
    source: CustomFeedSource, redis, session: AsyncSession | None, poll: _SourcePoll,
) -> list[NormalizedContent]:
    """共享单次抓取 GitHub 公开 Releases，利用 ETag 省匿名配额并按订阅者独立筛选预发布。"""
    collector = GithubCollector()
    cached_http = await _load_custom_cache(redis, source)
    ids = cached_http.get("ids")
    if ids and session is not None:
        current = set(await session.scalars(select(CustomSourceItem.external_id).where(
            CustomSourceItem.source_id == source.id, CustomSourceItem.external_id.in_(ids))))
        if current != set(ids):
            ids = None
    else:
        ids = None
    collector.source_config = {
        # 共享源总是包含预发布，分发阶段再按用户各自的 include_prerelease 过滤。
        "repo": {"include_prerelease": True},
        "_http_cache": cached_http if ids else {},
        "is_official": True,
    }

    async def fetch():
        async with platform_slot(redis, GITHUB_KEY, 5.0):
            return await collector.fetch(source.kind, source.target_value, 20)

    fetch_result = await fetch_with_fallback(collector, session, GITHUB_KEY, fetch)
    if collector.not_modified:
        if not ids:
            raise ValueError("没有可用的版本记录，请稍后重试")
        await session.execute(update(CustomSourceItem).where(
            CustomSourceItem.source_id == source.id, CustomSourceItem.external_id.in_(ids)
        ).values(collected_at=utcnow()))
        return []
    items = [parse_github_item(item) for item in fetch_result.items]
    poll.cache = ({**collector.last_http_cache, "ids": [item.external_id for item in items]}
                  if collector.last_http_cache and items else {})
    return sorted(items, key=lambda item: item.published_at.timestamp() if item.published_at else 0, reverse=True)


async def fetch_custom_items(source: CustomFeedSource, redis, session=None, *, feeds: list[CustomFeed] | None = None,
                             poll: _SourcePoll | None = None) -> list:
    """抓取并解析定制源；平台礼貌间隔与代理池回退与主采集完全一致。"""
    if source.platform == XIAOHEIHE_KEY and source.kind == XIAOHEIHE_KIND:
        return await refresh_xiaoheihe_items(session)
    if source.platform == WEB_PAGE_KEY:
        return await _fetch_web_page_custom_items(source, feeds or [], redis, session, poll or _SourcePoll())
    if source.platform == GITHUB_KEY:
        return await _fetch_github_custom_items(source, redis, session, poll or _SourcePoll())
    collector = _collector(source.platform)
    if hasattr(collector, "set_cookies") and session is not None:
        from app.services.bilibili_session import get_db_cookies

        collector.set_cookies(await get_db_cookies(session))
    if isinstance(collector, XiaoheiheCollector):
        collector.redis = redis
        collector.configure(await get_effective_xiaoheihe(session))
    preset = custom_preset(source.platform, source.kind, source.target_value)
    if not preset and (source.platform, source.kind) not in CUSTOM_SPECS:
        raise ValueError(f"unsupported custom kind: {source.platform}/{source.kind}")
    if source.platform == "x":
        collector.redis = redis
    use_fetch_result = bool(preset) or source.platform in {"rss", "youtube", "steam", XIAOHEIHE_KEY}
    async def fetch():
        if source.platform == "x":
            # X 自己按全局 30–90 秒间隔读取，主页/全文共用冷却；不叠加一个宽松槽位。
            return await collector.fetch(source.kind, source.target_value, 10)
        if isinstance(collector, XiaoheiheCollector) and source.kind in {"account_dynamics", XIAOHEIHE_ACCOUNT_KIND}:
            await collector.check_account_cooldown()
        min_interval = XIAOHEIHE_MIN_INTERVAL_SECONDS if source.platform == XIAOHEIHE_KEY else 5.0
        async with platform_slot(redis, source.platform, min_interval):
            if use_fetch_result:
                fetch_kind = "notices" if source.platform == "steam" else source.kind
                return await collector.fetch(fetch_kind, source.target_value, 30 if preset else 20)
            if source.kind == "uid":
                return await collector.user_dynamics(source.target_value, 20)
            return await collector.search_videos(source.target_value, 30)
    raw_items = await fetch_with_fallback(collector, session, source.platform, fetch)
    if session is not None:
        from app.services.custom_policy import record_collection_requests

        await record_collection_requests(session, source.platform, getattr(collector, "request_count", 0))
    if isinstance(collector, SteamCollector) and collector.last_snapshot and session is not None:
        from app.services.steam import save_steam_snapshot

        try:
            async with session.begin_nested():
                await save_steam_snapshot(session, "custom", collector.last_snapshot)
        except Exception:  # noqa: BLE001 - 定制监控遥测落库失败不得阻断公告抓取
            logger.warning("custom steam snapshot save failed for source %s", source.id, exc_info=True)
    if use_fetch_result:
        parse = {
            "game_official": parse_notice,
            "youtube": parse_rss_item,
            "steam": parse_steam_notice,
            "x": parse_post,
            "rss": parse_rss_feed_item,
            XIAOHEIHE_KEY: parse_xiaoheihe_post,
        }[source.platform]
        items = [parse(item) for item in raw_items.items]
        return sorted(items, key=lambda item: item.published_at.timestamp() if item.published_at else 0, reverse=True)
    parse = parse_dynamic if source.kind == "uid" else parse_video
    return [n for n in (parse(i) if i else None for i in raw_items) if n is not None]


async def distribute_custom_feed(session: AsyncSession, feed: CustomFeed) -> int:
    """从共享公开缓存按个人条件分发；不再次访问平台，不进入主公共内容库。"""
    result = await _distribute(session, feed)
    return result[0] if result else 0


async def _shared_contents(session: AsyncSession, source_id: int) -> list[NormalizedContent]:
    # 仅在本轮同一公开目标内复用。个人意图、命中词、游标和投递决定不进入共享对象。
    rows = await session.scalars(select(CustomSourceItem.normalized).where(CustomSourceItem.source_id == source_id))
    return [NormalizedContent.model_validate(value) for value in rows]


async def _existing_items(session: AsyncSession, feed: CustomFeed, ids: set[str]) -> dict[str, CustomFeedItem]:
    query = select(CustomFeedItem).where(CustomFeedItem.feed_id == feed.id)
    if feed.kind == XIAOHEIHE_KIND:
        # 热帖是当前榜单，已下榜的条目需要移除。其余订阅保留完整历史。
        return {item.external_id: item for item in await session.scalars(query)}
    existing = {}
    for group in batched(sorted(ids), 512):
        rows = await session.scalars(query.where(CustomFeedItem.external_id.in_(group)))
        existing.update((row.external_id, row) for row in rows)
    return existing


def _matches_personal_filters(feed: CustomFeed, content: NormalizedContent, view: int) -> bool:
    if feed.kind in {"keyword", XIAOHEIHE_KEYWORD_KIND} and feed.min_views > 0 and view < feed.min_views:
        return False
    filters = feed.filters or {}
    if (feed.platform == GITHUB_KEY and feed.kind == GH_RELEASES_KIND
            and filters.get("include_prerelease") is False and content.extra.get("prerelease")):
        return False
    if not (filters.get("include") or filters.get("exclude")):
        return True
    text = f"{content.title or ''}\n{content.text or ''}".casefold()
    if filters.get("include") and not any(term.casefold() in text for term in filters["include"]):
        return False
    return not any(term.casefold() in text for term in filters.get("exclude", []))


def _feed_item_fields(n: NormalizedContent) -> dict:
    return {
        "platform": n.platform.value[:16],
        "content_type": n.content_type.value[:16],
        "title": (n.title or n.external_id[:64])[:255],
        "url": n.url[:512] if n.url else None,
        "cover": n.media[0][:512] if n.media and n.media[0] else None,
        "author_name": n.author.name[:64] if n.author and n.author.name else None,
        "view": int(n.metrics.get("view") or 0),
        "published_at": to_naive_utc(n.published_at) if n.published_at else None,
    }


def _delivery_config(feed: CustomFeed) -> tuple:
    # MySQL 时间列可能只精确到秒，不能只比较 updated_at。
    return (feed.user_id, feed.source_id, feed.platform, feed.kind, feed.target_value,
            feed.enabled, feed.status, feed.name, feed.filters, feed.min_views,
            feed.interval_minutes, feed.page_cursor, feed.next_run_at)


async def _lock_unchanged_feed(session, feed_id, expected):
    current = await session.get(CustomFeed, feed_id, with_for_update=True, populate_existing=True)
    if current and _delivery_config(current) == expected:
        return current
    return None


async def _distribute(
    session: AsyncSession, feed: CustomFeed, shared: list[NormalizedContent] | None = None,
) -> tuple[int, int] | None:
    feed_id, expected = feed.id, _delivery_config(feed)
    signature = web_rule_signature(extract_web_filter_config(feed.filters)) if feed.platform == WEB_PAGE_KEY else None
    if feed.kind == PAGE_WATCH_KIND:
        incoming = await pending_pages(session, feed, signature)
    else:
        if shared is None:
            shared = await _shared_contents(session, feed.source_id)
        incoming = [(n, {}) for n in shared if not signature or (n.extra.get("rule_sig") or "default") == signature]
    ids = {n.external_id[:64] for n, _ in incoming}
    existing = await _existing_items(session, feed, ids)
    corrections = []
    pending_new: list[tuple[NormalizedContent, str, dict]] = []
    for n, decision in incoming:
        ext_id = n.external_id[:64]
        if item := existing.get(ext_id):
            if feed.kind != PAGE_WATCH_KIND:
                # 同步更正与指标，不改变首次采集时间，也不重复计入新内容推送。
                corrections.append((item, n))
            continue
        if _matches_personal_filters(feed, n, int(n.metrics.get("view") or 0)):
            pending_new.append((n, ext_id, {**_feed_item_fields(n), **decision}))

    evaluated = None
    if pending_new and (feed.filters or {}).get("intent_prompt"):
        from app.services.intent_filter import evaluate_custom_feed_intent

        # 编译意图会更新缓存并可能单独提交用量，先在未绑定会话的副本上运行。
        evaluated = CustomFeed(id=feed_id, name=feed.name, filters=dict(feed.filters))
        kept_norms = await evaluate_custom_feed_intent(session, evaluated, [row[0] for row in pending_new])
        kept_ids = {id(n) for n in kept_norms}
        pending_new = [row for row in pending_new if id(row[0]) in kept_ids]

    # 外部请求结束后只短暂锁定本条订阅。用户改过规则、切换目标或暂停时丢弃旧结果。
    feed = await _lock_unchanged_feed(session, feed_id, expected)
    if feed is None:
        await session.commit()
        return None
    if evaluated is not None:
        feed.filters = evaluated.filters
    feed.rule_error = None
    if feed.kind == XIAOHEIHE_KIND:
        for key in existing.keys() - ids:
            await session.delete(existing[key])
    for item, n in corrections:
        for key, value in _feed_item_fields(n).items():
            if getattr(item, key) != value:
                setattr(item, key, value)
    # 游标、列表更正和个人条目必须同时提交。
    if incoming and feed.kind == PAGE_WATCH_KIND:
        feed.page_cursor = incoming[-1][0].external_id
    for _n, ext_id, values in pending_new:
        session.add(CustomFeedItem(feed_id=feed.id, external_id=ext_id, **values))
    now = utcnow()
    if feed.kind != PAGE_WATCH_KIND or incoming or feed.page_cursor is not None:
        feed.last_collected_at = now
    feed.next_run_at = now + timedelta(minutes=feed.interval_minutes)
    await session.commit()
    return len(pending_new), sum(values.get("notify_eligible", True) for _, _, values in pending_new)


async def push_custom_feed_digest(session: AsyncSession, feed: CustomFeed, new_count: int) -> bool:
    """新消息推送：每监控每天至多一封，正文列出最新几条标题。"""
    if feed.user_id is None:
        return False
    user = await session.get(User, feed.user_id, populate_existing=True)
    if user is None or user.status != "active" or not user.is_verified or not user.notification_enabled:
        return False
    today = beijing_today(utcnow())
    dedupe_key = f"custom-push:{feed.id}:{today.isoformat()}"
    existing = await session.scalar(
        select(NotificationDelivery.id).where(NotificationDelivery.dedupe_key == dedupe_key)
    )
    if existing is not None:
        return False

    latest = list(
        (
            await session.execute(
                select(CustomFeedItem)
                .where(CustomFeedItem.feed_id == feed.id, CustomFeedItem.notify_eligible.is_(True))
                .order_by(CustomFeedItem.published_at.desc(), CustomFeedItem.id.desc())
                .limit(min(PUSH_MAX_ITEMS, new_count) if feed.kind == PAGE_WATCH_KIND else PUSH_MAX_ITEMS)
            )
        ).scalars()
    )
    from app.services.notification_events import custom_feed_notice
    notice = custom_feed_notice(feed, latest, new_count, today)
    delivery = NotificationDelivery(
        user_id=feed.user_id,
        kind="custom",
        source="schedule",
        period_date=today,
        dedupe_key=notice.dedupe_key,
        status="pending",
        subject=notice.subject,
        body=notice.body,
        # custom 类型下记录的是独立监控条目 ID，供投递记录显示真实条数。
        content_ids=notice.content_ids,
    )
    session.add(delivery)
    await session.commit()

    from app.services.notifications import send_admin_email

    result = await send_admin_email(session, delivery.id)
    return result.get("status") == "sent"


def _active_feeds():
    presets = [(p["platform"], p["kind"], p["target_value"]) for p in CUSTOM_PRESETS.values()]
    return select(CustomFeed).outerjoin(User, User.id == CustomFeed.user_id).where(
        CustomFeed.enabled.is_(True), CustomFeed.status == "active",
        or_(tuple_(CustomFeed.platform, CustomFeed.kind).in_(CUSTOM_SPECS), tuple_(CustomFeed.platform, CustomFeed.kind, CustomFeed.target_value).in_(presets)),
        or_(CustomFeed.user_id.is_(None), (User.status == "active") & User.is_verified.is_(True)))


async def _save_source_items(session, source_id, items, now, hot_posts):
    ids = [item.external_id for item in items]
    existing = {row.external_id: row for row in await session.scalars(select(CustomSourceItem).where(
        CustomSourceItem.source_id == source_id, CustomSourceItem.external_id.in_(ids)))} if ids else {}
    for item in items:
        row = existing.get(item.external_id)
        if row is None:
            row = CustomSourceItem(source_id=source_id, external_id=item.external_id)
            session.add(row)
            existing[item.external_id] = row
        row.normalized = item.model_dump(mode="json")
        row.collected_at = now
    if hot_posts:
        await session.execute(delete(CustomSourceItem).where(
            CustomSourceItem.source_id == source_id, CustomSourceItem.external_id.notin_(ids)))


async def _save_rule_health(session, source_id, poll):
    # 当前读避免 MySQL 沿用抓取前的事务快照。新规则本次未尝试，留到下一轮。
    query = _active_feeds().where(CustomFeed.source_id == source_id).execution_options(populate_existing=True)
    for feed in await session.scalars(query.with_for_update()):
        try:
            sig = web_rule_signature(extract_web_filter_config(feed.filters))
        except WebParseError:
            sig = None
        if sig and sig not in poll.attempted:
            poll.untested_feeds.add(feed.id)
        else:
            feed.rule_error = None if sig in poll.parsed else WEB_RULE_ERROR
    if not poll.parsed and not poll.untested_feeds:
        raise CollectorError(WEB_RULE_ERROR)


async def _deliver_to_readers(session, source_id, poll, stats):
    now = utcnow()
    query = _active_feeds().where(
        CustomFeed.source_id == source_id,
        or_(CustomFeed.next_run_at.is_(None), CustomFeed.next_run_at <= now)
    ).execution_options(populate_existing=True)
    feeds = list(await session.scalars(query.with_for_update()))
    pending = []
    for feed in feeds:
        if feed.id in poll.untested_feeds:
            continue
        if feed.rule_error == WEB_RULE_ERROR:
            feed.next_run_at = now + timedelta(minutes=feed.interval_minutes)
        elif feed.page_cursor in poll.unchanged:
            # 仅跳过已同步至当前快照的订阅；间隔较长的读者仍要补齐中间变化。
            feed.last_collected_at = now
            feed.next_run_at = now + timedelta(minutes=feed.interval_minutes)
            stats["feeds"] += 1
        else:
            pending.append(feed.id)
    await session.commit()
    delivered = 0
    errors = 0
    shared = None
    for feed_id in pending:
        # 正常路径命中上方列表保留的会话对象。前一个订阅回滚后则重新读取。
        feed = await session.get(CustomFeed, feed_id)
        if not feed or not feed.enabled or feed.status != "active" or feed.source_id != source_id:
            continue
        expected = _delivery_config(feed)
        try:
            if shared is None and feed.kind != PAGE_WATCH_KIND:
                shared = await _shared_contents(session, source_id)
            result = await _distribute(session, feed, shared)
            if result is None:
                continue
            new_count, alerts = result
        except Exception as exc:  # noqa: BLE001 - 个人规则或数据异常不能让整个共享源退避
            await session.rollback()
            feed = await _lock_unchanged_feed(session, feed_id, expected)
            if feed is None:
                await session.commit()
                continue
            errors += 1
            feed.rule_error = "本次内容处理失败，下次采集时重试"
            feed.next_run_at = now + timedelta(minutes=feed.interval_minutes)
            await session.commit()
            logger.warning("custom feed %s processing failed: %s", feed_id, type(exc).__name__)
            continue
        delivered += new_count
        stats["feeds"] += 1
        stats["new_items"] += new_count
        if alerts and feed.push_enabled:
            try:
                stats["pushed"] += int(await push_custom_feed_digest(session, feed, alerts))
            except Exception as exc:  # noqa: BLE001
                await session.rollback()
                logger.warning("custom digest for %s failed: %s", feed_id, type(exc).__name__)
    return delivered, errors


async def _run_shared_source(session, redis, source_id, stats):
    now = utcnow()
    # 原子租约覆盖采集和个人分发；多 worker / 手工触发也不会同时抓同一目标。
    claimed = await session.execute(update(CustomFeedSource).where(CustomFeedSource.id == source_id,
        or_(CustomFeedSource.lease_until.is_(None), CustomFeedSource.lease_until < now))
        .values(lease_until=now + timedelta(minutes=31)).execution_options(synchronize_session=False))
    await session.commit()
    if not claimed.rowcount:
        stats["deferred"] += 1
        return
    run_id = None
    interval = 30
    try:
        source = await session.get(CustomFeedSource, source_id, populate_existing=True)
        feeds = list(await session.scalars(_active_feeds().where(CustomFeed.source_id == source_id).execution_options(populate_existing=True)))
        is_hot_posts = source.platform == XIAOHEIHE_KEY and source.kind == XIAOHEIHE_KIND
        if not feeds and not is_hot_posts:
            return
        interval = XIAOHEIHE_INTERVAL_MINUTES if is_hot_posts else min(f.interval_minutes for f in feeds)
        poll = _SourcePoll()
        if source.next_run_at is None or source.next_run_at <= now:
            await claim_collection_budget(session, source.platform, custom=True)
            run = CustomCollectRun(source_id=source_id)
            session.add(run); await session.commit(); run_id = run.id
            stats["sources"] += 1
            items = (
                await fetch_custom_items(source, redis, session, feeds=feeds, poll=poll)
                if source.platform in {WEB_PAGE_KEY, GITHUB_KEY}
                else await fetch_custom_items(source, redis, session)
            )
            if poll.attempted:
                await _save_rule_health(session, source_id, poll)
                if not poll.parsed:
                    source.next_run_at = None
                    if source.last_error == WEB_RULE_ERROR:
                        source.last_error = None
                    run.status = "deferred"
                    run.finished_at = utcnow()
                    stats["deferred"] += 1
                    return
            await _save_source_items(session, source_id, items, now, is_hot_posts)
            source.last_success_at = utcnow(); source.consecutive_failures = 0; source.last_error = None
            source.next_run_at = None if poll.untested_feeds else source.last_success_at + timedelta(minutes=interval)
            run.items_found = len(items)
            await session.commit()
            if poll.cache is not None:
                await _save_custom_cache(redis, source, poll.cache)
        elif source.last_success_at is None or (not is_hot_posts and (source.consecutive_failures or source.last_error)):
            stats["deferred"] += 1
            return
        delivered, errors = await _deliver_to_readers(session, source_id, poll, stats)
        if run_id:
            run = await session.get(CustomCollectRun, run_id)
            run.status = "partial" if errors else "success"
            run.finished_at = utcnow()
            run.items_delivered = delivered
            run.error = f"{errors} 个订阅处理失败" if errors else None
    except Exception as exc:
        await session.rollback()
        source = await session.get(CustomFeedSource, source_id, populate_existing=True)
        from app.services.bilibili_session import load_credentials, redact
        from app.services.collector_proxy import redact_url_secrets

        source.last_error = redact_url_secrets(redact(str(exc), (await load_credentials(session))[1]))[:1000]
        if isinstance(exc, CollectorDeferred):
            source.next_run_at = exc.retry_at
            if source.platform == "x":
                source.next_run_at = max(source.next_run_at, utcnow() + timedelta(minutes=interval))
            stats["deferred"] += 1
        else:
            source.consecutive_failures += 1
            cap = 1440
            if is_youtube_rss_transient(source.platform, source.last_error):
                cap = max(interval, YOUTUBE_RSS_RETRY_MAX_MINUTES)
            source.next_run_at = utcnow() + timedelta(minutes=min(interval * 2 ** min(source.consecutive_failures, 8), cap))
            stats["failed"] += 1
            logger.warning("custom source %s failed: %s", source_id, source.last_error)
        if run_id:
            run = await session.get(CustomCollectRun, run_id)
            run.status = "deferred" if isinstance(exc, CollectorDeferred) else "failed"
            run.finished_at = utcnow(); run.error = source.last_error
    finally:
        source = await session.get(CustomFeedSource, source_id)
        source.lease_until = None
        await session.commit()


async def sweep_custom_feeds(session: AsyncSession, redis, limit: int = SWEEP_BATCH) -> dict:
    """每轮限独立目标数；共享采集后再按各用户自己的周期、过滤条件分发。"""
    # 兼容旧记录及进程内测试，迁移后正常创建路径已立即绑定 source_id。
    for feed in list(await session.scalars(_active_feeds().where(CustomFeed.source_id.is_(None)))):
        feed.source_id = (await shared_source(session, feed.platform, feed.kind, feed.target_value)).id
    await session.commit()
    now = utcnow()
    await session.execute(delete(CustomSourceItem).where(
        CustomSourceItem.collected_at < now - timedelta(days=30),
        CustomSourceItem.source_id.notin_(select(CustomFeedSource.id).where(
            CustomFeedSource.platform == XIAOHEIHE_KEY, CustomFeedSource.kind == XIAOHEIHE_KIND,
        )),
    ))
    sources = list(await session.scalars(_active_feeds().with_only_columns(CustomFeed.source_id)
        .join(CustomFeedSource, CustomFeedSource.id == CustomFeed.source_id)
        .where(or_(CustomFeed.next_run_at.is_(None), CustomFeed.next_run_at <= now))
        .where(or_(CustomFeedSource.lease_until.is_(None), CustomFeedSource.lease_until < now))
        .where(or_(CustomFeedSource.next_run_at.is_(None), CustomFeedSource.next_run_at <= now,
            CustomFeedSource.last_success_at.is_not(None) & or_(
                CustomFeedSource.last_error.is_(None),
                (CustomFeedSource.platform == XIAOHEIHE_KEY) & (CustomFeedSource.kind == XIAOHEIHE_KIND))))
        .group_by(CustomFeed.source_id).order_by(func.min(func.coalesce(CustomFeed.next_run_at, CustomFeed.created_at))).limit(limit)))
    await ensure_communities_synced(session)
    hot_source = await get_xiaoheihe_source(session)
    if await xiaoheihe_hot_configured(session):
        if hot_source is None:
            hot_source = await shared_source(session, XIAOHEIHE_KEY, XIAOHEIHE_KIND, XIAOHEIHE_TARGET)
        if hot_source.id not in sources and (hot_source.next_run_at is None or hot_source.next_run_at <= now):
            sources = [hot_source.id, *sources][:limit]
    elif hot_source is not None and hot_source.id in sources:
        # 未配置外部热帖源时不再空转刷假成功，已有历史记录原样保留。
        sources = [sid for sid in sources if sid != hot_source.id]
    await session.commit()
    stats = {"feeds": 0, "sources": 0, "new_items": 0, "pushed": 0, "failed": 0, "deferred": 0}
    for source_id in sources:
        await _run_shared_source(session, redis, source_id, stats)
    return stats


async def count_feed_items(session: AsyncSession, feed_ids: list[int]) -> dict[int, int]:
    if not feed_ids:
        return {}
    rows = await session.execute(
        select(CustomFeedItem.feed_id, func.count())
        .where(CustomFeedItem.feed_id.in_(feed_ids))
        .group_by(CustomFeedItem.feed_id)
    )
    return {fid: cnt for fid, cnt in rows}
