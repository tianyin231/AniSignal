"""账号中心定制监控 API：自建 B站/RSS/YouTube/Steam/网页/GitHub/小黑盒监控源与解析预览。"""

import logging
import re
import time
from collections import deque
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import get_current_user
from app.api.deps import delete_owned_record, get_queue
from app.clock import utcnow
from app.db import get_session
from app.models.custom_feed import CustomFeed, CustomFeedSource
from app.models.user import User
from app.services.queue import BaseQueue
from app.services.custom_feeds import WEB_RULE_ERROR
from app.services.xiaoheihe import (
    XIAOHEIHE_ACCOUNT_KIND,
    XIAOHEIHE_INTERVAL_MINUTES,
    XIAOHEIHE_KEY,
    XIAOHEIHE_KEYWORD_KIND,
    XIAOHEIHE_KIND,
    xiaoheihe_capabilities,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/account",
    dependencies=[Depends(get_current_user)],
    tags=["account-custom-feeds"],
)

_KIND_DEFAULT_PLATFORM = {
    "uid": "bilibili",
    "keyword": "bilibili",
    "feed": "rss",
    "channel_rss": "youtube",
    "steam_app": "steam",
    "page_watch": "web_page",
    "list_watch": "web_page",
    "gh_releases": "github",
    "hot_posts": "xiaoheihe",
    XIAOHEIHE_ACCOUNT_KIND: XIAOHEIHE_KEY,
    XIAOHEIHE_KEYWORD_KIND: XIAOHEIHE_KEY,
}
_YT_CHANNEL_RE = re.compile(r"^(?:UC[A-Za-z0-9_-]{20,30}|@[A-Za-z0-9._-]{3,30})$")
_HTTP_URL_RE = re.compile(r"^https?://[^\s]{1,247}$")
_WEB_PREVIEW_BUCKETS: dict[int, deque[float]] = {}
_WEB_PREVIEW_WINDOW_SECONDS = 60.0
_WEB_PREVIEW_MAX_PER_WINDOW = 10


def _normalize_youtube_channel(raw: str) -> str:
    from app.schemas.api import normalize_youtube_channel_input

    return normalize_youtube_channel_input(raw)


def _validate_custom_target(kind: str, target: str) -> str:
    if kind == "hot_posts" and target != "hot":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请选择小黑盒热帖")
    if kind == XIAOHEIHE_ACCOUNT_KIND:
        from app.parsers.xiaoheihe import account_target

        try:
            return account_target(target)
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    if kind == XIAOHEIHE_KEYWORD_KIND:
        if len(target) > 64 or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in target):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "小黑盒关键词需为 1 至 64 字且不含控制字符")
        return target
    if kind == "uid":
        if not target.isdigit():
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "UID 只能是数字")
        return target
    if kind == "channel_rss":
        chan = _normalize_youtube_channel(target)
        if not _YT_CHANNEL_RE.fullmatch(chan):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "请填写 YouTube 频道链接、@handle 或以 UC 开头的频道 ID")
        return chan
    if kind == "steam_app":
        from app.parsers.steam import extract_app_id

        try:
            return extract_app_id(target)
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    if kind in {"page_watch", "list_watch"}:
        if not _HTTP_URL_RE.fullmatch(target) or any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in target):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "请填写公开的 http(s) 网页地址")
        return target
    if kind == "gh_releases":
        from app.collectors.github import normalize_github_repo

        try:
            return normalize_github_repo(target)
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    return target


async def _resolve_custom_target(session: AsyncSession, kind: str, target: str) -> str:
    """创建或修改时将分享标识解析成平台的稳定账号 ID。"""
    if kind == XIAOHEIHE_ACCOUNT_KIND and not target.isdecimal():
        from app.collectors.base import CollectorError
        from app.collectors.xiaoheihe import resolve_account_uid

        try:
            return await resolve_account_uid(target, session=session)
        except CollectorError:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "暂时无法解析小黑盒主页，请稍后重试或填写数字 UID") from None
    if kind != "channel_rss" or not target.startswith("@"):
        return target
    from app.collectors.base import CollectorError
    from app.collectors.youtube_rss import resolve_youtube_handle

    try:
        return await resolve_youtube_handle(session, target)
    except CollectorError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None


async def _ensure_safe_custom_target(kind: str, target: str) -> None:
    if kind == "feed":
        from app.collectors.base import CollectorError
        from app.collectors.rss import public_feed_url

        try:
            await public_feed_url(target)
        except CollectorError as exc:
            from app.services.collect_errors import user_facing_error

            # 普通用户看不到也改不了服务端配置，提示里不带解析地址和环境变量名。
            raise HTTPException(status.HTTP_400_BAD_REQUEST, user_facing_error("rss", str(exc))) from exc
    elif kind in {"page_watch", "list_watch"}:
        from app.collectors.base import CollectorError
        from app.collectors.web_page import public_web_url

        try:
            await public_web_url(target)
        except CollectorError as exc:
            from app.services.collect_errors import user_facing_error

            raise HTTPException(status.HTTP_400_BAD_REQUEST, user_facing_error("web_page", str(exc))) from exc


def _parse_custom_min_views(min_views):
    if min_views is None:
        return None
    try:
        parsed_views = int(min_views)
        if isinstance(min_views, bool) or (isinstance(min_views, float) and min_views != parsed_views):
            raise ValueError
        if not 0 <= parsed_views <= 10_000_000:
            raise ValueError
        return parsed_views
    except (TypeError, ValueError, OverflowError):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "播放量门槛需为 0 至 10000000 的整数") from None


def _validate_custom_filters(filters, effective_kind: str) -> dict | None:
    if filters is None:
        return None
    is_web = effective_kind in {"page_watch", "list_watch"}
    is_git_rel = effective_kind == "gh_releases"
    if is_web:
        allowed_keys = {"include", "exclude", "intent_prompt", "selector", "exclude_selector", "link_pattern", "ignore_patterns"}
    elif is_git_rel:
        allowed_keys = {"include", "exclude", "intent_prompt", "include_prerelease"}
    else:
        allowed_keys = {"include", "exclude", "intent_prompt"}
    if effective_kind == "page_watch":
        allowed_keys.update({"alert_when", "alert_terms"})
    if not isinstance(filters, dict) or (set(filters) - allowed_keys):
        raise HTTPException(400, "筛选规则包含不支持的配置项")
    cleaned_filters: dict = {}
    if "alert_when" in filters or "alert_terms" in filters:
        if filters.get("alert_when") not in ("appears", "disappears") or not filters.get("alert_terms"):
            raise HTTPException(400, "请选择提醒条件并填写关键词")
        cleaned_filters["alert_when"] = filters["alert_when"]
    for kw_key in ("include", "exclude", "alert_terms"):
        if kw_key in filters:
            values = filters[kw_key]
            if (
                not isinstance(values, list)
                or len(values) > 10
                or any(not isinstance(term, str) or not 1 <= len(term.strip()) <= 64 for term in values)
            ):
                raise HTTPException(400, "每组最多 10 个关键词，每个 1 至 64 字")
            cleaned_filters[kw_key] = list(dict.fromkeys(term.strip() for term in values))
    if "intent_prompt" in filters and filters["intent_prompt"] is not None:
        raw_prompt = filters["intent_prompt"]
        if not isinstance(raw_prompt, str):
            raise HTTPException(400, "语义过滤条件必须是文本")
        trimmed_prompt = raw_prompt.strip()
        if trimmed_prompt:
            if not 4 <= len(trimmed_prompt) <= 300:
                raise HTTPException(400, "语义过滤条件需为 4 至 300 字")
            cleaned_filters["intent_prompt"] = trimmed_prompt
    if is_web:
        from app.services.web_parser import WebParseError, normalize_web_config

        web_raw = {k: filters[k] for k in ("selector", "exclude_selector", "link_pattern", "ignore_patterns") if k in filters and filters[k]}
        if web_raw:
            try:
                cleaned_filters.update(normalize_web_config(web_raw))
            except WebParseError as exc:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    if is_git_rel and "include_prerelease" in filters and filters["include_prerelease"] is not None:
        from app.collectors.github import normalize_repo_config

        cleaned_filters.update(
            normalize_repo_config({"include_prerelease": filters["include_prerelease"]}, target_type=effective_kind)
        )
    return cleaned_filters


def _validate_custom_payload(body: dict, *, partial: bool = False, default_kind: str = "") -> dict:
    from app.services.custom_feeds import CUSTOM_SPECS

    kind = str(body.get("kind") or "").strip()
    if kind and kind not in _KIND_DEFAULT_PLATFORM:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "不支持的监控类型")
    effective_kind = kind or default_kind
    raw_platform = body.get("platform")
    platform = str(raw_platform).strip() if raw_platform is not None else (_KIND_DEFAULT_PLATFORM.get(kind, "bilibili") if not partial else "")
    if kind and platform and (platform, kind) not in CUSTOM_SPECS:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"不支持的平台与监控类型组合：{platform}/{kind}")
    if not kind and platform and platform not in _KIND_DEFAULT_PLATFORM.values():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "不支持的监控平台")
    name = str(body.get("name") or "").strip()
    if ("name" in body or not partial) and not 1 <= len(name) <= 64:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "监控名称需为 1 至 64 字")
    target = str(body.get("target_value") or "").strip()
    if effective_kind and target:
        target = _validate_custom_target(effective_kind, target)
    max_target_len = 255 if effective_kind in {"feed", "page_watch", "list_watch"} else 128
    if ("target_value" in body or not partial) and not 1 <= len(target) <= max_target_len:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"监控目标需为 1 至 {max_target_len} 字")
    min_views = _parse_custom_min_views(body.get("min_views"))
    interval = body.get("interval_minutes")
    if interval is not None and (type(interval) is not int or not 1 <= interval <= 1440):
        raise HTTPException(400, "采集周期需为 1 至 1440 分钟的整数")
    filters = _validate_custom_filters(body.get("filters"), effective_kind)
    return {
        "name": name,
        "kind": kind,
        "platform": platform,
        "target_value": target,
        "min_views": min_views,
        "push_enabled": body.get("push_enabled"),
        "is_public": body.get("is_public"),
        "enabled": body.get("enabled"),
        "interval_minutes": interval,
        "filters": filters,
    }


@router.get("/custom-feeds")
async def my_custom_feeds(
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """我的定制监控（公开与私有全部返回，仅本人可见）。"""
    from app.services.collect_errors import user_facing_error
    from app.services.custom_feeds import count_feed_items

    feeds = list(
        (
            await session.execute(
                select(CustomFeed)
                .where(CustomFeed.user_id == user.id)
                .order_by(CustomFeed.id.desc())
            )
        ).scalars()
    )
    counts = await count_feed_items(session, [f.id for f in feeds])
    source_ids = {f.source_id for f in feeds if f.source_id}
    errors = dict((await session.execute(
        select(CustomFeedSource.id, CustomFeedSource.last_error).where(CustomFeedSource.id.in_(source_ids))
    )).all()) if source_ids else {}
    return [
        {
            "id": f.id,
            "name": f.name,
            "kind": f.kind,
            "platform": f.platform,
            "target_value": f.target_value,
            "min_views": f.min_views,
            "push_enabled": f.push_enabled,
            "is_public": f.is_public,
            "enabled": f.enabled,
            "status": f.status,
            "item_count": counts.get(f.id, 0),
            "last_collected_at": f.last_collected_at,
            # 只给友好文案，不回显上游 URL 或服务端配置项。
            "last_error": user_facing_error(f.platform, errors.get(f.source_id)) or f.rule_error,
            "interval_minutes": f.interval_minutes,
            "filters": {k: v for k, v in (f.filters or {}).items() if not str(k).startswith("_")},
            "created_at": f.created_at,
        }
        for f in feeds
    ]


@router.get("/custom-quota")
async def custom_quota(user: User = Depends(get_current_user), session: AsyncSession = Depends(get_session)):
    from app.services.custom_policy import user_quota

    xhh = await xiaoheihe_capabilities(session)
    return {
        **(await user_quota(session, user.id)),
        "notification_channels": ["email", "astrbot"],
        "planned_channels": [],
        "astrbot_requires_authorized_binding": True,
        "xiaoheihe_keyword_enabled": xhh["keyword_enabled"],
        "xiaoheihe_hot_enabled": xhh["hot_enabled"],
    }


@router.post("/custom-feeds", status_code=status.HTTP_201_CREATED)
async def create_custom_feed(
    body: dict,
    user: User = Depends(get_current_user),
    queue: BaseQueue = Depends(get_queue),
    session: AsyncSession = Depends(get_session),
):
    """新建定制监控；额度与最短周期由账号公测配置决定。"""
    payload = _validate_custom_payload(body)
    if not payload["name"] or not payload["kind"] or not payload["target_value"]:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "名称、监控类型与目标均不能为空")
    if payload["kind"] in {XIAOHEIHE_KEYWORD_KIND, XIAOHEIHE_KIND}:
        caps = await xiaoheihe_capabilities(session)
        if payload["kind"] == XIAOHEIHE_KEYWORD_KIND and not caps["keyword_enabled"]:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "管理员尚未配置小黑盒关键词采集网关")
        if payload["kind"] == XIAOHEIHE_KIND and not caps["hot_enabled"]:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "管理员尚未配置小黑盒热帖采集源")
    await _ensure_safe_custom_target(payload["kind"], payload["target_value"])
    payload["target_value"] = await _resolve_custom_target(session, payload["kind"], payload["target_value"])
    from app.services.custom_policy import check_admission, request_interval, shared_source, user_quota

    quota = await user_quota(session, user.id)
    interval = payload["interval_minutes"] or (
        XIAOHEIHE_INTERVAL_MINUTES if payload["kind"] == XIAOHEIHE_KIND else quota["min_interval_minutes"]
    )
    await check_admission(session, user.id, payload["platform"], payload["kind"], payload["target_value"], interval)
    if payload["platform"] == XIAOHEIHE_KEY and await session.scalar(select(CustomFeed.id).where(
        CustomFeed.user_id == user.id, CustomFeed.platform == XIAOHEIHE_KEY,
        CustomFeed.kind == payload["kind"], CustomFeed.target_value == payload["target_value"],
    ).limit(1)):
        messages = {
            XIAOHEIHE_ACCOUNT_KIND: "已监控该小黑盒账号",
            XIAOHEIHE_KEYWORD_KIND: "已监控该小黑盒关键词",
            XIAOHEIHE_KIND: "已关注小黑盒热帖",
        }
        raise HTTPException(status.HTTP_409_CONFLICT, messages.get(payload["kind"], "已创建相同的小黑盒监控"))
    source = await shared_source(session, payload["platform"], payload["kind"], payload["target_value"])
    request_interval(source, interval)
    if payload["platform"] in {"web_page", "github"} and source.last_error in (None, WEB_RULE_ERROR):
        source.next_run_at = None
    feed = CustomFeed(
        user_id=user.id,
        name=payload["name"],
        kind=payload["kind"],
        platform=payload["platform"] or _KIND_DEFAULT_PLATFORM[payload["kind"]],
        target_value=payload["target_value"],
        min_views=(payload["min_views"] or 0) if payload["kind"] in {"keyword", XIAOHEIHE_KEYWORD_KIND} else 0,
        push_enabled=bool(payload["push_enabled"]),
        is_public=bool(payload["is_public"]),
        source_id=source.id,
        interval_minutes=interval,
        filters=payload["filters"] or {},
    )
    session.add(feed)
    await session.commit()
    try:
        await queue.enqueue_custom_sweep()
    except Exception:  # noqa: BLE001 - 队列暂不可用不阻断入库，下轮轮询自动补采
        logger.debug("enqueue_custom_sweep skipped after create", exc_info=True)
    return {"id": feed.id, "name": feed.name}


async def _reset_source_schedule_if_healthy(
    session: AsyncSession, source_id: int | None, *, rule_changed: bool = False,
) -> None:
    if not source_id:
        return
    source = await session.get(CustomFeedSource, source_id)
    if source and (not source.last_error or (rule_changed and source.last_error == WEB_RULE_ERROR)):
        source.next_run_at = None


@router.patch("/custom-feeds/{feed_id}")
async def update_custom_feed(
    feed_id: int,
    body: dict,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    feed = await session.get(CustomFeed, feed_id)
    if feed is None or feed.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "监控不存在")
    payload = _validate_custom_payload(body, partial=True, default_kind=feed.kind)
    if ("kind" in body and payload["kind"] != feed.kind) or (
        "platform" in body and payload["platform"] != feed.platform
    ):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "监控类型与平台创建后不可修改")
    from app.services.custom_policy import check_admission, request_interval, shared_source

    if payload["target_value"]:
        await _ensure_safe_custom_target(feed.kind, payload["target_value"])
        payload["target_value"] = await _resolve_custom_target(session, feed.kind, payload["target_value"])
    if payload["target_value"] or payload["interval_minutes"] is not None or payload["enabled"] is True:
        await check_admission(
            session, user.id, feed.platform, feed.kind,
            payload["target_value"] or feed.target_value,
            payload["interval_minutes"] or feed.interval_minutes,
            exclude_id=feed.id,
        )
    if payload["name"]:
        feed.name = payload["name"]
    if payload["target_value"] and payload["target_value"] != feed.target_value:
        # 已采集历史保留，新的目标从下一次调度开始生效。
        feed.target_value = payload["target_value"]
        feed.source_id = (await shared_source(session, feed.platform, feed.kind, feed.target_value)).id
        feed.last_collected_at = None
        feed.page_cursor = None
        feed.rule_error = None
        feed.next_run_at = None
    if payload["min_views"] is not None and payload["min_views"] != feed.min_views:
        feed.min_views = payload["min_views"]
        feed.next_run_at = None
    if payload["push_enabled"] is not None:
        feed.push_enabled = bool(payload["push_enabled"])
    if payload["is_public"] is not None:
        feed.is_public = bool(payload["is_public"])
    if payload["enabled"] is not None:
        feed.enabled = bool(payload["enabled"])
        feed.next_run_at = None  # 重新启用立即调度
    if payload["filters"] is not None:
        next_filters = dict(payload["filters"])
        old_filters = feed.filters or {}
        if (
            next_filters.get("intent_prompt")
            and next_filters.get("intent_prompt") == old_filters.get("_compiled_prompt")
            and isinstance(old_filters.get("_compiled_intent"), dict)
        ):
            next_filters["_compiled_prompt"] = old_filters["_compiled_prompt"]
            next_filters["_compiled_intent"] = old_filters["_compiled_intent"]
        rule_changed = feed.platform == "web_page" and any(
            next_filters.get(k) != old_filters.get(k)
            for k in ("selector", "exclude_selector", "link_pattern", "ignore_patterns")
        )
        if rule_changed:
            feed.page_cursor = None
            feed.last_collected_at = None
            feed.rule_error = None
        feed.filters = next_filters
        feed.next_run_at = None
        if feed.platform in {"web_page", "github"}:
            await _reset_source_schedule_if_healthy(session, feed.source_id, rule_changed=rule_changed)
    if payload["interval_minutes"] is not None:
        feed.interval_minutes = payload["interval_minutes"]
        feed.next_run_at = None
        if feed.kind != XIAOHEIHE_KIND:
            await _reset_source_schedule_if_healthy(session, feed.source_id)
    if feed.source_id and (payload["target_value"] or payload["enabled"] is True):
        source = await session.get(CustomFeedSource, feed.source_id)
        request_interval(source, feed.interval_minutes)
        if feed.platform in {"web_page", "github"}:
            await _reset_source_schedule_if_healthy(session, feed.source_id, rule_changed=True)
    await session.commit()
    return {"id": feed.id, "updated": True, "target_value": feed.target_value}


@router.post("/custom-feeds/{feed_id}/collect", status_code=status.HTTP_202_ACCEPTED)
async def collect_my_custom_feed_now(
    feed_id: int,
    user: User = Depends(get_current_user),
    queue: BaseQueue = Depends(get_queue),
    session: AsyncSession = Depends(get_session),
):
    """用户手动触发一次定制监控采集（5 分钟冷却保护）。"""
    feed = await session.get(CustomFeed, feed_id)
    if feed is None or feed.user_id != user.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "监控不存在")
    if feed.status != "active" or not feed.enabled:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "监控处于暂停或停用状态，请先恢复后再抓取")
    now = utcnow()
    if feed.last_collected_at and (now - feed.last_collected_at) < timedelta(minutes=5):
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "刚刚采集过，请至少间隔 5 分钟再手动刷新")
    feed.next_run_at = None
    if feed.kind != XIAOHEIHE_KIND:
        await _reset_source_schedule_if_healthy(session, feed.source_id)
    await session.commit()
    job_id = await queue.enqueue_custom_sweep()
    if job_id is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "任务队列暂时不可用")
    return {"id": feed.id, "status": "queued"}


@router.delete("/custom-feeds/{feed_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_custom_feed(
    feed_id: int,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    await delete_owned_record(session, CustomFeed, feed_id, user.id, "监控不存在")


@router.post("/web-page/preview")
async def preview_web_page_account(
    body: dict,
    user: User = Depends(get_current_user),
    session: AsyncSession = Depends(get_session),
):
    """账号中心测试网页监控解析效果（每分钟限 10 次，强制 SSRF 校验）。"""
    import httpx
    from app.collectors.base import CollectorError
    from app.collectors.web_page import WebPageCollector, preview_webpage
    from app.services.collect_errors import user_facing_error
    from app.services.collector_proxy import fetch_with_fallback
    from app.services.web_parser import WebParseError, normalize_web_config

    now = time.monotonic()
    bucket = _WEB_PREVIEW_BUCKETS.setdefault(user.id, deque())
    while bucket and now - bucket[0] > _WEB_PREVIEW_WINDOW_SECONDS:
        bucket.popleft()
    if len(bucket) >= _WEB_PREVIEW_MAX_PER_WINDOW:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, "测试解析过于频繁，请稍后再试")
    bucket.append(now)

    url = str(body.get("url") or "").strip()
    mode = str(body.get("mode") or "page_watch").strip()
    if mode not in {"page_watch", "list_watch"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "仅支持单页变更或列表新增模式")
    url = _validate_custom_target(mode, url)
    alerts = _validate_custom_filters({key: body[key] for key in ("alert_when", "alert_terms") if key in body}, mode)
    try:
        web_cfg = normalize_web_config(body.get("web_config") if isinstance(body.get("web_config"), dict) else {})
    except WebParseError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None

    collector = WebPageCollector()

    async def run():
        return await preview_webpage(url, mode=mode, web_config=web_cfg, proxy_url=collector.proxy_url,
                                     alert_terms=alerts.get("alert_terms"))

    try:
        return await fetch_with_fallback(collector, session, "web_page", run)
    except (CollectorError, WebParseError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, user_facing_error("web_page", str(exc))) from None
    except httpx.HTTPError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, user_facing_error("web_page", str(exc))) from None
