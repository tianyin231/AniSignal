"""账号中心自然语言「语义意图过滤」API：CRUD、近 7 天试跑预览、命中流与不相关自校准。"""

from __future__ import annotations

import time
from collections import deque
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_current_user
from app.api.deps import delete_owned_record
from app.clock import utcnow
from app.communities import COMMUNITIES, get_community
from app.db import get_session
from app.models.content import ContentBrief, ContentReview, ContentVersion, RawContent
from app.models.intent import UserIntent, UserIntentMatch
from app.models.source import Source
from app.models.user import User
from app.services.ai import ai_available, check_ai_budget, get_ai_config
from app.services.intent_filter import (
    DEFAULT_DAILY_PUSH_LIMIT,
    IDENTITY_SCOPES,
    INTENT_TASK,
    MAX_INTENTS_PER_USER,
    SENSITIVITY_THRESHOLDS,
    backfill_intent_matches,
    compile_intent,
    list_user_bot_targets,
    normalize_compiled_spec,
    preview_intent,
    record_intent_negative_example,
    remove_intent_negative_example,
    validate_user_bot_target_ids,
)
from app.services.notifications import _plain, _safe_url

router = APIRouter(
    prefix="/api/account/intents",
    dependencies=[Depends(get_current_user)],
    tags=["account-intents"],
)

_PREVIEW_BUCKETS: dict[int, deque[float]] = {}
_PREVIEW_WINDOW_SECONDS = 60.0
_PREVIEW_MAX_PER_WINDOW = 6


class IntentPreviewIn(BaseModel):
    prompt: str = Field(min_length=4, max_length=500)
    communities: list[str] = Field(default_factory=list)
    identity_scope: str = Field(default="all", max_length=16)
    sensitivity: str = Field(default="balanced", max_length=16)
    compiled_override: dict | None = None
    days: int = Field(default=7, ge=1, le=14)


class IntentCreateIn(BaseModel):
    name: str | None = Field(default=None, max_length=64)
    prompt: str = Field(min_length=4, max_length=500)
    communities: list[str] = Field(default_factory=list)
    identity_scope: str = Field(default="all", max_length=16)
    sensitivity: str = Field(default="balanced", max_length=16)
    compiled_spec: dict | None = None
    enabled: bool = True
    push_enabled: bool = True
    bot_target_ids: list[int] = Field(default_factory=list)
    daily_push_limit: int = Field(default=DEFAULT_DAILY_PUSH_LIMIT, ge=1, le=20)
    backfill_24h: bool = True


class IntentUpdateIn(BaseModel):
    name: str | None = Field(default=None, max_length=64)
    prompt: str | None = Field(default=None, min_length=4, max_length=500)
    communities: list[str] | None = None
    identity_scope: str | None = Field(default=None, max_length=16)
    sensitivity: str | None = Field(default=None, max_length=16)
    compiled_spec: dict | None = None
    enabled: bool | None = None
    push_enabled: bool | None = None
    bot_target_ids: list[int] | None = None
    daily_push_limit: int | None = Field(default=None, ge=1, le=20)
    clear_negative_examples: bool = False


def _enforce_preview_rate_limit(user_id: int) -> None:
    now_mono = time.monotonic()
    bucket = _PREVIEW_BUCKETS.setdefault(user_id, deque())
    while bucket and now_mono - bucket[0] >= _PREVIEW_WINDOW_SECONDS:
        bucket.popleft()
    if len(bucket) >= _PREVIEW_MAX_PER_WINDOW:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "预览过于频繁，请稍候 1 分钟再试",
        )
    bucket.append(now_mono)


def _validate_scope(communities: list[str], identity_scope: str, sensitivity: str) -> tuple[list[str], str, str]:
    clean_comms = list(dict.fromkeys(c.strip() for c in communities if isinstance(c, str) and c.strip()))
    if any(c not in COMMUNITIES for c in clean_comms):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请选择有效分区")
    scope = (identity_scope or "all").strip().lower()
    if scope not in IDENTITY_SCOPES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "信源范围仅支持全部或仅官方")
    sens = (sensitivity or "balanced").strip().lower()
    if sens not in SENSITIVITY_THRESHOLDS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "灵敏度仅支持严格、平衡或宽松")
    return clean_comms, scope, sens


def _intent_view(
    intent: UserIntent,
    *,
    count_7d: int = 0,
    count_total: int = 0,
) -> dict:
    return {
        "id": intent.id,
        "name": intent.name,
        "prompt": intent.prompt,
        "communities": intent.communities or [],
        "identity_scope": intent.identity_scope,
        "sensitivity": intent.sensitivity,
        "compiled_spec": intent.compiled_spec or {},
        "negative_examples": intent.negative_examples or [],
        "enabled": bool(intent.enabled),
        "push_enabled": bool(intent.push_enabled),
        "bot_target_ids": [int(tid) for tid in (intent.bot_target_ids or []) if isinstance(tid, int)],
        "daily_push_limit": int(intent.daily_push_limit or DEFAULT_DAILY_PUSH_LIMIT),
        "last_evaluated_at": intent.last_evaluated_at,
        "last_matched_at": intent.last_matched_at,
        "created_at": intent.created_at,
        "updated_at": intent.updated_at,
        "match_count_7d": count_7d,
        "match_count_total": count_total,
    }


@router.get("")
async def list_intents(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    rows = list(
        await session.scalars(
            select(UserIntent)
            .where(UserIntent.user_id == user.id)
            .order_by(UserIntent.id.desc())
        )
    )
    intent_ids = [r.id for r in rows]
    total_counts: dict[int, int] = {}
    recent_counts: dict[int, int] = {}
    if intent_ids:
        since_7d = utcnow() - timedelta(days=7)
        for intent_id, cnt in (
            await session.execute(
                select(UserIntentMatch.intent_id, func.count(UserIntentMatch.id))
                .join(RawContent, RawContent.id == UserIntentMatch.raw_content_id)
                .where(
                    UserIntentMatch.intent_id.in_(intent_ids),
                    UserIntentMatch.dismissed.is_(False),
                    UserIntentMatch.verdict == "strong",
                    RawContent.hidden.is_(False),
                )
                .group_by(UserIntentMatch.intent_id)
            )
        ).all():
            total_counts[intent_id] = int(cnt or 0)
        for intent_id, cnt in (
            await session.execute(
                select(UserIntentMatch.intent_id, func.count(UserIntentMatch.id))
                .join(RawContent, RawContent.id == UserIntentMatch.raw_content_id)
                .where(
                    UserIntentMatch.intent_id.in_(intent_ids),
                    UserIntentMatch.dismissed.is_(False),
                    UserIntentMatch.verdict == "strong",
                    UserIntentMatch.created_at >= since_7d,
                    RawContent.hidden.is_(False),
                )
                .group_by(UserIntentMatch.intent_id)
            )
        ).all():
            recent_counts[intent_id] = int(cnt or 0)

    cfg = await get_ai_config(session, task=INTENT_TASK)
    has_ai = ai_available(cfg) and await check_ai_budget(session, cfg)
    bot_targets = await list_user_bot_targets(session, user.id)
    return {
        "items": [
            _intent_view(
                r,
                count_7d=recent_counts.get(r.id, 0),
                count_total=total_counts.get(r.id, 0),
            )
            for r in rows
        ],
        "used": len(rows),
        "max_intents": MAX_INTENTS_PER_USER,
        "ai_available": has_ai,
        "can_create": bool(user.is_verified),
        "bot_targets": bot_targets,
    }


@router.post("/preview")
async def preview_my_intent(
    body: IntentPreviewIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """保存前试跑近 7 天真实全站内容，帮助用户即时校准意图与灵敏度。"""
    if not user.is_verified:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "请先完成邮箱验证后再预览匹配效果")
    prompt = body.prompt.strip()
    if len(prompt) < 4:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请用至少 4 个字描述想关注的内容")
    communities, scope, sens = _validate_scope(body.communities, body.identity_scope, body.sensitivity)
    _enforce_preview_rate_limit(user.id)
    return await preview_intent(
        session,
        user,
        prompt=prompt,
        communities=communities,
        identity_scope=scope,
        sensitivity=sens,
        compiled_override=body.compiled_override,
        days=body.days,
    )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_intent(
    body: IntentCreateIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    if not user.is_verified:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "请先完成邮箱验证后再创建语义意图")
    prompt = body.prompt.strip()
    if len(prompt) < 4:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请用至少 4 个字描述想关注的内容")
    communities, scope, sens = _validate_scope(body.communities, body.identity_scope, body.sensitivity)
    try:
        bot_target_ids = await validate_user_bot_target_ids(session, user.id, body.bot_target_ids)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    existing_count = (
        await session.scalar(select(func.count(UserIntent.id)).where(UserIntent.user_id == user.id)) or 0
    )
    if existing_count >= MAX_INTENTS_PER_USER:
        raise HTTPException(status.HTTP_409_CONFLICT, f"每个账号最多创建 {MAX_INTENTS_PER_USER} 个语义意图")

    if body.compiled_spec is not None:
        compiled = normalize_compiled_spec(body.compiled_spec, fallback_prompt=prompt)
    else:
        compiled = await compile_intent(
            session,
            prompt=prompt,
            communities=communities,
            identity_scope=scope,
            ref_id=user.id,
        )

    clean_name = (body.name or "").strip()[:64] or compiled["summary"][:64] or "自定义语义意图"
    latest_raw_id = await session.scalar(select(func.max(RawContent.id))) or 0

    intent = UserIntent(
        user_id=user.id,
        name=clean_name,
        prompt=prompt,
        communities=communities,
        identity_scope=scope,
        sensitivity=sens,
        compiled_spec=compiled,
        negative_examples=[],
        enabled=bool(body.enabled),
        push_enabled=bool(body.push_enabled),
        bot_target_ids=bot_target_ids,
        daily_push_limit=int(body.daily_push_limit),
        cursor_content_id=latest_raw_id,
    )
    session.add(intent)
    await session.flush()

    backfilled = 0
    if body.backfill_24h and intent.enabled:
        backfilled = await backfill_intent_matches(session, user, intent, hours=24)

    await session.commit()
    await session.refresh(intent)
    return _intent_view(intent, count_7d=backfilled, count_total=backfilled)


@router.patch("/{intent_id}")
async def update_intent(
    intent_id: int,
    body: IntentUpdateIn,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    intent = await session.get(UserIntent, intent_id)
    if intent is None or intent.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "语义意图不存在")

    communities = intent.communities or [] if body.communities is None else body.communities
    scope = intent.identity_scope if body.identity_scope is None else body.identity_scope
    sens = intent.sensitivity if body.sensitivity is None else body.sensitivity
    clean_comms, clean_scope, clean_sens = _validate_scope(communities, scope, sens)

    prompt_changed = False
    if body.prompt is not None:
        cleaned_prompt = body.prompt.strip()
        if len(cleaned_prompt) < 4:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "请用至少 4 个字描述想关注的内容")
        prompt_changed = cleaned_prompt != intent.prompt
        intent.prompt = cleaned_prompt

    intent.communities = clean_comms
    intent.identity_scope = clean_scope
    intent.sensitivity = clean_sens

    if body.compiled_spec is not None:
        intent.compiled_spec = normalize_compiled_spec(body.compiled_spec, fallback_prompt=intent.prompt)
    elif prompt_changed:
        intent.compiled_spec = await compile_intent(
            session,
            prompt=intent.prompt,
            communities=clean_comms,
            identity_scope=clean_scope,
            ref_id=intent.id,
        )

    if body.name is not None:
        cleaned_name = body.name.strip()[:64]
        if not cleaned_name:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "名称不能为空")
        intent.name = cleaned_name
    if body.enabled is not None:
        was_disabled = not intent.enabled
        intent.enabled = bool(body.enabled)
        if was_disabled and intent.enabled:
            # 重新启用时对齐到当前最新内容，避免补推停用期间的历史堆积
            intent.cursor_content_id = await session.scalar(select(func.max(RawContent.id))) or 0
    if body.push_enabled is not None:
        intent.push_enabled = bool(body.push_enabled)
    if body.bot_target_ids is not None:
        try:
            intent.bot_target_ids = await validate_user_bot_target_ids(session, user.id, body.bot_target_ids)
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    if body.daily_push_limit is not None:
        intent.daily_push_limit = int(body.daily_push_limit)
    if body.clear_negative_examples:
        intent.negative_examples = []

    await session.commit()
    await session.refresh(intent)
    return _intent_view(intent)


@router.delete("/{intent_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_intent(
    intent_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    intent = await session.get(UserIntent, intent_id)
    if intent is None or intent.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "语义意图不存在")
    await session.execute(delete(UserIntentMatch).where(UserIntentMatch.intent_id == intent_id))
    await delete_owned_record(session, UserIntent, intent_id, user.id, "语义意图不存在")


@router.get("/matches")
async def list_intent_matches(
    intent_id: int | None = Query(default=None),
    include_weak: bool = Query(default=False),
    include_dismissed: bool = Query(default=False),
    limit: int = Query(default=30, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """查询当前账号的语义意图命中流（全量过滤已隐藏内容）。"""
    conditions = [
        UserIntentMatch.user_id == user.id,
        RawContent.hidden.is_(False),
    ]
    if intent_id is not None:
        owned = await session.get(UserIntent, intent_id)
        if owned is None or owned.user_id != user.id:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "语义意图不存在")
        conditions.append(UserIntentMatch.intent_id == intent_id)
    if not include_weak:
        conditions.append(UserIntentMatch.verdict == "strong")
    if not include_dismissed:
        conditions.append(UserIntentMatch.dismissed.is_(False))

    total = (
        await session.scalar(
            select(func.count(UserIntentMatch.id))
            .join(RawContent, RawContent.id == UserIntentMatch.raw_content_id)
            .where(*conditions)
        )
        or 0
    )

    stmt = (
        select(
            UserIntentMatch,
            UserIntent.name.label("intent_name"),
            RawContent.community,
            RawContent.platform,
            RawContent.content_type,
            RawContent.url,
            RawContent.published_at,
            RawContent.collected_at,
            ContentVersion.title,
            func.substr(ContentVersion.text, 1, 320).label("text_head"),
            Source.name.label("source_name"),
            Source.identity.label("source_identity"),
            ContentReview.news.label("review_news"),
            ContentBrief.headline.label("brief_headline"),
            ContentBrief.summary.label("brief_summary"),
        )
        .join(UserIntent, UserIntent.id == UserIntentMatch.intent_id)
        .join(RawContent, RawContent.id == UserIntentMatch.raw_content_id)
        .join(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
        .outerjoin(Source, Source.id == RawContent.source_id)
        .outerjoin(ContentReview, ContentReview.raw_content_id == RawContent.id)
        .outerjoin(ContentBrief, ContentBrief.raw_content_id == RawContent.id)
        .where(*conditions)
        .order_by(UserIntentMatch.created_at.desc(), UserIntentMatch.id.desc())
        .limit(limit)
        .offset(offset)
    )
    rows = (await session.execute(stmt)).all()
    items = []
    for row in rows:
        match: UserIntentMatch = row[0]
        summary = ""
        if isinstance(row.review_news, dict):
            summary = _plain(str(row.review_news.get("summary") or row.review_news.get("headline") or ""))
        if not summary and row.brief_summary:
            summary = _plain(row.brief_summary)
        if not summary:
            summary = _plain(row.text_head or "")
        meta = get_community(row.community)
        items.append({
            "id": match.id,
            "intent_id": match.intent_id,
            "intent_name": row.intent_name,
            "raw_content_id": match.raw_content_id,
            "verdict": match.verdict,
            "confidence": match.confidence,
            "reason": match.reason,
            "evidence_quote": match.evidence_quote,
            "matched_by": match.matched_by,
            "dismissed": bool(match.dismissed),
            "notified_at": match.notified_at,
            "matched_at": match.created_at,
            "community": row.community,
            "community_label": meta.label,
            "platform": row.platform,
            "content_type": row.content_type,
            "identity": row.source_identity or "community",
            "source_name": _plain(row.source_name or "") or row.platform,
            "title": _plain(row.title or "") or f"内容 #{match.raw_content_id}",
            "summary": summary[:220],
            "url": _safe_url(row.url),
            "published_at": row.published_at or row.collected_at,
            "collected_at": row.collected_at,
        })

    return {
        "items": items,
        "total": total,
        "has_more": offset + len(items) < total,
    }


@router.post("/matches/{match_id}/dismiss")
async def dismiss_intent_match(
    match_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """一键标记不相关：隐藏该命中并将条目摘要写入对应意图的负样本库，供后续判定自校准。"""
    match = await session.get(UserIntentMatch, match_id)
    if match is None or match.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "命中记录不存在")
    intent = await session.get(UserIntent, match.intent_id)
    match.dismissed = True
    if intent is not None and intent.user_id == user.id:
        await record_intent_negative_example(session, intent, match.raw_content_id)
    await session.commit()
    return {
        "ok": True,
        "dismissed": True,
        "negative_examples_count": len(intent.negative_examples or []) if intent is not None else 0,
    }


@router.post("/matches/{match_id}/restore")
async def restore_intent_match(
    match_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """撤销「不相关」标记，恢复展示并同步移出负样本库。"""
    match = await session.get(UserIntentMatch, match_id)
    if match is None or match.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "命中记录不存在")
    intent = await session.get(UserIntent, match.intent_id)
    match.dismissed = False
    if intent is not None and intent.user_id == user.id:
        await remove_intent_negative_example(intent, match.raw_content_id)
    await session.commit()
    return {
        "ok": True,
        "dismissed": False,
        "negative_examples_count": len(intent.negative_examples or []) if intent is not None else 0,
    }
