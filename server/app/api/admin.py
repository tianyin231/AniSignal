"""Admin API：采集目标、事件复核/编辑/锁定/合并/重算、商品 CRUD、分类词典 CRUD、内容浏览。"""

import logging
import time
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.clock import utcnow
from app.communities import (
    BUILTIN_COMMUNITIES,
    COMMUNITIES,
    COMMUNITY_ALL,
    COMMUNITY_OPTIONAL_QUERY_DEP,
    COMMUNITY_SYNC_DEP,
    DEFAULT_COMMUNITY,
    community_to_public_dict,
    get_community,
    sync_communities,
)
from app.api.deps import get_queue, require_admin
from app.services.public_cache import invalidate_official_links_cache
from app.db import get_session
from app.models import (
    ClassificationRule,
    CollectRun,
    CollectTarget,
    ContentReview,
    ContentVersion,
    Event,
    EventRevision,
    Evidence,
    MetricSnapshot,
    NewsArchive,
    Platform,
    Product,
    RawContent,
    Source,
)
from app.models.collect_target import supports_view_threshold
from app.schemas.api import (
    validate_target_value,
    CollectTargetCreate,
    CollectTargetOut,
    CollectTargetUpdate,
    CommunityBatchRequest,
    CommunityCreate,
    CommunityUpdate,
    ContentItemOut,
    ContentListOut,
    EventListOut,
    EventMergeRequest,
    EventOut,
    EventSplitRequest,
    EventUpdate,
    OverviewOut,
    ProductCreate,
    ProductCandidateListOut,
    ProductCandidateOut,
    ProductListOut,
    ProductOut,
    ProductSignalListOut,
    ProductSignalOut,
    ProductSignalUpdate,
    ProductUpdate,
    QueueStats,
    RuleCreate,
    RuleOut,
    RunTriggerOut,
    TargetBatchRequest,
    TargetImportPresetsRequest,
    WebPagePreviewRequest,
    XiaoheiheShareCreate,
)
from app.services.queue import BaseQueue
from app.services.views import events_to_out, product_to_out, products_to_out

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin), COMMUNITY_SYNC_DEP])


# ---------- 分区与采集目标 ----------


def _unpack_communities_raw(raw: dict | None) -> tuple[set[str], set[str], dict[str, dict], list[dict]]:
    data = raw if isinstance(raw, dict) else {}
    disabled = set(data.get("disabled_builtins") or [])
    deleted = set(data.get("deleted_builtins") or [])
    overrides = {
        k: dict(v)
        for k, v in (data.get("builtin_overrides") or {}).items()
        if k in BUILTIN_COMMUNITIES and isinstance(v, dict)
    }
    custom = [dict(x) for x in (data.get("custom") or []) if isinstance(x, dict)]
    return disabled, deleted, overrides, custom


def _pack_communities_raw(
    disabled: set[str],
    deleted: set[str],
    overrides: dict[str, dict],
    custom: list[dict],
) -> dict:
    return {
        "disabled_builtins": sorted(disabled - deleted),
        "deleted_builtins": sorted(deleted),
        "builtin_overrides": {k: v for k, v in overrides.items() if k not in deleted and v},
        "custom": custom,
    }


async def _admin_communities_payload(session: AsyncSession) -> dict:
    raw = await sync_communities(session)
    _, deleted, _, _ = _unpack_communities_raw(raw)
    counts = dict(
        (await session.execute(select(CollectTarget.community, func.count(CollectTarget.id)).group_by(CollectTarget.community))).all()
    )
    share_counts = dict((await session.execute(
        select(RawContent.community, func.count(RawContent.id))
        .where(RawContent.platform == Platform.XIAOHEIHE)
        .group_by(RawContent.community)
    )).all())
    items = []
    for meta in COMMUNITIES.values():
        row = community_to_public_dict(meta)
        row["official_bili_mid"] = meta.official_bili_mid_default or ""
        row["aliases"] = list(meta.extra_names)
        row["target_count"] = int(counts.get(meta.key, 0))
        row["share_count"] = int(share_counts.get(meta.key, 0))
        items.append(row)
    deleted_builtins = [
        {"key": k, "label": BUILTIN_COMMUNITIES[k].label}
        for k in BUILTIN_COMMUNITIES
        if k in deleted
    ]
    return {"items": items, "deleted_builtins": deleted_builtins, "raw": raw}


@router.get("/communities")
async def list_communities_admin(session: AsyncSession = Depends(get_session)):
    data = await _admin_communities_payload(session)
    return {"items": data["items"], "deleted_builtins": data["deleted_builtins"]}


@router.post("/communities", status_code=status.HTTP_201_CREATED)
async def create_community_admin(body: CommunityCreate, session: AsyncSession = Depends(get_session)):
    from app.services.settings import set_setting

    raw = await sync_communities(session)
    disabled, deleted, overrides, custom = _unpack_communities_raw(raw)
    key = body.key.strip().lower()
    if key == COMMUNITY_ALL or key in COMMUNITIES:
        raise HTTPException(status.HTTP_409_CONFLICT, f"分区标识 {key} 已存在或为系统保留字")
    entry = {
        "label": body.label.strip(),
        "en": body.en.strip(),
        "color": body.color.lower() if body.color.startswith("#") else body.color,
        "official_bili_mid": (body.official_bili_mid or "").strip(),
        "aliases": [x.strip() for x in body.aliases if x.strip()],
        "ai_summary": bool(body.ai_summary),
        "include_in_digest": bool(body.include_in_digest),
    }
    if key in BUILTIN_COMMUNITIES:
        deleted.discard(key)
        if body.active:
            disabled.discard(key)
        else:
            disabled.add(key)
        overrides[key] = entry
    else:
        custom.append({"key": key, "domain": body.domain, "active": body.active, **entry})
    await set_setting(session, "communities", _pack_communities_raw(disabled, deleted, overrides, custom))
    data = await _admin_communities_payload(session)
    return next(item for item in data["items"] if item["key"] == key)


@router.put("/communities/{key}")
async def update_community_admin(key: str, body: CommunityUpdate, session: AsyncSession = Depends(get_session)):
    from app.services.settings import set_setting

    raw = await sync_communities(session)
    if key not in COMMUNITIES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "分区不存在")
    if body.active is False and COMMUNITIES[key].active:
        if sum(1 for k, m in COMMUNITIES.items() if k != key and m.active) == 0:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "全站至少保留一个启用分区")
    disabled, deleted, overrides, custom = _unpack_communities_raw(raw)
    color = (body.color.lower() if body.color.startswith("#") else body.color) if body.color is not None else None
    if key in BUILTIN_COMMUNITIES:
        ov = dict(overrides.get(key) or {})
        if body.label is not None:
            ov["label"] = body.label.strip()
        if body.en is not None:
            ov["en"] = body.en.strip()
        if color is not None:
            ov["color"] = color
        if body.official_bili_mid is not None:
            ov["official_bili_mid"] = body.official_bili_mid.strip()
        if body.aliases is not None:
            ov["aliases"] = [x.strip() for x in body.aliases if x.strip()]
        if body.ai_summary is not None:
            ov["ai_summary"] = bool(body.ai_summary)
        if body.include_in_digest is not None:
            ov["include_in_digest"] = bool(body.include_in_digest)
        overrides[key] = ov
        if body.active is not None:
            disabled.discard(key) if body.active else disabled.add(key)
    else:
        for item in custom:
            if item.get("key") == key:
                if body.label is not None:
                    item["label"] = body.label.strip()
                if body.en is not None:
                    item["en"] = body.en.strip()
                if color is not None:
                    item["color"] = color
                if body.domain is not None:
                    item["domain"] = body.domain
                if body.official_bili_mid is not None:
                    item["official_bili_mid"] = body.official_bili_mid.strip()
                if body.aliases is not None:
                    item["aliases"] = [x.strip() for x in body.aliases if x.strip()]
                if body.active is not None:
                    item["active"] = body.active
                if body.ai_summary is not None:
                    item["ai_summary"] = bool(body.ai_summary)
                if body.include_in_digest is not None:
                    item["include_in_digest"] = bool(body.include_in_digest)
                break
    await set_setting(session, "communities", _pack_communities_raw(disabled, deleted, overrides, custom))
    data = await _admin_communities_payload(session)
    return next(item for item in data["items"] if item["key"] == key)


async def _official_target_sources(session: AsyncSession, *conditions) -> list[tuple[str, str]]:
    return [
        (t.platform, t.target_value)
        for t in (await session.scalars(select(CollectTarget).where(*conditions))).all()
        if t.is_official
    ]


async def _sync_official_sources(session: AsyncSession, pairs: list[tuple[str, str]]) -> None:
    if not pairs:
        return
    from app.services.ingest import sync_source_official_identity, target_source_external_id

    await session.flush()
    for platform, value in set(pairs):
        await sync_source_official_identity(session, platform, target_source_external_id(platform, value))


@router.post("/communities/batch")
async def batch_communities_admin(body: CommunityBatchRequest, session: AsyncSession = Depends(get_session)):
    from app.services.settings import set_setting

    raw = await sync_communities(session)
    disabled, deleted, overrides, custom = _unpack_communities_raw(raw)
    wanted = set(body.keys)
    if body.action == "enable":
        for key in wanted:
            if key in BUILTIN_COMMUNITIES:
                deleted.discard(key)
                disabled.discard(key)
        for item in custom:
            if item.get("key") in wanted:
                item["active"] = True
    elif body.action == "disable":
        if sum(1 for k, m in COMMUNITIES.items() if k not in wanted and m.active) == 0:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "全站至少保留一个启用分区")
        for key in wanted:
            if key in BUILTIN_COMMUNITIES and key not in deleted:
                disabled.add(key)
        for item in custom:
            if item.get("key") in wanted:
                item["active"] = False
    else:
        existing_wanted = wanted & set(COMMUNITIES)
        if sum(1 for k, m in COMMUNITIES.items() if k not in existing_wanted and m.active) == 0:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "全站至少保留一个启用分区，请先新建或启用其他分区后再删除")
        if existing_wanted:
            count = await session.scalar(select(func.count(CollectTarget.id)).where(CollectTarget.community.in_(existing_wanted))) or 0
            if count and not body.purge_targets:
                raise HTTPException(status.HTTP_409_CONFLICT, f"所选分区下仍有 {count} 个采集目标，请勾选同时清理目标后再删除")
            if count and body.purge_targets:
                official = await _official_target_sources(session, CollectTarget.community.in_(existing_wanted))
                await session.execute(delete(CollectTarget).where(CollectTarget.community.in_(existing_wanted)))
                await _sync_official_sources(session, official)
        for key in existing_wanted:
            if key in BUILTIN_COMMUNITIES:
                deleted.add(key)
                disabled.discard(key)
                overrides.pop(key, None)
        custom = [item for item in custom if item.get("key") not in existing_wanted]
    await set_setting(session, "communities", _pack_communities_raw(disabled, deleted, overrides, custom))
    data = await _admin_communities_payload(session)
    return {"items": data["items"], "deleted_builtins": data["deleted_builtins"]}


@router.delete("/communities/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_community_admin(
    key: str,
    purge_targets: bool = Query(default=False),
    session: AsyncSession = Depends(get_session),
):
    from app.services.settings import set_setting

    raw = await sync_communities(session)
    if key not in COMMUNITIES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "分区不存在")
    if sum(1 for k, m in COMMUNITIES.items() if k != key and m.active) == 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "全站至少保留一个启用分区，请先新建或启用其他分区后再删除")
    count = await session.scalar(select(func.count(CollectTarget.id)).where(CollectTarget.community == key)) or 0
    if count and not purge_targets:
        raise HTTPException(status.HTTP_409_CONFLICT, f"该分区下仍有 {count} 个采集目标，请勾选同时清理目标后再删除")
    if count and purge_targets:
        official = await _official_target_sources(session, CollectTarget.community == key)
        await session.execute(delete(CollectTarget).where(CollectTarget.community == key))
        await _sync_official_sources(session, official)
    disabled, deleted, overrides, custom = _unpack_communities_raw(raw)
    if key in BUILTIN_COMMUNITIES:
        deleted.add(key)
        disabled.discard(key)
        overrides.pop(key, None)
    else:
        custom = [item for item in custom if item.get("key") != key]
    await set_setting(session, "communities", _pack_communities_raw(disabled, deleted, overrides, custom))
    await sync_communities(session)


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
    totals = dict(
        (
            await session.execute(
                select(CollectRun.target_id, func.coalesce(func.sum(CollectRun.items_new), 0))
                .where(CollectRun.target_id.in_([t.id for t in targets]))
                .group_by(CollectRun.target_id)
            )
        ).all()
    )
    return [
        CollectTargetOut.model_validate(t).model_copy(
            update={"total_items_new": int(totals[t.id]) if t.id in totals else None}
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
    if body.interval_minutes is not None:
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


@router.get("/overview", response_model=OverviewOut)
async def overview(
    session: AsyncSession = Depends(get_session),
    queue: BaseQueue = Depends(get_queue),
):
    result = await session.execute(select(CollectTarget).order_by(CollectTarget.id))
    targets = list(result.scalars())
    total_contents = await session.scalar(select(func.count(RawContent.id)))
    pending = await queue.pending_count()
    return OverviewOut(
        targets=[CollectTargetOut.model_validate(t) for t in targets],
        queue=QueueStats(pending_jobs=pending),
        total_contents=total_contents or 0,
    )


# ---------- 内容浏览 ----------


@router.post("/contents/xiaoheihe")
async def add_xiaoheihe_share(body: XiaoheiheShareCreate, session: AsyncSession = Depends(get_session)):
    from app.parsers.xiaoheihe import parse_share
    from app.services.ingest import ingest_items

    meta = get_community(body.community)
    if meta.domain != "feed":
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请选择主题流分区")
    raw = body.model_dump(exclude={"community"})
    try:
        post = parse_share(raw)
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "请填写小黑盒公开帖子链接") from exc
    raw["url"] = post.url
    stats = await ingest_items(session, "xiaoheihe_share", [raw], body.community, skip_existing=True)
    stored = await session.scalar(select(RawContent).where(
        RawContent.platform == post.platform, RawContent.external_id == post.external_id,
    ))
    if stored is None:
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "收录失败")
    if stored.community != body.community:
        raise HTTPException(status.HTTP_409_CONFLICT, "该帖子已收录到其他分区")
    return {"id": stored.id, "created": bool(stats.items_new)}


@router.get("/contents", response_model=ContentListOut)
async def list_contents(
    platform: str | None = Query(default=None),
    community: str | None = COMMUNITY_OPTIONAL_QUERY_DEP,
    hidden: bool | None = Query(default=None),
    review: str | None = Query(default=None, description="violation / irrelevant / ok"),
    q: str | None = Query(default=None, description="标题关键词"),
    tier: str | None = Query(default=None, description="core / general / none（来源分级）"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    conditions = []
    if platform:
        conditions.append(RawContent.platform == platform)
    if community:
        conditions.append(RawContent.community == community)
    if hidden is not None:
        conditions.append(RawContent.hidden.is_(hidden))
    if q:
        conditions.append(
            RawContent.id.in_(
                select(ContentVersion.raw_content_id).where(
                    ContentVersion.title.like(f"%{q}%")
                )
            )
        )
    if review == "violation":
        conditions.append(ContentReview.violation.is_(True))
    elif review == "irrelevant":
        conditions.append(ContentReview.relevant.is_(False))
    elif review == "ok":
        conditions.append(
            ContentReview.violation.is_(False) & ContentReview.relevant.is_(True)
        )

    core_terms: set[str] = set()
    core_rows = await session.scalars(
        select(CollectTarget).where(CollectTarget.tier == "core")
    )
    for target in core_rows:
        if target.target_type == "keyword_search" and target.target_value:
            core_terms.add(target.target_value)
        if target.display_name:
            core_terms.add(target.display_name)
        for term in target.co_terms or []:
            if term:
                core_terms.add(term)

    # 分级筛选时全量扫描后 Python 过滤分页（SQL offset 会漏掉窗口外的匹配行）；
    # 两阶段先查 ID 再水合，避免 RawContent.raw_json 撑爆 MySQL sort_buffer
    page_ids = list(
        await session.scalars(
            select(RawContent.id)
            .join(Source, RawContent.source_id == Source.id, isouter=True)
            .join(ContentReview, ContentReview.raw_content_id == RawContent.id, isouter=True)
            .where(*conditions)
            .order_by(RawContent.collected_at.desc(), RawContent.id.desc())
            .limit(2000 if tier is not None else limit)
            .offset(0 if tier is not None else offset)
        )
    )
    fetched = {
        row[0].id: row
        for row in (
            await session.execute(
                select(RawContent, Source.name)
                .options(defer(RawContent.raw_json))
                .join(Source, RawContent.source_id == Source.id, isouter=True)
                .where(RawContent.id.in_(page_ids))
            )
        ).all()
    } if page_ids else {}
    rows = [fetched[cid] for cid in page_ids if cid in fetched]
    all_items = []
    content_tiers: dict[int, str] = {}
    for raw, name in rows:
        keywords = raw.matched_keywords or []
        content_tier = (
            "core"
            if any(str(k) in core_terms for k in keywords)
            else "general"
            if keywords
            else "none"
        )
        if tier is not None and content_tier != tier:
            continue
        all_items.append((raw, name, content_tier))
        content_tiers[raw.id] = content_tier
    if tier is not None:
        total = len(all_items)
        page_items = all_items[offset:offset + limit]
    else:
        page_items = all_items
    content_ids = [raw.id for raw, _, _ in page_items]

    reviews: dict[int, ContentReview] = {}
    if content_ids:
        review_rows = await session.execute(
            select(ContentReview)
            .options(
                defer(ContentReview.links),
                defer(ContentReview.fulfillment),
                defer(ContentReview.news),
            )
            .where(ContentReview.raw_content_id.in_(content_ids))
        )
        reviews = {row.raw_content_id: row for row in review_rows.scalars()}

    latest_versions: dict[int, ContentVersion] = {}
    latest_metrics: dict[int, dict] = {}
    if content_ids:
        version_rows = await session.execute(
            select(ContentVersion)
            .options(defer(ContentVersion.text), defer(ContentVersion.normalized_json))
            .where(ContentVersion.raw_content_id.in_(content_ids))
            .order_by(ContentVersion.raw_content_id, ContentVersion.version.desc())
        )
        for version in version_rows.scalars():
            latest_versions.setdefault(version.raw_content_id, version)
        snapshot_rows = await session.execute(
            select(MetricSnapshot)
            .where(MetricSnapshot.raw_content_id.in_(content_ids))
            .order_by(MetricSnapshot.raw_content_id, MetricSnapshot.id.desc())
        )
        for snapshot in snapshot_rows.scalars():
            latest_metrics.setdefault(snapshot.raw_content_id, snapshot.metrics)

    matched_keyword_map = {raw.id: (raw.matched_keywords or [])[:8] for raw, _, _ in page_items}
    items = [
        ContentItemOut(
            id=raw.id,
            platform=raw.platform,
            content_type=raw.content_type,
            external_id=raw.external_id,
            community=getattr(raw, "community", None) or DEFAULT_COMMUNITY,
            url=raw.url,
            published_at=raw.published_at,
            collected_at=raw.collected_at,
            source_name=name,
            title=latest_versions[raw.id].title if raw.id in latest_versions else None,
            version=latest_versions[raw.id].version if raw.id in latest_versions else None,
            latest_metrics=latest_metrics.get(raw.id),
            hidden=raw.hidden,
            tier=content_tiers[raw.id],
            matched_keywords=matched_keyword_map.get(raw.id, []),
            review=(
                {
                    "relevant": review.relevant,
                    "promotional": review.promotional,
                    "violation": review.violation,
                    "quality_score": review.quality_score,
                    "reason": review.reason,
                    "updated_at": review.updated_at,
                }
                if (review := reviews.get(raw.id))
                else None
            ),
        )
        for raw, name, content_tier in page_items
    ]

    if tier is None:
        total = await session.scalar(
            select(func.count(RawContent.id))
            .join(ContentReview, ContentReview.raw_content_id == RawContent.id, isouter=True)
            .where(*conditions)
        ) or 0
    return ContentListOut(items=items, total=total)


async def _get_content_or_404(session: AsyncSession, content_id: int) -> RawContent:
    raw = await session.get(RawContent, content_id)
    if raw is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "content not found")
    return raw


@router.patch("/contents/{content_id}/visibility")
async def set_content_visibility(
    content_id: int,
    body: dict,
    session: AsyncSession = Depends(get_session),
):
    """人工下架/恢复：公开侧立即排除 hidden 内容，AI 不会再自动改动人工状态。"""
    raw = await _get_content_or_404(session, content_id)
    from app.services.events import refresh_content_fulfillment
    from app.services.fulfillment import capture_content_fulfillment

    snapshots = await capture_content_fulfillment(session, content_id)
    raw.hidden = bool(body.get("hidden"))
    if raw.community == "ai":
        session.add(
            NewsArchive(
                kind="visibility",
                key=f"{time.time_ns():020d}-{uuid.uuid4().hex[:8]}",
                raw_content_id=raw.id,
                payload={"hidden": raw.hidden, "reason": "admin_contents"},
                created_at=utcnow(),
            )
        )
    await refresh_content_fulfillment(session, snapshots, reaggregate=not raw.hidden)
    await session.commit()
    invalidate_official_links_cache()
    return {"id": raw.id, "hidden": raw.hidden}


@router.delete("/contents/{content_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_content(
    content_id: int,
    session: AsyncSession = Depends(get_session),
):
    """彻底删除内容（版本/指标/审核/证据随 FK 级联清除；事件本身保留）。"""
    raw = await _get_content_or_404(session, content_id)
    from app.services.events import refresh_content_fulfillment
    from app.services.fulfillment import capture_content_fulfillment

    snapshots = await capture_content_fulfillment(session, content_id)
    await session.delete(raw)
    await session.flush()
    await refresh_content_fulfillment(session, snapshots)
    await session.commit()
    invalidate_official_links_cache()


@router.get("/contents/{content_id}/detail")
async def content_edit_detail(
    content_id: int,
    session: AsyncSession = Depends(get_session),
):
    """编辑表单数据：最新版本的标题与正文。"""
    raw = await _get_content_or_404(session, content_id)
    version = await session.scalar(
        select(ContentVersion)
        .where(ContentVersion.raw_content_id == content_id)
        .order_by(ContentVersion.version.desc())
        .limit(1)
    )
    return {
        "id": raw.id,
        "hidden": raw.hidden,
        "title": version.title if version else None,
        "text": version.text if version else None,
        "version": version.version if version else None,
    }


@router.patch("/contents/{content_id}")
async def edit_content(
    content_id: int,
    body: dict,
    session: AsyncSession = Depends(get_session),
):
    """人工修订标题/正文：按设计原则产生新版本，不改写既有版本与原始数据。"""
    title = str(body.get("title") or "").strip() or None
    text = str(body.get("text") or "").strip() or None
    if title is None and text is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "标题与正文不能同时为空")
    raw = await _get_content_or_404(session, content_id)
    latest_version = await session.scalar(
        select(ContentVersion)
        .where(ContentVersion.raw_content_id == content_id)
        .order_by(ContentVersion.version.desc())
        .limit(1)
    )
    if latest_version is None:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "该内容暂无可编辑的解析版本")
    from app.services.fulfillment import capture_content_fulfillment
    from app.services.events import run_aggregation

    snapshots = await capture_content_fulfillment(session, content_id)
    new_version = ContentVersion(
        raw_content_id=content_id,
        version=latest_version.version + 1,
        title=title if title is not None else latest_version.title,
        text=text if text is not None else latest_version.text,
        normalized_json=latest_version.normalized_json,
        parser_version=f"{latest_version.parser_version}+admin",
        category=latest_version.category,
    )
    session.add(new_version)
    await run_aggregation(session, product_snapshots=snapshots)
    await session.commit()
    invalidate_official_links_cache()
    return {"id": content_id, "version": new_version.version}


@router.post("/contents/{content_id}/review")
async def rereview_content(
    content_id: int,
    session: AsyncSession = Depends(get_session),
    queue=Depends(get_queue),
):
    """手动重审：忽略既有判定，重新走多模态审核（结论会覆盖并重新计算下架状态）。"""
    await _get_content_or_404(session, content_id)
    await session.execute(
        ContentReview.__table__.delete().where(ContentReview.raw_content_id == content_id)
    )
    await session.commit()
    job_id = await queue.enqueue_review([content_id])
    if job_id is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "任务队列暂时不可用")
    return {"id": content_id, "status": "queued"}


@router.get("/runs")
async def list_runs(
    target_id: int | None = Query(default=None),
    community: str | None = COMMUNITY_OPTIONAL_QUERY_DEP,
    limit: int = Query(default=20, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
):
    query = select(CollectRun).order_by(CollectRun.started_at.desc()).limit(limit)
    if target_id is not None:
        query = query.where(CollectRun.target_id == target_id)
    if community:
        query = query.join(CollectTarget, CollectTarget.id == CollectRun.target_id).where(
            CollectTarget.community == community
        )
    result = await session.execute(query)
    return [
        {
            "id": run.id,
            "target_id": run.target_id,
            "started_at": run.started_at,
            "finished_at": run.finished_at,
            "status": run.status,
            "error": run.error,
            "items_found": run.items_found,
            "items_new": run.items_new,
            "items_fetched": run.items_fetched,
            "items_filtered": run.items_filtered,
            "parse_failed": run.parse_failed,
        }
        for run in result.scalars()
    ]


# ---------- 事件复核 ----------


@router.get("/events", response_model=EventListOut)
async def list_events(
    category: str | None = Query(default=None),
    community: str | None = COMMUNITY_OPTIONAL_QUERY_DEP,
    include_inactive: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    session: AsyncSession = Depends(get_session),
):
    conditions = []
    if not include_inactive:
        conditions.append(Event.is_active.is_(True))
    if category:
        conditions.append(Event.category == category)
    if community:
        conditions.append(Event.community == community)
    total = await session.scalar(select(func.count(Event.id)).where(*conditions)) or 0
    events = list(
        (
            await session.execute(
                select(Event)
                .where(*conditions)
                .order_by(Event.last_updated_at.desc())
                .limit(limit)
                .offset(offset)
            )
        ).scalars()
    )
    items = await events_to_out(session, events, include_detail=True)
    return EventListOut(items=items, total=total)


@router.put("/events/{event_id}", response_model=EventOut)
async def update_event(
    event_id: int,
    body: EventUpdate,
    session: AsyncSession = Depends(get_session),
):
    event = await session.get(Event, event_id)
    if event is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "event not found")
    from app.services.fulfillment import build_fulfillment_snapshot, sync_product_signals

    before = await build_fulfillment_snapshot(session, event.product_id) if event.product_id else None
    changes: list[str] = []
    for field, value in body.model_dump(exclude_unset=True).items():
        if getattr(event, field) != value:
            setattr(event, field, value)
            changes.append(field)
    if changes:
        if "summary" in changes:
            from app.clock import utcnow

            event.summary_status = "manual" if event.summary else None
            event.summary_updated_at = utcnow() if event.summary else None
        event.manual_locked = True  # 人工编辑后锁定，引擎不再覆盖（§12）
        session.add(
            EventRevision(
                event_id=event.id, actor="admin", note=f"人工编辑字段：{', '.join(changes)}"
            )
        )
        if event.product_id:
            await sync_product_signals(session, event.product_id, before=before)
    await session.commit()
    await session.refresh(event)
    return (await events_to_out(session, [event], include_detail=True))[0]


@router.post("/events/{event_id}/lock", response_model=EventOut)
async def set_lock(
    event_id: int,
    locked: bool = Query(...),
    session: AsyncSession = Depends(get_session),
):
    event = await session.get(Event, event_id)
    if event is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "event not found")
    event.manual_locked = locked
    session.add(
        EventRevision(
            event_id=event.id,
            actor="admin",
            note="人工锁定，引擎暂停改动" if locked else "解除锁定，恢复引擎维护",
        )
    )
    await session.commit()
    await session.refresh(event)
    return (await events_to_out(session, [event], include_detail=True))[0]


@router.post("/events/{event_id}/split", response_model=EventOut)
async def split_event_endpoint(
    event_id: int,
    body: EventSplitRequest,
    session: AsyncSession = Depends(get_session),
):
    from app.services.events import split_event

    try:
        event = await split_event(session, event_id, body.content_ids)
    except ValueError as exc:
        if str(exc) in {"event_not_found", "evidence_not_found"}:
            raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    if event.category == "ai_news":
        from app.models import NewsGrouping
        from sqlalchemy import update
        await session.execute(update(NewsGrouping).where(NewsGrouping.raw_content_id.in_(body.content_ids))
            .values(event_id=event.id, story_id=event.id))
    await session.commit()
    await session.refresh(event)
    return (await events_to_out(session, [event], include_detail=True))[0]


@router.delete("/events/{event_id}/evidences/{content_id}")
async def remove_event_evidence(
    event_id: int,
    content_id: int,
    session: AsyncSession = Depends(get_session),
):
    from app.services.events import exclude_evidence

    try:
        remaining, deactivated = await exclude_evidence(session, event_id, content_id)
    except ValueError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    await session.commit()
    return {
        "removed": True,
        "remaining_evidences": remaining,
        "deactivated": deactivated,
    }


@router.post("/events/{event_id}/summarize")
async def regenerate_event_summary(
    event_id: int,
    session: AsyncSession = Depends(get_session),
):
    from app.services.ai import summarize_event

    result = await summarize_event(session, event_id, force=True)
    if result.get("status") == "failed":
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, result.get("reason", "AI 摘要失败"))
    if result.get("status") == "skipped":
        code = (
            status.HTTP_404_NOT_FOUND
            if result.get("reason") == "event_not_found"
            else status.HTTP_409_CONFLICT
        )
        raise HTTPException(code, result.get("reason", "摘要任务已跳过"))
    return result


@router.post("/events/merge")
async def merge_events(
    body: EventMergeRequest, session: AsyncSession = Depends(get_session)
):
    if body.source_id == body.target_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "cannot merge into itself")
    source = await session.get(Event, body.source_id)
    target = await session.get(Event, body.target_id)
    if source is None or target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "event not found")
    if (source.category == "ai_news" or target.category == "ai_news") and (
        source.category != target.category or source.community != target.community
    ):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "资讯事件只能在同一分区内合并")

    existing = set(
        await session.scalars(
            select(Evidence.raw_content_id).where(Evidence.event_id == target.id)
        )
    )
    moved = 0
    for evidence in list(
        (await session.execute(select(Evidence).where(Evidence.event_id == source.id))).scalars()
    ):
        if evidence.raw_content_id in existing:
            await session.delete(evidence)
            continue
        evidence.event_id = target.id
        moved += 1
    source.is_active = False
    source.manual_locked = True
    if source.category == "ai_news":
        from app.models import NewsGrouping
        from sqlalchemy import update
        target_story = await session.scalar(select(NewsGrouping.story_id).where(NewsGrouping.event_id == target.id).limit(1)) or target.id
        await session.execute(update(NewsGrouping).where(NewsGrouping.event_id == source.id)
            .values(event_id=target.id, story_id=target_story))
        await session.execute(update(NewsGrouping).where(NewsGrouping.story_id == source.id).values(story_id=target_story))
        target.manual_locked = True
    session.add(
        EventRevision(
            event_id=target.id,
            actor="admin",
            note=f"合并事件 #{source.id}（迁入 {moved} 条证据）",
        )
    )
    await session.commit()
    return {"merged": True, "moved_evidences": moved, "deactivated": source.id}


@router.post("/events/recompute")
async def recompute_events(session: AsyncSession = Depends(get_session)):
    from app.services.events import run_aggregation

    stats = await run_aggregation(session)
    await session.commit()
    return {
        "events_created": stats.events_created,
        "evidences_added": stats.evidences_added,
        "evidences_removed": stats.evidences_removed,
        "events_deactivated": stats.events_deactivated,
        "revisions_written": stats.revisions_written,
        "stage_advances": stats.stage_advances,
        "skipped_locked": stats.skipped_locked,
    }


# ---------- 商品 ----------


@router.get("/products", response_model=ProductListOut)
async def list_products_admin(
    community: str | None = COMMUNITY_OPTIONAL_QUERY_DEP,
    session: AsyncSession = Depends(get_session),
):
    query = select(Product).order_by(Product.id)
    if community:
        query = query.where(Product.community == community)
    products = list((await session.execute(query)).scalars())
    items = await products_to_out(session, products, include_pending=True)
    return ProductListOut(items=items)


@router.post("/products", response_model=ProductOut, status_code=status.HTTP_201_CREATED)
async def create_product(body: ProductCreate, session: AsyncSession = Depends(get_session)):
    from app.clock import utcnow
    from app.services.events import run_aggregation

    slug = (body.slug or "").strip() or f"product-{uuid.uuid4().hex[:8]}"
    duplicate = await session.scalar(select(Product).where(Product.slug == slug))
    if duplicate is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "slug already exists")
    watch_terms = list(dict.fromkeys(t.strip() for t in body.watch_terms if t.strip()))
    if not watch_terms:
        watch_terms = [body.name.strip()]
    data = body.model_dump(
        exclude={"slug", "create_bilibili_target", "monitor_keyword", "monitor_enabled", "monitor_interval_minutes", "monitor_min_views"}
    )
    data["watch_terms"] = watch_terms
    product = Product(slug=slug, **data)
    session.add(product)
    await session.flush()

    from app.services.product_monitoring import configure_product_monitor

    try:
        await configure_product_monitor(
            session, product,
            enabled=body.monitor_enabled if body.monitor_enabled is not None else body.create_bilibili_target,
            keyword=body.monitor_keyword, interval_minutes=body.monitor_interval_minutes,
            min_views=body.monitor_min_views,
        )
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc

    # 新商品立即回看已入库内容；新监控位由调度器在下一轮执行。
    await run_aggregation(session)
    await session.commit()
    await session.refresh(product)
    return await product_to_out(session, product, include_pending=True)


@router.put("/products/{product_id}", response_model=ProductOut)
async def update_product(
    product_id: int, body: ProductUpdate, session: AsyncSession = Depends(get_session)
):
    product = await session.get(Product, product_id, with_for_update=True)
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "product not found")
    changes = body.model_dump(exclude_unset=True)
    legacy_stage_fields = {
        "stage_hint",
        "stage_hint_reason",
        "stage_hint_evidence_ids",
    }
    if legacy_stage_fields.intersection(changes):
        raise HTTPException(
            status.HTTP_410_GONE,
            "整段履约阶段覆盖已停用，请改为审核具体履约信号",
        )
    from app.services.fulfillment import build_fulfillment_snapshot
    from app.services.product_monitoring import configure_product_monitor

    before = await build_fulfillment_snapshot(session, product_id)
    monitor_changes = {key.removeprefix("monitor_"): changes.pop(key) for key in list(changes) if key.startswith("monitor_")}
    for field, value in changes.items():
        setattr(product, field, value)
    try:
        if monitor_changes or product.monitor_target_id:
            await configure_product_monitor(session, product, **monitor_changes)
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    if {"watch_terms", "community"}.intersection(changes):
        from app.services.events import run_aggregation

        product.watch_terms = list(
            dict.fromkeys(t.strip() for t in (product.watch_terms or []) if t.strip())
        )
        await session.flush()
        await run_aggregation(session, product_snapshots={product_id: before})
    await session.commit()
    await session.refresh(product)
    return await product_to_out(session, product, include_pending=True)


@router.post("/products/{product_id}/rebuild-terms", response_model=ProductOut)
async def rebuild_product_terms(
    product_id: int, session: AsyncSession = Depends(get_session)
):
    """按最新登记与现役监控词重算匹配词，修复只有官方全名的存量词表。"""
    from app.services.events import run_aggregation
    from app.services.fulfillment import build_fulfillment_snapshot
    from app.services.product_discovery import rebuild_product_watch_terms

    product = await session.get(Product, product_id, with_for_update=True)
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "product not found")
    before = await build_fulfillment_snapshot(session, product_id)
    terms = await rebuild_product_watch_terms(session, product)
    await session.flush()
    await run_aggregation(session, product_snapshots={product_id: before})
    await session.commit()
    await session.refresh(product)
    return await product_to_out(session, product, include_pending=True)


@router.get("/product-candidates", response_model=ProductCandidateListOut)
async def list_product_candidates(
    status_filter: str = Query(default="pending", alias="status", pattern="^(pending|accepted|ignored)$"),
    session: AsyncSession = Depends(get_session),
):
    from app.models import ProductCandidate

    rows = list(await session.scalars(
        select(ProductCandidate).where(ProductCandidate.status == status_filter).order_by(ProductCandidate.id.desc()).limit(100)
    ))
    return ProductCandidateListOut(items=[ProductCandidateOut.model_validate(row, from_attributes=True) for row in rows])


@router.post("/product-candidates/{candidate_id}/accept", response_model=ProductOut)
async def accept_product_candidate_route(
    candidate_id: int, session: AsyncSession = Depends(get_session),
):
    from app.services.product_discovery import accept_product_candidate

    try:
        product = await accept_product_candidate(session, candidate_id)
    except ValueError as exc:
        code = status.HTTP_404_NOT_FOUND if str(exc) == "candidate_not_found" else status.HTTP_409_CONFLICT
        raise HTTPException(code, str(exc)) from exc
    return await product_to_out(session, product, include_pending=True)


@router.post("/product-candidates/{candidate_id}/ignore", response_model=ProductCandidateOut)
async def ignore_product_candidate_route(
    candidate_id: int, session: AsyncSession = Depends(get_session),
):
    from app.models import ProductCandidate
    from app.services.product_discovery import ignore_product_candidate

    try:
        await ignore_product_candidate(session, candidate_id)
    except ValueError as exc:
        code = status.HTTP_404_NOT_FOUND if str(exc) == "candidate_not_found" else status.HTTP_409_CONFLICT
        raise HTTPException(code, str(exc)) from exc
    row = await session.get(ProductCandidate, candidate_id)
    return ProductCandidateOut.model_validate(row, from_attributes=True)


@router.post("/products/{product_id}/archive", response_model=ProductOut)
async def archive_product_route(
    product_id: int, session: AsyncSession = Depends(get_session),
):
    from app.services.product_discovery import archive_product

    product = await session.get(Product, product_id, with_for_update=True)
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "product not found")
    await archive_product(session, product)
    await session.commit()
    await session.refresh(product)
    return await product_to_out(session, product, include_pending=True)


@router.post("/products/{product_id}/assess", response_model=ProductOut)
async def assess_product(
    product_id: int, session: AsyncSession = Depends(get_session)
):
    raise HTTPException(
        status.HTTP_410_GONE,
        "AI 整体阶段判断已停用；模型输出只能进入候选信号，不能直接形成公开结论",
    )


@router.get(
    "/products/{product_id}/signals", response_model=ProductSignalListOut
)
async def list_product_signals_admin(
    product_id: int, session: AsyncSession = Depends(get_session)
):
    from app.services.fulfillment import list_product_signals

    if await session.get(Product, product_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "product not found")
    items = await list_product_signals(session, product_id, include_rejected=True)
    return ProductSignalListOut(items=items, total=len(items))


@router.patch(
    "/products/{product_id}/signals/{signal_id}", response_model=ProductSignalOut
)
async def update_product_signal(
    product_id: int,
    signal_id: int,
    body: ProductSignalUpdate,
    session: AsyncSession = Depends(get_session),
):
    from app.services.fulfillment import list_product_signals, review_product_signal

    try:
        await review_product_signal(
            session,
            product_id,
            signal_id,
            **body.model_dump(),
        )
    except ValueError as exc:
        if str(exc) in {"signal_not_found", "signal_evidence_not_found"}:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "signal not found") from exc
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)) from exc
    await session.commit()
    items = await list_product_signals(session, product_id, include_rejected=True)
    return next(item for item in items if item["id"] == signal_id)


@router.delete("/products/{product_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_product(product_id: int, session: AsyncSession = Depends(get_session)):
    product = await session.get(Product, product_id)
    if product is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "product not found")
    if product.monitor_target_id:
        target = await session.get(CollectTarget, product.monitor_target_id)
        if target:
            target.enabled = False
    for event in await session.scalars(select(Event).where(Event.product_id == product.id)):
        event.is_active = False
    await session.delete(product)
    await session.commit()


# ---------- 分类词典 ----------


@router.get("/classification-rules", response_model=list[RuleOut])
async def list_rules(session: AsyncSession = Depends(get_session)):
    if not await session.scalar(select(func.count(ClassificationRule.id))):
        from app.services.classify import seed_defaults

        await seed_defaults(session)
    rules = list(
        (
            await session.execute(
                select(ClassificationRule).order_by(
                    ClassificationRule.priority, ClassificationRule.id
                )
            )
        ).scalars()
    )
    return rules


@router.post(
    "/classification-rules", response_model=RuleOut, status_code=status.HTTP_201_CREATED
)
async def create_rule(body: RuleCreate, session: AsyncSession = Depends(get_session)):
    rule = ClassificationRule(**body.model_dump())
    session.add(rule)
    await session.commit()
    await session.refresh(rule)
    return rule


@router.put("/classification-rules/{rule_id}", response_model=RuleOut)
async def update_rule(
    rule_id: int, body: RuleCreate, session: AsyncSession = Depends(get_session)
):
    rule = await session.get(ClassificationRule, rule_id)
    if rule is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "rule not found")
    for field, value in body.model_dump(exclude_unset=True).items():
        setattr(rule, field, value)
    await session.commit()
    await session.refresh(rule)
    return rule


@router.delete("/classification-rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_rule(rule_id: int, session: AsyncSession = Depends(get_session)):
    rule = await session.get(ClassificationRule, rule_id)
    if rule is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "rule not found")
    await session.delete(rule)
    await session.commit()


# ---------- 账号辅助 ----------


@router.get("/email-codes")
async def list_email_codes(
    limit: int = Query(default=20, ge=1, le=50),
    session: AsyncSession = Depends(get_session),
):
    """只列注册验证码；发信失败时保留注册码明文，密码重置码不返回。"""
    from app.models import EmailCode, User

    rows = await session.execute(
        select(EmailCode, User.email)
        .join(User, EmailCode.user_id == User.id)
        .where(EmailCode.purpose == "register")
        .order_by(EmailCode.id.desc())
        .limit(limit)
    )
    return [
        {
            "id": code.id,
            "email": email,
            "purpose": code.purpose,
            # 明文只在「注册 + 发信失败」时给出；reset 类已在上面被整类过滤
            "code": code.code_plain,
            "attempts": code.attempts,
            "expires_at": code.expires_at,
            "used": code.used_at is not None,
            "sent_via_smtp": code.code_plain is None,
        }
        for code, email in rows
    ]


@router.get("/users/count")
async def users_count(session: AsyncSession = Depends(get_session)):
    from app.models import User

    total = await session.scalar(select(func.count(User.id))) or 0
    verified = await session.scalar(
        select(func.count(User.id)).where(User.is_verified.is_(True))
    ) or 0
    return {"total": total, "verified": verified}


# ---------- 重算入口 ----------


@router.post("/reparse")
async def reparse_all(
    platform: str | None = Query(default=None, description="缺省 = 全部平台"),
    content_type: str | None = Query(default=None),
    session: AsyncSession = Depends(get_session),
):
    """parser/词典调整后的全量重算：重解析 + 重分类 + 事件重聚合。"""
    from app.services.events import run_aggregation
    from app.services.ingest import reparse_contents

    platforms = (
        [platform] if platform else [item.value for item in Platform]
    )
    summary = {"checked": 0, "updated": 0, "failed": 0}
    for name in platforms:
        result = await reparse_contents(session, name, content_type)
        for key in summary:
            summary[key] += result[key]
    stats = await run_aggregation(session)
    await session.commit()
    summary["stage_advances"] = stats.stage_advances
    return summary
