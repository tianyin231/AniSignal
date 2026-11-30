"""Admin 核心 API：分区管理、站点总览、采集记录、分类词典、验证码查询与重解析。"""

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_queue, require_admin
from app.communities import (
    BUILTIN_COMMUNITIES,
    COMMUNITIES,
    COMMUNITY_ALL,
    COMMUNITY_OPTIONAL_QUERY_DEP,
    COMMUNITY_SYNC_DEP,
    community_to_public_dict,
    sync_communities,
)
from app.db import get_session
from app.models.classification import ClassificationRule
from app.models.collect_target import CollectTarget
from app.models.content import RawContent
from app.models.enums import Platform
from app.models.run import CollectRun
from app.schemas.api import (
    CollectTargetOut,
    CommunityBatchRequest,
    CommunityCreate,
    CommunityUpdate,
    OverviewOut,
    QueueStats,
    RuleCreate,
    RuleOut,
)
from app.services.queue import BaseQueue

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
