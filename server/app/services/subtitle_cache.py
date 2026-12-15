"""仅在手动刷新成功时替换已有字幕，首次并发填充时保留先写入的结果。"""

from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import utcnow
from app.models.content import SubtitleCache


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
