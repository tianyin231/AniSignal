"""Admin 采集目标管理：预设导入、批量操作、目标 CRUD、网页预览与手动触发采集。"""

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.admin import (
    _official_target_sources,
    _pack_communities_raw,
    _sync_official_sources,
    _unpack_communities_raw,
)
from app.api.deps import get_queue, require_admin
from app.clock import utcnow
from app.communities import COMMUNITY_OPTIONAL_QUERY_DEP, COMMUNITY_SYNC_DEP, get_community, sync_communities
from app.db import get_session
from app.models.collect_target import CollectTarget, supports_view_threshold
from app.models.product import Product
from app.models.run import CollectRun
from app.schemas.api import (
    CollectTargetCreate,
    CollectTargetOut,
    CollectTargetUpdate,
    RunTriggerOut,
    TargetBatchRequest,
    TargetImportPresetsRequest,
    WebPagePreviewRequest,
    validate_target_value,
)
from app.services.queue import BaseQueue

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin), COMMUNITY_SYNC_DEP])


@router.get("/collect-targets/presets")
async def list_target_presets(session: AsyncSession = Depends(get_session)):
    from app.seeds import preset_catalog

    await sync_communities(session)
    return {"items": preset_catalog()}


@router.post("/collect-targets/import-presets")
async def import_target_presets(body: TargetImportPresetsRequest, session: AsyncSession = Depends(get_session)):
    from app.seeds import import_preset_targets, load_preset_packs
    from app.services.settings import set_setting

    raw = await sync_communities(session)
    disabled, deleted, overrides, custom = _unpack_communities_raw(raw)
    packs = load_preset_packs()
    wanted = [c for c in (body.communities if body.communities is not None else list(packs.keys())) if c in packs]
    restored = False
    for key in wanted:
        if key in deleted or key in disabled:
            deleted.discard(key)
            disabled.discard(key)
            restored = True
    if restored:
        await set_setting(session, "communities", _pack_communities_raw(disabled, deleted, overrides, custom))
        await sync_communities(session)
    return await import_preset_targets(session, body.communities)


@router.post("/collect-targets/batch")
async def batch_targets(body: TargetBatchRequest, session: AsyncSession = Depends(get_session)):
    from app.clock import utcnow

    if not body.ids and not body.community:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请指定要操作的目标 ID 列表或分区")
    conditions = []
    if body.ids:
        conditions.append(CollectTarget.id.in_(body.ids))
    if body.community:
        conditions.append(CollectTarget.community == body.community)
    official = await _official_target_sources(session, *conditions)
    if body.action == "delete":
        res = await session.execute(delete(CollectTarget).where(*conditions))
    elif body.action == "enable":
        res = await session.execute(
            update(CollectTarget).where(*conditions).values(enabled=True, next_run_at=utcnow())
        )
    else:
        res = await session.execute(
            update(CollectTarget).where(*conditions).values(enabled=False, next_run_at=None)
        )
    await _sync_official_sources(session, official)
    await session.commit()
    return {"affected": int(res.rowcount or 0), "action": body.action}


def _x_target_value(value: str, target_type: str, interval_minutes: int) -> str:
    from app.parsers.x import normalize_account

    if target_type != "account_dynamics":
        raise HTTPException(422, "X 目前仅支持账号动态监控")
    if interval_minutes < 30:
        raise HTTPException(422, "X 账号采集间隔至少 30 分钟")
    try:
        return normalize_account(value)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _splits_by_co_terms(community: str, platform: str, tier: str, co_terms: list[str] | None) -> bool:
    return (
        get_community(community).domain == "game"
        and platform != "rss"
        and tier == "general"
        and bool(co_terms)
    )


async def _ensure_no_target_conflict(
    session: AsyncSession,
    *,
    platform: str,
    target_type: str,
    target_value: str,
    community: str,
    tier: str,
    co_terms: list[str] | None,
    exclude_id: int | None = None,
) -> None:
    await sync_communities(session)
    stmt = select(CollectTarget).where(
        CollectTarget.platform == platform,
        CollectTarget.target_type == target_type,
        CollectTarget.target_value == target_value,
    )
    if exclude_id is not None:
        stmt = stmt.where(CollectTarget.id != exclude_id)
    others = list((await session.execute(stmt)).scalars())
    if not others:
        return
    if any(row.community == community for row in others):
        raise HTTPException(status.HTTP_409_CONFLICT, "该分区下已存在相同的采集目标")
    if not (
        _splits_by_co_terms(community, platform, tier, co_terms)
        and all(_splits_by_co_terms(r.community, r.platform, r.tier, r.co_terms) for r in others)
    ):
        label = get_community(others[0].community).label
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"已在「{label}」分区采集；同一来源的内容全站只入库一次",
        )


@router.get("/collect-targets", response_model=list[CollectTargetOut])
async def list_targets(
    community: str | None = COMMUNITY_OPTIONAL_QUERY_DEP,
    session: AsyncSession = Depends(get_session),
):
    query = select(CollectTarget).order_by(CollectTarget.platform, CollectTarget.id)
    if community:
        query = query.where(CollectTarget.community == community)
    targets = list((await session.execute(query)).scalars())
    if not targets:
        return []
    target_ids = [t.id for t in targets]
    totals = dict(
        (
            await session.execute(
                select(CollectRun.target_id, func.coalesce(func.sum(CollectRun.items_new), 0))
                .where(CollectRun.target_id.in_(target_ids))
                .group_by(CollectRun.target_id)
            )
        ).all()
    )
    recent = await session.execute(
        select(CollectRun.target_id, func.count(), func.sum(CollectRun.items_fetched),
               func.sum(CollectRun.items_filtered), func.avg(CollectRun.duration_ms))
        .where(CollectRun.target_id.in_(target_ids),
               CollectRun.started_at >= utcnow() - timedelta(days=7), CollectRun.status == "success")
        .group_by(CollectRun.target_id)
    )
    product_targets = set(await session.scalars(
        select(Product.monitor_target_id).where(Product.monitor_target_id.in_(target_ids))
    ))
    diagnostics = {
        target_id: {
            "weekly_filtered_all": int(fetched) if fetched and fetched == filtered else None,
            "weekly_slow_seconds": round(duration / 1000) if duration and duration >= 20000 else None,
        }
        for target_id, runs, fetched, filtered, duration in recent if runs >= 3
    }
    return [
        CollectTargetOut.model_validate(t).model_copy(
            update={"total_items_new": int(totals[t.id]) if t.id in totals else None,
                    "product_monitor": t.id in product_targets, **diagnostics.get(t.id, {})}
        )
        for t in targets
    ]


@router.post(
    "/collect-targets", response_model=CollectTargetOut, status_code=status.HTTP_201_CREATED
)
async def create_target(
    body: CollectTargetCreate, session: AsyncSession = Depends(get_session)
):
    from app.clock import utcnow

    if body.platform == "x":
        body.target_value = _x_target_value(body.target_value, body.target_type, body.interval_minutes)
    if body.platform == "youtube":
        body.target_value = await _resolve_youtube_value(session, body.target_value)
    if body.platform == "xiaoheihe" and body.target_type == "account_dynamics" and not body.target_value.isdecimal():
        from app.collectors.base import CollectorError
        from app.collectors.xiaoheihe import resolve_account_uid

        try:
            body.target_value = await resolve_account_uid(body.target_value, session=session)
        except CollectorError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    if body.platform == "web_page":
        from app.collectors.base import CollectorError
        from app.collectors.web_page import public_web_url

        try:
            await public_web_url(body.target_value)
        except CollectorError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    await _ensure_no_target_conflict(
        session,
        platform=body.platform,
        target_type=body.target_type,
        target_value=body.target_value,
        community=body.community,
        tier=body.tier,
        co_terms=body.co_terms,
    )
    min_views = (
        body.min_views
        if "min_views" in body.model_fields_set
        else (0 if body.target_type == "account_videos" else 10000)
    )
    if get_community(body.community).domain == "news" or not supports_view_threshold(body.platform, body.target_type):
        min_views = 0
    is_official = bool(body.is_official and body.target_type not in ("keyword_search", "topic_search"))
    target_config: dict = {}
    if is_official:
        target_config["is_official"] = True
    if body.platform == "web_page" and body.web_config is not None:
        web_dict = body.web_config.to_storage_dict()
        if web_dict:
            target_config["web"] = web_dict
    if body.platform == "github" and body.repo_config is not None:
        repo_dict = body.repo_config.to_storage_dict(str(body.target_type))
        if repo_dict:
            target_config["repo"] = repo_dict
    target = CollectTarget(
        platform=body.platform,
        target_type=body.target_type,
        target_value=body.target_value,
        display_name=body.display_name,
        config=target_config,
        interval_minutes=body.interval_minutes,
        enabled=body.enabled,
        co_terms=body.co_terms,
        min_views=min_views,
        tier=body.tier,
        community=body.community,
        next_run_at=utcnow() if body.enabled else None,
    )
    session.add(target)
    await session.flush()
    if is_official:
        from app.services.ingest import sync_source_official_identity, target_source_external_id

        await sync_source_official_identity(
            session, target.platform, target_source_external_id(target.platform, target.target_value)
        )
    await session.commit()
    await session.refresh(target)
    return target


async def _validate_updated_target_value(
    session: AsyncSession, target: CollectTarget, raw_value: str
) -> str:
    # 目标类型不能改，格式按既有的 (platform, target_type) 组合判
    try:
        next_value = validate_target_value(target.platform, target.target_type, raw_value)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    if target.platform == "youtube":
        next_value = await _resolve_youtube_value(session, next_value)
    if target.platform == "xiaoheihe" and target.target_type == "account_dynamics" and not next_value.isdecimal():
        from app.collectors.base import CollectorError
        from app.collectors.xiaoheihe import resolve_account_uid

        try:
            next_value = await resolve_account_uid(next_value, session=session)
        except CollectorError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    if target.platform == "web_page":
        from app.collectors.base import CollectorError
        from app.collectors.web_page import public_web_url

        try:
            await public_web_url(next_value)
        except CollectorError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    return next_value


def _apply_target_config_update(target: CollectTarget, body: CollectTargetUpdate) -> None:
    has_config_update = (
        body.is_official is not None
        or (body.web_config is not None and target.platform == "web_page")
        or (body.repo_config is not None and target.platform == "github")
    )
    if not has_config_update:
        return
    next_cfg = dict(target.config or {})
    if body.is_official is not None:
        if body.is_official and target.target_type not in ("keyword_search", "topic_search"):
            next_cfg["is_official"] = True
        else:
            next_cfg.pop("is_official", None)
    if body.web_config is not None and target.platform == "web_page":
        web_dict = body.web_config.to_storage_dict()
        if web_dict:
            next_cfg["web"] = web_dict
        else:
            next_cfg.pop("web", None)
        next_cfg.pop("_http_cache", None)
    if body.repo_config is not None and target.platform == "github":
        try:
            repo_dict = body.repo_config.to_storage_dict(str(target.target_type))
        except ValueError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
        if repo_dict:
            next_cfg["repo"] = repo_dict
        else:
            next_cfg.pop("repo", None)
        next_cfg.pop("_http_cache", None)
    target.config = next_cfg


def _apply_target_enable_state(target: CollectTarget, bound_product: Product | None, enabled: bool) -> None:
    from app.clock import utcnow

    was_disabled = not target.enabled
    target.enabled = enabled
    if enabled and (was_disabled or target.next_run_at is None):
        target.next_run_at = utcnow()
    if enabled and bound_product and bound_product.monitor_status == "archived":
        bound_product.monitor_status = "watching"
        bound_product.archived_at = None
        bound_product.monitor_started_at = utcnow()


@router.put("/collect-targets/{target_id}", response_model=CollectTargetOut)
async def update_target(
    target_id: int,
    body: CollectTargetUpdate,
    session: AsyncSession = Depends(get_session),
):
    from app.clock import utcnow
    from app.services.ingest import sync_source_official_identity, target_source_external_id

    target = await session.get(CollectTarget, target_id)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "target not found")
    if target.platform == "game_official" and (body.target_value or target.target_value) != (body.community or target.community):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "游戏官网公告目标必须与所属游戏分区一致")
    if target.platform == "x":
        body.target_value = _x_target_value(
            body.target_value or target.target_value,
            target.target_type,
            body.interval_minutes if body.interval_minutes is not None else target.interval_minutes,
        )
    bound_product = await session.scalar(select(Product).where(Product.monitor_target_id == target.id))
    if bound_product and body.community is not None and body.community != bound_product.community:
        raise HTTPException(status.HTTP_409_CONFLICT, "该目标已关联商品，请从商品管理修改所属分区")
    old_value, old_official = target.target_value, target.is_official
    if body.display_name is not None:
        target.display_name = body.display_name
    if body.interval_minutes is not None and target.interval_minutes != body.interval_minutes:
        if bound_product:
            target.config = {**(target.config or {}), "monitor_auto": False}
            if target.enabled and not target.consecutive_failures:
                target.next_run_at = utcnow() + timedelta(minutes=body.interval_minutes)
        target.interval_minutes = body.interval_minutes
    next_community = body.community if body.community is not None else target.community
    next_tier = body.tier if body.tier is not None else target.tier
    next_co_terms = body.co_terms if body.co_terms is not None else target.co_terms
    next_value = target.target_value
    value_changed = False
    if body.target_value is not None and body.target_value != target.target_value:
        next_value = await _validate_updated_target_value(session, target, body.target_value)
        value_changed = next_value != target.target_value
    if value_changed or next_community != target.community or body.tier is not None or body.co_terms is not None:
        await _ensure_no_target_conflict(
            session,
            platform=target.platform,
            target_type=target.target_type,
            target_value=next_value,
            community=next_community,
            tier=next_tier,
            co_terms=next_co_terms,
            exclude_id=target.id,
        )
    if value_changed:
        target.target_value = next_value
        target.last_success_at, target.last_error, target.consecutive_failures = None, None, 0
        if target.platform in ("web_page", "github"):
            next_cfg = dict(target.config or {})
            next_cfg.pop("_http_cache", None)
            target.config = next_cfg
        if target.enabled:
            target.next_run_at = utcnow()
    if body.tier is not None:
        target.tier = body.tier
    if body.community is not None:
        target.community = body.community
    _apply_target_config_update(target, body)
    if body.min_views is not None:
        target.min_views = body.min_views
    if get_community(target.community).domain == "news" or not supports_view_threshold(target.platform, target.target_type):
        target.min_views = 0
    if body.co_terms is not None:
        target.co_terms = body.co_terms
    if body.enabled is not None:
        _apply_target_enable_state(target, bound_product, body.enabled)
    await session.flush()
    if value_changed or old_official != target.is_official or body.enabled is not None:
        touched_ext_ids = {target_source_external_id(target.platform, target.target_value)}
        if value_changed:
            touched_ext_ids.add(target_source_external_id(target.platform, old_value))
        for ext_id in touched_ext_ids:
            await sync_source_official_identity(session, target.platform, ext_id)
    await session.commit()
    await session.refresh(target)
    return target


@router.delete("/collect-targets/{target_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_target(target_id: int, session: AsyncSession = Depends(get_session)):
    from app.services.ingest import sync_source_official_identity, target_source_external_id

    target = await session.get(CollectTarget, target_id)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "target not found")
    platform, old_value, was_official = target.platform, target.target_value, target.is_official
    await session.delete(target)
    await session.flush()
    if was_official:
        await sync_source_official_identity(
            session, platform, target_source_external_id(platform, old_value)
        )
    await session.commit()


@router.post("/web-page/preview")
async def preview_web_page_admin(
    body: WebPagePreviewRequest,
    session: AsyncSession = Depends(get_session),
):
    """管理员测试自定义网页解析规则：校验 SSRF、返回正文/列表预览、RSS 探测与 SPA 提示。"""
    import httpx
    from app.collectors.base import CollectorError
    from app.collectors.web_page import WebPageCollector, preview_webpage
    from app.services.collector_proxy import fetch_with_fallback
    from app.services.web_parser import WebParseError

    collector = WebPageCollector()
    web_cfg = body.web_config.to_storage_dict() if body.web_config is not None else {}

    async def run():
        return await preview_webpage(
            body.url.strip(),
            mode=body.mode,
            web_config=web_cfg,
            proxy_url=collector.proxy_url,
        )

    try:
        return await fetch_with_fallback(collector, session, "web_page", run)
    except (CollectorError, WebParseError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None
    except httpx.HTTPError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"网页请求失败：{exc}") from None


async def _resolve_youtube_value(session: AsyncSession, value: str) -> str:
    """YouTube 目标填的是 @handle 时，创建/修改那一刻解析成 UC 频道 ID，存储与采集逻辑不变。"""
    if not value.startswith("@"):
        return value
    from app.collectors.base import CollectorError
    from app.collectors.youtube_rss import resolve_youtube_handle

    try:
        return await resolve_youtube_handle(session, value)
    except CollectorError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None


@router.post("/collect-targets/{target_id}/run", response_model=RunTriggerOut)
async def trigger_run(
    target_id: int,
    request: Request,
    session: AsyncSession = Depends(get_session),
    queue: BaseQueue = Depends(get_queue),
):
    target = await session.get(CollectTarget, target_id)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "target not found")
    job_id = await queue.enqueue_collect(target_id)
    return RunTriggerOut(job_enqueued=job_id is not None, job_id=job_id)
