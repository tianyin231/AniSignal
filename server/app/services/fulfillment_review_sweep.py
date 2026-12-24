"""补齐履约审核：版本不完整才付费，失败冷却后继续，人工锁定不触碰。"""

from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import utcnow
from app.models import AiUsage, ContentReview, ContentVersion, Product, ProductSignal, ProductSignalEvidence, RawContent
from app.services.ai import ai_available, get_ai_config
from app.services.fulfillment_automation import has_current_fulfillment_review
from app.services.html import strip_html_plain
from app.services.product_matching import matches_product_text

REVIEW_BATCH_SIZE = 8
REVIEW_COOLDOWN_MS = 30 * 60 * 1000


async def enqueue_pending_fulfillment_reviews(
    session: AsyncSession, redis, enqueue_review, *, now: datetime | None = None,
    limit: int = REVIEW_BATCH_SIZE,
) -> dict:
    """enqueue_review 接受内容 ID 列表；生产与本地调度共用同一选择和冷却规则。"""
    if not ai_available(await get_ai_config(session)):
        return {"candidates": 0, "queued": 0, "skipped_reason": "ai_not_configured"}
    now = now or utcnow()
    last_attempt = select(func.max(AiUsage.created_at)).where(
        AiUsage.task == "review_content", AiUsage.ref_id == RawContent.id,
    ).correlate(RawContent).scalar_subquery()
    rows = (await session.execute(select(
        RawContent.id,
        ContentVersion.version.label("version"),
        ContentVersion.title.label("title"),
        ContentVersion.text.label("text"),
        ContentReview.fulfillment,
        Product.id.label("product_id"),
        Product.watch_terms.label("watch_terms"),
    ).join(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
    .join(ProductSignalEvidence, ProductSignalEvidence.raw_content_id == RawContent.id)
    .join(ProductSignal, ProductSignal.id == ProductSignalEvidence.signal_id)
    .join(Product, Product.id == ProductSignal.product_id)
    .outerjoin(ContentReview, ContentReview.raw_content_id == RawContent.id).where(
        RawContent.hidden.is_(False),
        RawContent.platform != "xiaoheihe",
        ProductSignalEvidence.role != "excluded",
        ProductSignal.active.is_(True), ProductSignal.locked.is_(False),
        ProductSignal.community == RawContent.community, Product.community == RawContent.community,
        last_attempt.is_(None) | (last_attempt <= now - timedelta(minutes=10)),
    ).order_by(RawContent.id))).all()
    text_cache: dict[int, tuple[str, str]] = {}
    contents = {}
    for row in rows:
        # 与 curation._review_candidates 保持一致：仅当正文/标题仍命中商品关注词时才要求履约审核，
        # 防止历史关联证据因词表调整不再被审核器纳入 product_context 而每 30 分钟死循环。
        terms = [t for t in (row.watch_terms or []) if isinstance(t, str) and len(t.strip()) >= 2]
        if not terms:
            continue
        cached_text = text_cache.get(row.id)
        if cached_text is None:
            cached_text = (row.title or "", strip_html_plain(row.text or ""))
            text_cache[row.id] = cached_text
        title, plain_text = cached_text
        if not any(matches_product_text(title, plain_text, [term]) for term in terms):
            continue
        value = contents.setdefault(row.id, {"row": row, "products": set()})
        value["products"].add(row.product_id)
    pending = [value["row"] for value in contents.values() if not has_current_fulfillment_review(
        value["row"].fulfillment, content_version=value["row"].version, product_ids=value["products"],
    )]
    queued = 0
    claimed = 0
    for row in pending:
        # 与现有审核 job 去重互补：任务失败/缺字段也不会每个调度 tick 重新付费。
        if not await redis.set(
            f"anisignal:fulfillment-review:{row.id}:{row.version}", "1", nx=True, px=REVIEW_COOLDOWN_MS,
        ):
            continue
        claimed += 1
        if await enqueue_review([row.id]) is not None:
            queued += 1
        if claimed >= limit:
            break
    return {"candidates": len(pending), "queued": queued, "skipped_reason": None}
