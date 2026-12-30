"""管理端投递诊断。列表不读取消息正文，展开单条时再核对公开来源。"""

from datetime import timedelta

from sqlalchemy import case, func, select

from app.clock import utcnow
from app.models import BotDelivery, BotTarget, ContentReview, ContentVersion, RawContent
from app.services.bot_access import target_error
from app.services.bot_policy import delivery_window_reason


def delivery_state():
    return case((BotDelivery.confirmed_at.is_not(None), "confirmed"), else_=BotDelivery.status).label("state")


async def delivery_counts(session, since, target_id=None):
    query = select(delivery_state(), func.count()).where(BotDelivery.created_at >= since)
    if target_id is not None:
        query = query.where(BotDelivery.target_id == target_id)
    return dict((await session.execute(query.group_by("state"))).all())


async def delivery_report(session, *, days, target_id, state, before_id, limit):
    since = utcnow() - timedelta(days=days)
    counts = await delivery_counts(session, since, target_id)
    query = select(
        BotDelivery.id, BotDelivery.target_id, BotTarget.name, BotDelivery.kind,
        delivery_state(), BotDelivery.attempts, BotDelivery.created_at, BotDelivery.updated_at,
        BotDelivery.claimed_at, BotDelivery.confirmed_at,
    ).join(BotTarget, BotTarget.id == BotDelivery.target_id).where(BotDelivery.created_at >= since)
    if target_id is not None:
        query = query.where(BotDelivery.target_id == target_id)
    if state:
        query = query.where(delivery_state() == state)
    if before_id:
        query = query.where(BotDelivery.id < before_id)
    rows = (await session.execute(query.order_by(BotDelivery.id.desc()).limit(limit + 1))).mappings().all()
    return {"counts": counts, "items": [dict(row) for row in rows[:limit]],
            "next_before": rows[limit - 1]["id"] if len(rows) > limit else None}


async def retry_blocked(session, row, target):
    if row.confirmed_at or row.status not in ("unknown", "failed"):
        return "这条记录无需重试"
    if not target.enabled and row.kind != "manual":
        return "会话已暂停"
    config = target.config or {}
    if row.kind == "reminder" and not config.get("reminders_enabled", True):
        return "会话未开启提醒推送"
    if config.get("delivery_mode") == "astrbot":
        if config.get("_plugin_configured") is False:
            return "该会话已从插件配置中移除"
        if reason := await target_error(session, target):
            return reason
    return await delivery_window_reason(session, row, utcnow(), daily_time=config.get("daily_time") or "08:00")


def _content_ids(brief):
    ids = {}
    for item in (brief or {}).get("items") or []:
        for source in item.get("sources") or [item]:
            if source.get("custom_feed"):
                continue
            for key in source.get("content_ids") or [source.get("id")]:
                if isinstance(key, int) and key > 0:
                    ids[key] = None
                    if len(ids) >= 12:
                        return list(ids)
    return list(ids)


async def visible_delivery_sources(session, delivery):
    ids = _content_ids(delivery.brief)
    if not ids:
        return []
    rows = await session.execute(
        select(RawContent.id, RawContent.published_at, RawContent.collected_at, ContentVersion.title,
               ContentReview.updated_at)
        .outerjoin(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
        .outerjoin(ContentReview, ContentReview.raw_content_id == RawContent.id)
        .where(RawContent.id.in_(ids), RawContent.visible)
    )
    by_id = {
        rid: {"id": rid, "title": title, "published_at": published, "collected_at": collected,
              # 现存记录可能已经重审，不能把投递后的时间当作投递前审核。
              "reviewed_at": reviewed if reviewed and collected <= reviewed <= delivery.created_at else None}
        for rid, published, collected, title, reviewed in rows
    }
    return [by_id[key] for key in ids if key in by_id]
