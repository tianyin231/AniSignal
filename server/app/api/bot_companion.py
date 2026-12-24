"""机器人插件领取播报、回传结果及按真实会话身份操作订阅。"""
import hashlib
import json
import logging
import secrets
from datetime import date, datetime, time, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.bot import TargetBody, apply_target, require_tools
from app.api.deps import require_admin
from app.clock import BJ_OFFSET, beijing_date, to_naive_utc, utcnow
from app.db import get_session
from app.models import BotDelivery, BotReminder, BotTarget, RawContent
from app.services.bot_policy import reserve_delivery
from app.services.bot import (
    SEARCH_LIST_LIMIT,
    SEARCH_PAGE_LIMIT,
    collect_images,
    format_search_results,
    image_limit,
    prepare_delivery,
    query_target,
    search_delivery_brief,
    search_evidence,
    search_target,
    subscribed_communities,
)
from app.services.bot_channels import channel_options
from app.services.bot_briefs import format_detail, publication_label
from app.services.settings import get_setting, set_setting
from app.services.bot_clients import setting_key
from app.services.bot_access import actor_error, chat_push_error, target_error
from app.services.bot_preferences import resolve_target
from app.services.bot_push import create_delivery

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/bot", dependencies=[Depends(require_tools)])
admin_router = APIRouter(prefix="/api/admin/bot", dependencies=[Depends(require_admin)])


class Actor(BaseModel):
    umo: str = Field(min_length=3, max_length=255)
    actor_id: str = Field(min_length=1, max_length=255)


async def actor_target(body, session, client_id):
    target = await session.scalar(select(BotTarget).where(BotTarget.client_id == client_id,
        BotTarget.umo == body.umo, BotTarget.enabled.is_(True)))
    if not target:
        raise HTTPException(403, "此会话未启用 AniSignal")
    if reason := actor_error(body.umo, body.actor_id) or await target_error(session, target):
        raise HTTPException(403, reason)
    return target


class SearchFilters(Actor):
    query: str = Field(default="", max_length=180)
    days: int = Field(default=7, ge=1, le=31)
    since: date | None = None
    until: date | None = None
    source_type: Literal["all", "official", "community"] = "all"

    def window(self, now: datetime) -> tuple[datetime, datetime]:
        if min(value.year for value in (self.since, self.until, now) if value) < 1970:
            raise HTTPException(422, "检索日期须为 1970 年或之后")
        end = now
        if self.until and self.until < beijing_date(now):
            end = datetime.combine(self.until + timedelta(days=1), time.min) - BJ_OFFSET
        start = datetime.combine(self.since, time.min) - BJ_OFFSET if self.since else end - timedelta(days=self.days)
        if not timedelta(0) < end - start <= timedelta(days=31):
            raise HTTPException(422, "请指定最多 31 天的检索范围")
        if len(self.query.split("|")) > 5:
            raise HTTPException(422, "每次最多组合 5 组关键词条件")
        return start, end


class SearchBody(SearchFilters):
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=SEARCH_LIST_LIMIT, ge=1, le=SEARCH_PAGE_LIMIT)
    as_of: datetime | None = None
    summarize: bool = False
    scope: Literal["subscribed", "all"] = "subscribed"


@router.post("/search")
async def conversation_search(body: SearchBody, session: AsyncSession = Depends(get_session), client_id: str = Depends(require_tools)):
    target = await actor_target(body, session, client_id)
    if "news" not in target.config.get("tools", []):
        raise HTTPException(403, "此会话未开放资讯查询")
    now = utcnow()
    if body.as_of:
        now = min(now, to_naive_utc(body.as_of))
    start, end = body.window(now)
    result = await search_target(
        session, target, body.query, start, end, source_type=body.source_type, all_public=body.scope == "all"
    )
    if body.summarize and body.offset == 0:
        result["evidence"] = search_evidence(result["items"])
    result["items"] = result["items"][body.offset:body.offset + body.limit]
    next_offset = body.offset + len(result["items"])
    return {**result, "offset": body.offset, "next_offset": next_offset if next_offset < result["total"] else None,
            "as_of": now.isoformat()}


class ChatPushBody(SearchFilters):
    tool: Literal["digest", "news", "search"] = "digest"
    request_id: str = Field(min_length=1, max_length=255, pattern=r"\S")
    summarize: bool = False


@router.post("/push")
async def chat_push(body: ChatPushBody, session: AsyncSession = Depends(get_session), client_id: str = Depends(require_tools)):
    target = await actor_target(body, session, client_id)
    if reason := chat_push_error(target, body.actor_id, body.tool):
        raise HTTPException(403, reason)
    key = "chat_push:" + hashlib.sha256(f"{target.id}:{body.request_id}".encode()).hexdigest()
    row = await session.scalar(select(BotDelivery).where(BotDelivery.dedupe_key == key))
    if row is None:
        now = utcnow()
        if body.tool == "search":
            start, end = body.window(now)
            found = await search_target(session, target, body.query, start, end, source_type=body.source_type)
            if not body.summarize and found["total"] > SEARCH_LIST_LIMIT:
                return {"delivery_id": None, "status": "too_many", "total": found["total"], "limit": SEARCH_LIST_LIMIT}
            brief = search_delivery_brief(found, body.summarize)
            text, media = format_search_results(brief, limit=SEARCH_LIST_LIMIT), []
        else:
            notification = "daily" if body.tool == "digest" else "updates"
            result = await query_target(session, target, body.tool, body.query[:100], now=now, notification=notification)
            brief, text = result["brief"], result["text"]
            media = collect_images(result["items"], image_limit(target.config))
        if not brief or not brief["items"]:
            return {"delivery_id": None, "status": "empty"}
        brief = {**brief, "chat_push_actor": body.actor_id, "chat_push_tool": body.tool,
                 "expires_at": (now + timedelta(minutes=10)).isoformat()}
        row = await create_delivery(session, target, "chat_push", text, key, media, jsonable_encoder(brief))
    return {"delivery_id": row.id, "status": row.status}


class SubscriptionBody(Actor):
    action: Literal["view", "keywords", "exclude_keywords", "community", "channels", "daily", "updates", "revisions"] = "view"
    value: str = Field(default="", max_length=1300)


@router.post("/subscription")
async def subscription(body: SubscriptionBody, session: AsyncSession = Depends(get_session), client_id: str = Depends(require_tools)):
    target = await actor_target(body, session, client_id)
    if body.action != "view":
        if not target.config.get("chat_controls"):
            raise HTTPException(403, "此会话未开放聊天修改订阅")
        if ":GroupMessage:" in target.umo and body.actor_id not in target.config.get("manager_ids", []):
            raise HTTPException(403, "仅插件设置中授权的群管理者可以修改全群订阅；发送 /情报会话 获取你的标识")
        config = dict(target.config)
        if body.action in {"keywords", "exclude_keywords"}:
            config[body.action] = body.value.replace("，", ",").split(",")
        elif body.action == "community":
            config["scope_mode"] = "legacy"
            from app.communities import COMMUNITY_LABELS
            config["communities"] = None
            config["channels"] = []
            config["community"] = next((k for k, v in COMMUNITY_LABELS.items() if v == body.value), body.value)
            if body.value == "全站":
                config["community"] = "all"
        elif body.action == "channels":
            config["scope_mode"] = "channels"
            labels = {label: key for key, label in channel_options().items()}
            config["channels"] = [labels.get(value.strip(), value.strip()) for value in body.value.replace("，", ",").split(",") if value.strip()]
        elif body.action == "daily":
            config["daily_enabled"] = body.value != "off"
            if body.value != "off":
                config["daily_time"] = body.value
        elif body.action == "revisions":
            if body.value not in ("on", "off"):
                raise HTTPException(422, "官方修订提醒请使用 on 或 off")
            config["revisions_enabled"] = body.value == "on"
        else:
            if body.value not in ("on", "off"):
                raise HTTPException(422, "即时推送请使用 on 或 off")
            config["updates_enabled"] = body.value == "on"
        try:
            validated = TargetBody(name=target.name, umo=target.umo, enabled=target.enabled, **config)
        except ValueError:
            raise HTTPException(422, "设置无效，请核对分区、关键词长度或 HH:mm 时间")
        await apply_target(target, validated, session)
        await session.commit()
    effective = await resolve_target(session, target)
    return {"name": target.name, "community": target.config.get("community", "all"),
            "communities": subscribed_communities(target),
            "scope_mode": target.config.get("scope_mode", "legacy"),
            "effective_communities": subscribed_communities(effective),
            "effective_keywords": effective.config.get("keywords", []),
            "effective_exclude_keywords": effective.config.get("exclude_keywords", []),
            "inherit_preferences": target.config.get("inherit_preferences", False),
            "inherit_keywords": target.config.get("inherit_keywords", False),
            "channels": target.config.get("channels", []),
            "channel_labels": [channel_options()[key] for key in target.config.get("channels", [])],
            "exclude_keywords": target.config.get("exclude_keywords", []),
            "keywords": target.config.get("keywords", []), "daily_enabled": target.config.get("daily_enabled", True),
            "daily_time": target.config.get("daily_time", "08:00"), "updates_enabled": target.config.get("updates_enabled", False),
            "revisions_enabled": target.config.get("revisions_enabled", False),
            "changed": body.action != "view"}


class ReminderBody(Actor):
    action: Literal["list", "create", "cancel"] = "list"
    text: str = Field(default="", max_length=500)
    due_at: datetime | None = None
    reminder_id: int | None = None
    request_id: str = Field(default="", max_length=255)


def reminder_view(row):
    return {"id": row.id, "target_id": row.target_id, "owner_id": row.owner_id, "body": row.body,
            "due_at": (row.due_at + timedelta(hours=8)).isoformat() + "+08:00", "status": row.status}


async def cancel_reminder(row, session):
    delivery = await session.scalar(select(BotDelivery).where(BotDelivery.dedupe_key == f"reminder:{row.id}"))
    if delivery:
        changed = await session.execute(update(BotDelivery).where(
            BotDelivery.id == delivery.id, BotDelivery.status.in_(["pending", "failed"]),
        ).values(status="cancelled", receipt=None))
        if not changed.rowcount:
            raise HTTPException(409, "提醒已进入发送或已发送，无法撤回")
    row.status = "cancelled"
    await session.commit()


@router.post("/reminders")
async def reminders(body: ReminderBody, session: AsyncSession = Depends(get_session), client_id: str = Depends(require_tools)):
    target = await actor_target(body, session, client_id)
    if not target.config.get("reminders_enabled"):
        raise HTTPException(403, "此会话未开放定时提醒")
    if body.action == "create":
        if not body.text.strip() or not body.due_at or not body.request_id:
            raise HTTPException(422, "请提供提醒内容、明确时间和消息标识")
        due = body.due_at.astimezone(timezone.utc).replace(tzinfo=None) if body.due_at.tzinfo else body.due_at - timedelta(hours=8)
        key = hashlib.sha256(f"{target.id}:{body.actor_id}:{body.request_id}".encode()).hexdigest()
        existing = await session.scalar(select(BotReminder).where(BotReminder.request_key == key))
        if existing:
            return {"reminder": reminder_view(existing), "reused": True}
        if not utcnow() + timedelta(seconds=30) <= due <= utcnow() + timedelta(days=90):
            raise HTTPException(422, "提醒时间须在 30 秒后至 90 天内，默认北京时间")
        # 锁定会话后检查额度，避免同群并发创建绕过上限。
        await session.scalar(select(BotTarget).where(BotTarget.id == target.id).with_for_update())
        existing = await session.scalar(select(BotReminder).where(BotReminder.request_key == key).with_for_update())
        if existing:
            return {"reminder": reminder_view(existing), "reused": True}
        pending = list(await session.scalars(select(BotReminder).where(BotReminder.target_id == target.id, BotReminder.status == "pending").with_for_update()))
        if len(pending) >= 100 or sum(r.owner_id == body.actor_id for r in pending) >= 10:
            raise HTTPException(409, "待执行提醒已达上限：每人 10 条，每会话 100 条")
        row = BotReminder(target_id=target.id, owner_id=body.actor_id, request_key=key, body=body.text.strip(), due_at=due)
        session.add(row)
        await session.commit()
        return {"reminder": reminder_view(row), "notice": "将在当前会话公开发送，按分钟调度；停用会话期间不发送。"}
    if body.action == "cancel":
        row = await session.scalar(select(BotReminder).where(BotReminder.id == body.reminder_id,
            BotReminder.target_id == target.id, BotReminder.owner_id == body.actor_id).with_for_update())
        if not row:
            raise HTTPException(404, "未找到属于你的提醒")
        await cancel_reminder(row, session)
        return {"cancelled": row.id}
    rows = await session.scalars(select(BotReminder).where(BotReminder.target_id == target.id,
        BotReminder.owner_id == body.actor_id).order_by(BotReminder.id.desc()).limit(20))
    return {"reminders": [reminder_view(r) for r in rows]}


@router.post("/context")
async def conversation_context(body: Actor, session: AsyncSession = Depends(get_session), client_id: str = Depends(require_tools)):
    target = await actor_target(body, session, client_id)
    rows = await session.scalars(select(BotDelivery).where(BotDelivery.target_id == target.id,
        BotDelivery.status == "accepted", BotDelivery.created_at >= utcnow() - timedelta(days=7))
        .order_by(BotDelivery.id.desc()).limit(5))
    effective = await resolve_target(session, target)
    visible = []
    for row in rows:
        if all([await snapshot_accessible(session, effective, item) for item in (row.brief or {}).get("items", [])]):
            visible.append(row)
    return {"recent_notifications": [{"id": r.id, "kind": r.kind, "text": (r.rendered_body or r.body)[:4000],
            "brief": {"items": [{**{k: item.get(k) for k in ("title", "summary", "community", "published_at")},
                                 "published_label": publication_label(item)}
                                for item in r.brief["items"]]} if r.brief else None,
            "sent_at": (r.updated_at + timedelta(hours=8)).isoformat() + "+08:00"} for r in visible]}


async def snapshot_accessible(session, target, item):
    from app.models.intent import UserIntent
    from app.services.bot import matches_target_scope
    from app.services.bot_custom import valid_item

    intent_id = item.get("intent_id")
    if isinstance(intent_id, int):
        intent = await session.get(UserIntent, intent_id)
        target_ids = [int(tid) for tid in (intent.bot_target_ids or []) if isinstance(tid, int)] if intent else []
        if intent is None or target.id not in target_ids:
            return False
    elif not matches_target_scope(target, item):
        return False
    sources = item.get("sources") or [item]
    for source in sources:
        if source.get("custom_feed") and not await valid_item(session, source, target):
            return False
    ids = {i for source in sources for i in source.get("content_ids", []) if isinstance(i, int)}
    if ids:
        visible = set(await session.scalars(select(RawContent.id).where(RawContent.id.in_(ids), RawContent.hidden.is_(False))))
        if visible != ids:
            return False
    return True


class DetailBody(Actor):
    number: int = Field(default=1, ge=1, le=8)
    delivery_id: int | None = None
    query_id: str | None = Field(default=None, min_length=32, max_length=32)


@router.post("/detail")
async def brief_detail(body: DetailBody, session: AsyncSession = Depends(get_session), client_id: str = Depends(require_tools)):
    target = await actor_target(body, session, client_id)
    if not set(target.config.get("tools", [])).intersection({"digest", "news", "revisions"}):
        raise HTTPException(403, "此会话未开放资讯查询")
    row = None
    all_public = False
    if body.query_id:
        snapshot = await get_setting(session, f"bot_query_{target.id}") or {}
        if (snapshot.get("id") != body.query_id or
                datetime.fromisoformat(snapshot["created_at"]) <= utcnow() - timedelta(days=7)):
            raise HTTPException(404, "查询清单已更新或过期，请重新查询。")
        brief = snapshot["brief"]
        all_public = bool(snapshot.get("all_public"))
    else:
        stmt = select(BotDelivery).where(BotDelivery.target_id == target.id, BotDelivery.status == "accepted",
                                        BotDelivery.created_at >= utcnow() - timedelta(days=7))
        if body.delivery_id is not None:
            stmt = stmt.where(BotDelivery.id == body.delivery_id)
        rows = await session.scalars(stmt.order_by(BotDelivery.id.desc()).limit(20))
        row = next((r for r in rows if r.brief and r.brief.get("items")), None)
        brief = row.brief if row else {}
    if body.number > len(brief.get("items", [])):
        raise HTTPException(404, "没找到这条编号，先发 /早报 看一下最新清单吧。")
    item = brief["items"][body.number - 1]
    effective = await resolve_target(session, target, all_public=all_public)
    if not await snapshot_accessible(session, effective, item):
        raise HTTPException(404, "此资料已不在当前账号的订阅或可访问范围，请重新查询。")
    return {"text": format_detail(item), "item": item, "delivery_id": row.id if row else None, "query_id": body.query_id,
            "grounding": "这是原播报的资料快照。时间以来源标注为准，不能当作刚刚发生的新消息。"}


class ClaimBody(BaseModel):
    version: str = Field(default="", max_length=30)


class ActivityBody(BaseModel):
    activities: dict[str, str] = Field(default_factory=dict, max_length=200)


@router.post("/activity")
async def report_activity(body: ActivityBody, session: AsyncSession = Depends(get_session), client_id: str = Depends(require_tools)):
    """插件回传各会话最近活跃时间；仅运营参考数据，失败不影响主流程。"""
    known = set(await session.scalars(select(BotTarget.umo).where(BotTarget.client_id == client_id)))
    key = setting_key("bot_activity", client_id)
    current = {umo: ts for umo, ts in (await get_setting(session, key) or {}).items() if umo in known}
    for umo, value in body.activities.items():
        if umo not in known:
            continue
        try:
            ts = datetime.fromisoformat(value)
        except ValueError:
            continue
        if ts.tzinfo:
            ts = ts.astimezone(timezone.utc).replace(tzinfo=None)
        prev = current.get(umo)
        if not prev or ts > datetime.fromisoformat(prev):
            current[umo] = ts.isoformat()
    await set_setting(session, key, current)
    return {"ok": True}


@router.post("/outbox/claim")
async def claim(body: ClaimBody, session: AsyncSession = Depends(get_session), client_id: str = Depends(require_tools)):
    now = utcnow()
    runtime = {"last_seen": now.isoformat(), "version": body.version}
    from app.services.public_cache import BOT_RUNTIME_PERSIST_PREFIX, BOT_RUNTIME_PREFIX, get_cache_redis

    redis = get_cache_redis()
    should_persist = redis is None
    if redis is not None:
        try:
            await redis.set(
                f"{BOT_RUNTIME_PREFIX}{client_id}",
                json.dumps(runtime, ensure_ascii=False, separators=(",", ":")),
                ex=600,
            )
            should_persist = bool(await redis.set(f"{BOT_RUNTIME_PERSIST_PREFIX}{client_id}", "1", nx=True, ex=120))
        except Exception:  # noqa: BLE001 - Redis 异常时回退直接写库
            should_persist = True
    if should_persist:
        await set_setting(session, setting_key("bot_runtime", client_id), runtime)
    stmt = (select(BotDelivery, BotTarget).join(BotTarget, BotTarget.id == BotDelivery.target_id)
        .where(or_(BotDelivery.status == "pending", (BotDelivery.status == "failed") & (BotDelivery.updated_at <= now - timedelta(minutes=5))),
            BotDelivery.attempts < 3, BotTarget.client_id == client_id,
            BotTarget.config["delivery_mode"].as_string() == "astrbot",
            or_(BotTarget.config["_plugin_configured"].as_boolean().is_(True),
                BotTarget.config["_plugin_configured"].as_string().is_(None)),
            or_(BotTarget.enabled.is_(True), BotDelivery.kind == "manual"),
            or_(BotDelivery.kind != "reminder", BotTarget.config["reminders_enabled"].as_boolean().is_(True)))
        .order_by(BotDelivery.id))
    after_id = 0
    while True:
        # 不可发送的旧消息不占死首批名额；按主键继续扫描后面的会话。
        rows = (await session.execute(stmt.where(BotDelivery.id > after_id).limit(100))).all()
        if not rows:
            return {"delivery": None}
        for row, target in rows:
            after_id = row.id
            if target.config.get("delivery_mode") != "astrbot" or (not target.enabled and row.kind != "manual"):
                continue
            if row.status == "failed" and row.updated_at > now - timedelta(minutes=5):
                continue
            receipt = secrets.token_hex(24)
            try:
                reserved = await reserve_delivery(
                    session, target, row, prepare=prepare_delivery, now=now, receipt=receipt
                )
            except OperationalError as exc:
                # 锁冲突只代表这一轮没领到；不把 500 抛给轮询中的插件，消息状态已随事务回滚。
                logger.warning("Bot outbox claim deferred delivery=%s: %s", after_id, type(exc.orig).__name__)
                await session.rollback()
                return {"delivery": None}
            if reserved:
                max_images = image_limit(target.config)
                return {"delivery": {"id": row.id, "receipt": receipt, "umo": target.umo, "body": row.body,
                        "kind": row.kind, "images": (row.media or [])[:max_images], "max_images": max_images,
                        "brief": row.brief}}


class ReceiptBody(BaseModel):
    receipt: str = Field(min_length=1, max_length=64)
    status: Literal["accepted", "failed", "unknown"]
    rendered_body: str = Field(default="", max_length=8000)
    error: str = Field(default="", max_length=255)


@router.post("/outbox/{delivery_id}/complete")
async def complete(delivery_id: int, body: ReceiptBody, session: AsyncSession = Depends(get_session), client_id: str = Depends(require_tools)):
    row = await session.scalar(select(BotDelivery).join(BotTarget, BotTarget.id == BotDelivery.target_id)
        .where(BotDelivery.id == delivery_id, BotTarget.client_id == client_id))
    if not row or not row.receipt or not secrets.compare_digest(row.receipt, body.receipt):
        raise HTTPException(409, "投递凭据已失效")
    if row.status == body.status:
        return {"ok": True}
    if row.status != "sending":
        raise HTTPException(409, "投递状态已改变，请人工核对")
    row.status, row.rendered_body = body.status, body.rendered_body or None
    row.error, row.updated_at = body.error or None, utcnow()
    await session.commit()
    return {"ok": True}


@admin_router.get("/companion")
async def companion(session: AsyncSession = Depends(get_session)):
    runtime = await get_setting(session, "bot_runtime") or {}
    last_seen = datetime.fromisoformat(runtime["last_seen"]) if runtime.get("last_seen") else None
    counts = dict((await session.execute(select(BotDelivery.status, func.count()).where(
        BotDelivery.created_at >= utcnow() - timedelta(days=1)).group_by(BotDelivery.status))).all())
    rows = (await session.execute(select(BotReminder, BotTarget.name).join(BotTarget, BotTarget.id == BotReminder.target_id)
        .order_by(BotReminder.id.desc()).limit(50))).all()
    return {"runtime": {**runtime, "online": bool(last_seen and last_seen > utcnow() - timedelta(minutes=2))},
            "counts": counts, "reminders": [{**reminder_view(r), "due_at": r.due_at, "name": name} for r, name in rows]}


@admin_router.post("/reminders/{reminder_id}/cancel")
async def admin_cancel(reminder_id: int, session: AsyncSession = Depends(get_session)):
    row = await session.scalar(select(BotReminder).where(BotReminder.id == reminder_id).with_for_update())
    if not row:
        raise HTTPException(404, "提醒不存在")
    await cancel_reminder(row, session)
    return {"ok": True}
