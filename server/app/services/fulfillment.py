"""结构化商品履约信号：自动判断、人工纠错与三轴状态投影。"""

import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.clock import utcnow
from app.communities import DEFAULT_COMMUNITY
from app.services.product_matching import detect_product_signal_types, matches_product_text
from app.models import (
    ContentReview,
    ContentVersion,
    Event,
    Evidence,
    MerchScan,
    Product,
    ProductSignal,
    ProductSignalEvidence,
    ProductSignalRevision,
    RawContent,
    Source,
)

CATEGORY_TO_SIGNAL = {
    "presale": "presale_open",
    "balance": "balance_open",
    "delay": "delayed",
    "shipping": "shipping_started",
    "arrived": "consumer_received",
    "unboxing": "consumer_received",
    "quality": "quality_issue",
}

SIGNAL_LABELS = {
    "presale_open": "开启预售",
    "balance_open": "开启尾款",
    "delayed": "延期",
    "shipping_started": "开始发货",
    "aftersales_notice": "售后说明",
    "consumer_received": "消费者到货",
    "quality_issue": "质量问题",
}

OFFICIAL_TYPES = {
    "presale_open",
    "balance_open",
    "delayed",
    "shipping_started",
    "aftersales_notice",
}
REVIEW_STATUSES = {"candidate", "verified", "rejected", "conflict"}
ACQUISITION_TYPES = {"unknown", "self_purchase", "seeded"}
ACTOR_TYPES = {"official", "user", "seeded", "media", "merchant", "unknown"}


def _plain(value: str | None) -> str:
    import bleach

    return re.sub(r"\s+", " ", bleach.clean(value or "", tags=[], strip=True)).strip()


def _source_key(raw: RawContent, source: Source | None) -> str:
    if source and source.external_id:
        return f"{raw.platform}:{source.external_id}"
    return f"{raw.platform}:content:{raw.external_id}"


def _review_method(signal: ProductSignal) -> str:
    if signal.locked:
        return "manual"
    automation = (signal.details or {}).get("automation") or {}
    if automation.get("method") == "ai":
        return "ai"
    return "rule" if signal.review_status == "verified" else "pending"


async def load_fulfillment_reviews(session: AsyncSession, raw_ids: set[int]) -> dict[int, dict]:
    """全站审核和官方商品发现共用信号协议；同版本明确判断优先于未涉及的轴。"""
    if not raw_ids:
        return {}
    reviews = {row.raw_content_id: row for row in await session.scalars(select(ContentReview).where(
        ContentReview.raw_content_id.in_(raw_ids)))}
    result = {rid: row.fulfillment for rid, row in reviews.items()
              if row.relevant and not row.violation and not row.promotional and row.fulfillment}
    scans = await session.scalars(select(MerchScan).join(RawContent).join(Source).where(
        MerchScan.raw_content_id.in_(raw_ids), Source.identity == "official", RawContent.hidden.is_(False)))
    for scan in scans:
        found = (scan.result or {}).get("fulfillment")
        if not found:
            continue
        review = reviews.get(scan.raw_content_id)
        if review and review.violation:
            continue
        base = result.get(scan.raw_content_id)
        if base and base.get("schema_version") == 2 and base.get("content_version") == found.get("content_version"):
            signals = {(item["product_id"], item["signal_type"]): item for item in found["signals"]}
            for item in base["signals"]:
                key = (item["product_id"], item["signal_type"])
                if item["verdict"] != "uncertain" or key not in signals:
                    signals[key] = item
            found = {**base, "signals": list(signals.values())}
        elif base and (base.get("content_version") or 0) > (found.get("content_version") or 0):
            continue
        result[scan.raw_content_id] = found
    return result


def product_signal_types(*, title, text, category, product_id, actor_type, content_version, review_fulfillment) -> set[str]:
    """规则提供候选，已追溯到原文的 AI 识别可补充规则未覆盖的表述。"""
    from app.services.fulfillment_automation import SIGNAL_TYPES, decide_signal_automation

    kinds = detect_product_signal_types(title, text, category)
    if isinstance(review_fulfillment, dict) and review_fulfillment.get("schema_version") == 2:
        for kind in SIGNAL_TYPES - kinds:
            decision = decide_signal_automation(
                signal_type=kind, product_id=product_id, actor_type=actor_type,
                title=title, text=text, content_version=content_version,
                review_fulfillment=review_fulfillment,
            )
            if decision["review_status"] == "verified":
                kinds.add(kind)
    return kinds


async def sync_product_signals(
    session: AsyncSession, product_id: int, *, before: dict | None = None,
) -> int:
    """对账当前有效证据，保留人工审核字段，失效证据退出公开计算。"""
    product = await session.scalar(select(Product).where(Product.id == product_id).with_for_update().execution_options(populate_existing=True))
    if product is None:
        return 0
    if before is None:
        before = await build_fulfillment_snapshot(session, product_id)
    product_community = product.community or DEFAULT_COMMUNITY
    rows = list(
        await session.execute(
            select(Event, RawContent, Source, ContentVersion)
            .options(defer(ContentVersion.normalized_json))
            .join(Evidence, Evidence.event_id == Event.id)
            .join(RawContent, RawContent.id == Evidence.raw_content_id)
            .join(Source, Source.id == RawContent.source_id, isouter=True)
            .join(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
            .where(
                Event.product_id == product_id,
                Event.community == product_community,
                Event.is_active.is_(True),
                Evidence.role == "support",
                RawContent.community == product_community,
                RawContent.hidden.is_(False),
                ~select(Evidence.id).where(
                    Evidence.raw_content_id == RawContent.id, Evidence.role == "excluded",
                ).correlate(RawContent).exists(),
            )
            .execution_options(populate_existing=True)
        )
    )

    existing_rows = list(
        await session.execute(
            select(ProductSignal, ProductSignalEvidence)
            .join(ProductSignalEvidence, ProductSignalEvidence.signal_id == ProductSignal.id)
            .where(ProductSignal.product_id == product_id)
        )
    )
    existing = {
        (evidence.raw_content_id, signal.signal_type): (signal, evidence)
        for signal, evidence in existing_rows
    }
    raw_ids = {raw.id for _, raw, _, _ in rows}
    reviews = await load_fulfillment_reviews(session, raw_ids)
    expected = {}
    event_signal_types = {
        category: {kind} for category, kind in CATEGORY_TO_SIGNAL.items()
    }
    event_signal_types["quality"].add("aftersales_notice")
    for event, raw, source, version in rows:
        review = reviews.get(raw.id)
        ai_linked = bool(review and review.get("content_version") == version.version
                         and any(item.get("product_id") == product_id for item in review.get("signals", [])))
        if not matches_product_text(version.title, version.text, product.watch_terms or []) and not ai_linked:
            continue
        kinds = product_signal_types(
            title=version.title, text=version.text, category=version.category,
            product_id=product_id, actor_type=source.identity if source else "unknown",
            content_version=version.version,
            review_fulfillment=review,
        )
        for kind in kinds & event_signal_types.get(event.category, set()):
            expected[(raw.id, kind)] = (event, raw, source, version)
    changed = False
    for signal, evidence in existing_rows:
        if signal.source_method == "rule":
            active = (evidence.raw_content_id, signal.signal_type) in expected and signal.community == product_community
            if signal.active != active:
                signal.active = active
                changed = True

    created = 0
    for key, (event, raw, source, version) in expected.items():
        signal_type = key[1]
        actor = source.identity if source else "unknown"
        is_official = actor == "official" and signal_type in OFFICIAL_TYPES
        title = _plain(version.title or event.title or raw.external_id)
        quote = _plain(version.text or version.title or event.title)[:500] or title
        current = existing.get(key)
        if current:
            signal, evidence = current
            # 不把其他分区历史信号换标签复活，也不覆盖人工纠错。
            if signal.community != product_community:
                continue
            signal.active = True
        else:
            signal = ProductSignal(
                product_id=product_id, community=product_community,
                signal_type=signal_type, actor_type=actor, summary=title,
                review_status="candidate", confidence=0.5,
                details={"legacy_event_id": event.id, "legacy_category": event.category},
                source_method="rule", active=True,
            )
            session.add(signal)
            await session.flush()
            evidence = ProductSignalEvidence(
                signal_id=signal.id, raw_content_id=raw.id, claim_quote=quote,
                acquisition_type="unknown", independent_source_key=_source_key(raw, source),
            )
            session.add(evidence)
            existing[key] = (signal, evidence)
            created += 1
        if not signal.locked:
            from app.services.fulfillment_automation import decide_signal_automation

            review = reviews.get(raw.id)
            decision = decide_signal_automation(
                signal_type=signal_type, product_id=product_id, actor_type=actor,
                title=version.title, text=version.text, content_version=version.version,
                review_fulfillment=review, occurred_at=raw.published_at or raw.collected_at,
                expected_ship_at=product.expected_ship_at,
            )
            # 已确认官方身份的明确公告仍可由规则采纳；AI 明确反证时可自动纠正。
            if is_official and decision["review_status"] == "candidate" and decision["method"] == "rule":
                decision = {"review_status": "verified", "actor_type": actor,
                            "acquisition_type": "unknown", "confidence": 1.0,
                            "reason": "已确认的官方账号发布履约公告", "method": "rule",
                            "quote": quote, "signature": f"official:{version.version}:{signal_type}"}
            previous = signal.review_status
            previous_decision = (signal.details or {}).get("automation")
            signal.actor_type = decision["actor_type"]
            signal.review_status = decision["review_status"]
            signal.confidence = decision["confidence"]
            signal.occurred_at = raw.published_at or raw.collected_at
            signal.summary = title
            signal.details = {**(signal.details or {}), "automation": decision}
            evidence.claim_quote = decision.get("quote") or quote
            evidence.independent_source_key = _source_key(raw, source)
            evidence.acquisition_type = decision["acquisition_type"]
            # 只由归档后新发布、已采纳的事实恢复搜索；旧公告回填不重新点亮商品。
            if (signal.review_status == "verified" and product.monitor_status == "archived"
                and product.archived_at and signal.occurred_at > product.archived_at):
                from app.services.product_monitoring import configure_product_monitor

                await configure_product_monitor(session, product, enabled=True)
            if (previous_decision != decision or previous != signal.review_status) and (decision["method"] == "ai" or previous != signal.review_status):
                session.add(ProductSignalRevision(
                    signal_id=signal.id, actor="automation", previous_status=previous,
                    next_status=signal.review_status, note=decision["reason"],
                ))
        changed = changed or session.is_modified(signal, include_collections=False) or session.is_modified(evidence, include_collections=False)
    if changed or created:
        product.fulfillment_updated_at = utcnow()
    await session.flush()
    if (changed or created) and product.monitor_status == "watching" and product.monitor_target_id:
        await refresh_product_schedule(session, product)
    from app.services.fulfillment_revisions import record_product_fulfillment_change

    after = await build_fulfillment_snapshot(session, product_id)
    if before != after and not (changed or created):
        product.fulfillment_updated_at = utcnow()
        after["updated_at"] = product.fulfillment_updated_at
    await record_product_fulfillment_change(session, product_id, before, after, "履约证据同步")
    return created


async def refresh_product_schedule(session: AsyncSession, product: Product) -> None:
    from app.services.product_monitoring import delivery_confirmed_at, retime_product

    rows = [(s, e) for s, e, _, _ in await _active_signal_rows(session, product.id)]
    now = utcnow()
    await retime_product(session, product, rows, now, delivery_confirmed_at(rows, product.expected_ship_at, now))


async def active_signal_evidences_by_product(
    session: AsyncSession, product_ids: list[int]
) -> dict[int, list[tuple[ProductSignal, ProductSignalEvidence]]]:
    """一次批量查询多个商品的活跃有效信号与证据，消除 settle_product_monitors 的 N+1 查表。"""
    if not product_ids:
        return {}
    rows = (
        await session.execute(
            select(ProductSignal, ProductSignalEvidence)
            .join(ProductSignalEvidence, ProductSignalEvidence.signal_id == ProductSignal.id)
            .join(RawContent, RawContent.id == ProductSignalEvidence.raw_content_id)
            .join(Product, Product.id == ProductSignal.product_id)
            .where(
                ProductSignal.product_id.in_(product_ids),
                ProductSignal.active.is_(True),
                ProductSignal.community == Product.community,
                RawContent.community == Product.community,
                RawContent.hidden.is_(False),
                ProductSignalEvidence.role != "excluded",
            )
            .order_by(ProductSignal.product_id, ProductSignal.occurred_at.desc(), ProductSignal.id.desc())
            .execution_options(populate_existing=True)
        )
    ).all()
    grouped: dict[int, list[tuple[ProductSignal, ProductSignalEvidence]]] = {pid: [] for pid in product_ids}
    for signal, evidence in rows:
        grouped.setdefault(signal.product_id, []).append((signal, evidence))
    return grouped


async def _active_signal_rows(session: AsyncSession, product_id: int) -> list[tuple]:
    return list(
        await session.execute(
            select(ProductSignal, ProductSignalEvidence, RawContent, Source)
            .join(ProductSignalEvidence, ProductSignalEvidence.signal_id == ProductSignal.id)
            .join(RawContent, RawContent.id == ProductSignalEvidence.raw_content_id)
            .join(Product, Product.id == ProductSignal.product_id)
            .join(Source, Source.id == RawContent.source_id, isouter=True)
            .where(
                ProductSignal.product_id == product_id,
                ProductSignal.active.is_(True),
                ProductSignal.community == Product.community,
                RawContent.community == Product.community,
                RawContent.hidden.is_(False),
                ProductSignalEvidence.role != "excluded",
            )
            .order_by(ProductSignal.occurred_at.desc(), ProductSignal.id.desc())
            .execution_options(populate_existing=True)
        )
    )


async def _load_fulfillment_hints(session: AsyncSession, raw_ids: set[int]) -> dict[int, dict]:
    if not raw_ids:
        return {}
    result = await session.execute(
        select(ContentReview.raw_content_id, ContentReview.fulfillment).where(
            ContentReview.raw_content_id.in_(raw_ids),
            ContentReview.fulfillment.is_not(None),
        )
    )
    return dict(result.all())


async def load_product_signal_data(session: AsyncSession, product_id: int) -> tuple[list, dict]:
    """同一次商品响应共享信号与 AI 提示，避免三轴快照和候选列表各查一遍。"""
    rows = await _active_signal_rows(session, product_id)
    raw_ids = {e.raw_content_id for _, e, _, _ in rows}
    hints = await _load_fulfillment_hints(session, raw_ids)
    return rows, hints


async def load_products_signal_data(
    session: AsyncSession, product_ids: list[int], *, verified_only: bool = False,
) -> dict[int, tuple[list, dict]]:
    """列表页批量版：商品列表一次取回全部信号行与 AI 提示，行结构与单商品版一致。"""
    if not product_ids:
        return {}
    rows = list(
        await session.execute(
            select(ProductSignal, ProductSignalEvidence, RawContent, Source, ProductSignal.product_id)
            .join(ProductSignalEvidence, ProductSignalEvidence.signal_id == ProductSignal.id)
            .join(RawContent, RawContent.id == ProductSignalEvidence.raw_content_id)
            .join(Product, Product.id == ProductSignal.product_id)
            .join(Source, Source.id == RawContent.source_id, isouter=True)
            .where(
                ProductSignal.product_id.in_(product_ids),
                *([ProductSignal.review_status == "verified"] if verified_only else []),
                ProductSignal.active.is_(True),
                ProductSignal.community == Product.community,
                RawContent.community == Product.community,
                RawContent.hidden.is_(False),
                ProductSignalEvidence.role != "excluded",
            )
            .order_by(ProductSignal.occurred_at.desc(), ProductSignal.id.desc())
            .execution_options(populate_existing=True)
        )
    )
    grouped: dict[int, list[tuple]] = {pid: [] for pid in product_ids}
    for signal, evidence, raw, source, pid in rows:
        grouped[pid].append((signal, evidence, raw, source))
    if verified_only:
        return {pid: (items, {}) for pid, items in grouped.items()}
    raw_ids = {evidence.raw_content_id for items in grouped.values() for _, evidence, _, _ in items}
    hints = await _load_fulfillment_hints(session, raw_ids)
    return {pid: (items, hints) for pid, items in grouped.items()}


KIND_PREVIEW_LABELS = {
    "self_purchase": "自购开箱",
    "pr_sample": "送测样品",
    "forward": "转发剪辑",
}


def _ai_preview(
    candidates: list[tuple], ai_hints: dict[int, dict], signal_type: str
) -> str:
    """未核验候选的 AI 预判概览（如"2 条自购开箱候选（依据…）"）。"""
    counts: dict[str, int] = {}
    reason = ""
    for signal, evidence in candidates:
        if signal.signal_type != signal_type:
            continue
        hint = ai_hints.get(evidence.raw_content_id)
        if not hint or hint.get("kind") in (None, "none"):
            continue
        kind = hint["kind"]
        counts[kind] = counts.get(kind, 0) + 1
        if not reason and hint.get("reason"):
            reason = hint["reason"]
    if not counts:
        return ""
    parts = [
        f"{count} 条{KIND_PREVIEW_LABELS.get(kind, kind)}"
        for kind, count in sorted(counts.items(), key=lambda item: -item[1])
    ]
    text = "、".join(parts) + "候选"
    return f"{text}（{reason}）" if reason else text


def _axis(
    key: str,
    label: str,
    state: str,
    state_label: str,
    summary: str,
    verified_ids: set[int],
    candidate_ids: set[int],
    updated_at,
    ai_preview: str = "",
) -> dict:
    return {
        "ai_preview": ai_preview,
        "key": key,
        "label": label,
        "state": state,
        "state_label": state_label,
        "summary": summary,
        "verified_count": len(verified_ids),
        "candidate_count": len(candidate_ids),
        "updated_at": updated_at,
        "signal_ids": sorted(verified_ids),
    }


def _build_official_axis(verified: list, candidates: list, ai_hints: dict) -> dict:
    official = [(s, e) for s, e in verified if s.actor_type == "official" and s.signal_type in OFFICIAL_TYPES]
    official_candidates = {s.id for s, _ in candidates if s.signal_type in OFFICIAL_TYPES}
    if official:
        priority = {"presale_open": 0, "balance_open": 1, "shipping_started": 2, "delayed": 3, "aftersales_notice": 4}
        latest_official, _ = max(
            official,
            key=lambda item: (item[0].occurred_at or item[0].updated_at, priority[item[0].signal_type], item[0].id),
        )
        state = latest_official.signal_type
        label = SIGNAL_LABELS[latest_official.signal_type]
        summary = latest_official.summary
        updated = latest_official.occurred_at or latest_official.updated_at
    else:
        state = "no_verified_signal"
        label = "暂无官方履约公告"
        summary = "持续监测官方来源，发现明确公告后自动更新"
        updated = None
    return _axis(
        "official", "官方履约", state, label, summary,
        {s.id for s, _ in official}, official_candidates, updated,
        _ai_preview(candidates, ai_hints, "presale_open")
        + _ai_preview(candidates, ai_hints, "shipping_started")
        + _ai_preview(candidates, ai_hints, "balance_open"),
    )


def _build_consumer_axis(verified: list, candidates: list, ai_hints: dict) -> tuple[dict, int, int]:
    receipt_by_source = {}
    for signal, evidence in verified:
        if signal.signal_type == "consumer_received" and evidence.acquisition_type == "self_purchase":
            receipt_by_source.setdefault(evidence.independent_source_key, signal)
    receipt_sources = set(receipt_by_source)
    receipt_ids = {signal.id for signal in receipt_by_source.values()}
    receipt_candidates = {s.id for s, _ in candidates if s.signal_type == "consumer_received"}

    if len(receipt_sources) >= 3:
        state, label = "multiple_receipts", "多名独立用户到货"
        summary = f"已采纳 {len(receipt_sources)} 个独立自购账号的到货证据"
    elif receipt_sources:
        state = "first_receipt" if len(receipt_sources) == 1 else "growing_receipts"
        label = "首位普通用户到货" if len(receipt_sources) == 1 else "已有消费者到货"
        summary = f"已采纳 {len(receipt_sources)} 个独立自购账号的到货证据"
    else:
        state, label = "no_verified_receipt", "暂无明确自购到货证据"
        summary = "自动识别自购、送测与转发；证据不足时继续跟踪"

    receipt_times = [s.occurred_at or s.updated_at for s, _ in verified if s.id in receipt_ids]
    sample_sources = {
        evidence.independent_source_key
        for signal, evidence in verified
        if signal.signal_type == "consumer_received" and evidence.acquisition_type == "seeded"
    } - receipt_sources
    observation_by_source = {
        evidence.independent_source_key: signal
        for signal, evidence in verified
        if signal.signal_type == "consumer_received"
        and evidence.acquisition_type == "unknown"
        and evidence.independent_source_key not in receipt_sources | sample_sources
    }
    if not receipt_sources and observation_by_source:
        state, label = "observed_receipts", "出现实物开箱"
        summary = f"已采纳 {len(observation_by_source)} 个独立来源的实物展示，购买方式未注明"
        receipt_times = [s.occurred_at or s.updated_at for s in observation_by_source.values()]
    elif not receipt_sources and sample_sources:
        state, label = "seeded_samples", "出现送测样品"
        summary = f"已采纳 {len(sample_sources)} 个送测来源，尚无明确自购到货证据"

    axis = _axis(
        "consumer", "消费者样本", state, label, summary,
        receipt_ids, receipt_candidates, max(receipt_times, default=None),
        _ai_preview(candidates, ai_hints, "consumer_received"),
    )
    return axis, len(sample_sources), len(observation_by_source)


def _build_quality_axis(verified: list, candidates: list, ai_hints: dict) -> dict:
    quality_by_source = {}
    for signal, evidence in verified:
        if signal.signal_type == "quality_issue":
            quality_by_source.setdefault(evidence.independent_source_key, signal)
    quality_sources = set(quality_by_source)
    quality_ids = {signal.id for signal in quality_by_source.values()}
    quality_candidates = {s.id for s, _ in candidates if s.signal_type == "quality_issue"}

    if len(quality_sources) >= 2:
        state, label = "repeated_issue", "多来源反馈质量问题"
        summary = f"已采纳 {len(quality_sources)} 个独立来源的质量反馈，不代表整体故障率"
    elif quality_sources:
        state, label = "isolated_issue", "发现单例质量反馈"
        summary = "当前只有一个可追溯来源，暂不能推断为普遍问题"
    else:
        candidate_sources = {
            evidence.independent_source_key
            for signal, evidence in candidates
            if signal.signal_type == "quality_issue"
        }
        if len(candidate_sources) >= 2:
            state, label = "candidate_attention", "多账号反馈质量问题"
            summary = f"正在自动跟踪 {len(candidate_sources)} 个独立来源，证据尚不充分"
        else:
            state, label = "no_verified_issue", "暂无明确质量风险"
            summary = "持续识别质量反馈，证据充分后自动更新"

    quality_times = [s.occurred_at or s.updated_at for s, _ in verified if s.id in quality_ids]
    return _axis(
        "quality", "质量风险", state, label, summary,
        quality_ids, quality_candidates, max(quality_times, default=None),
        _ai_preview(candidates, ai_hints, "quality_issue"),
    )


async def build_fulfillment_snapshot(
    session: AsyncSession, product_id: int, *, signal_data: tuple[list, dict] | None = None
) -> dict:
    rows, ai_hints = signal_data if signal_data is not None else await load_product_signal_data(session, product_id)
    verified = [(s, e) for s, e, _, _ in rows if s.review_status == "verified"]
    candidates = [(s, e) for s, e, _, _ in rows if s.review_status == "candidate"]

    official_axis = _build_official_axis(verified, candidates, ai_hints)
    consumer_axis, sample_count, observation_count = _build_consumer_axis(verified, candidates, ai_hints)
    quality_axis = _build_quality_axis(verified, candidates, ai_hints)

    verified_times = [s.updated_at for s, _ in verified]
    product = await session.get(Product, product_id)
    snapshot = {
        "official": official_axis,
        "consumer": consumer_axis,
        "quality": quality_axis,
        "sample_count": sample_count,
        "observation_count": observation_count,
        "automated_count": len({s.id for s, _ in verified if _review_method(s) != "manual"}),
        "manual_count": len({s.id for s, _ in verified if _review_method(s) == "manual"}),
        "automation_mode": "automatic",
        "candidate_total": len({s.id for s, _ in candidates}),
        "last_verified_at": max(verified_times, default=None),
        "updated_at": (product.fulfillment_updated_at if product else None) or max((s.updated_at for s, _, _, _ in rows), default=None),
    }
    for axis in (snapshot["official"], snapshot["consumer"], snapshot["quality"]):
        accepted = set(axis["signal_ids"])
        if axis["key"] == "consumer":
            accepted.update(s.id for s, _ in verified if s.signal_type == "consumer_received")
        axis["automated_count"] = len({s.id for s, _ in verified if s.id in accepted and _review_method(s) != "manual"})
        axis["manual_count"] = len({s.id for s, _ in verified if s.id in accepted and _review_method(s) == "manual"})
    return snapshot


async def list_product_signals(
    session: AsyncSession, product_id: int, *, include_rejected: bool = False,
    signal_data: tuple[list, dict] | None = None, include_notes: bool = True, verified_only: bool = False,
) -> list[dict]:
    rows, ai_hints = signal_data if signal_data is not None else await load_product_signal_data(session, product_id)
    last_notes: dict[int, str] = {}
    signal_ids = [signal.id for signal, _, _, _ in rows]
    if signal_ids and include_notes:
        revisions = await session.scalars(
            select(ProductSignalRevision)
            .where(ProductSignalRevision.signal_id.in_(signal_ids))
            .order_by(ProductSignalRevision.signal_id, ProductSignalRevision.id.desc())
        )
        for revision in revisions:
            last_notes.setdefault(revision.signal_id, revision.note)

    result = []
    seen: set[int] = set()
    for signal, evidence, raw, source in rows:
        if verified_only and signal.review_status != "verified":
            continue
        if signal.id in seen or (signal.review_status == "rejected" and not include_rejected):
            continue
        seen.add(signal.id)
        result.append(
            {
                "id": signal.id,
                "product_id": signal.product_id,
                "community": signal.community,
                "signal_type": signal.signal_type,
                "signal_label": SIGNAL_LABELS.get(signal.signal_type, signal.signal_type),
                "actor_type": signal.actor_type,
                "review_status": signal.review_status,
                "review_method": _review_method(signal),
                "review_reason": ((signal.details or {}).get("automation") or {}).get("reason", "") if not signal.locked else "管理员已确认或纠正此信号",
                "occurred_at": signal.occurred_at,
                "summary": signal.summary,
                "confidence": signal.confidence,
                "source_method": signal.source_method,
                "acquisition_type": evidence.acquisition_type,
                "claim_quote": evidence.claim_quote,
                "content_id": raw.id,
                "content_title": signal.summary,
                "platform": raw.platform,
                "account": source.name if source else None,
                "url": raw.url,
                "review_note": last_notes.get(signal.id),
                "ai_hint": ai_hints.get(raw.id),
                "updated_at": signal.updated_at,
            }
        )
    return result


async def review_product_signal(
    session: AsyncSession,
    product_id: int,
    signal_id: int,
    *,
    review_status: str,
    actor_type: str | None,
    acquisition_type: str | None,
    summary: str | None,
    claim_quote: str | None,
    note: str,
) -> None:
    if review_status not in REVIEW_STATUSES:
        raise ValueError("invalid_review_status")
    product = await session.scalar(select(Product).where(Product.id == product_id).with_for_update())
    before = await build_fulfillment_snapshot(session, product_id)
    signal = await session.scalar(
        select(ProductSignal).where(
            ProductSignal.id == signal_id,
            ProductSignal.product_id == product_id,
            ProductSignal.active.is_(True),
        )
    )
    if signal is None:
        raise ValueError("signal_not_found")
    evidence = await session.scalar(
        select(ProductSignalEvidence).where(ProductSignalEvidence.signal_id == signal.id)
    )
    if evidence is None:
        raise ValueError("signal_evidence_not_found")
    raw = await session.get(RawContent, evidence.raw_content_id)
    if product is None or raw is None or raw.hidden or raw.community != product.community or signal.community != product.community:
        raise ValueError("signal_not_found")
    if acquisition_type is not None and acquisition_type not in ACQUISITION_TYPES:
        raise ValueError("invalid_acquisition_type")
    if actor_type is not None and actor_type not in ACTOR_TYPES:
        raise ValueError("invalid_actor_type")

    next_actor = actor_type or signal.actor_type
    next_acquisition = acquisition_type or evidence.acquisition_type
    next_summary = (summary or signal.summary).strip()
    next_quote = (claim_quote or evidence.claim_quote or "").strip()
    if review_status == "verified":
        if not next_summary or not next_quote:
            raise ValueError("verified_signal_requires_summary_and_quote")
        if signal.signal_type == "consumer_received" and next_acquisition == "unknown":
            raise ValueError("receipt_requires_acquisition_type")
        if (
            signal.signal_type == "consumer_received"
            and next_acquisition == "self_purchase"
            and next_actor != "user"
        ):
            raise ValueError("self_purchase_receipt_requires_user_actor")
        if signal.signal_type in OFFICIAL_TYPES and next_actor != "official":
            raise ValueError("official_signal_requires_official_actor")

    previous = signal.review_status
    signal.review_status = review_status
    signal.actor_type = next_actor
    signal.summary = next_summary
    signal.locked = review_status != "candidate"
    signal.updated_at = utcnow()
    product.fulfillment_updated_at = signal.updated_at
    evidence.acquisition_type = next_acquisition
    evidence.claim_quote = next_quote or None
    session.add(
        ProductSignalRevision(
            signal_id=signal.id,
            actor="admin",
            previous_status=previous,
            next_status=review_status,
            note=note.strip() or f"履约信号审核：{previous} → {review_status}",
        )
    )
    await session.flush()
    from app.services.fulfillment_revisions import record_product_fulfillment_change

    if product.monitor_status == "watching" and product.monitor_target_id:
        await refresh_product_schedule(session, product)
    await record_product_fulfillment_change(session, product_id, before, await build_fulfillment_snapshot(session, product_id), "履约信号核验")


async def capture_content_fulfillment(session: AsyncSession, content_id: int) -> dict[int, dict]:
    """在原文隐藏、删除或修订前，保存受影响商品的公开状态。"""
    product_ids = set(await session.scalars(select(ProductSignal.product_id).join(
        ProductSignalEvidence, ProductSignalEvidence.signal_id == ProductSignal.id,
    ).where(ProductSignalEvidence.raw_content_id == content_id)))
    product_ids.update(await session.scalars(select(Event.product_id).join(Evidence).where(
        Evidence.raw_content_id == content_id, Event.product_id.is_not(None),
    )))
    raw = await session.get(RawContent, content_id)
    version = await session.scalar(select(ContentVersion).where(
        ContentVersion.raw_content_id == content_id,
    ).order_by(ContentVersion.version.desc()).limit(1))
    if raw and version:
        for product in await session.scalars(select(Product).where(Product.community == raw.community)):
            if matches_product_text(version.title, version.text, product.watch_terms or []):
                product_ids.add(product.id)
    result = {}
    for product_id in sorted(product_ids):
        await session.scalar(select(Product.id).where(Product.id == product_id).with_for_update())
        result[product_id] = await build_fulfillment_snapshot(session, product_id)
    return result
