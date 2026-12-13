"""公开列表共用的摘要和最新互动指标。"""

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

_EXCERPT_LEN = 140


async def latest_metrics(session: AsyncSession, content_ids: list[int]) -> dict[int, dict]:
    from app.models import MetricSnapshot

    if not content_ids:
        return {}
    latest_sq = (
        select(
            MetricSnapshot.raw_content_id.label("raw_content_id"),
            func.max(MetricSnapshot.id).label("snapshot_id"),
        )
        .where(MetricSnapshot.raw_content_id.in_(content_ids))
        .group_by(MetricSnapshot.raw_content_id)
        .subquery()
    )
    rows = await session.execute(
        select(MetricSnapshot).join(
            latest_sq, MetricSnapshot.id == latest_sq.c.snapshot_id
        )
    )
    return {snapshot.raw_content_id: snapshot.metrics for snapshot in rows.scalars()}


def excerpt(text: str) -> str | None:
    text = (text or "").strip()
    if not text:
        return None
    if "<" in text and ">" in text:
        import bleach

        text = bleach.clean(text, tags=[], strip=True).strip()
    return text[:_EXCERPT_LEN] + ("…" if len(text) > _EXCERPT_LEN else "")
