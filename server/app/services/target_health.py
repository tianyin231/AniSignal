"""后台来源健康。近 7 天与统计页同用北京时间自然日，明细清理不影响累计。"""

from datetime import datetime, time, timedelta

from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import BJ_OFFSET, beijing_date
from app.models import CollectionDailyStat, CollectRun


def _week(row) -> dict:
    runs = int(row.runs)
    complete = runs == row.detailed
    fetched = int(row.fetched) if complete else None
    updated = int(row.updated) if row.updated is not None and complete else None
    reliable = complete and runs >= 3 and not row.partial
    mean_ms = (row.duration or 0) / runs
    return {
        "weekly_runs": runs,
        "weekly_fetched": fetched,
        "weekly_new": int(row.added),
        "weekly_updated": updated,
        "weekly_unchanged": bool(reliable and row.added == 0 and updated == 0),
        "weekly_filtered_all": fetched if reliable and fetched and fetched == row.filtered else None,
        "weekly_slow_seconds": round(mean_ms / 1000) if complete and runs >= 3 and mean_ms >= 20000 else None,
    }


async def target_health(session: AsyncSession, ids: list[int]) -> dict[int, dict]:
    today = beijing_date()
    start = today - timedelta(days=6)
    day = CollectionDailyStat
    totals = dict((await session.execute(
        select(day.target_id, func.sum(day.items_new)).where(day.target_id.in_(ids)).group_by(day.target_id)
    )).all())
    weekly = await session.execute(
        select(day.target_id, func.sum(day.runs).label("runs"), func.sum(day.detailed_runs).label("detailed"),
               func.sum(day.items_fetched).label("fetched"), func.sum(day.items_filtered).label("filtered"),
               func.sum(day.items_new).label("added"), func.sum(day.items_updated).label("updated"),
               func.sum(day.duration_ms).label("duration"),
               func.count(case((day.status == "partial", 1))).label("partial"))
        .where(day.target_id.in_(ids), day.stat_date.between(start, today), day.status.in_(("success", "partial")))
        .group_by(day.target_id)
    )
    result = {row.target_id: _week(row) for row in weekly}

    # 旧库或导入数据没有日统计时才读明细；两个口径不相加。
    missing = [target_id for target_id in ids if target_id not in totals]
    if missing:
        run = CollectRun
        since = datetime.combine(start, time.min) - BJ_OFFSET
        totals.update((await session.execute(
            select(run.target_id, func.sum(run.items_new)).where(run.target_id.in_(missing)).group_by(run.target_id)
        )).all())
        rows = await session.execute(
            select(run.target_id, func.count().label("runs"), func.count(run.items_fetched).label("detailed"),
                   func.sum(run.items_fetched).label("fetched"), func.sum(run.items_filtered).label("filtered"),
                   func.sum(run.items_new).label("added"), func.sum(run.items_updated).label("updated"),
                   func.sum(run.duration_ms).label("duration"),
                   func.count(case((run.status == "partial", 1))).label("partial"))
            .where(run.target_id.in_(missing), func.coalesce(run.finished_at, run.started_at) >= since,
                   run.status.in_(("success", "partial")))
            .group_by(run.target_id)
        )
        result.update({row.target_id: _week(row) for row in rows})
    for target_id, total in totals.items():
        result.setdefault(target_id, {})["total_items_new"] = int(total)
    return result
