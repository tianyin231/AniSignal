"""账号中心 API：关键词监控 CRUD、个性化关注流、账号概览与邮件通知偏好。"""

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy import func, literal, or_, select, union_all, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.api.auth import get_current_user, sync_hidden_cookie
from app.api.deps import delete_owned_record, get_queue
from app.clock import utcnow
from app.communities import COMMUNITIES, DEFAULT_COMMUNITY
from app.db import get_session
from app.models.content import ContentVersion, RawContent
from app.models.event import EventRevision
from app.models.fulfillment_revision import ProductFulfillmentRevision
from app.models.intent import UserIntent, UserIntentMatch
from app.models.source import Source
from app.models.user import NotificationDelivery, User, UserKeyword
from app.schemas.api import PublicContentItem, PublicContentList
from app.services.feed_preferences import preference_conditions
from app.services.hidden_communities import PLATFORM_TOKENS, account_blocks, normalize_hidden, normalize_platforms
from app.services.notifications import beijing_today, create_delivery, enabled_keywords
from app.services.publication import publication_at
from app.services.queue import BaseQueue
from app.services.subtitle_cache import mark_subtitles

router = APIRouter(prefix="/api/account", dependencies=[Depends(get_current_user)])

MAX_KEYWORDS = 10


def _title_condition(keyword: str):
    return func.lower(ContentVersion.title).contains(keyword.lower(), autoescape=True)


def _join_latest(query):
    return query.select_from(RawContent).join(
        ContentVersion, ContentVersion.id == RawContent.latest_version_id
    )


async def _keyword_counts(
    session: AsyncSession, keywords: list[UserKeyword], preferences: dict | None = None
) -> dict[str, int]:
    """每个关键词当前命中的内容条数（单次 union_all 查询）。"""
    if not keywords:
        return {}
    queries = [
        _join_latest(select(
            literal(k.keyword).label("keyword"),
            func.count(RawContent.id).label("cnt"),
        ))
        .where(_title_condition(k.keyword), RawContent.hidden.is_(False), *preference_conditions(preferences))
        for k in keywords
    ]
    rows = await session.execute(union_all(*queries))
    return {row.keyword: row.cnt for row in rows}


@router.get("/overview")
async def overview(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """账号中心首屏：基础信息 + 关键词统计。"""
    keywords = list(
        (
            await session.execute(
                select(UserKeyword)
                .where(UserKeyword.user_id == user.id)
                .order_by(UserKeyword.id.desc())
            )
        ).scalars()
    )
    feed_total = 0
    if any(k.enabled for k in keywords):
        feed_total = (
            await session.scalar(
                _join_latest(select(func.count(RawContent.id)))
                .where(
                    or_(*[_title_condition(k.keyword) for k in keywords if k.enabled]),
                    RawContent.hidden.is_(False),
                    *preference_conditions(user.feed_preferences),
                )
            )
            or 0
        )
    intents = list(
        (
            await session.execute(
                select(UserIntent).where(UserIntent.user_id == user.id)
            )
        ).scalars()
    )
    intent_matches_7d = (
        await session.scalar(
            select(func.count(UserIntentMatch.id))
            .join(RawContent, RawContent.id == UserIntentMatch.raw_content_id)
            .where(
                UserIntentMatch.user_id == user.id,
                UserIntentMatch.dismissed.is_(False),
                UserIntentMatch.verdict == "strong",
                UserIntentMatch.created_at >= utcnow() - timedelta(days=7),
                RawContent.hidden.is_(False),
            )
        )
        or 0
    )
    return {
        "id": user.id,
        "email": user.email,
        "display_name": user.display_name,
        "avatar": user.avatar,
        "is_verified": user.is_verified,
        "created_at": user.created_at,
        "last_login_at": user.last_login_at,
        "keywords_total": len(keywords),
        "keywords_enabled": sum(1 for k in keywords if k.enabled),
        "intents_total": len(intents),
        "intents_enabled": sum(1 for item in intents if item.enabled),
        "intent_matches_7d": intent_matches_7d,
        "feed_total": feed_total,
    }


@router.get("/feed-preferences")
async def get_feed_preferences(user: User = Depends(get_current_user)):
    preferences = user.feed_preferences or {}
    return {"communities": preferences.get("communities", []), "exclude_keywords": preferences.get("exclude_keywords", [])}


@router.put("/feed-preferences")
async def update_feed_preferences(
    body: dict,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    communities = body.get("communities", [])
    excluded = body.get("exclude_keywords", [])
    if not isinstance(communities, list) or any(not isinstance(c, str) or c not in COMMUNITIES for c in communities):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请选择有效游戏分区")
    if not isinstance(excluded, list) or len(excluded) > 20 or any(not isinstance(k, str) or not k.strip() or len(k.strip()) > 64 for k in excluded):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "最多 20 个排除词，每个 1–64 字")
    preferences = {"communities": list(dict.fromkeys(communities)), "exclude_keywords": list(dict.fromkeys(k.strip() for k in excluded))}
    # 偏好改变后，手动早报不能复用旧筛选条件生成的快照。保留同一字段里的网站屏蔽设置。
    user.feed_preferences = {**(user.feed_preferences or {}), **preferences, "updated_at": utcnow().isoformat()}
    await session.commit()
    return preferences


def _blocks_body(blocks) -> dict:
    return {"communities": list(blocks.communities), "platforms": list(blocks.platforms)}


@router.get("/hidden-communities")
async def get_hidden_communities(user: User = Depends(get_current_user)):
    return _blocks_body(account_blocks(user))


@router.put("/hidden-communities")
async def update_hidden_communities(
    body: dict,
    request: Request,
    response: Response,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """网站浏览屏蔽：分区只隐藏跨分区聚合列表，来源平台按游戏 / AI 两组过滤；不影响邮件、Bot 与关注流。

    请求体缺少某个字段时保留该项原设置。
    """
    current = account_blocks(user)
    values = body.get("communities", list(current.communities))
    if not isinstance(values, list) or any(not isinstance(c, str) or c not in COMMUNITIES for c in values):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请选择有效游戏分区")
    hidden = normalize_hidden(values)
    if len(hidden) >= len(COMMUNITIES):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "至少保留一个分区")
    tokens = body.get("platforms", list(current.platforms))
    if not isinstance(tokens, list) or any(not isinstance(t, str) or t not in PLATFORM_TOKENS for t in tokens):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请选择有效来源平台")
    platforms = normalize_platforms(tokens)
    # 不更新 updated_at：它只用于邮件早报快照，屏蔽不改变邮件内容。
    user.feed_preferences = {**(user.feed_preferences or {}), "hidden_communities": hidden, "hidden_platforms": platforms}
    await session.commit()
    sync_hidden_cookie(request, response, user)
    return _blocks_body(account_blocks(user))


CALENDAR_TIMEZONES = frozenset({
    "Asia/Shanghai",
    "Asia/Tokyo",
    "America/New_York",
    "Europe/Berlin",
    "UTC",
    "local",
})
DEFAULT_CALENDAR_TIMEZONE = "Asia/Shanghai"
MAX_CLAIMED_CODES = 200
MAX_COMPLETED_SCHEDULES = 300


def _read_calendar_state(user: User) -> dict:
    raw = (user.feed_preferences or {}).get("calendar_state")
    if not isinstance(raw, dict):
        return {"claimed_codes": [], "completed_schedules": [], "timezone": DEFAULT_CALENDAR_TIMEZONE}
    claimed = [c for c in raw.get("claimed_codes", []) if isinstance(c, str) and c]
    completed = [i for i in raw.get("completed_schedules", []) if type(i) is int and i > 0]
    tz = raw.get("timezone")
    if not isinstance(tz, str) or tz not in CALENDAR_TIMEZONES:
        tz = DEFAULT_CALENDAR_TIMEZONE
    return {
        "claimed_codes": claimed[-MAX_CLAIMED_CODES:],
        "completed_schedules": completed[-MAX_COMPLETED_SCHEDULES:],
        "timezone": tz,
    }


@router.get("/calendar-state")
async def get_calendar_state(user: User = Depends(get_current_user), account_id: int | None = None):
    """个人日历打卡状态（已领兑换码、已完成日程、时区偏好）。"""
    if account_id is not None and account_id != user.id:
        raise HTTPException(409, "登录账号已切换，请刷新页面")
    return _read_calendar_state(user)


@router.put("/calendar-state")
async def update_calendar_state(
    body: dict,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """更新个人日历打卡与时区偏好；缺少的字段保留原值，不影响关注流与屏蔽设置。"""
    if "account_id" in body and body["account_id"] != user.id:
        raise HTTPException(409, "登录账号已切换，请刷新页面")
    await session.refresh(user, attribute_names=["feed_preferences"], with_for_update=True)
    current = _read_calendar_state(user)
    if "base" in body and body["base"] != current:
        raise HTTPException(409, "日历已在其他设备更新")
    next_state = dict(current)

    if "claimed_codes" in body:
        raw_codes = body["claimed_codes"]
        if not isinstance(raw_codes, list) or len(raw_codes) > 1000:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "已领兑换码格式无效")
        cleaned_codes: list[str] = []
        seen_codes: set[str] = set()
        for item in raw_codes:
            if not isinstance(item, str):
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "兑换码标识必须是字符串")
            token = item.strip()
            if not token or len(token) > 80:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "兑换码标识长度需在 1–80 字符之间")
            if token not in seen_codes:
                seen_codes.add(token)
                cleaned_codes.append(token)
        next_state["claimed_codes"] = cleaned_codes[-MAX_CLAIMED_CODES:]

    if "completed_schedules" in body:
        raw_ids = body["completed_schedules"]
        if not isinstance(raw_ids, list) or len(raw_ids) > 1000:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "已完成日程格式无效")
        cleaned_ids: list[int] = []
        seen_ids: set[int] = set()
        for item in raw_ids:
            if type(item) is not int or item <= 0:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "日程 ID 必须是正整数")
            if item not in seen_ids:
                seen_ids.add(item)
                cleaned_ids.append(item)
        next_state["completed_schedules"] = cleaned_ids[-MAX_COMPLETED_SCHEDULES:]

    if "timezone" in body:
        tz = body["timezone"]
        if not isinstance(tz, str) or tz not in CALENDAR_TIMEZONES:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "请选择支持的时区")
        next_state["timezone"] = tz

    # 不更新 updated_at：它只用于邮件早报快照，打卡不改变早报内容。
    user.feed_preferences = {**(user.feed_preferences or {}), "calendar_state": next_state}
    await session.commit()
    return next_state


@router.get("/notifications")
async def notification_status(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    rows = list(
        (
            await session.execute(
                select(NotificationDelivery)
                .where(NotificationDelivery.user_id == user.id)
                .order_by(NotificationDelivery.id.desc())
                .limit(8)
            )
        ).scalars()
    )
    return {
        "enabled": user.notification_enabled,
        "instant_enabled": user.instant_notification_enabled,
        "revision_enabled": user.revision_notification_enabled,
        "schedule": "每天 08:00（北京时间）",
        "records": [
            {
                "id": row.id,
                "kind": row.kind,
                "source": row.source,
                "period_date": row.period_date,
                "status": row.status,
                "subject": row.subject,
                "matched_keywords": row.matched_keywords or [],
                "content_count": len(row.content_ids or []),
                "error": row.error,
                "created_at": row.created_at,
                "sent_at": row.sent_at,
            }
            for row in rows
        ],
    }


@router.put("/notifications")
async def update_notification_preference(
    body: dict,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    # 与即时通知准备共用用户行锁，防止恢复时的新基线被旧批次覆盖。
    user = await session.get(User, user.id, populate_existing=True, with_for_update=True)
    was_active = user.notification_enabled and user.instant_notification_enabled
    was_rev_active = user.notification_enabled and user.revision_notification_enabled
    for field in ("enabled", "instant_enabled", "revision_enabled"):
        if field in body and not isinstance(body[field], bool):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "通知开关必须是布尔值")
    if body.get("instant_enabled"):
        if not user.is_verified:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "请先验证邮箱")
        if not await enabled_keywords(session, user.id):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "请先启用至少一个关键词")
    if body.get("revision_enabled") and not user.is_verified:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请先验证邮箱")
    if "enabled" in body:
        user.notification_enabled = body["enabled"]
    if "instant_enabled" in body:
        user.instant_notification_enabled = body["instant_enabled"]
    if "revision_enabled" in body:
        user.revision_notification_enabled = body["revision_enabled"]
    if user.notification_enabled and user.instant_notification_enabled and not was_active:
        # MySQL 的普通查询可能沿用鉴权阶段的旧快照；锁定读取得真正的最新基线。
        user.instant_notification_cursor = await session.scalar(
            select(EventRevision.id).order_by(EventRevision.id.desc()).limit(1).with_for_update()
        ) or 0
        user.instant_fulfillment_cursor = await session.scalar(
            select(ProductFulfillmentRevision.id).order_by(ProductFulfillmentRevision.id.desc()).limit(1).with_for_update()
        ) or 0
    if user.notification_enabled and user.revision_notification_enabled and not was_rev_active:
        user.instant_revision_cursor = await session.scalar(
            select(ContentVersion.id).order_by(ContentVersion.id.desc()).limit(1).with_for_update()
        ) or 0
    if not user.notification_enabled:
        await session.execute(update(NotificationDelivery).where(
            NotificationDelivery.user_id == user.id, NotificationDelivery.kind == "instant",
            NotificationDelivery.status == "pending",
        ).values(status="skipped", error="用户已关闭邮件通知"))
    else:
        if not user.instant_notification_enabled:
            await session.execute(update(NotificationDelivery).where(
                NotificationDelivery.user_id == user.id, NotificationDelivery.kind == "instant",
                NotificationDelivery.status == "pending",
                ~NotificationDelivery.dedupe_key.startswith("instant-revision:"),
            ).values(status="skipped", error="用户已关闭即时邮件通知"))
        if not user.revision_notification_enabled:
            await session.execute(update(NotificationDelivery).where(
                NotificationDelivery.user_id == user.id, NotificationDelivery.kind == "instant",
                NotificationDelivery.status == "pending",
                NotificationDelivery.dedupe_key.startswith("instant-revision:"),
            ).values(status="skipped", error="用户已关闭官方公告修订提醒"))
    await session.commit()
    return {
        "enabled": user.notification_enabled,
        "instant_enabled": user.instant_notification_enabled,
        "revision_enabled": user.revision_notification_enabled,
        "schedule": "每天 08:00（北京时间）",
    }


@router.post("/notifications/send", status_code=status.HTTP_202_ACCEPTED)
async def request_notification(
    body: dict,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
    queue: BaseQueue = Depends(get_queue),
):
    kind = str(body.get("kind") or "")
    if kind not in {"morning", "ai"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "通知类型只支持 morning / ai")
    if not user.is_verified:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请先验证邮箱")
    if not user.notification_enabled:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请先启用邮件通知")
    if kind == "ai" and not await enabled_keywords(session, user.id):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请先启用至少一个关键词")
    pending = await session.scalar(
        select(NotificationDelivery).where(
            NotificationDelivery.user_id == user.id,
            NotificationDelivery.kind == kind,
            NotificationDelivery.status == "pending",
        )
    )
    if pending is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "同类通知正在生成，请稍后查看")
    delivery = await create_delivery(
        session,
        user.id,
        kind,
        "manual",
        day=beijing_today(),
    )
    job_id = await queue.enqueue_notification(delivery.id)
    if job_id is None:
        delivery.status = "failed"
        delivery.error = "任务队列暂时不可用"
        await session.commit()
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "任务队列暂时不可用")
    return {
        "delivery_id": delivery.id,
        "status": "pending",
        "message": "AI 精炼通知已进入队列，通常需要几分钟" if kind == "ai" else "今日早报已进入发送队列",
    }


@router.get("/keywords")
async def list_keywords(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    keywords = list(
        (
            await session.execute(
                select(UserKeyword)
                .where(UserKeyword.user_id == user.id)
                .order_by(UserKeyword.id.desc())
            )
        ).scalars()
    )
    counts = await _keyword_counts(session, keywords, user.feed_preferences)
    return [
        {
            "id": k.id,
            "keyword": k.keyword,
            "enabled": k.enabled,
            "matches": counts.get(k.keyword, 0),
            "created_at": k.created_at,
        }
        for k in keywords
    ]


@router.post("/keywords", status_code=status.HTTP_201_CREATED)
async def add_keyword(
    body: dict,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    keyword = str(body.get("keyword", "")).strip()
    if not keyword or len(keyword) > 64:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "关键词不能为空且不超过 64 字")
    count = await session.scalar(
        select(func.count(UserKeyword.id)).where(UserKeyword.user_id == user.id)
    )
    if (count or 0) >= MAX_KEYWORDS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, f"最多 {MAX_KEYWORDS} 个关键词（基础订阅开放后可扩展）"
        )
    duplicate = await session.scalar(
        select(UserKeyword).where(
            UserKeyword.user_id == user.id, UserKeyword.keyword == keyword
        )
    )
    if duplicate is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "关键词已存在")
    row = UserKeyword(user_id=user.id, keyword=keyword)
    session.add(row)
    await session.commit()
    await session.refresh(row)
    return {"id": row.id, "keyword": row.keyword, "enabled": row.enabled, "created_at": row.created_at}


@router.put("/keywords/{keyword_id}")
async def toggle_keyword(
    keyword_id: int,
    body: dict,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    row = await session.get(UserKeyword, keyword_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "关键词不存在")
    if "enabled" in body:
        row.enabled = bool(body["enabled"])
    await session.commit()
    return {"id": row.id, "keyword": row.keyword, "enabled": row.enabled}


@router.delete("/keywords/{keyword_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_keyword(
    keyword_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    await delete_owned_record(session, UserKeyword, keyword_id, user.id, "关键词不存在")


@router.get("/feed", response_model=PublicContentList)
async def my_feed(
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    keyword_id: int | None = Query(default=None),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """我的关注流：命中启用关键词的最新内容（标题匹配）。

    keyword_id 提供时只看该关键词（仍须属于当前用户）。
    """
    keywords = list(
        (
            await session.execute(
                select(UserKeyword).where(
                    UserKeyword.user_id == user.id, UserKeyword.enabled.is_(True)
                )
            )
        ).scalars()
    )
    if keyword_id is not None:
        owned = await session.get(UserKeyword, keyword_id)
        if owned is None or owned.user_id != user.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "关键词不存在")
        keywords = [owned]
    if not keywords:
        return PublicContentList(items=[], total=0, new_today=0)

    conditions = [or_(*[_title_condition(k.keyword) for k in keywords]), RawContent.hidden.is_(False), *preference_conditions(user.feed_preferences)]
    joined = _join_latest(select(func.count(RawContent.id))).where(*conditions)
    total = await session.scalar(joined) or 0
    new_today = (
        await session.scalar(
            joined.where(RawContent.collected_at >= utcnow() - timedelta(hours=24))
        )
        or 0
    )

    page_ids = list(
        await session.scalars(
            _join_latest(select(RawContent.id))
            .join(Source, RawContent.source_id == Source.id, isouter=True)
            .where(*conditions)
            .order_by(RawContent.collected_at.desc(), RawContent.id.desc())
            .limit(limit)
            .offset(offset)
        )
    )
    fetched = {
        row[0].id: row
        for row in (
            await session.execute(
                _join_latest(select(RawContent, Source, ContentVersion))
                .options(defer(Source.raw_json))
                .join(Source, RawContent.source_id == Source.id, isouter=True)
                .where(RawContent.id.in_(page_ids))
            )
        ).all()
    } if page_ids else {}
    rows = [fetched[cid] for cid in page_ids if cid in fetched]
    items: list[PublicContentItem] = []
    for raw, source, version in rows:
        normalized = version.normalized_json or {}
        media = normalized.get("media") or []
        title = version.title or raw.external_id
        lowered = title.lower()
        matched_user_keywords = [k.keyword for k in keywords if k.keyword.lower() in lowered]
        items.append(
            PublicContentItem(
                id=raw.id,
                platform=raw.platform,
                content_type=raw.content_type,
                external_id=raw.external_id,
                url=raw.url,
                title=title,
                text_excerpt=_excerpt(version.text or str(normalized.get("text") or "")),
                published_at=publication_at(raw),
                collected_at=raw.collected_at,
                source_name=(source.name if source else None),
                identity=(source.identity if source else "unknown"),
                metrics=None,
                cover=media[0] if isinstance(media, list) and media else None,
                preview_mode=(
                    "full"
                    if (version.text or str(normalized.get("text") or "")).strip()
                    else ("partial" if media else "external_only")
                ),
                matched_keywords=matched_user_keywords,
                community=(getattr(raw, "community", None) or DEFAULT_COMMUNITY),
            )
        )
    await mark_subtitles(session, items)
    return PublicContentList(items=items, total=total, new_today=new_today)


def _excerpt(text: str) -> str | None:
    text = (text or "").strip()
    if not text:
        return None
    if "<" in text and ">" in text:
        import bleach

        text = bleach.clean(text, tags=[], strip=True).strip()
    return text[:140] + ("…" if len(text) > 140 else "")

