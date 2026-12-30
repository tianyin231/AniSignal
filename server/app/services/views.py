"""事件/商品的 API 视图序列化（公开与管理端共用）。"""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import aliased
from sqlalchemy.ext.asyncio import AsyncSession

from app.communities import DEFAULT_COMMUNITY, get_community
from app.models import (
    CollectTarget,
    ContentVersion,
    Event,
    EventRevision,
    Evidence,
    Product,
    RawContent,
    Source,
)
from app.schemas.api import (
    EventCorrectionOut,
    EventOut,
    EventSourceOut,
    ProductCardOut,
    ProductOut,
    ProductEvidenceOut,
    ProductStageOut,
)
from app.services.publication import publication_column

_REGION_OF_PLATFORM = {
    "bilibili": "cn",
    "miyoushe": "cn",
    "xiaoheihe": "cn",
    "kuro_cn": "cn",
    "kuro_global": "global",
    "game_official": "cn",
    "steam": "global",
    "youtube": "global",
}


async def _latest_meta(session: AsyncSession, raw_ids: list[int]) -> dict[int, tuple[str | None, int]]:
    if not raw_ids:
        return {}
    rows = await session.execute(
        select(RawContent.id, ContentVersion.title, ContentVersion.version)
        .join(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
        .where(RawContent.id.in_(raw_ids))
    )
    return {raw_id: (title, int(version or 1)) for raw_id, title, version in rows.all()}


async def _latest_titles(session: AsyncSession, raw_ids: list[int]) -> dict[int, str | None]:
    meta = await _latest_meta(session, raw_ids)
    return {raw_id: title for raw_id, (title, _ver) in meta.items()}


async def load_event_page(
    session: AsyncSession, conditions: list, *, limit: int, offset: int = 0, cutoff: datetime | None = None,
) -> tuple[list[Event], int]:
    """网页和 MCP 共用。公开事件必须有同区、未排除的可见证据，快讯另走发布审核。"""
    # 先做一次窄列聚合，同时计算准确总数，只回表读取当前页的事件正文。
    proof = aliased(Evidence)
    latest = func.max(publication_column(fallback=True))
    matches = (
        select(Event.id, Event.importance, latest.label("latest"))
        .join(proof, proof.event_id == Event.id)
        .join(RawContent, RawContent.id == proof.raw_content_id)
        .where(Event.is_active.is_(True), Event.category != "ai_news", *conditions,
               proof.role != "excluded", RawContent.visible, Event.community == RawContent.community)
        .group_by(Event.id)
    )
    if cutoff is not None:
        # 无发布时间的内容仍可用于排序，但不充当窗口内的新证据。
        matches = matches.having(func.max(publication_column()) >= cutoff)
    page = (
        matches.add_columns(func.count().over().label("total"))
        .order_by(latest.desc(), Event.importance.desc(), Event.id.desc())
        .limit(limit).offset(offset).subquery()
    )
    rows = (await session.execute(
        select(Event, page.c.total).join(page, page.c.id == Event.id)
        .order_by(page.c.latest.desc(), page.c.importance.desc(), page.c.id.desc())
    )).all()
    total = rows[0].total if rows else 0
    if not rows and offset:
        total = await session.scalar(select(func.count()).select_from(matches.subquery())) or 0
    return [row[0] for row in rows], total


async def events_to_out(
    session: AsyncSession, events: list[Event], include_detail: bool = False
) -> list[EventOut]:
    """批量序列化事件；include_detail 时附带 conflicts 与 corrections。"""
    if not events:
        return []
    event_ids = [e.id for e in events]

    evidence_rows = await session.execute(
        select(Evidence, RawContent, Source)
        .join(RawContent, Evidence.raw_content_id == RawContent.id)
        .join(Source, RawContent.source_id == Source.id, isouter=True)
        .join(Event, Event.id == Evidence.event_id)
        .where(Evidence.event_id.in_(event_ids), Evidence.role != "excluded",
               RawContent.community == Event.community, RawContent.visible)
        .order_by(Evidence.event_id, RawContent.published_at.asc(), Evidence.id)
    )
    evidences_by_event: dict[int, list[EventSourceOut]] = {}
    conflicts_by_event: dict[int, list[EventSourceOut]] = {}
    keywords_by_event: dict[int, set] = {}
    latest_evidence_by_event: dict[int, datetime] = {}
    evidence_data = list(evidence_rows)
    raw_ids = [raw.id for _, raw, _ in evidence_data]
    latest_meta = await _latest_meta(session, raw_ids)
    rev_summaries = {}
    if include_detail:
        platform_by_id = {raw.id: raw.platform for _, raw, _ in evidence_data}
        multi_platforms = {
            rid: platform_by_id[rid]
            for rid, (_title, ver) in latest_meta.items()
            if ver > 1 and rid in platform_by_id
        }
        if multi_platforms:
            from app.services.content_diff import load_revision_summaries

            rev_summaries = await load_revision_summaries(
                session, list(multi_platforms), platforms=multi_platforms
            )

    for evidence, raw, source in evidence_data:
        published = raw.published_at or raw.collected_at
        current_latest = latest_evidence_by_event.get(evidence.event_id)
        if current_latest is None or published > current_latest:
            latest_evidence_by_event[evidence.event_id] = published
        for kw in raw.matched_keywords or []:
            keywords_by_event.setdefault(evidence.event_id, set()).add(kw)
        meta_entry = latest_meta.get(raw.id)
        rev = rev_summaries.get(raw.id)
        item = EventSourceOut(
            platform=raw.platform,
            account=(source.name if source else None),
            title=(meta_entry[0] if meta_entry else None),
            region=(get_community(raw.community).official_notice_region if raw.platform == "game_official"
                    else _REGION_OF_PLATFORM.get(raw.platform, "cn")),
            published_at=raw.published_at,
            url=raw.url,
            content_id=raw.id,
            identity=(source.identity if source else "unknown"),
            revision_count=rev.revision_count if rev else 0,
            has_source_revision=rev.has_source_revision if rev else False,
        )
        bucket = (
            conflicts_by_event if evidence.role == "conflict" else evidences_by_event
        )
        bucket.setdefault(evidence.event_id, []).append(item)

    corrections_by_event: dict[int, list[EventCorrectionOut]] = {}
    if include_detail:
        revision_rows = await session.execute(
            select(EventRevision)
            .where(EventRevision.event_id.in_(event_ids))
            .order_by(EventRevision.event_id, EventRevision.id)
        )
        for revision in revision_rows.scalars():
            corrections_by_event.setdefault(revision.event_id, []).append(
                EventCorrectionOut(
                    at=revision.created_at, actor=revision.actor, note=revision.note
                )
            )

    products = {
        p.id: p
        for p in (
            await session.execute(
                select(Product).where(Product.id.in_([e.product_id for e in events if e.product_id]))
            )
        ).scalars()
    }

    result: list[EventOut] = []
    for event in events:
        sources = evidences_by_event.get(event.id, [])
        conflicts = conflicts_by_event.get(event.id, [])
        product = products.get(event.product_id) if event.product_id else None
        result.append(
            EventOut(
                id=event.id,
                title=(event.title or "").strip() or next(
                    (source.title.strip() for source in (*sources, *conflicts) if source.title and source.title.strip()),
                    "未命名事件",
                ),
                summary=event.summary,
                summary_status=event.summary_status,
                summary_updated_at=event.summary_updated_at,
                category=event.category,
                community=(event.community or DEFAULT_COMMUNITY),
                product_id=event.product_id,
                product_slug=(product.slug if product else None),
                identity=event.identity,
                importance=event.importance,
                manual_locked=event.manual_locked,
                confidence=event.confidence,
                confidence_reason=event.confidence_reason,
                conclusion=event.conclusion,
                status_label=event.status_label,
                facts=(event.facts or []),
                matched_keywords=sorted(keywords_by_event.get(event.id, set()))[:6],
                regions=(event.regions or []),
                evidence_count=len(sources) + len(conflicts),
                sources=sources,
                conflicts=conflicts if include_detail else [],
                corrections=corrections_by_event.get(event.id, []) if include_detail else [],
                first_seen_at=event.first_seen_at,
                latest_evidence_at=latest_evidence_by_event.get(event.id),
                updated_at=event.last_updated_at,
            )
        )
    return result


_UNSET = object()


async def product_to_out(
    session: AsyncSession, product: Product, *, include_pending: bool = False,
    signal_data: tuple[list, dict] | None = None,
    evidence_rows: list[tuple] | None = None,
    titles: dict[int, str | None] | None = None,
    monitor_target=_UNSET,
) -> ProductOut:
    """商品公开视图：结论只来自已核验履约信号，旧事件仅作证据目录。

    signal_data / evidence_rows / titles / monitor_target 由列表页的
    products_to_out 批量预取后传入；缺省时自行单查，行为与旧版一致。
    """
    from app.services.fulfillment import build_fulfillment_snapshot, list_product_signals, load_product_signal_data
    from app.services.product_discovery import public_brief

    if signal_data is None:
        signal_data = await load_product_signal_data(session, product.id)
    if not include_pending:
        signal_data = ([row for row in signal_data[0] if row[0].review_status == "verified"], {})
    fulfillment = await build_fulfillment_snapshot(session, product.id, signal_data=signal_data)
    signals = await list_product_signals(session, product.id, signal_data=signal_data, include_notes=False)

    if evidence_rows is None:
        rows = await session.execute(
            select(Evidence, Event, RawContent, Source)
            .join(Event, Evidence.event_id == Event.id)
            .join(RawContent, Evidence.raw_content_id == RawContent.id)
            .join(Source, RawContent.source_id == Source.id, isouter=True)
            .where(
                Event.product_id == product.id,
                Event.community == product.community,
                Event.is_active.is_(True),
                Evidence.role != "excluded",
                RawContent.visible,
                RawContent.community == product.community,
            )
        )
        evidence_rows = list(rows)
    relevant_rows = [
        (evidence, event, raw, source)
        for evidence, event, raw, source in evidence_rows
        if event.product_id == product.id
        and event.community == product.community
        and event.is_active
        and evidence.role != "excluded"
        and raw.visible
        and raw.community == product.community
    ]
    if titles is None:
        raw_ids = list({raw.id for _, _, raw, _ in relevant_rows})
        titles = await _latest_titles(session, raw_ids)

    evidence_items: list[ProductEvidenceOut] = []
    seen_raw_ids: set[int] = set()
    for _, event, raw, source in relevant_rows:
        identity = source.identity if source else "unknown"
        if raw.id not in seen_raw_ids:
            seen_raw_ids.add(raw.id)
            evidence_items.append(
                ProductEvidenceOut(
                    content_id=raw.id,
                    title=titles.get(raw.id) or raw.external_id,
                    platform=raw.platform,
                    account=(source.name if source else None),
                    identity=identity,
                    category=event.category,
                    published_at=raw.published_at,
                    url=raw.url,
                )
            )

    latest_candidate_signal = next(
        (s for s in signals if s["review_status"] == "candidate"), None
    )
    latest_candidate = (
        {
            "summary": latest_candidate_signal["summary"],
            "signal_label": latest_candidate_signal["signal_label"],
            "occurred_at": latest_candidate_signal["occurred_at"],
            "content_id": latest_candidate_signal["content_id"],
        }
        if latest_candidate_signal
        else None
    )

    consumer = fulfillment["consumer"]
    verified_count = consumer["verified_count"]
    effective = 3 if verified_count >= 3 else 2 if verified_count else 1 if fulfillment["sample_count"] else 0
    verified_signal_ids = set(consumer["signal_ids"])
    selected_content_ids = sorted(
        {
            signal["content_id"]
            for signal in signals
            if signal["id"] in verified_signal_ids
        }
    )
    stages = [
        ProductStageOut(
            label="首位普通用户到货",
            state="done" if verified_count >= 3 else "current" if verified_count else "pending",
            tone="sky",
            evidence=verified_count or None,
            note="只统计有明确自购到货证据的独立账号；自动判断可追溯、可纠正",
        ),
        ProductStageOut(
            label="多名独立用户到货",
            state="current" if verified_count >= 3 else "pending",
            tone="emerald",
            evidence=verified_count or None,
            note="至少三个独立自购账号；同账号内容不重复计数",
        ),
    ]

    if monitor_target is _UNSET:
        monitor_target = (
            await session.get(CollectTarget, product.monitor_target_id) if product.monitor_target_id else None
        )
    from app.clock import beijing_date
    from app.services.product_monitoring import automatic

    target = monitor_target if product.monitor_target_id else None
    monitor = {
        "target_id": target.id, "keyword": target.target_value, "enabled": target.enabled,
        "auto": automatic(target),
        "reason": (target.config or {}).get("monitor_reason") if include_pending and automatic(target) else None,
        "next_run_at": target.next_run_at if include_pending and target.enabled else None,
        "ship_date": (target.config or {}).get("monitor_ship_date") if include_pending else None,
        "expected_date": (beijing_date(product.expected_ship_at) if product.expected_ship_at
                          else (target.config or {}).get("monitor_verified_day")) if include_pending else None,
        "interval_minutes": target.interval_minutes, "min_views": target.min_views, "tier": target.tier,
    } if target else None
    return ProductOut(
        id=product.id,
        slug=product.slug,
        name=product.name,
        product_type=(product.discovery or {}).get("product_type"),
        images=(product.discovery or {}).get("images") or [],
        images_source_url=(product.discovery or {}).get("images_source_url"),
        publisher=product.publisher,
        community=(product.community or DEFAULT_COMMUNITY),
        skus=(product.skus or []),
        price_note=product.price_note,
        presale_at=product.presale_at,
        balance_window=product.balance_window,
        original_ship_at=product.original_ship_at,
        ship_note=product.ship_note,
        watch_terms=(product.watch_terms or []),
        monitor_status=product.monitor_status or "watching",
        source_url=product.source_url,
        brief=public_brief(product, fulfillment, signals),
        monitor=monitor,
        stage_hint=-1,
        current_stage=effective,
        stage_label=consumer["state_label"],
        stage_source="signals",
        stage_reason=consumer["summary"],
        stage_evidence_ids=selected_content_ids,
        stage_updated_at=consumer["updated_at"],
        official_status=fulfillment["official"]["summary"],
        official_evidence_count=fulfillment["official"]["verified_count"],
        consumer_status=consumer["summary"],
        consumer_evidence_count=verified_count,
        evidences=evidence_items,
        stages=stages,
        fulfillment=fulfillment,
        latest_candidate=latest_candidate,
        updated_at=product.updated_at,
    )


async def products_to_out(
    session: AsyncSession, products: list[Product], *, include_pending: bool = False
) -> list[ProductOut]:
    """商品列表批量视图：信号、证据、标题与监控目标各查一次，避免逐商品 N+1。"""
    from app.models import CollectTarget as CollectTargetModel
    from app.services.fulfillment import load_products_signal_data

    product_ids = [p.id for p in products]
    if not product_ids:
        return []
    signals_by_product = await load_products_signal_data(session, product_ids)
    evidence_rows = list(await session.execute(
        select(Evidence, Event, RawContent, Source)
        .join(Event, Evidence.event_id == Event.id)
        .join(RawContent, Evidence.raw_content_id == RawContent.id)
        .join(Source, RawContent.source_id == Source.id, isouter=True)
        .where(
            Event.product_id.in_(product_ids),
            Event.is_active.is_(True),
            Evidence.role != "excluded",
            RawContent.visible,
        )
    ))
    raw_ids = list({raw.id for _, _, raw, _ in evidence_rows})
    titles = await _latest_titles(session, raw_ids)
    target_ids = [p.monitor_target_id for p in products if p.monitor_target_id]
    targets = {
        t.id: t for t in (
            await session.scalars(
                select(CollectTargetModel).where(CollectTargetModel.id.in_(target_ids))
            )
        )
    } if target_ids else {}
    return [
        await product_to_out(
            session, p, include_pending=include_pending,
            signal_data=signals_by_product.get(p.id) or ([], {}),
            evidence_rows=evidence_rows,
            titles=titles,
            monitor_target=targets.get(p.monitor_target_id),
        )
        for p in products
    ]


async def product_cards(session: AsyncSession, products: list[Product]) -> list[ProductCardOut]:
    """沿用详情页的核验规则，跳过证据目录、监控配置和候选提示。"""
    from app.schemas.validators import safe_link_list
    from app.services.fulfillment import build_fulfillment_snapshot, list_product_signals, load_products_signal_data
    from app.services.product_discovery import public_brief

    grouped = await load_products_signal_data(session, [p.id for p in products], verified_only=True)
    cards = []
    for p in products:
        data = grouped[p.id]
        snapshot = await build_fulfillment_snapshot(session, p.id, signal_data=data)
        signals = await list_product_signals(session, p.id, signal_data=data, include_notes=False)
        discovery = p.discovery or {}
        cards.append(ProductCardOut(
            id=p.id, slug=p.slug, name=p.name, community=p.community or DEFAULT_COMMUNITY,
            product_type=discovery.get("product_type"), images=safe_link_list(discovery.get("images"))[:1],
            publisher=p.publisher, skus=p.skus or [], price_note=p.price_note,
            monitor_status=p.monitor_status or "watching", brief=public_brief(p, snapshot, signals),
            fulfillment={"official_label": snapshot["official"]["state_label"], "updated_at": snapshot["updated_at"]},
        ))
    return cards
