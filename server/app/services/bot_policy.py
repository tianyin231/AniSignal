"""直发和插件领取共用的发送门禁；推送间隔由插件会话配置。"""

import asyncio
from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import defer

from app.clock import to_beijing, utcnow
from app.models import BotClient, BotDelivery, BotTarget, ContentSchedule
from app.services.account_limits import QUOTA_EXHAUSTED, claim_notification
from app.services.bot_calendar import scheduled_at

AUTOMATIC_KINDS = {"daily", "updates", "calendar", "critical", "revisions", "intent"}
SCHEDULED_SEND_WINDOW = timedelta(hours=2)
_UPDATE_SEND_WINDOW = timedelta(hours=12)
_target_locks = defaultdict(asyncio.Lock)


async def _legacy_calendar_expiry_reason(session, row: BotDelivery, now: datetime) -> str | None:
    # 兼容旧版的 calendar:target:schedule:stage 投递记录。
    parts = row.dedupe_key.split(":")
    schedule = await session.get(ContentSchedule, int(parts[2])) if len(parts) == 4 and parts[2].isdigit() else None
    due = (schedule.start_at if parts[-1] == "maintenance_start" else schedule.end_at) if schedule else None
    if not due or due <= now or schedule.kind == "broadcast":
        return "旧日历事项已过期，不再补发"
    return None


async def delivery_window_reason(
    session, row: BotDelivery, now: datetime, *, daily_time: str = "08:00", check_start: bool = False,
) -> str | None:
    """检查发送窗口。领件也检查窗口是否开始，后台只结束已过期的通知。"""
    brief = row.brief or {}
    expires_at = brief.get("expires_at")
    if expires_at and datetime.fromisoformat(expires_at) <= now:
        return "消息已过有效期，不再补发"
    if row.kind in {"updates", "critical", "revisions", "intent"} and row.created_at + _UPDATE_SEND_WINDOW <= now:
        return "动态已超过 12 小时发送窗口"
    if row.kind == "calendar" and brief.get("mode") != "calendar":
        return await _legacy_calendar_expiry_reason(session, row, now)
    if row.kind not in {"daily", "calendar"}:
        return None

    if row.kind == "daily" and not brief.get("scheduled_at"):
        due = scheduled_at(row.created_at, daily_time)
    else:
        due = datetime.fromisoformat(brief["scheduled_at"])
    if now >= due + SCHEDULED_SEND_WINDOW or (check_start and now < due):
        return "已错过早报发送窗口，不补发" if row.kind == "daily" else "日程清单不在发送窗口，不再补发"
    return None


async def expire_pending_deliveries(session, now: datetime) -> None:
    waiting = (BotDelivery.status.in_(["pending", "failed"]), BotDelivery.attempts < 3)
    rows = await session.execute(
        select(BotDelivery, BotTarget.config["daily_time"].as_string())
        .options(
            defer(BotDelivery.body),
            defer(BotDelivery.media),
            defer(BotDelivery.rendered_body),
            defer(BotDelivery.receipt),
        )
        .join(BotTarget, BotTarget.id == BotDelivery.target_id)
        .where(BotDelivery.kind.in_(AUTOMATIC_KINDS | {"chat_push"}), *waiting)
        .order_by(BotDelivery.id)
        .execution_options(populate_existing=True)
    )
    for row, daily_time in rows:
        reason = await delivery_window_reason(session, row, now, daily_time=daily_time or "08:00")
        if reason:
            # 领取、回执或待发内容变更后，以更新后的状态为准。
            await session.execute(update(BotDelivery).where(
                BotDelivery.id == row.id, BotDelivery.updated_at == row.updated_at, *waiting,
            ).values(status="cancelled", receipt=None, error=reason, updated_at=now))


def is_quiet(now: datetime, config: dict) -> bool:
    hour = to_beijing(now).hour
    start, end = config.get("quiet_start", 23), config.get("quiet_end", 8)
    return start <= hour < end if start < end else (hour >= start or hour < end) if start != end else False


async def send_interval_pending(session, target_id: int, config: dict, now: datetime) -> bool:
    """按实际发送时间执行插件配置的间隔，默认立即发送。

    不加 FOR UPDATE：领取路径已持有目标行锁，而 bot_deliveries 只有 target_id 索引，
    范围锁会锁住该会话全部历史投递，与回执更新、新消息入队互相死锁。
    """
    gap = int(config.get("min_push_interval_minutes", 0) or 0)
    if not gap:
        return False
    recent = list(await session.scalars(select(BotDelivery.updated_at).where(
        BotDelivery.target_id == target_id, BotDelivery.kind.in_(AUTOMATIC_KINDS),
        BotDelivery.status.in_(["sending", "accepted", "unknown"]),
        BotDelivery.updated_at >= now - timedelta(minutes=gap))))
    return bool(recent and max(recent) > now - timedelta(minutes=gap))


async def delivery_congested(session, target, now: datetime) -> bool:
    """已有待发消息或尚未到配置的推送时间时，将新动态留在缓冲中合并。"""
    waiting = await session.scalar(select(BotDelivery.id).where(
        BotDelivery.target_id == target.id, BotDelivery.kind.in_(AUTOMATIC_KINDS),
        BotDelivery.status.in_(["pending", "failed"]), BotDelivery.attempts < 3,
        BotDelivery.created_at > now - _UPDATE_SEND_WINDOW).limit(1))
    return waiting is not None or await send_interval_pending(session, target.id, target.config, now)


async def reserve_delivery(session, target, row, *, prepare, now=None, receipt=None, force=False) -> bool:
    """锁住目标直到 sending 提交完成，保护并发领取与配置的推送间隔。"""
    now = now or utcnow()
    async with _target_locks[target.id]:
        # 先结束调用方事务，在拿到目标行锁之后读取最新发送时间。
        await session.commit()
        # MySQL 行锁跨进程生效；进程锁也让 SQLite 本地模式保持相同语义。
        target = await session.scalar(select(BotTarget).where(BotTarget.id == target.id).with_for_update().execution_options(populate_existing=True))
        row = await session.scalar(select(BotDelivery).where(BotDelivery.id == row.id).with_for_update().execution_options(populate_existing=True))
        if not row or row.status not in {"pending", "failed"} or row.attempts >= 3:
            await session.commit()
            return False
        if not target.enabled and row.kind != "manual":
            await session.commit()
            return False
        if row.status == "failed" and row.updated_at > now - timedelta(minutes=5) and not force:
            await session.commit()
            return False
        if not await prepare(session, row, target=target, now=now, commit=False):
            await session.commit()
            return False
        config = target.config
        if row.kind == "reminder" and not config.get("reminders_enabled"):
            await session.commit()
            return False
        if row.kind in AUTOMATIC_KINDS:
            if is_quiet(now, config) and (row.kind != "critical" or not config.get("quiet_critical", False)):
                await session.commit()
                return False
            if await send_interval_pending(session, target.id, config, now):
                await session.commit()
                return False
        client = await session.get(BotClient, target.client_id)
        if client and not await claim_notification(session, client.user_id, now=now):
            row.status, row.receipt, row.error, row.updated_at = "cancelled", None, QUOTA_EXHAUSTED, now
            await session.commit()
            return False
        row.status, row.receipt, row.claimed_at = "sending", receipt, now
        row.attempts += 1
        row.updated_at = now
        await session.commit()
        return True
