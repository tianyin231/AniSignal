"""Async engine / session 工厂。"""

from collections.abc import AsyncIterator

from sqlalchemy import event
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from sqlalchemy.orm import Session

from app.config import get_settings


@event.listens_for(Session, "after_flush")
def _sync_versions(session, context):
    from app.services.public_cache import track_visibility_changes
    from app.services.topic_index import track_topic_changes

    track_visibility_changes(session)
    track_topic_changes(session)
    # 只读入口和迁移无需加载正文、媒体和解析服务。
    if session.new or session.deleted or session.dirty:
        from app.models.content import ContentVersion

        if any(
            isinstance(item, ContentVersion)
            for group in (session.new, session.deleted, session.dirty)
            for item in group
        ):
            from app.services.revision_index import sync_revision_index

            sync_revision_index(session, context)


@event.listens_for(Session, "after_flush_postexec")
def _sync_topics(session, context):
    from app.services.topic_index import refresh_topics

    refresh_topics(session, context)


@event.listens_for(Session, "before_commit")
def _publish_content_changes(session):
    from app.services.public_cache import publish_visibility_changes

    publish_visibility_changes(session)


def _engine_kwargs(database_url: str) -> dict:
    if database_url.startswith("sqlite"):
        # 本地测试用：等待锁而不是立刻报 database is locked
        return {"connect_args": {"timeout": 30}}
    return {"pool_pre_ping": True, "pool_recycle": 3600, "pool_size": 5, "max_overflow": 5}


_db_url = get_settings().resolved_database_url
engine = create_async_engine(_db_url, **_engine_kwargs(_db_url))
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)


async def get_session() -> AsyncIterator[AsyncSession]:
    """FastAPI 依赖。"""
    async with SessionLocal() as session:
        yield session
