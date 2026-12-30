"""已过明细保留期的 AI 用量，按北京时间与任务汇总。"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import delete, func, select, union_all
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import beijing_date
from app.models import AiDailyStat, AiUsage


async def _save_days(session: AsyncSession, rows) -> None:
    grouped = {}
    for row in rows:
        if row.status == "deferred":  # 等待额度或冷却，没有实际调用。
            continue
        day = beijing_date(row.created_at)
        bucket = grouped.setdefault((day, row.task), dict(
            stat_date=day, task=row.task, calls=0, succeeded=0, prompt_tokens=0,
            completion_tokens=0, total_tokens=0, cost=Decimal(0),
        ))
        bucket["calls"] += 1
        bucket["succeeded"] += int(row.status == "ok")
        bucket["prompt_tokens"] += row.prompt_tokens
        bucket["completion_tokens"] += row.completion_tokens
        bucket["total_tokens"] += row.total_tokens
        bucket["cost"] += Decimal(str(row.cost))
    if not grouped:
        return
    sqlite = session.get_bind().dialect.name == "sqlite"
    statement = (sqlite_insert if sqlite else mysql_insert)(AiDailyStat)
    increments = statement.excluded if sqlite else statement.inserted
    updates = {col.name: col + increments[col.name] for col in AiDailyStat.__table__.columns if not col.primary_key}
    if sqlite:
        statement = statement.on_conflict_do_update(index_elements=["stat_date", "task"], set_=updates)
    else:
        statement = statement.on_duplicate_key_update(**updates)
    await session.execute(statement, [grouped[key] for key in sorted(grouped)])


async def archive_usage(session: AsyncSession, cutoff: datetime, *, size: int, batches: int) -> int:
    """每批锁定、删除和累计在同一事务，失败时不会留下只删明细或只加统计的半批。"""
    removed = 0
    for _ in range(batches):
        rows = (await session.execute(
            select(AiUsage.id, AiUsage.created_at, AiUsage.task, AiUsage.status, AiUsage.prompt_tokens,
                   AiUsage.completion_tokens, AiUsage.total_tokens, AiUsage.cost)
            .where(AiUsage.created_at < cutoff).order_by(AiUsage.created_at, AiUsage.id)
            .limit(size).with_for_update(skip_locked=True)
        )).all()
        if not rows:
            break
        try:
            result = await session.execute(delete(AiUsage).where(AiUsage.id.in_([r.id for r in rows])))
            if result.rowcount != len(rows):
                # SQLite 无行锁。并发清理已挪走部分记录时整批重读。
                await session.rollback()
                continue
            await _save_days(session, rows)
            await session.commit()
        except Exception:
            await session.rollback()
            raise
        removed += len(rows)
    return removed


async def lifetime_usage(session: AsyncSession) -> tuple[int, int, float]:
    """单条语句同时读取明细和归档，避免在清理提交的边界上重复计数。"""
    totals = union_all(
        select(func.count().label("calls"), func.sum(AiUsage.total_tokens).label("tokens"),
               func.sum(AiUsage.cost).label("cost")).where(AiUsage.status != "deferred"),
        select(func.sum(AiDailyStat.calls), func.sum(AiDailyStat.total_tokens), func.sum(AiDailyStat.cost)),
    ).subquery()
    calls, tokens, cost = (await session.execute(
        select(func.sum(totals.c.calls), func.sum(totals.c.tokens), func.sum(totals.c.cost))
    )).one()
    return int(calls or 0), int(tokens or 0), float(cost or 0)
