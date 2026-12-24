"""商品专属监控的关联与维护。

周期按交付进度结束，不看有没有新内容：预售可能持续半年以上，这期间本来就没有用户内容，
安静不代表商品结束。搜索频率同样跟着阶段走，等待发货时不必高频搜索。
"""

import re
from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import BJ_OFFSET, utcnow
from app.models import CollectTarget, ContentVersion, Product, RawContent, Source

DELIVERY_GRACE = timedelta(days=14)
SHIP_WINDOW = timedelta(days=30)
LATE_SHIP_WINDOW = timedelta(days=60)
RECENT_DELIVERY_SIGNAL = timedelta(days=14)
WATCH_INTERVAL_MINUTES = 30
WAITING_INTERVAL_MINUTES = 720
# 仅旧版用间隔推断模式，新目标显式保存选择。
_LEGACY_AUTO = {30, 360}
_ROUND_SIGNALS = {"presale_open", "balance_open", "delayed"}
_DELIVERY_SIGNALS = {"shipping_started", "consumer_received"}


def delivery_confirmed_at(
    rows: list[tuple], expected_ship_at: datetime | None, now: datetime,
) -> datetime | None:
    """本轮交付的确认时间，rows 为 (信号, 证据)。

    单条用户开箱不足以结束周期：线上出现过盗版、预定卡和同名旧款被认成到货。
    所以要官方发货、两位不同作者开箱，或预计出货期内有人开箱。官方开了新一轮预售、
    尾款或延期，就只看这之后的证据，否则旧批次会把新一轮提前结束。
    """
    if expected_ship_at and expected_ship_at > now + SHIP_WINDOW:
        return None
    verified = [(signal, evidence) for signal, evidence in rows
                if signal.review_status == "verified" and signal.occurred_at]
    round_at = max((signal.occurred_at for signal, _ in verified
                    if signal.actor_type == "official" and signal.signal_type in _ROUND_SIGNALS), default=None)
    current = sorted(((signal, evidence) for signal, evidence in verified
                      if round_at is None or signal.occurred_at >= round_at),
                     key=lambda row: row[0].occurred_at)
    confirmed = [signal.occurred_at for signal, _ in current
                 if signal.signal_type == "shipping_started" and signal.actor_type == "official"]
    reporters: dict[str, datetime] = {}
    for signal, evidence in current:
        if (signal.signal_type == "consumer_received" and signal.actor_type != "seeded"
                and evidence.acquisition_type != "seeded"):
            reporters.setdefault(evidence.independent_source_key or f"signal:{signal.id}", signal.occurred_at)
    reports = sorted(reporters.values())
    if len(reports) >= 2:
        confirmed.append(reports[1])
    if expected_ship_at:
        confirmed.extend(reported for reported in reports if reported >= expected_ship_at - SHIP_WINDOW)
    return min(confirmed, default=None)


def automatic(target: CollectTarget) -> bool:
    return (target.config or {}).get("monitor_auto", target.interval_minutes in _LEGACY_AUTO)


def explicit_ship_day(note: str) -> date | None:
    """只接受单一完整日期和明确发货措辞，不推断相对时间、区间或旧计划。"""
    match = re.fullmatch(
        r"(?:预计(?:将于|于)?|计划于|发货时间[：:]?|预计发货时间[：:]?)?"
        r"(20\d{2})年(\d{1,2})月(\d{1,2})日(?:开始|陆续|前)?(?:发货|出货|交付)?[。！]?",
        re.sub(r"\s+", "", note),
    )
    if not match or not re.search(r"发货|出货|交付", note):
        return None
    try:
        return date(*map(int, match.groups()))
    except ValueError:
        return None


async def verified_ship_days(session, products):
    """批量校验旧档案中的发货摘录。只用于调度，不修改商品事实。"""
    candidates = {}
    for product in products:
        source = product.discovery or {}
        if product.expected_ship_at or not product.ship_note or not source.get("raw_content_id"):
            continue
        day = explicit_ship_day(product.ship_note)
        if day:
            candidates[product.id] = (product, day)
    if not candidates:
        return {}
    ids = {p.discovery["raw_content_id"] for p, _ in candidates.values()}
    rows = await session.execute(
        select(RawContent.id, RawContent.community, ContentVersion.version, ContentVersion.text)
        .join(Source, Source.id == RawContent.source_id)
        .join(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
        .where(RawContent.id.in_(ids), RawContent.hidden.is_(False), Source.identity == "official")
    )
    texts = {(rid, community, version): text or "" for rid, community, version, text in rows}
    days = {}
    for product, day in candidates.values():
        source = product.discovery
        text = texts.get((source["raw_content_id"], product.community, source.get("content_version")), "")
        if re.search(r"延期|推迟|取消|原定|暂缓|不再", text) or len(re.findall(r"发货|出货|交付", text)) != 1:
            continue
        parts = re.split(r"[。！？；\n]", text)
        note = product.ship_note.rstrip("。！")
        if any(product.name in part and note in part for part in parts):
            days[product.id] = day.isoformat()
    return days


def schedule_date(product: Product, target: CollectTarget) -> datetime | None:
    # 手动校准只影响采集，不能让一条开箱记录因此满足归档条件。
    value = (target.config or {}).get("monitor_ship_date")
    if value:
        return datetime.combine(date.fromisoformat(value), time.max) - BJ_OFFSET
    inferred = (target.config or {}).get("monitor_verified_day")
    if not product.expected_ship_at and inferred:
        return datetime.combine(date.fromisoformat(inferred), time.max) - BJ_OFFSET
    return product.expected_ship_at


def monitor_plan(rows: list[tuple], expected: datetime | None, confirmed: datetime | None,
                 now: datetime, started: datetime | None = None) -> tuple[int, str]:
    official = [s for s, _ in rows if s.actor_type == "official" and s.review_status == "verified"
                and s.occurred_at and s.occurred_at <= now and s.signal_type in _ROUND_SIGNALS]
    latest = max(official, key=lambda s: s.occurred_at, default=None)
    since = latest.occurred_at if latest else datetime.min
    if confirmed:
        if any(s.signal_type == "shipping_started" and s.actor_type == "official"
               and s.review_status == "verified" and s.occurred_at
               and max(since, now - timedelta(days=1)) <= s.occurred_at <= now for s, _ in rows):
            return WATCH_INTERVAL_MINUTES, "官方发货公告发布首日"
        return 120, "交付观察期"
    if any(s.signal_type in _DELIVERY_SIGNALS and s.review_status in {"candidate", "verified"}
           and s.occurred_at and max(since, now - RECENT_DELIVERY_SIGNAL) <= s.occurred_at <= now
           and s.actor_type != "seeded" and e.acquisition_type != "seeded" for s, e in rows):
        return WATCH_INTERVAL_MINUTES, "近期有发货或开箱线索"
    if latest and latest.signal_type == "delayed" and (not expected or expected <= since):
        return WAITING_INTERVAL_MINUTES, "延期后等待新日期"
    if expected:
        remaining = expected - now
        if remaining < -LATE_SHIP_WINDOW:
            return WAITING_INTERVAL_MINUTES, "超过预计发货期，等待更新"
        if remaining <= timedelta(days=7):
            return 60, "临近预计发货" if remaining >= timedelta() else "已过预计发货日"
        if remaining <= SHIP_WINDOW:
            return 240, "距预计发货不超过 30 天"
    if latest and latest.signal_type == "balance_open" and now - since < timedelta(days=7):
        return 240, "近期开放补款"
    age = now - max(started or datetime.min, since)
    if age < timedelta(days=7):
        return 240, "新一轮追踪首周"
    if expected:
        if remaining > timedelta(days=90):
            return 1440, "距预计发货超过 90 天"
        return WAITING_INTERVAL_MINUTES, "等待预计发货"
    if age < timedelta(days=30):
        return 480, "追踪首月，发货日期待定"
    if started and age >= timedelta(days=90):
        return 1440, "长期等待发货日期"
    return WAITING_INTERVAL_MINUTES, "发货日期待定"


async def apply_monitor_interval(
    session: AsyncSession, product: Product, minutes: int, now: datetime,
    *, reason: str = "", trigger: datetime | None = None, target: CollectTarget | None = None,
) -> bool:
    if not product.monitor_target_id:
        return False
    if target is None:
        target = await session.get(CollectTarget, product.monitor_target_id)
    if target is None or not target.enabled or target.is_official or not automatic(target):
        return False
    config = target.config or {}
    changed = target.interval_minutes != minutes
    next_config = {**config, "monitor_auto": True, "monitor_reason": reason}
    if next_config != config:
        target.config = next_config
    if changed:
        target.interval_minutes = minutes
    # 只对新公告触发一次；不能让旧证据、重扫或调频绕过失败退避。
    if not target.consecutive_failures:
        if trigger and (not target.last_run_at or target.last_run_at < trigger):
            if target.next_run_at is None or target.next_run_at > now:
                target.next_run_at = now
        elif changed:
            soonest = now + timedelta(minutes=minutes)
            if target.next_run_at is None or target.next_run_at > soonest:
                target.next_run_at = soonest
    return changed


async def retime_product(session, product, rows, now, confirmed=None, *, target: CollectTarget | None = None):
    if not product.monitor_target_id:
        return False
    if target is None:
        target = await session.get(CollectTarget, product.monitor_target_id)
    if not target or not target.enabled or not automatic(target) or target.is_official:
        return False
    expected = schedule_date(product, target)
    started = product.monitor_started_at or product.created_at
    minutes, reason = monitor_plan(rows, expected, confirmed, now, started)
    trigger = max((s.occurred_at for s, _ in rows
                   if s.actor_type == "official" and s.review_status == "verified"
                   and s.signal_type in _ROUND_SIGNALS | {"shipping_started"}
                   and s.occurred_at and now - timedelta(days=1) <= s.occurred_at <= now), default=None)
    return await apply_monitor_interval(session, product, minutes, now, reason=reason, trigger=trigger, target=target)


async def configure_product_monitor(
    session: AsyncSession, product: Product, *, enabled: bool | None = None,
    keyword: str | None = None, interval_minutes: int | None = None,
    min_views: int | None = None, auto: bool | None = None, ship_date: date | None = None,
    clear_ship_date: bool = False,
) -> None:
    current = await session.get(CollectTarget, product.monitor_target_id) if product.monitor_target_id else None
    if current is None and enabled is not True and keyword is None:
        return
    keyword = (keyword or (current.target_value if current else product.name)).strip()
    if not keyword:
        raise ValueError("商品监控搜索词不能为空")
    target = await session.scalar(select(CollectTarget).where(
        CollectTarget.platform == "bilibili",
        CollectTarget.target_type == "keyword_search",
        CollectTarget.target_value == keyword,
    ).with_for_update())
    if target is not None:
        if target.community != product.community and target is not current:
            raise ValueError("该搜索词已用于其他分区，请设置包含游戏名称的独立搜索词")
        owner = await session.scalar(select(Product.id).where(
            Product.monitor_target_id == target.id, Product.id != product.id,
        ))
        if owner is not None:
            raise ValueError("该搜索词已由其他商品使用，请设置独立搜索词")
    else:
        target = CollectTarget(
            platform="bilibili", target_type="keyword_search", target_value=keyword,
            community=product.community, co_terms=[], tier="core", min_views=0,
            interval_minutes=current.interval_minutes if current else 30,
            enabled=current.enabled if current else True,
        )
        session.add(target)
        await session.flush()
    was_enabled = target.enabled
    if target.is_official or (current and current.is_official):
        raise ValueError("不能将官方信源用作商品专属搜索")
    if current is not None and current is not target:
        target.enabled = current.enabled
        target.interval_minutes = current.interval_minutes
        target.min_views = current.min_views
        current.enabled = False
    if auto is None:
        auto = False if interval_minutes is not None else automatic(current or target)
    config = dict(target.config or {})
    if current and current is not target:
        config["monitor_ship_date"] = (current.config or {}).get("monitor_ship_date")
        config.pop("monitor_verified_day", None)
    if ship_date or clear_ship_date:
        config["monitor_ship_date"] = ship_date.isoformat() if ship_date else None
    config["monitor_auto"] = auto
    target.config = config
    target.community = product.community
    target.display_name = f"B站搜索·{product.name}"
    target.tier = "core"
    if enabled is not None:
        target.enabled = enabled
        if enabled and product.monitor_status == "archived":
            product.monitor_status = "watching"
            product.archived_at = None
            product.monitor_started_at = utcnow()
    if not auto and interval_minutes is not None and interval_minutes != target.interval_minutes:
        target.interval_minutes = interval_minutes
        if target.enabled and not target.consecutive_failures:
            target.next_run_at = utcnow() + timedelta(minutes=interval_minutes)
    if auto and (current is None or current is not target or not config.get("monitor_reason")):
        minutes, reason = monitor_plan([], schedule_date(product, target), None, utcnow(),
                                       product.monitor_started_at or product.created_at)
        target.interval_minutes = minutes
        target.config = {**target.config, "monitor_reason": reason}
    if min_views is not None:
        target.min_views = min_views
    if target.enabled and (current is not target or target.next_run_at is None or not was_enabled):
        target.next_run_at = utcnow()
    product.monitor_target_id = target.id
