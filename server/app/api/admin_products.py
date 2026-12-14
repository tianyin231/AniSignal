"""Admin 商品、周边候选与履约信号管理 API。"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import require_admin
from app.communities import COMMUNITY_OPTIONAL_QUERY_DEP, COMMUNITY_SYNC_DEP
from app.db import get_session
from app.models.collect_target import CollectTarget
from app.models.event import Event
from app.models.product import Product
from app.schemas.api import (
    ProductCandidateListOut,
    ProductCandidateOut,
    ProductCreate,
    ProductListOut,
    ProductOut,
    ProductSignalListOut,
    ProductSignalOut,
    ProductSignalUpdate,
    ProductUpdate,
)
from app.services.views import product_to_out, products_to_out

router = APIRouter(prefix="/api/admin", dependencies=[Depends(require_admin), COMMUNITY_SYNC_DEP])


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
        exclude={"slug", "create_bilibili_target", "monitor_keyword", "monitor_enabled", "monitor_interval_minutes", "monitor_min_views",
                 "monitor_auto", "monitor_ship_date"}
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
            min_views=body.monitor_min_views, auto=body.monitor_auto, ship_date=body.monitor_ship_date,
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
    if "ship_date" in monitor_changes and monitor_changes["ship_date"] is None:
        monitor_changes["clear_ship_date"] = True
    for field, value in changes.items():
        setattr(product, field, value)
    try:
        if monitor_changes or product.monitor_target_id:
            await configure_product_monitor(session, product, **monitor_changes)
            if product.monitor_target_id:
                from app.services.fulfillment import refresh_product_schedule

                await refresh_product_schedule(session, product)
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
