"""仅在手动刷新成功时替换已有字幕，首次并发填充时保留先写入的结果。"""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import utcnow
from app.models.content import SubtitleCache
from app.schemas.api import PublicContentItem


async def subtitle_times(session: AsyncSession, ids: list[int]) -> dict[int, datetime]:
    """列表只批量查最近一次成功时间，不加载字幕正文。"""
    if not ids:
        return {}
    rows = await session.execute(
        select(SubtitleCache.raw_content_id, func.max(SubtitleCache.fetched_at))
        .where(SubtitleCache.raw_content_id.in_(ids))
        .group_by(SubtitleCache.raw_content_id)
    )
    return dict(rows.all())


async def mark_subtitles(session: AsyncSession, items: list[PublicContentItem]) -> None:
    ids = [item.id for item in items if item.platform == "bilibili" and item.content_type == "video"]
    times = await subtitle_times(session, ids)
    for item in items:
        item.has_subtitles = item.id in times


async def save_subtitles(session: AsyncSession, content_id: int, result: dict, *, refresh: bool) -> None:
    key = {"raw_content_id": content_id, "page": result["page"]}
    values = {"payload": result, "fetched_at": utcnow()}
    if session.get_bind().dialect.name == "sqlite":
        stmt = sqlite_insert(SubtitleCache).values(**key, **values)
        updates = {k: stmt.excluded[k] for k in values}
        stmt = stmt.on_conflict_do_update(set_=updates) if refresh else stmt.on_conflict_do_nothing()
    else:
        stmt = mysql_insert(SubtitleCache).values(**key, **values)
        updates = {k: stmt.inserted[k] for k in values} if refresh else {"page": stmt.inserted.page}
        stmt = stmt.on_duplicate_key_update(**updates)
    await session.execute(stmt)
