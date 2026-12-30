"""个人单页监控的增量分发、历史摘录与条件提醒。"""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import CustomFeed, CustomFeedItem, CustomSourceItem
from app.schemas.content import NormalizedContent
from app.services.web_parser import matching_page_terms


def page_snapshots(source_id: int, signature: str):
    return select(CustomSourceItem).where(
        CustomSourceItem.source_id == source_id,
        CustomSourceItem.external_id.like(f"pw:{signature}:%"),
    )


def _present(page: NormalizedContent, terms: list[str]) -> list[str]:
    return matching_page_terms(page.extra.get("page_title"), page.text, terms)


def _decision(previous: NormalizedContent | None, page: NormalizedContent, filters: dict) -> dict:
    direction = filters.get("alert_when")
    matched = []
    baseline = previous is None or page.extra.get("change_label") == "初始快照"
    if direction and not baseline:
        terms = filters["alert_terms"]
        before = _present(previous, terms)
        after = _present(page, terms)
        left, right = (after, before) if direction == "appears" else (before, after)
        matched = [term for term in left if term not in right]
    return {
        "notify_eligible": not baseline and (not direction or bool(matched)),
        "change_detail": {
            "change_label": "初始快照" if baseline else page.extra.get("change_label"),
            "change_lines": [] if baseline else page.extra.get("change_lines") or [],
            "alert_when": direction,
            "matched_terms": matched,
        },
    }


async def pending_pages(session: AsyncSession, feed: CustomFeed, signature: str) -> list[tuple[NormalizedContent, dict]]:
    """先按相邻快照判定，再应用个人内容筛选。新订阅只取当前基线，不追推他人历史。"""
    query = page_snapshots(feed.source_id, signature)
    cursor = feed.page_cursor
    if cursor is None and feed.last_collected_at:
        # 升级后的首次采集，从旧版本最近收录的记录衔接。
        cursor = await session.scalar(select(CustomFeedItem.external_id).where(
            CustomFeedItem.feed_id == feed.id, CustomFeedItem.external_id.like(f"pw:{signature}:%"),
        ).order_by(CustomFeedItem.id.desc()).limit(1))
    previous_row = await session.scalar(query.where(CustomSourceItem.external_id == cursor)) if cursor else None
    previous = None
    if previous_row is None:
        query = query.order_by(CustomSourceItem.id.desc()).limit(1)
    else:
        query = query.where(CustomSourceItem.id > previous_row.id).order_by(CustomSourceItem.id)
        previous = NormalizedContent.model_validate(previous_row.normalized)
    pending = []
    for row in await session.scalars(query):
        page = NormalizedContent.model_validate(row.normalized)
        decision = _decision(previous, page, feed.filters or {})
        if previous is None:
            page.title = f"[初始快照] {page.extra.get('page_title') or feed.name}"[:240]
        pending.append((page, decision))
        previous = page
    return pending
