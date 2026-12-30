"""AstrBot 消息通道、只读查询工具和按会话调度。"""

import hashlib
import json
import logging
import re
from collections import Counter, defaultdict, deque
from datetime import datetime, timedelta

import httpx
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import format_beijing, utcnow
from app.communities import COMMUNITIES, COMMUNITY_LABELS, ensure_communities_synced
from app.models import BotDelivery, BotReminder, BotTarget, ContentMatch, ContentVersion, Event, Evidence, Product, RawContent, RedeemCode, Source
from app.schemas.validators import safe_link
from app.services.notifications import group_candidates, is_empty_dynamic_item, load_candidates
from app.services.bot_briefs import (_published, _source, build_brief, build_shared_brief, changed_points, fallback_items, format_brief,
                                    LAYOUT, is_recent_item, news_points, point_key, products_brief, prune_shared_copies, publication_label,
                                    single_item_brief)
from app.services.settings import get_media_visibility, get_setting, hidden_platforms, set_setting
from app.services.views import product_to_out
from app.services.bot_calendar import calendar_brief, upcoming_entries, refresh_calendar, scheduled_at, normalized_title
from app.services.bot_policy import (
    SCHEDULED_SEND_WINDOW,
    delivery_congested,
    delivery_window_reason,
    expire_pending_deliveries,
    reserve_delivery,
)
from app.services.bot_push import create_delivery, matches_target_scope
from app.services.bot_channels import subscribed_communities
from app.services import bot_channels, bot_custom
from app.services.bot_preferences import resolve_target
from app.services.bot_access import chat_push_error, matches_keywords, target_error
from app.services.bot_media import notification_image
from app.services.bot_search import matches_terms, search_condition, search_excerpt, search_terms, split_communities

logger = logging.getLogger(__name__)

SEARCH_DAYS = 30
SEARCH_PAGE_LIMIT = 120
SEARCH_LIST_LIMIT = 12
SEARCH_EVIDENCE_LIMIT = 12
GROUNDING = "仅根据查询结果回答，保留来源和时间；待核验消息不得表述为已证实。检索不到不能凭记忆补写。"
SEARCH_MISS = ("这只说明 AniSignal 没有收录，不代表没有这件事；需要时改用联网搜索核实，"
               "不要把群聊里的说法或记忆当成查询结果。")

TOOLS = {
    "digest": "今日速报",
    "news": "资讯查询",
    "products": "商品进展",
    "trending": "热度飙升",
    "calendar": "活动日历",
    "codes": "兑换码",
    "revisions": "官方修订",
}

# 合并缓冲存 site_settings，避免为一期加表迁移；key 按目标隔离。
_MERGE_KEY_PREFIX = "bot_merge_"
_MAX_MERGE_BUFFER_ITEMS = 60


def _community_label(community: str | None) -> str:
    return COMMUNITY_LABELS.get(community or "", "")


def _fmt_bj(dt: datetime, fmt: str = "%m/%d %H:%M") -> str:
    return (dt + timedelta(hours=8)).strftime(fmt)


def format_short_update(item: dict) -> str:
    """未合并的即时消息也使用同一短讯格式，来源链接保存在展开资料中。"""
    return format_brief({"mode": "updates", "items": fallback_items([item])})


def format_daily_brief(items: list[dict], now: datetime, limit: int = 3) -> str:
    return format_brief({"title": "今日速报", "date": _fmt_bj(now, "%m/%d"),
                         "items": fallback_items(items[:limit])})


def format_merged_updates(items: list[dict], now: datetime) -> str:
    """合并窗口内多条 updates 压成一条列表，避免连环刷屏。"""
    return format_brief({"mode": "updates", "items": fallback_items(items)})


def collect_images(items: list[dict], limit: int) -> list[str]:
    images: list[str] = []
    for item in items:
        for source in [item, *(item.get("sources") or [])]:
            image = source.get("image")
            if image and image not in images:
                images.append(image)
            if len(images) >= limit:
                return images[:limit]
    return images


def image_limit(config: dict) -> int:
    return max(1, min(9, int(config.get("max_images", 1))))


def _merge_setting_key(target_id: int) -> str:
    return f"{_MERGE_KEY_PREFIX}{target_id}"


async def load_merge_buffer(session: AsyncSession, target_id: int) -> dict:
    stored = (await get_setting(session, _merge_setting_key(target_id))) or {"items": [], "flush_at": None}
    # JSON 字段原地改列表不会触发 SQLAlchemy 更新，返回独立缓冲后再显式保存。
    return {**stored, "items": list(stored.get("items", []))}


async def save_merge_buffer(session: AsyncSession, target_id: int, buffer: dict) -> None:
    await set_setting(session, _merge_setting_key(target_id), buffer)


def _is_quiet(local_hour: int, config: dict) -> bool:
    start, end = config.get("quiet_start", 23), config.get("quiet_end", 8)
    if start == end:
        return False
    if start < end:
        return start <= local_hour < end
    return local_hour >= start or local_hour < end


def classify_item(item: dict) -> str:
    """critical 立即推（可穿透静默）；normal 进合并窗口。"""
    if item.get("importance"):
        return "critical"
    return "normal"


async def load_target_candidates(session, target, keywords, start_at, end_at, *, collected_after=None,
                                 communities: set[str] | None = None, search: list[str] | None = None, all_matches=False,
                                 alerts_only: bool = False):
    selected = subscribed_communities(target)
    if communities:
        selected = [key for key in selected if key in communities]
    games = [key for key in selected if COMMUNITIES[key].domain == "game"]
    channels = target.config.get("channels") or []
    conditions = (bot_channels.channel_condition(channels),) if channels else ()
    if search:
        conditions += (search_condition(search),)
    if all_matches and (hidden := hidden_platforms(await get_media_visibility(session))):
        conditions += (RawContent.platform.notin_(hidden),)
    candidates = await load_candidates(session, keywords, start_at, end_at,
        preferences={"communities": games, "exclude_keywords": target.config.get("exclude_keywords", [])}, collected_after=collected_after, text_limit=None,
        extra_conditions=conditions, all_matches=all_matches) if games else []
    news_communities = [key for key in selected if COMMUNITIES[key].domain == "news"]
    if news_communities:
        from app.services.ai_news import load_bot_news

        candidates += await load_bot_news(
            session, keywords, start_at, end_at, collected_after=collected_after,
            collapse=not all_matches, all_matches=all_matches, communities=news_communities,
        )
    if channels:
        from app.services import bot_products
        candidates = await bot_channels.annotate_candidates(session, candidates)
        revisions = await bot_products.candidates(session, target, keywords, start_at, end_at,
                                                   collected_after=collected_after, all_matches=all_matches)
        # 同一公告同时形成履约修订时只保留状态变化，避免官方频道和商品频道各发一次。
        covered = {cid for item in revisions for cid in item["fulfillment_evidence_ids"]}
        candidates = [item for item in candidates if all_matches or item["id"] not in covered] + revisions
    candidates += await bot_custom.candidates(session, target, keywords, start_at, end_at,
                                               collected_after=collected_after, all_matches=all_matches,
                                               alerts_only=alerts_only)
    return candidates


async def _term_counts(session, target, terms, communities, start_at, end_at) -> dict[str, int]:
    """每个词单独检索的命中条数，走与正式查询相同的取数和订阅范围；单词上限沿用取数的 200 条。"""
    counts = {}
    for term in terms:
        found = await load_target_candidates(session, target, [term], start_at, end_at, communities=communities, search=[term])
        counts[term] = sum(1 for item in found if matches_terms(item, [term]) and matches_target_scope(target, item))
    return counts


def _count_label(count: int) -> str:
    return "200 条以上" if count >= 200 else f"{count} 条"


def _narrow_query_scope(selected: list[str], query: str, fallback_scope: str) -> tuple[list[str], list[str], str]:
    """按查询词收窄分区范围；仅当明确指定分区名时收窄，其余词留给条目匹配。"""
    if not query:
        return selected, [], fallback_scope
    text_terms, named = split_communities(search_terms(query))
    if not named:
        return selected, text_terms, fallback_scope
    active = [key for key in selected if key in named]
    label = " / ".join(COMMUNITY_LABELS[key] for key in active) or fallback_scope
    return active, text_terms, label


async def _query_trending(
    session: AsyncSession, target: BotTarget, *, scope: str, selected: list[str], query: str, now: datetime
) -> tuple[list[str], list[dict], dict | None, str]:
    from app.services.curation import select_trending

    active, text_terms, scope_label = _narrow_query_scope(selected, query, scope)
    community = active[0] if len(active) == 1 else "all"
    items = (
        await select_trending(
            session, 5, community=community, hours=24,
            item_filter=lambda item: (
                item.get("community") in active
                and matches_target_scope(target, item)
                and (not text_terms or matches_terms(item, text_terms))
            ),
        )
        if active
        else []
    )
    lines = [
        f"{scope_label} · 热度飙升（24 小时播放增量）",
        (now + timedelta(hours=8)).strftime("更新于 %Y/%m/%d %H:%M（北京时间）"),
    ]
    for i, it in enumerate(items, 1):
        label = COMMUNITY_LABELS.get(it.get("community"), "")
        views = int((it.get("metrics") or {}).get("view") or 0)
        lines.extend([
            f"\n{i}. [{label}] {it['title']}",
            f"24 小时播放 +{it['delta_view']:,} · 当前 {views:,}",
        ])
        if it.get("url"):
            lines.append(it["url"])
    if not items:
        lines.append("窗口内还没有明显的热度变化。")
    return lines, items, None, GROUNDING


async def _query_calendar(
    session: AsyncSession, target: BotTarget, *, scope: str, selected: list[str], query: str, now: datetime
) -> tuple[list[str], list[dict], dict | None, str]:
    from app.services.calendar import calendar_entries

    config = target.config
    active, text_terms, scope_label = _narrow_query_scope(selected, query, scope)
    community = active[0] if len(active) == 1 else "all"
    entries = (
        await calendar_entries(
            session, community, now=now,
            extra_conditions=(bot_channels.channel_condition(config["channels"]),) if config.get("channels") else (),
        )
        if active
        else []
    )
    allowed_kinds = config.get("calendar_kinds", ["activity", "pool", "maintenance", "deadline"])
    entries = [
        entry for entry in entries
        if entry["community"] in active and matches_keywords(config, entry) and entry["kind"] in allowed_kinds
        and (not text_terms or matches_terms(entry, text_terms))
    ]
    entries.sort(key=lambda e: e["end_at"] or e["start_at"])
    lines = [f"{scope_label} · 活动日历", _fmt_bj(now, "更新于 %Y/%m/%d %H:%M（北京时间）")]
    count = 0
    show_community = len(active) > 1
    for entry in entries:
        start, end = entry["start_at"], entry["end_at"]
        fmt = "%m/%d" if entry["all_day"] else "%m/%d %H:%M"
        if start > now:
            when = f"{_fmt_bj(start, fmt)} {'截止' if entry['kind'] == 'deadline' else '开始'}"
        elif end and end > now:
            when = f"进行中 · {_fmt_bj(end, fmt)} 结束"
        else:
            continue
        prefix = f"[{COMMUNITY_LABELS[entry['community']]}] " if show_community and entry["community"] in COMMUNITY_LABELS else ""
        lines.append(f"\n{prefix}{entry['title']}\n{when}")
        if entry["url"]:
            lines.append(entry["url"])
        count += 1
        if count >= 8:
            break
    if not count:
        lines.append("暂无可展示的日程。")
    return lines, [], None, GROUNDING


def _format_redeem_code_line(code: RedeemCode, *, include_community: bool = False) -> str:
    tags: list[str] = []
    if include_community and code.community in COMMUNITY_LABELS:
        tags.append(COMMUNITY_LABELS[code.community])
    if code.server == "cn":
        tags.append("国服")
    elif code.server == "global":
        tags.append("国际服")
    if code.source_kind == "community":
        tags.append(f"{code.source_count}位博主确认" if (code.source_count or 1) >= 2 else "社区整理")
    tag_str = f" [{'·'.join(tags)}]" if tags else ""
    reward_str = f" · {code.reward}" if code.reward else ""
    expiry = (
        f"（{'预计 ' if code.expiry_estimated else ''}{_fmt_bj(code.expires_at)} 前）"
        if code.expires_at
        else ""
    )
    return f"\n{code.code}{tag_str}{reward_str}{expiry}"


async def _query_codes(
    session: AsyncSession, target: BotTarget, *, scope: str, selected: list[str], query: str, now: datetime
) -> tuple[list[str], list[dict], dict | None, str]:
    from app.services.redeem_codes import active_redeem_code_conditions

    config = target.config
    active, text_terms, scope_label = _narrow_query_scope(selected, query, scope)
    lines = [f"{scope_label} · 可用兑换码", (now + timedelta(hours=8)).strftime("更新于 %Y/%m/%d %H:%M（北京时间）")]
    if not active:
        lines.append("当前没有可用的兑换码。")
        return lines, [], None, GROUNDING
    conditions = [*active_redeem_code_conditions(now), RedeemCode.community.in_(active)]
    if config.get("channels"):
        conditions.append(bot_channels.channel_condition(config["channels"]))
    latest_ver = (
        select(func.max(ContentVersion.id))
        .where(ContentVersion.raw_content_id == RawContent.id)
        .correlate(RawContent)
        .scalar_subquery()
    )
    rows = await session.stream(
        select(RedeemCode, RawContent.url, ContentVersion.title, ContentVersion.text)
        .join(RawContent, RawContent.id == RedeemCode.raw_content_id)
        .outerjoin(ContentVersion, (ContentVersion.raw_content_id == RawContent.id) & (ContentVersion.id == latest_ver))
        .outerjoin(Source, Source.id == RawContent.source_id)
        .where(*conditions)
        .order_by(
            (RedeemCode.source_kind == "official").desc(),
            RedeemCode.source_count.desc(),
            RedeemCode.created_at.desc(),
            RedeemCode.id.desc(),
        )
        .execution_options(yield_per=100)
    )
    found = 0
    show_community = len(active) > 1
    try:
        async for code, url, title, text in rows:
            if not matches_keywords(config, {"title": title, "text": text}):
                continue
            if text_terms and not matches_terms(
                {"title": title, "text": f"{code.code} {code.reward or ''} {text or ''}", "community": code.community},
                text_terms,
            ):
                continue
            lines.append(_format_redeem_code_line(code, include_community=show_community))
            if url:
                lines.append(url)
            found += 1
            if found == 8:
                break
    finally:
        await rows.close()
    if not found:
        lines.append("当前没有可用的兑换码。")
    return lines, [], None, GROUNDING


async def _query_products(
    session: AsyncSession, target: BotTarget, *, scope: str, selected: list[str], query: str
) -> tuple[list[str], list[dict], dict | None, str]:
    config = target.config
    stmt = select(Product).order_by(Product.id).where(Product.community.in_(selected))
    if config.get("channels"):
        stmt = stmt.where(
            Product.community.in_([key.split(":", 1)[0] for key in config["channels"] if key.endswith(":product")])
        )
    products = list(await session.scalars(stmt))
    terms = search_terms(query) if query else []
    products = [
        p for p in products
        if matches_terms({"title": p.name, "text": " ".join(p.watch_terms or []), "community": p.community}, terms)
        and matches_keywords(config, {"title": p.name})
    ]
    items = [(await product_to_out(session, p)).model_dump(mode="json") for p in products[:5]]
    lines = [f"{scope} · 商品进展"]
    for p in items:
        lines.extend([p["name"], f"官方：{p['official_status']}", f"用户到货：{p['consumer_status']}"])
        if p.get("latest_candidate"):
            lines.append(f"待核验：{p['latest_candidate']['summary']}")
        for evidence in p.get("evidences", [])[:2]:
            if evidence.get("url"):
                lines.append(evidence["url"])
    if not items:
        lines.append("没有找到匹配的商品档案，请使用商品名称或更短的关键词。")
    return lines, items, None, GROUNDING


async def _query_revisions(
    session: AsyncSession, target: BotTarget, *, scope: str, selected: list[str], query: str, now: datetime
) -> tuple[list[str], list[dict], dict | None, str]:
    from app.services.revision_notifications import bot_revision_brief, load_official_revision_events

    config = target.config
    terms = search_terms(query) if query else []
    text_terms, named = split_communities(terms)
    days = SEARCH_DAYS if text_terms else 14
    query_communities = [key for key in selected if key in named] if named else selected

    def matches(item):
        if not matches_target_scope(target, bot_revision_brief([item])["items"][0]):
            return False
        return not text_terms or matches_terms({
            "title": item["title"],
            "text": " ".join([item.get("text") or "", " ".join(item.get("change_lines") or [])]),
            "community": item["community"],
        }, text_terms)

    matched, _ = await load_official_revision_events(
        session, since_parsed_at=now - timedelta(days=days), communities=query_communities,
        exclude_keywords=config.get("exclude_keywords", []), limit=5, matches=matches,
    )
    lines = [f"{scope} · 官方公告修订（抓暗改）", _fmt_bj(now, "更新于 %Y/%m/%d %H:%M（北京时间）")]
    for idx, it in enumerate(matched, 1):
        parsed_bj = _fmt_bj(it["parsed_at"], "%m/%d %H:%M")
        lines.extend([
            f"\n{idx}. [{it['community_label']}] {it['title']}",
            f"v{it['from_version']}→v{it['to_version']} · {it['change_label']} · 修订于 {parsed_bj}",
        ])
        for snippet in (it.get("change_lines") or [])[:2]:
            lines.append(snippet)
        lines.append(it["detail_url"])
    if matched:
        return lines, matched, bot_revision_brief(matched), GROUNDING
    if query:
        lines.append(f"近 {days} 天订阅范围内没有找到与「{query}」相关的官方公告修订。")
        return lines, matched, None, SEARCH_MISS
    lines.append("近 14 天订阅范围内暂未检测到实质性的官方公告修订。")
    return lines, matched, None, GROUNDING


async def _load_digest_supplements(
    session: AsyncSession,
    target: BotTarget,
    candidates: list[dict],
    *,
    selected: list[str],
    keywords: list[str],
    load_keywords: list[str] | None,
    narrowing: dict,
    now: datetime,
) -> list[dict]:
    # 晚采到的官方资料最多补一条，发布时间仍取原文，不回灌即时推送。
    supplements = await load_target_candidates(
        session, target, load_keywords, now - timedelta(days=7),
        now - timedelta(hours=24), collected_after=now - timedelta(hours=24), **narrowing,
    )
    filtered = [c for c in candidates if is_recent_item(c, now)]
    filtered.extend(
        {**c, "is_supplement": True} for c in supplements
        if c.get("published_at") and c["collected_at"] < now and c["identity"] == "official"
    )
    news_communities = [key for key in selected if COMMUNITIES[key].domain == "news"]
    if news_communities:
        from app.services.news_publication import edition_bot_items

        for news_key in news_communities:
            edition = await edition_bot_items(session, now=now, keywords=keywords, community=news_key)
            if edition is not None:
                filtered = [
                    c for c in filtered if not (c.get("news") and c.get("community") == news_key)
                ] + edition
    return filtered


def _format_digest_lines(items: list[dict], *, scope: str, tool: str, collected_after) -> list[str]:
    lines = [f"{scope} · {'重要动态' if collected_after else TOOLS[tool]}"]
    for i, item in enumerate(items[:5], 1):
        label = COMMUNITY_LABELS.get(item.get("community"), "")
        lines.extend([f"\n{i}. [{label}] {item['title']}", (item.get("summary") or item["text"])[:240]])
        when = publication_label(item)
        lines.append(f"来源：{item.get('source') or item['platform']}" + (f" · {when}" if when else ""))
        if item.get("url"):
            lines.append(item["url"])
    if len(items) > 5:
        lines.append(f"\n本次共 {len(items)} 条，以上为前 5 条精选。")
    if not items:
        lines.append("当前范围内没有匹配的新资讯。")
    return lines


async def _build_empty_search_miss(
    session: AsyncSession,
    target: BotTarget,
    *,
    tool: str,
    query: str,
    days: int,
    selected: list[str],
    text_terms: list[str],
    named: set[str],
    now: datetime,
) -> tuple[list[str], str]:
    # 不能沿用推送的「暂时没有新消息」：模型会当成没有这件事，转而拿群聊内容硬答。
    span = "近 24 小时" if tool == "digest" else f"近 {days} 天"
    where = " / ".join(COMMUNITY_LABELS[key] for key in selected if key in named) if named else "订阅范围内"
    if len(text_terms) > 1:
        # 不替模型猜哪个词不重要：报告每个词各自的命中数，由模型决定换哪个词重查。
        counts = await _term_counts(session, target, text_terms, named, now - timedelta(days=days), now)
        lines = [
            f"{span}{where}的资讯里没有同时包含" + "".join(f"「{t}」" for t in text_terms) + "的内容。",
            "各词单独命中：" + "，".join(f"「{t}」{_count_label(n)}" for t, n in counts.items()) + "。",
        ]
        return lines, SEARCH_MISS + "可以只用命中的词重新查询，再判断结果是否真是对方问的那件事。"
    return [f"{span}{where}的资讯里没有找到与「{query}」相关的内容。"], SEARCH_MISS


async def _query_digest_or_news(
    session: AsyncSession,
    target: BotTarget,
    *,
    tool: str,
    scope: str,
    selected: list[str],
    keywords: list[str],
    query: str,
    now: datetime,
    collected_after,
    shared_copy: bool,
    alerts_only: bool,
    limit: int | None = None,
) -> tuple[list[str], list[dict], dict | None, str]:
    config = target.config
    terms = search_terms(query) if query else []
    text_terms, named = split_communities(terms)
    # 带正文关键词的检索按词在库里筛选，可以放宽到 30 天；不带时仍是最近资讯。
    days = 1 if tool == "digest" else (SEARCH_DAYS if text_terms else 7)
    load_keywords = text_terms or keywords or None
    narrowing = {"communities": named, "search": text_terms, "alerts_only": alerts_only}
    candidates = await load_target_candidates(
        session, target, load_keywords, now - timedelta(days=days), now,
        collected_after=collected_after, **narrowing,
    )
    if tool == "digest" and not collected_after:
        candidates = await _load_digest_supplements(
            session, target, candidates,
            selected=selected, keywords=keywords, load_keywords=load_keywords, narrowing=narrowing, now=now,
        )
    if terms:
        candidates = [c for c in candidates if matches_terms(c, terms)]
    candidates = [c for c in candidates if matches_target_scope(target, c)]
    if not text_terms:
        # 检索词命中正文同样算数；只有按订阅关键词取数时才要求标题命中。
        candidates = [c for c in candidates if c["strength"] == "strong"]

    regular = [
        item for item in candidates
        if not item.get("news") and not item.get("fulfillment_revision") and not item.get("custom_feed")
    ]
    items = await group_candidates(session, regular, use_event_summary=not bool(config.get("channels")))
    items += [item for item in candidates if item.get("news") or item.get("fulfillment_revision") or item.get("custom_feed")]
    items = await _collapse_releases(session, items)

    if collected_after:
        community_channels = {key for key in config.get("channels", []) if ":community:" in key}
        items = [
            i for i in items
            if is_recent_item(i, now) and (
                i.get("news") or i.get("custom_feed") or i["identity"] == "official" or i["importance"]
                or community_channels.intersection(bot_channels.item_channels(i))
            )
        ]
        return _format_digest_lines(items, scope=scope, tool=tool, collected_after=collected_after), items, None, GROUNDING

    if tool == "digest":
        known = await known_notification_keys(session, target.id, now)
        supplements = [await identify_item(session, i) for i in items if i.get("is_supplement")]
        items = [i for i in items if not i.get("is_supplement")]
        items += [i for i in supplements if not item_was_notified(i, known)][:1]

    mode = "daily" if tool == "digest" else "updates"
    # 手动查询优先复用已缓存的共享中文文案，不为每次查询重复调用 AI。
    brief = (
        await build_shared_brief(session, items, now, mode=mode)
        if shared_copy
        else await build_brief(session, items, now, mode=mode, use_ai=False, limit=limit)
    )
    items = brief["items"]
    if query and not items:
        lines, grounding = await _build_empty_search_miss(
            session, target, tool=tool, query=query, days=days,
            selected=selected, text_terms=text_terms, named=named, now=now,
        )
        return lines, items, None, grounding
    return [format_brief(brief, limit=limit)], items, brief, GROUNDING


async def query_target(session: AsyncSession, target: BotTarget, tool: str = "digest", query: str = "", now=None, collected_after=None,
                       *, shared_copy=False, notification=None, all_public: bool = False, limit: int | None = None) -> dict:
    await ensure_communities_synced(session)
    now = now or utcnow()
    target = await resolve_target(session, target, notification, all_public=all_public)
    selected = subscribed_communities(target)
    keywords = target.config.get("keywords", [])
    scope = ("全站" if len(selected) == len(COMMUNITIES) else " / ".join(COMMUNITY_LABELS[key] for key in selected)) or "定制订阅"

    if tool == "trending":
        lines, items, brief, grounding = await _query_trending(session, target, scope=scope, selected=selected, query=query, now=now)
    elif tool == "calendar":
        lines, items, brief, grounding = await _query_calendar(session, target, scope=scope, selected=selected, query=query, now=now)
    elif tool == "codes":
        lines, items, brief, grounding = await _query_codes(session, target, scope=scope, selected=selected, query=query, now=now)
    elif tool == "products":
        lines, items, brief, grounding = await _query_products(session, target, scope=scope, selected=selected, query=query)
    elif tool == "revisions":
        lines, items, brief, grounding = await _query_revisions(session, target, scope=scope, selected=selected, query=query, now=now)
    else:
        lines, items, brief, grounding = await _query_digest_or_news(
            session, target, tool=tool, scope=scope, selected=selected, keywords=keywords,
            query=query, now=now, collected_after=collected_after, shared_copy=shared_copy, limit=limit,
            alerts_only=notification is not None,
        )
    return {"text": "\n".join(lines), "items": items, "brief": brief, "grounding": grounding}


async def search_target(session: AsyncSession, target: BotTarget, query: str, start_at: datetime, end_at: datetime,
                        *, source_type: str = "all", all_public: bool = False) -> dict:
    """在会话权限内检索所有匹配的原始资料，再按页取用。"""
    await ensure_communities_synced(session)
    target = await resolve_target(session, target, all_public=all_public)
    found = {}
    conditions = [part.strip() for part in query.split("|") if part.strip()] or [""]
    for condition in conditions:
        terms = search_terms(condition)
        text_terms, communities = split_communities(terms)
        candidates = await load_target_candidates(
            session, target, text_terms or None, start_at, end_at, communities=communities,
            search=text_terms, all_matches=True,
        )
        for item in candidates:
            if source_type != "all" and item.get("identity") != source_type:
                continue
            if item["id"] in found or not matches_terms(item, terms) or not matches_target_scope(target, item):
                continue
            published = item.get("published_at")
            found[item["id"]] = (published or item.get("collected_at") or start_at, {
                "id": item["id"], "title": item["title"], "summary": search_excerpt(item, text_terms),
                "community": item.get("community"), "community_label": _community_label(item.get("community")),
                "source": item.get("source") or item.get("platform") or "来源未署名",
                "url": safe_link(item.get("url")), "image": notification_image(item), "identity": item.get("identity"),
                "matched_condition": condition,
                "published_at": published.isoformat() if published else None, "published_label": publication_label(item),
                "content_ids": item.get("content_ids") or ([item["id"]] if isinstance(item["id"], int) else []),
                **{key: item[key] for key in ("custom_feed", "fulfillment_revision", "notification_channels") if item.get(key)},
                **({"news": {"kind": item["news"]["kind"]}} if item.get("news") else {}),
            })
    items = [item for _, item in sorted(found.values(), key=lambda pair: (pair[0], str(pair[1]["id"])), reverse=True)]
    return {
        "mode": "search", "title": "综合检索", "query": query, "source_type": source_type,
        "scope": "all" if all_public else "subscribed",
        "items": items, "total": len(items),
        "source_counts": dict(Counter(item.get("identity") or "unknown" for item in items)),
        "start_at": start_at.isoformat(), "end_at": end_at.isoformat(),
        "range": f"{format_beijing(start_at)} 至 {format_beijing(end_at)}（北京时间）",
    }


def search_evidence(items: list[dict]) -> list[dict]:
    """按原文和实际内容去重，交替取不同主题与分区的证据。"""
    unique = {}
    for item in items:
        key = (item.get("community"), item.get("url") or item["title"], item["summary"])
        previous = unique.get(key)
        if previous is None or (item["identity"] == "official" and previous["identity"] != "official"):
            unique[key] = item
    buckets = defaultdict(deque)
    for item in unique.values():
        buckets[(item["matched_condition"], item["community"] or item["source"])].append(item)
    active = deque(buckets.values())
    result = []
    while active and len(result) < SEARCH_EVIDENCE_LIMIT:
        bucket = active.popleft()
        result.append(bucket.popleft())
        if bucket:
            active.append(bucket)
    return result


def search_delivery_brief(result: dict, summarize: bool) -> dict:
    return {**result, "items": search_evidence(result["items"]) if summarize else result["items"], "summarize": summarize}


def format_search_results(result: dict, *, offset: int = 0, limit: int = 8) -> str:
    lines = [f"综合检索 · {result['total']} 条", result["range"]]
    items = result["items"][:limit]
    for number, item in enumerate(items, offset + 1):
        source = " · ".join(filter(None, (item.get("source"), item.get("published_label"))))
        label = item.get("community_label") or "定制订阅"
        lines.append(f"{number}. [{label}] {item['title'][:140]}\n{source}".strip())
        if item.get("url"):
            lines.append(item["url"])
    if not result["total"]:
        lines.append("当前会话的订阅来源中没有匹配资料。")
    elif result.get("summarize") and len(items) < result["total"]:
        lines.append(f"本条展示 {len(items)} 条代表资料，可按原条件继续查看。")
    elif offset + len(items) < result["total"]:
        lines.append(f"本页列出 {offset + 1}–{offset + len(items)} 条，可继续查看。")
    return "\n".join(lines)


async def send_message(bridge: dict, umo: str, content: str) -> tuple[str, str | None]:
    if not bridge.get("endpoint") or not bridge.get("api_key"):
        return "failed", "请先配置 AstrBot 通道"
    try:
        async with httpx.AsyncClient(timeout=25, trust_env=False) as client:
            response = await client.post(bridge["endpoint"], headers={"X-API-Key": bridge["api_key"]},
                                         json={"umo": umo, "message": content})
        if response.status_code >= 500:
            return "unknown", f"网关 HTTP {response.status_code}，请核对是否收到后再重发"
        if response.status_code != 200:
            return "failed", f"网关 HTTP {response.status_code}"
        data = response.json()
        if data.get("status") != "ok":
            # 不回显远端异常，避免响应中混入带密钥的 URL。
            return "failed", "AstrBot 拒绝发送，请查看机器人端日志及会话权限"
        return "accepted", None
    except httpx.TimeoutException:
        return "unknown", "请求超时，可能已发送；请核对收件端后再重发"
    except (httpx.HTTPError, ValueError):
        return "unknown", "网关连接或响应异常；请核对收件端后再重发"


async def _with_release_keys(session, items: list[dict]) -> list[dict]:
    """复用已核对的同一官方发布物；不靠语言、标题或整个事件 ID 猜测重复。"""
    from app.services.similarity import MATCH_CONFIDENCE

    ids = {item["id"] for item in items if isinstance(item.get("id"), int)
           and item.get("identity") == "official" and not item.get("news") and not item.get("fulfillment_revision")}
    if ids:
        # 拆成左右两侧各自命中索引的查询，避免 OR 跨列条件导致 MySQL 退化为全表扫描。
        pair_map: dict[int, ContentMatch] = {}
        for col in (ContentMatch.left_raw_id, ContentMatch.right_raw_id):
            found = await session.scalars(
                select(ContentMatch).where(
                    ContentMatch.is_same_event.is_(True),
                    ContentMatch.confidence >= MATCH_CONFIDENCE,
                    col.in_(ids),
                )
            )
            for row in found:
                pair_map[row.id] = row
        pairs = list(pair_map.values())
    else:
        pairs = []
    linked_ids = {cid for pair in pairs for cid in (pair.left_raw_id, pair.right_raw_id)}
    metadata = {rid: (community, parsed) for rid, community, parsed in (await session.execute(
        select(RawContent.id, RawContent.community, func.max(ContentVersion.parsed_at))
        .join(ContentVersion, ContentVersion.raw_content_id == RawContent.id)
        .join(Source, Source.id == RawContent.source_id).where(RawContent.id.in_(linked_ids), Source.identity == "official")
        .group_by(RawContent.id, RawContent.community))).all()} if linked_ids else {}
    keys = {}
    for pair in pairs:
        left, right = metadata.get(pair.left_raw_id), metadata.get(pair.right_raw_id)
        # 来源修订后须重新匹配；旧结论不能吞掉新奖励、价格或延期通知。
        if not left or not right or left[0] != right[0] or max(left[1], right[1]) > pair.updated_at:
            continue
        shared = {f"release:{left[0]}:{cid}" for cid in (pair.left_raw_id, pair.right_raw_id)}
        for cid in (pair.left_raw_id, pair.right_raw_id):
            keys.setdefault(cid, set()).update(shared)
    return [{**item, "same_release_keys": sorted(keys.get(item.get("id"), set()))}
            if item.get("id") in ids else item for item in items]


async def _with_repost_keys(session, items: list[dict]) -> list[dict]:
    """按 B 站原帖关联官方动态；旧投递快照也能直接使用已保存的 orig_id。"""
    items = await _with_release_keys(session, items)
    ids = {item["id"] for item in items if isinstance(item.get("id"), int)
           and item.get("identity") == "official" and not item.get("news") and not item.get("fulfillment_revision")
           and item.get("platform") in (None, "bilibili")}
    if not ids:
        return items
    rows = await session.execute(select(
        RawContent.id, RawContent.community, RawContent.source_id, RawContent.content_type, RawContent.external_id,
        RawContent.raw_json["orig_id"].as_string(), RawContent.raw_json["video_bvid"].as_string(),
    ).where(RawContent.id.in_(ids), RawContent.platform == "bilibili",
            RawContent.content_type.in_(("dynamic", "video"))))
    keys = {}
    for cid, community, author, kind, external, original, bvid in rows:
        meta = {}
        if kind == "dynamic":
            meta["repost_key"] = f"repost:{community}:bilibili:{original or external}"
        else:
            bvid = external
        # 仅关联同分区、同作者明确附带的视频，不把其他账号的转发评论归入原稿。
        if author and not original and re.fullmatch(r"BV[0-9A-Za-z]{10}", bvid or ""):
            meta["video_key"] = f"video:{community}:{author}:{bvid}"
        keys[(cid, community)] = meta
    result = []
    for item in items:
        meta = keys.get((item.get("id"), item.get("community")))
        if meta and item.get("identity") == "official" and not item.get("news") and not item.get("fulfillment_revision"):
            item = {**item, **meta}
            if meta.get("video_key"):
                # 同一视频的正文新增事实仍可续报。没有可提取事实时保守比较标题。
                facts = sorted(point_key(p) for p in news_points(item)) or [point_key(item.get("title") or "")]
                digest = hashlib.sha256("\n".join(facts).encode()).hexdigest()[:24]
                item["same_release_keys"] = [*item.get("same_release_keys", []), f"{meta['video_key']}:{digest}"]
        result.append(item)
    return result


async def _collapse_releases(session, items: list[dict]) -> list[dict]:
    """同一批早报或查询只展示一次已确认的发布物，来源条目仍留在内容库。"""
    selected, seen = [], {}
    for item in await _with_repost_keys(session, items):
        keys = item.get("same_release_keys") or []
        previous = next((seen[key] for key in keys if key in seen), None)
        if previous is None:
            selected.append(item)
            previous = item
        else:
            previous["content_ids"] = list(dict.fromkeys(
                (previous.get("content_ids") or [previous["id"]]) + (item.get("content_ids") or [item["id"]])))
        for key in keys:
            seen[key] = previous
    return selected


async def known_notification_keys(session, target_id: int, now=None, *, before_delivery_id=None) -> set[str]:
    now = now or utcnow()
    recent_cutoff = now - timedelta(days=7)
    topic_cutoff = now - timedelta(hours=72)
    base_filters = [
        BotDelivery.target_id == target_id,
        BotDelivery.kind.in_(["updates", "critical", "daily"]),
        BotDelivery.status.in_(["pending", "failed", "sending", "accepted", "unknown"]),
        *([or_(BotDelivery.id < before_delivery_id, BotDelivery.status.in_(["sending", "accepted", "unknown"]))]
          if before_delivery_id is not None else []),
    ]
    # 近 7 天按需投影 brief（跳过 body/media/rendered_body/receipt）；更早记录仅取 notification_keys，
    # 避免每次去重都把 90% 历史大字段整行拉出数据库。
    recent_rows = (
        await session.execute(
            select(BotDelivery.id, BotDelivery.created_at, BotDelivery.dedupe_key, BotDelivery.brief).where(
                *base_filters, BotDelivery.created_at >= recent_cutoff
            )
        )
    ).all()
    old_rows = (
        await session.execute(
            select(
                BotDelivery.id,
                BotDelivery.dedupe_key,
                BotDelivery.brief["notification_keys"],
            ).where(*base_filters, BotDelivery.created_at < recent_cutoff)
        )
    ).all()
    keys = set()
    sources = [source for _rid, _created_at, _dkey, brief in recent_rows
               for item in (brief or {}).get("items", []) for source in (item.get("sources") or [item])]
    for source in await _with_repost_keys(session, sources):
        keys.update(source.get("same_release_keys") or [])
        if source.get("repost_key"):
            keys.add((await identify_item(session, source))["dedupe"])
    legacy_content_ids = set()
    legacy_event_ids = set()

    def _collect_legacy_brief(brief: dict, *, recent: bool) -> None:
        for item in brief.get("items", []):
            # 用来源原始标题，不把 AI 编辑后的短标题当作主题身份。
            if recent:
                keys.update(topic for source in (item.get("sources") or [item]) if (topic := notification_topic(source)))
            for source in [item, *item.get("sources", [])]:
                if source.get("dedupe"):
                    keys.add(source["dedupe"])
                    continue
                # 旧快照没有结论指纹，按精确事件/内容身份降噪；新快照始终按结论指纹。
                if source.get("event_id") and recent:
                    legacy_event_ids.add(source["event_id"])
                ids = source.get("content_ids") or ([source["id"]] if source.get("id") else [])
                if recent:
                    legacy_content_ids.update(cid for cid in ids if isinstance(cid, int))
                keys.update(hashlib.sha256(f"content:{cid}".encode()).hexdigest()[:32] for cid in ids)

    for _rid, created_at, dedupe_key, brief in recent_rows:
        brief = brief or {}
        recent = created_at >= topic_cutoff
        nkeys = brief.get("notification_keys")
        if nkeys:
            keys.update(key for key in nkeys if not key.startswith("topic:") or recent)
        else:
            _collect_legacy_brief(brief, recent=recent)
        if dedupe_key.startswith((f"updates:{target_id}:", f"critical:{target_id}:")):
            keys.add(dedupe_key.rsplit(":", 1)[-1])

    legacy_old_ids: list[int] = []
    for rid, dedupe_key, raw_nkeys in old_rows:
        parsed_nkeys = raw_nkeys
        if isinstance(raw_nkeys, str):
            try:
                parsed_nkeys = json.loads(raw_nkeys)
            except ValueError:
                parsed_nkeys = None
        if isinstance(parsed_nkeys, list) and parsed_nkeys:
            keys.update(key for key in parsed_nkeys if isinstance(key, str) and not key.startswith("topic:"))
        else:
            legacy_old_ids.append(rid)
        if dedupe_key.startswith((f"updates:{target_id}:", f"critical:{target_id}:")):
            keys.add(dedupe_key.rsplit(":", 1)[-1])

    if legacy_old_ids:
        for (brief,) in (
            await session.execute(select(BotDelivery.brief).where(BotDelivery.id.in_(legacy_old_ids)))
        ).all():
            _collect_legacy_brief(brief or {}, recent=False)
    if legacy_content_ids:
        events = await session.scalars(select(Evidence.event_id).join(Event, Event.id == Evidence.event_id).where(
            Evidence.raw_content_id.in_(legacy_content_ids), Evidence.role != "excluded", Event.is_active.is_(True)))
        legacy_event_ids.update(events)
    if legacy_event_ids:
        # 商品履约的结论会真正推进，不能用旧快照永久屏蔽整个商品事件。
        events = await session.scalars(select(Event.id).where(Event.id.in_(legacy_event_ids), Event.identity == "official", Event.product_id.is_(None)))
        keys.update(f"legacy-event:{eid}" for eid in events)
    return keys


async def identify_item(session, item: dict) -> dict:
    facts = point_key(item.get("source_title") or item.get("title") or "") + "\n" + "\n".join(sorted(point_key(point) for point in news_points(item)))
    # 事件结论常是固定模板；用实际来源事实辨认修订，改写摘要本身不触发续报。
    identity = f"event:{item['event_id']}:{facts}" if item.get("event_id") else f"content:{item['id']}"
    if item.get("repost_key"):
        # 原帖和转发的标题、账号不同，但同一原帖的相同事实只推一次。
        identity = item["repost_key"] + ":" + "\n".join(sorted(point_key(point) for point in news_points(item)))
    if item.get("news", {}).get("engine") == "aihot" and item["news"].get("fact_id"):
        identity = f"aihot-fact:{item['news']['fact_id']}"
    return {**item, "dedupe": hashlib.sha256(identity.encode()).hexdigest()[:32],
            "topic_key": item.get("repost_key") or notification_topic(item)}


def notification_topic(item: dict) -> str | None:
    """官方同标题转发的主题键；使用方只保留 72 小时，短泛化标题不用。"""
    title = normalized_title(item.get("source_title") or item.get("title") or "")
    if item.get("identity") != "official" or len(title) < 12:
        return None
    identity = f"topic:{item.get('community')}:{title}"
    return "topic:" + hashlib.sha256(identity.encode()).hexdigest()[:32]


def item_was_notified(item: dict, known: set[str]) -> bool:
    return (bool(set(item.get("same_release_keys") or []) & known) or item.get("dedupe") in known or (not item.get("is_followup") and (
            item.get("topic_key") in known or notification_topic(item) in known
            or (item.get("event_id") and f"legacy-event:{item['event_id']}" in known))))


def update_topic(item: dict) -> str:
    return update_topics(item)[0]


def update_topics(item: dict) -> list[str]:
    return list(dict.fromkeys(filter(None, (
        item.get("video_key"), item.get("repost_key"),
        f"{item.get('community', '')}:event:{item['event_id']}" if item.get("event_id") else None,
        notification_topic(item), f"{item.get('community', '')}:content:{item.get('id')}",
    ))))


async def prepare_update_items(session, target_id: int, items: list[dict], now: datetime, known: set[str]) -> list[dict]:
    """按本群已送达的来源快照对比；其他群、失败消息和人工查询不充当已知信息。"""
    if not items:
        return []
    briefs = await session.scalars(select(BotDelivery.brief).where(
        BotDelivery.target_id == target_id, BotDelivery.status == "accepted",
        BotDelivery.kind.in_(["daily", "updates", "critical"]),
        BotDelivery.updated_at >= now - timedelta(days=7),
    ).order_by(BotDelivery.updated_at.desc(), BotDelivery.id.desc()).limit(200))
    sources = [source for brief in briefs for item in (brief or {}).get("items", [])
               for source in (item.get("sources") or [item])]
    previous, history_points = {}, {}
    for source in await _with_repost_keys(session, sources):
        for topic in update_topics(source):
            previous.setdefault(topic, source)
            points = history_points.setdefault(topic, {})
            for point in [source.get("title") or "", *news_points(source)]:
                points.setdefault(point_key(point), point)
    prepared = []
    seen = set(known)
    for item in await _with_repost_keys(session, items):
        item = await identify_item(session, item)
        topic = next((topic for topic in update_topics(item) if topic in previous), None)
        old = previous.get(topic)
        if old:
            if ((item.get("repost_key") and item["repost_key"] == old.get("repost_key"))
                    or (topic == item.get("video_key") and news_points(item))):
                # 转发导语或标题变化不算新增事实，也不能把早先发过的事实重新带回来。
                changes = [point for point in news_points(item) if point_key(point) not in history_points[topic]]
            else:
                changes = changed_points(item, old)
            if not changes:
                continue
            item = {**item, "is_followup": True, "key_points": news_points(item),
                    "new_points": changes, "previous_points": list(history_points[topic].values())[:18]}
        if not item_was_notified(item, seen):
            prepared.append(item)
            seen.add(item["dedupe"])
            seen.update(item.get("same_release_keys") or [])
    return prepared


def notification_brief(brief: dict, items: list[dict]) -> dict:
    """主题指纹独立于编辑后的标题；不因补来源或缩写标题重复播报。"""
    sources = [source for item in brief.get("items", []) for source in (item.get("sources") or [item])]
    selected_ids = {cid for source in sources for cid in (source.get("content_ids") or ([source["id"]] if source.get("id") else []))}
    selected_keys = {source["dedupe"] for source in sources if source.get("dedupe")}
    selected = [item for item in items if item.get("id") in selected_ids or item.get("dedupe") in selected_keys]
    keys = [item["dedupe"] for item in selected if item.get("dedupe")]
    keys.extend(topic for source in sources if (topic := notification_topic(source)))
    return {**brief, "notification_keys": list(dict.fromkeys(keys))}


async def deliver(session, target, row, *, force=False, now=None):
    if not target.enabled and not force:
        return row
    # 人格播报由 AstrBot 插件领取，使用它实际配置的人格与模型。
    if target.config.get("delivery_mode") == "astrbot":
        return row
    if not await reserve_delivery(session, target, row, prepare=prepare_delivery, now=now, force=force):
        return row
    status, error = await send_message(await get_setting(session, "bot_bridge") or {}, target.umo, row.body)
    row.status, row.error, row.updated_at = status, error, now or utcnow()
    await session.commit()
    return row


async def _delivery_cancel_reason(
    session: AsyncSession,
    row: BotDelivery,
    target: BotTarget,
    brief: dict,
    notification: str,
    now: datetime,
) -> str | None:
    config = target.config
    reason = await delivery_window_reason(
        session, row, now, daily_time=config.get("daily_time", "08:00"), check_start=True,
    )
    if reason:
        return reason
    if reason := await target_error(session, target):
        return reason
    if row.kind == "chat_push":
        return chat_push_error(target, brief.get("chat_push_actor", ""), brief.get("chat_push_tool", ""))
    if row.kind in {"updates", "critical", "calendar"} and notification != "daily" and not config.get("updates_enabled"):
        return "此会话已关闭自动动态，取消积压消息"
    if row.kind == "revisions" and not config.get("revisions_enabled"):
        return "此会话已关闭官方公告修订提醒，取消积压消息"
    if notification == "daily" and not config.get("daily_enabled", True):
        return "此会话已关闭早报"
    if row.kind == "calendar" and not config.get("calendar_enabled", True):
        return "此会话已关闭日程提醒"

    if row.kind in {"daily", "updates", "critical", "calendar"} and not row.brief and (
        config.get("scope_mode", "legacy") != "legacy"
        or any(config.get(key) for key in ("channels", "keywords", "exclude_keywords", "custom_feed_ids"))
    ):
        return "旧通知缺少来源快照，无法核对当前筛选，已取消"

    if row.kind == "critical" and (brief.get("code") or row.dedupe_key.startswith("code:")):
        code_value = brief.get("code") or row.dedupe_key.split(":")[2]
        community = row.dedupe_key.split(":")[1]
        code = await session.scalar(
            select(RedeemCode).join(RawContent, RawContent.id == RedeemCode.raw_content_id)
            .where(RedeemCode.code == code_value, RedeemCode.community == community, RawContent.visible)
        )
        if not code or code.status != "active" or (code.expires_at and code.expires_at <= now):
            return "兑换码已失效，不再补发"

    if row.kind == "calendar" and brief.get("mode") == "calendar":
        refreshed = await refresh_calendar(session, brief, now, channels=config.get("channels", []), target=target)
        if not refreshed:
            return "清单已过期或日程已变更，不再补发"
        row.body, row.brief = refreshed
    return None


async def _prepare_revision_delivery(
    session: AsyncSession, row: BotDelivery, target: BotTarget, now: datetime, commit: bool
) -> bool:
    rev_items = row.brief.get("items") or []
    rev_ids = {
        cid
        for item in rev_items
        for source in (item.get("sources") or [item])
        for cid in (source.get("content_ids") or [source.get("id")])
        if isinstance(cid, int)
    }
    visible_ids = (
        set(await session.scalars(select(RawContent.id).where(RawContent.id.in_(rev_ids), RawContent.visible)))
        if rev_ids
        else set()
    )
    if not rev_items or visible_ids != rev_ids or not all(matches_target_scope(target, item) for item in rev_items):
        row.status, row.receipt, row.error, row.updated_at = "cancelled", None, "修订内容已隐藏或不再符合当前订阅范围", now
        if commit:
            await session.commit()
        return False
    return True


async def _prepare_intent_delivery(
    session: AsyncSession, row: BotDelivery, target: BotTarget, now: datetime, commit: bool
) -> bool:
    """语义意图推送在被机器人领走前复核意图开关、绑定会话与原内容可见性。"""
    from app.models.intent import UserIntent

    brief = row.brief or {}
    intent_id = brief.get("intent_id")
    intent = await session.get(UserIntent, intent_id) if isinstance(intent_id, int) else None
    target_ids = [int(tid) for tid in (intent.bot_target_ids or []) if isinstance(tid, int)] if intent else []
    item_ids = {
        cid
        for item in (brief.get("items") or [])
        for source in (item.get("sources") or [item])
        for cid in (source.get("content_ids") or [source.get("id")])
        if isinstance(cid, int)
    }
    visible_ids = (
        set(await session.scalars(select(RawContent.id).where(RawContent.id.in_(item_ids), RawContent.visible)))
        if item_ids
        else set()
    )
    if (
        intent is None
        or not intent.enabled
        or not intent.push_enabled
        or target.id not in target_ids
        or not item_ids
        or visible_ids != item_ids
    ):
        row.status, row.receipt, row.error, row.updated_at = "cancelled", None, "语义意图已调整或对应内容已隐藏，取消本次推送", now
        if commit:
            await session.commit()
        return False
    return True


async def _filter_visible_delivery_items(session, channels, items):
    def raw_ids(item):
        return {
            cid for source in (item.get("sources") or [item])
            if not source.get("custom_feed") and (source.get("news") or {}).get("engine") != "aihot"
            for cid in (source.get("content_ids") or [source.get("id")]) if isinstance(cid, int)
        }

    grouped = [(item, raw_ids(item)) for item in items]
    ids = {cid for _, keys in grouped for cid in keys}
    if not ids:
        return items
    if channels:
        allowed = await bot_channels.allowed_content_ids(session, channels, list(ids))
    else:
        allowed = set(await session.scalars(select(RawContent.id).where(RawContent.id.in_(ids), RawContent.visible)))
    return [item for item, keys in grouped if keys <= allowed]


async def _filter_verified_delivery_items(
    session: AsyncSession, target: BotTarget, usable: list[dict]
) -> list[dict]:
    from app.services.bot_products import valid_item

    verified_items = []
    for item in usable:
        revisions = [
            source for source in (item.get("sources") or [item])
            if source.get("fulfillment_revision") or source.get("custom_feed")
        ]
        valid = True
        for source in revisions:
            valid_source = (
                await bot_custom.valid_item(session, source, target)
                if source.get("custom_feed")
                else await valid_item(session, source)
            )
            if not valid_source:
                valid = False
                break
        if valid:
            verified_items.append(item)
    return verified_items


async def _filter_news_delivery_items(
    session: AsyncSession, usable: list[dict]
) -> tuple[list[dict] | None, bool]:
    if not any(item.get("news") for item in usable):
        return usable, False
    from app.services import aihot
    from app.services.ai_news import approved_news_query, news_review_identity

    native = [i for i in usable if i.get("news", {}).get("engine") == "aihot"]
    if native:
        try:
            native_approved = await aihot.validate_bot_items(native) if aihot.enabled() else set()
        except Exception:
            return None, False
    else:
        native_approved = set()

    query = (await approved_news_query(session, community=None)).where(
        RawContent.id.in_([item["id"] for item in usable if isinstance(item["id"], int)])
    )
    approved = {raw.id: review.news for raw, _ver, _src, review in (await session.execute(query)).all()}

    def same_review(item: dict) -> bool:
        if item.get("news", {}).get("engine") == "aihot":
            return item["id"] in native_approved
        if aihot.enabled():
            return False
        return item["id"] in approved and news_review_identity(item["news"]) == news_review_identity(approved[item["id"]])

    invalid_review = any(item.get("news") and not same_review(item) for item in usable)
    filtered = [item for item in usable if not item.get("news") or same_review(item)]
    return filtered, invalid_review


async def _filter_duplicate_reposts(
    session: AsyncSession, row: BotDelivery, target: BotTarget, usable: list[dict], now: datetime
) -> tuple[list[dict], bool]:
    sources = [source for item in usable for source in (item.get("sources") or [item])]
    linked = await _with_repost_keys(session, sources)
    if not any(source.get("repost_key") or source.get("same_release_keys") for source in linked):
        return usable, False
    known = await known_notification_keys(session, target.id, now, before_delivery_id=row.id)
    duplicates = {
        id(source)
        for source, enriched in zip(sources, linked)
        if (enriched.get("repost_key") or enriched.get("same_release_keys"))
        and item_was_notified(await identify_item(session, enriched), known)
    }
    filtered = [
        item for item in usable
        if not all(id(source) in duplicates for source in (item.get("sources") or [item]))
    ]
    return filtered, len(filtered) < len(usable)


async def prepare_delivery(session: AsyncSession, row: BotDelivery, *, target=None, now=None, commit=True) -> bool:
    """发送前重新检查开关、时效和日程，不补发过期快照。"""
    now = now or utcnow()
    target = target or await session.get(BotTarget, row.target_id)
    brief = dict(row.brief or {})
    if row.kind == "chat_push":
        notification = {"digest": "daily", "news": "updates"}.get(brief.get("chat_push_tool"))
    elif row.kind == "manual":
        notification = None
    else:
        notification = "daily" if row.kind == "daily" or (row.kind in {"updates", "critical"} and brief.get("scheduled_at")) else "updates"
    target = await resolve_target(session, target, notification)
    config = target.config

    reason = await _delivery_cancel_reason(session, row, target, brief, notification, now)
    if reason:
        row.status, row.receipt, row.error, row.updated_at = "cancelled", None, reason, now
        if commit:
            await session.commit()
        return False

    if row.kind == "chat_push" and brief.get("chat_push_tool") == "search":
        result = await search_target(session, target, brief["query"], datetime.fromisoformat(brief["start_at"]),
                                     datetime.fromisoformat(brief["end_at"]), source_type=brief["source_type"])
        if not result["total"] or (not brief.get("summarize") and result["total"] > SEARCH_LIST_LIMIT):
            row.status, row.receipt, row.error, row.updated_at = (
                "cancelled", None, "订阅范围内资料为空或超过单次推送容量，请重新检索", now
            )
            if commit:
                await session.commit()
            return False
        # 同一时间窗口重新检索，确保隐藏、审核和订阅权限变化立即生效。
        row.brief = {**brief, **search_delivery_brief(result, brief.get("summarize", False))}
        row.body = format_search_results(row.brief, limit=SEARCH_LIST_LIMIT)
        if commit:
            await session.commit()
        return True
    if row.kind == "revisions" and row.brief:
        return await _prepare_revision_delivery(session, row, target, now, commit)
    if row.kind == "intent" and row.brief:
        return await _prepare_intent_delivery(session, row, target, now, commit)
    # 管理员纯文本不依赖站内稿件。手动发送的站内简报也要复核排队期间的撤稿。
    if row.kind not in {"daily", "updates", "critical", "chat_push", "manual"} or not row.brief:
        return True

    items = row.brief.get("items") or []
    scoped = [item for item in items if matches_target_scope(target, item)]
    # 旧版按分区订阅也必须复核。合并后的标题和摘要可能引用任一来源，不拆发残缺摘要。
    scoped = await _filter_visible_delivery_items(session, config.get("channels"), scoped)

    empty_sources = any(is_empty_dynamic_item(item) for item in scoped)
    usable = [item for item in scoped if not is_empty_dynamic_item(item)]
    usable = await _filter_verified_delivery_items(session, target, usable)
    usable_after_news, invalid_review = await _filter_news_delivery_items(session, usable)
    if usable_after_news is None:
        return False
    usable = usable_after_news

    # 早报拆条和兑换码各自有有效期；普通即时消息不能用刚入队的时间续命。
    if row.kind in {"updates", "critical"} and not brief.get("scheduled_at") and brief.get("mode") != "notice":
        usable = [item for item in usable if is_recent_item(item, now)]
    usable = await _collapse_releases(session, usable)

    duplicate_reposts = False
    if row.kind in {"updates", "critical"} and not brief.get("scheduled_at"):
        usable, duplicate_reposts = await _filter_duplicate_reposts(session, row, target, usable, now)

    if row.kind not in {"chat_push", "manual"} and any(item.get("news") for item in usable) and not brief.get("news_dedupe_checked"):
        # 去重需要模型比较事实，在 worker 中完成，不能占着领取行锁等待模型。
        return False

    if len(usable) == len(items) and (usable or row.brief.get("mode") == "notice"):
        # 已排队的早报也使用当前事实模板；新版式按实际发送时刻重排，“今天/昨天”不会因免打扰顺延而说错。
        if brief.get("mode") == "daily" or (brief.get("layout") == LAYOUT and brief.get("mode") in {"updates", "products"}):
            body = format_brief(brief, now)
            if body != row.body:
                row.body = body
                if commit:
                    await session.commit()
        return True

    if usable:
        rebuilt = notification_brief(
            {**row.brief, "items": usable},
            [source for item in usable for source in (item.get("sources") or [item])],
        )
        if rebuilt.get("mode") == "single":
            item = dict(usable[0])
            if isinstance(item.get("published_at"), str):
                item["published_at"] = datetime.fromisoformat(item["published_at"])
            body = format_short_update(item)
        else:
            body = format_brief(rebuilt, now)
        values = {"brief": rebuilt, "body": body, "rendered_body": None,
                  "media": collect_images(usable, image_limit(config)) or None}
    else:
        error_msg = (
            "同一原帖或同一官方发布物已推送或已排队，取消重复转发" if duplicate_reposts else
            "消息已不符合此会话订阅范围或审核结果" if row.kind == "chat_push" or invalid_review or len(scoped) < len(items) else
            "来源动态正文和图片均为空，已取消本次推送" if empty_sources else
            "来源发布时间未知或已超过 24 小时，不再作为新动态推送"
        )
        values = {"status": "cancelled", "receipt": None, "updated_at": now, "error": error_msg}

    for key, value in values.items():
        setattr(row, key, value)
    if commit:
        await session.commit()
    return bool(usable)


async def _flush_merge_buffer(session, target, buffer: dict, now: datetime, *, quiet: bool, quiet_critical: bool,
                              max_images: int, congested: bool = False) -> None:
    original_items = list(buffer.get("items", []))
    original_flush_at = buffer.get("flush_at")
    if not original_items:
        # 绝大多数分钟巡检合并缓冲为空，直接早退避免每分钟拉取近 7 天 BotDelivery.brief 大字段。
        if original_flush_at is not None:
            await save_merge_buffer(session, target.id, {"items": [], "flush_at": None})
        return
    target = await resolve_target(session, target, "updates")
    known = await known_notification_keys(session, target.id, now)
    previously_known = set(known)
    usable = []
    for item in original_items:
        if not matches_target_scope(target, item):
            continue
        buffered_at = datetime.fromisoformat(item.get("buffered_at") or item.get("published_at") or now.isoformat())
        if item.get("dedupe") in known or buffered_at <= now - timedelta(hours=12) or not is_recent_item(item, now):
            continue
        usable.append(item)
        known.update(key for key in (item.get("dedupe"),) if key)
    prepared_items = await prepare_update_items(session, target.id, usable, now, previously_known)
    if len(prepared_items) > _MAX_MERGE_BUFFER_ITEMS:
        prepared_items = sorted(
            prepared_items,
            key=lambda item: _published(item.get("published_at")) or datetime.min,
            reverse=True,
        )[:_MAX_MERGE_BUFFER_ITEMS]
    buffer = {**buffer, "items": prepared_items}
    if not buffer["items"]:
        if original_items or original_flush_at is not None:
            await save_merge_buffer(session, target.id, {"items": [], "flush_at": None})
        return
    if not (buffer.get("items") and buffer.get("flush_at")):
        return
    flush_at = datetime.fromisoformat(buffer["flush_at"])
    if now < flush_at:
        if len(prepared_items) != len(original_items):
            await save_merge_buffer(session, target.id, buffer)
        return
    merge_minutes = int(target.config.get("merge_minutes", 0) or 0)
    can_send = True
    if quiet or congested:
        can_send = False
    if can_send:
        # 合并时先发最新内容，未进入本批的消息留在缓冲中。
        items = sorted(buffer["items"], key=lambda item: _published(item.get("published_at")) or datetime.min, reverse=True)
        fresh_official = [item for item in items if item.get("identity") == "official" and not item.get("is_followup")]
        brief = await build_shared_brief(session, items, now)
        brief = notification_brief(brief, items)
        if brief["items"]:
            selected_keys = set(brief["notification_keys"])
            window_key = hashlib.sha256(
                (f"merge:{target.id}:" + "".join(sorted(i["dedupe"] for i in items if i["dedupe"] in selected_keys))).encode()
            ).hexdigest()[:32]
            await create_delivery(session, target, "updates", format_brief(brief, now), f"updates:{target.id}:{window_key}",
                                  media=collect_images(brief["items"], max_images), brief=brief)
            # 纯 AI 快讯批次已按单窗口上限精选合并，超量旧条目不再留待后续轮次逐批泄洪；
            # 游戏官方公告与混合队列仍保留未选中的来源，等待下一个合并窗口。
            pure_news_flushed = bool(brief.get("compact_news")) and all(item.get("news") for item in items)
            remaining = [
                item for item in items
                if item["dedupe"] not in selected_keys and not (pure_news_flushed and item.get("news"))
            ]
            next_wait = max(5, merge_minutes)
        else:
            # 社区内容和重复续报仍可被编辑筛掉；无法生成原文短讯的官方新消息保留重试。
            remaining = fresh_official
            next_wait = 5
        logger.info("Bot merge target=%s candidates=%d selected=%d remaining=%d",
                    target.id, len(items), len(brief["items"]), len(remaining))
        await save_merge_buffer(session, target.id, {
            "items": remaining, "flush_at": (now + timedelta(minutes=next_wait)).isoformat() if remaining else None,
        })
    elif len(prepared_items) != len(original_items) or buffer.get("flush_at") != original_flush_at:
        # 免打扰或积压期间保持已到期 flush_at 不变，避免每分钟重复全量落盘写爆 binlog；
        # 仅在过期清理缩减了条目或首次补全 flush_at 时写库，条件解除后立即可发。
        await save_merge_buffer(session, target.id, buffer)


async def _queue_due_reminders(session: AsyncSession, target: BotTarget, now: datetime) -> None:
    reminder_ids = list(await session.scalars(select(BotReminder.id).where(
        BotReminder.target_id == target.id, BotReminder.status == "pending", BotReminder.due_at <= now,
    ).order_by(BotReminder.due_at).limit(20)))
    for reminder_id in reminder_ids:
        reminder = await session.scalar(select(BotReminder).where(
            BotReminder.id == reminder_id, BotReminder.status == "pending",
        ).with_for_update())
        if not reminder:
            continue
        due = _fmt_bj(reminder.due_at, "%Y/%m/%d %H:%M")
        reminder.status = "queued"
        await create_delivery(
            session, target, "reminder",
            f"约定提醒 #{reminder.id} · {due}（北京时间）\n{reminder.body}",
            f"reminder:{reminder.id}",
        )
    await session.commit()


async def _queue_daily_brief(
    session: AsyncSession, target: BotTarget, local: datetime, now: datetime, max_images: int
) -> None:
    config = target.config
    hour, minute = map(int, config.get("daily_time", "08:00").split(":"))
    due = local.replace(hour=hour, minute=minute, second=0, microsecond=0) - timedelta(hours=8)
    expires_at = due + SCHEDULED_SEND_WINDOW
    if not (due <= now < expires_at and target.created_at <= due):
        return
    key = f"daily:{target.id}:{local.date()}"
    if await session.scalar(select(BotDelivery.id).where(BotDelivery.dedupe_key == key)):
        return

    payload = await query_target(session, target, now=due, shared_copy=True, notification="daily")
    items = payload.get("items") or []
    style = config.get("daily_style", "compact")
    covers = collect_images(items, max_images)
    parts = min(len(items), 2)
    gap = int(config.get("min_push_interval_minutes", 0) or 0)
    remaining_minutes = (expires_at - now).total_seconds() / 60
    # 用户配置的间隔下发不完时，改发一条完整早报。
    if style == "split" and items and parts * gap < remaining_minutes:
        head = payload["text"].split("\n", 2)[0]
        lifespan = {"scheduled_at": due.isoformat(), "expires_at": expires_at.isoformat()}
        await create_delivery(
            session, target, "daily", f"{head}\n共 {len(items)} 条重点，详情如下", key,
            media=covers, brief={**lifespan, "mode": "notice", "items": []},
        )
        for idx, item in enumerate(items[:2], 1):
            await create_delivery(
                session, target, "updates", format_short_update(item),
                f"daily:{target.id}:{local.date()}:{idx}",
                media=[item["image"]] if item.get("image") else None,
                brief={**single_item_brief(item), **lifespan},
            )
        return

    brief = payload.get("brief") or await build_shared_brief(session, items, due, mode="daily")
    identified = [await identify_item(session, item) for item in items if item.get("id")]
    brief = {
        **notification_brief(brief, identified),
        "scheduled_at": due.isoformat(),
        "expires_at": expires_at.isoformat(),
    }
    if brief["items"]:
        await create_delivery(session, target, "daily", format_brief(brief, due), key, media=covers, brief=brief)


async def _queue_calendar_digest(session: AsyncSession, target: BotTarget, local: datetime, now: datetime) -> None:
    config = target.config
    due = scheduled_at(now, config.get("calendar_time", "20:00"))
    key = f"calendar-digest:{target.id}:{local.date()}"
    if not (due <= now < due + SCHEDULED_SEND_WINDOW):
        return
    if await session.scalar(select(BotDelivery.id).where(BotDelivery.dedupe_key == key)):
        return
    scoped = await resolve_target(session, target, "updates")
    selected = subscribed_communities(scoped)
    entries = await upcoming_entries(
        session, selected[0] if len(selected) == 1 else "all", now, channels=scoped.config.get("channels", [])
    )
    allowed_kinds = config.get("calendar_kinds", ["activity", "pool", "maintenance", "deadline"])
    entries = [
        entry for entry in entries
        if entry["community"] in selected and matches_keywords(scoped.config, entry) and entry["kind"] in allowed_kinds
    ]
    if entries:
        text, brief = calendar_brief(entries, due)
        await create_delivery(session, target, "calendar", text, key, brief=brief)


def _append_items_to_merge_buffer(buffer: dict, normal_items: list[dict], now: datetime, merge_minutes: int) -> None:
    known = {
        key for entry in buffer.get("items", [])
        for key in (entry.get("dedupe"), entry.get("topic_key") or notification_topic(entry)) if key
    }
    for item in normal_items:
        digest = item["dedupe"]
        older = next((entry for entry in buffer.get("items", []) if update_topic(entry) == update_topic(item)), None)
        if older:
            if not changed_points(item, older) or _source(item)["published_at"] < older["published_at"]:
                continue
            buffer["items"].remove(older)
            known = {key for entry in buffer["items"] for key in (entry.get("dedupe"), entry.get("topic_key")) if key}
        if item_was_notified(item, known):
            continue
        known.update(key for key in (digest, item.get("topic_key")) if key)
        buffer.setdefault("items", []).append({
            **_source(item),
            "topic_key": item.get("topic_key"),
            "buffered_at": older["buffered_at"] if older else now.isoformat(),
        })
    if len(buffer.get("items", [])) > _MAX_MERGE_BUFFER_ITEMS:
        buffer["items"] = sorted(
            buffer["items"],
            key=lambda entry: _published(entry.get("published_at")) or datetime.min,
            reverse=True,
        )[:_MAX_MERGE_BUFFER_ITEMS]
    if buffer.get("items") and not buffer.get("flush_at"):
        buffer["flush_at"] = (now + timedelta(minutes=merge_minutes)).isoformat()


async def _process_target_updates(
    session: AsyncSession,
    target: BotTarget,
    buffer: dict,
    now: datetime,
    *,
    quiet: bool,
    quiet_critical: bool,
    merge_minutes: int,
    max_images: int,
) -> None:
    payload = await query_target(session, target, now=now, collected_after=target.last_scan_at, notification="updates")
    critical_items, normal_items, product_items = [], [], []
    candidates = [item for item in payload["items"] if is_recent_item(item, now)]
    if candidates:
        already = await known_notification_keys(session, target.id, now)
        for item in await prepare_update_items(session, target.id, candidates, now, already):
            if item.get("fulfillment_revision"):
                product_items.append(item)
            elif classify_item(item) == "critical":
                critical_items.append(item)
            else:
                normal_items.append(item)

    if product_items:
        # 同一轮的周边变化合成一条；预售、到货不算急事，按普通动态遵守免打扰。
        brief = notification_brief(products_brief(product_items, now), product_items)
        digest = hashlib.sha256("".join(sorted(item["dedupe"] for item in product_items)).encode()).hexdigest()[:32]
        await create_delivery(
            session, target, "updates", format_brief(brief, now), f"products:{target.id}:{digest}", brief=brief
        )

    # 空闲时单条立刻发；同轮多条、免打扰、尚未到配置的推送时间或已有待发时，合并缓冲内容。
    hold_updates = (
        merge_minutes > 0 or quiet or len(normal_items) > 1 or bool(buffer.get("items"))
        or await delivery_congested(session, target, now)
    )
    for kind, immediate in (("critical", critical_items), ("updates", [] if hold_updates else normal_items)):
        for item in immediate:
            brief = notification_brief(await build_shared_brief(session, [item], now), [item])
            if brief["items"]:
                await create_delivery(
                    session, target, kind, format_brief(brief, now),
                    f"{kind}:{target.id}:{item['dedupe']}",
                    media=collect_images(brief["items"], max_images), brief=brief,
                )

    if normal_items and hold_updates:
        _append_items_to_merge_buffer(buffer, normal_items, now, merge_minutes)
        # 新条目进缓冲后立刻落库，进程重启也不丢。
        await save_merge_buffer(session, target.id, buffer)

    target.last_scan_at = now
    await session.commit()
    if merge_minutes <= 0 and buffer.get("items") and not buffer.get("flush_at"):
        buffer["flush_at"] = now.isoformat()
    await _flush_merge_buffer(
        session, target, buffer, now,
        quiet=quiet, quiet_critical=quiet_critical, max_images=max_images,
        congested=await delivery_congested(session, target, now),
    )


async def _queue_target_revisions(
    session: AsyncSession, target: BotTarget, scan_since: datetime | None, now: datetime, max_images: int
) -> None:
    from app.services.revision_notifications import (
        bot_revision_brief,
        format_bot_revision_message,
        load_official_revision_events,
    )

    rev_since = max(scan_since, now - timedelta(hours=24)) if scan_since else now - timedelta(hours=24)
    rev_target = await resolve_target(session, target, "updates")
    rev_events, _ = await load_official_revision_events(
        session,
        since_parsed_at=rev_since,
        communities=subscribed_communities(rev_target),
        exclude_keywords=rev_target.config.get("exclude_keywords", []),
        limit=50,
        matches=lambda item: matches_target_scope(rev_target, bot_revision_brief([item])["items"][0]),
    )
    for item in rev_events:
        brief = bot_revision_brief([item])
        await create_delivery(
            session, target, "revisions", format_bot_revision_message(item),
            f"revision:{target.id}:{item['content_id']}:{item['version_id']}",
            media=(item.get("media_added") or [])[:max_images] or None, brief=brief,
        )
    if not target.config.get("updates_enabled"):
        target.last_scan_at = now
        await session.commit()


async def _deliver_pending_target_rows(
    session: AsyncSession, target: BotTarget, now: datetime, *, quiet: bool, quiet_critical: bool
) -> int:
    config = target.config
    # 插件领取模式不由服务端直推，避免离线会话有积压早报时每分钟空查整行 brief。
    if config.get("delivery_mode") == "astrbot":
        return 0
    pending = list(await session.scalars(select(BotDelivery).where(
        BotDelivery.target_id == target.id,
        BotDelivery.kind.in_(["daily", "updates", "critical", "reminder", "calendar", "revisions", "intent"]),
        BotDelivery.status.in_(["pending", "failed"]),
        BotDelivery.attempts < 3,
    ).order_by(BotDelivery.id).limit(10)))
    processed = 0
    for row in pending:
        if row.kind == "reminder" and not config.get("reminders_enabled"):
            continue
        if row.kind in {"updates", "calendar", "revisions", "intent"} and quiet:
            continue
        if row.kind == "critical" and quiet and not quiet_critical:
            continue
        if row.status == "failed" and row.updated_at > now - timedelta(minutes=5):
            continue
        await deliver(session, target, row, now=now)
        processed += 1
    return processed


async def run_bot_notifications(session: AsyncSession, now=None) -> dict:
    await ensure_communities_synced(session)
    now = now or utcnow()
    local = now + timedelta(hours=8)
    # 进程在发送中退出时无法判定远端结果，绝不盲目自动重发。
    await session.execute(update(BotDelivery).where(
        BotDelivery.status == "sending", BotDelivery.updated_at < now - timedelta(minutes=5),
    ).values(status="unknown", error="发送过程中进程中断，请核对收件端后再重发", updated_at=now))
    await expire_pending_deliveries(session, now)
    await prune_shared_copies(session, now)
    await session.commit()

    from app.services.bot_news import dedupe_pending_news

    ids = list(await session.scalars(select(BotTarget.id).where(BotTarget.enabled.is_(True))))
    processed = 0
    for target_id in ids:
        target = await session.get(BotTarget, target_id)
        if await target_error(session, target):
            continue
        config = target.config
        quiet = _is_quiet(local.hour, config)
        quiet_critical = bool(config.get("quiet_critical", False))
        merge_minutes = int(config.get("merge_minutes", 0) or 0)
        max_images = image_limit(config)

        if config.get("reminders_enabled"):
            await _queue_due_reminders(session, target, now)
        if config.get("daily_enabled"):
            await _queue_daily_brief(session, target, local, now, max_images)
        if config.get("updates_enabled") and config.get("calendar_enabled", True) and not quiet:
            await _queue_calendar_digest(session, target, local, now)

        buffer = await load_merge_buffer(session, target.id)
        scan_since = target.last_scan_at
        if config.get("updates_enabled"):
            await _process_target_updates(
                session, target, buffer, now,
                quiet=quiet, quiet_critical=quiet_critical,
                merge_minutes=merge_minutes, max_images=max_images,
            )
        elif buffer.get("items"):
            await save_merge_buffer(session, target.id, {"items": [], "flush_at": None})

        if config.get("revisions_enabled"):
            await _queue_target_revisions(session, target, scan_since, now, max_images)

        await dedupe_pending_news(session, target.id, now)
        processed += await _deliver_pending_target_rows(session, target, now, quiet=quiet, quiet_critical=quiet_critical)
    return {"targets": len(ids), "processed": processed}
