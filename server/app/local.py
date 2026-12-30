"""本地测试入口：`uv run python -m app.local`

零依赖跑通面板全链路（不需要 Docker / MySQL / Redis）：
- SQLite（./server/local.db）自动建表；
- 采集任务在当前进程内执行（LocalQueue），调度循环由 API lifespan 启动；
- 与正式部署一样从空库开始，在管理看板导入需要的预设信源；
- B 站采集需安装 bili CLI 并放入 PATH，或设置 ANISIGNAL_BILI_BIN。

启动后打开 web（npm run dev）访问 http://localhost:3000/admin，
Token 默认 local-dev（可用 ANISIGNAL_ADMIN_TOKEN 覆盖）。
"""

import asyncio
import os

# 必须在导入任何 app 模块之前设置（Settings 有 lru_cache，engine 在模块级创建）
os.environ.setdefault("ANISIGNAL_LOCAL_MODE", "1")
os.environ.setdefault("ANISIGNAL_DATABASE_URL", "sqlite+aiosqlite:///./local.db")
os.environ.setdefault("ANISIGNAL_ADMIN_TOKEN", "local-dev")
os.environ.setdefault("ANISIGNAL_NEWS_UNIFIED_ENABLED", "true")

import uvicorn  # noqa: E402
from sqlalchemy import inspect  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.db import engine  # noqa: E402
from app.models import Base  # noqa: E402
from app.release_tags import backfill_release_tags  # noqa: E402
from app.services.revision_index import backfill_revision_index  # noqa: E402


async def init_db() -> None:
    async with engine.begin() as conn:
        if engine.dialect.name == "sqlite":
            # 浏览页面的读事务不应阻塞后台采集写入。
            await conn.exec_driver_sql("PRAGMA journal_mode=WAL")
        has_topics = await conn.run_sync(lambda db: inspect(db).has_table("content_topics"))
        await conn.run_sync(Base.metadata.create_all)
        # 本地 SQLite 不走 Alembic，create_all 不会给已有表补列。
        if engine.dialect.name == "sqlite":
            columns = await conn.run_sync(lambda db: inspect(db).get_columns("content_versions"))
            if not any(c["name"] == "release_tag" for c in columns):
                await conn.exec_driver_sql("ALTER TABLE content_versions ADD COLUMN release_tag VARCHAR(16)")
                await conn.run_sync(backfill_release_tags)
                await conn.exec_driver_sql("CREATE INDEX ix_content_versions_release_tag ON content_versions(release_tag)")
            for table, definitions in (
                ("content_versions", (("source_json", "JSON"),)),
                ("collect_targets", (("last_change_at", "DATETIME"),)),
                ("bot_deliveries", (("claimed_at", "DATETIME"), ("confirmed_at", "DATETIME"))),
                ("custom_feeds", (("page_cursor", "VARCHAR(64)"), ("rule_error", "VARCHAR(160)"))),
                ("custom_feed_items", (("notify_eligible", "BOOLEAN NOT NULL DEFAULT 1"), ("change_detail", "JSON"))),
            ):
                existing = await conn.run_sync(lambda db: {c["name"] for c in inspect(db).get_columns(table)})
                for name, column_type in definitions:
                    if name not in existing:
                        await conn.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN {name} {column_type}")
                        if name == "last_change_at":
                            await conn.exec_driver_sql("""
                                UPDATE collect_targets SET last_change_at = (
                                    SELECT MAX(COALESCE(finished_at, started_at)) FROM collect_runs
                                    WHERE target_id = collect_targets.id AND status IN ('success', 'partial')
                                      AND (items_new > 0 OR items_updated > 0)
                                ) WHERE last_success_at IS NOT NULL AND last_change_at IS NULL
                            """)
                        if name == "notify_eligible":
                            await conn.exec_driver_sql("UPDATE custom_feed_items SET notify_eligible = 0 "
                                                       "WHERE platform = 'web_page' AND external_id LIKE 'pw:%:init:%'")
            await conn.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_bot_deliveries_created_at ON bot_deliveries(created_at)")
            raw_columns = await conn.run_sync(lambda db: {c["name"] for c in inspect(db).get_columns("raw_contents")})
            for name, column_type in (
                ("raw_only", "BOOLEAN NOT NULL DEFAULT 0"),
                ("manual_hidden", "BOOLEAN"), ("revision_count", "INTEGER NOT NULL DEFAULT 0"),
                ("has_source_revision", "BOOLEAN NOT NULL DEFAULT 0"), ("last_revision_at", "DATETIME"),
            ):
                if name not in raw_columns:
                    await conn.exec_driver_sql(f"ALTER TABLE raw_contents ADD COLUMN {name} {column_type}")
            if "latest_version_id" not in raw_columns:
                await conn.exec_driver_sql("ALTER TABLE raw_contents ADD COLUMN latest_version_id INTEGER")
                await conn.exec_driver_sql(
                    "UPDATE raw_contents SET latest_version_id = (SELECT id FROM content_versions "
                    "WHERE raw_content_id = raw_contents.id ORDER BY version DESC LIMIT 1)"
                )
            if "latest_category" not in raw_columns:
                await conn.exec_driver_sql("ALTER TABLE raw_contents ADD COLUMN latest_category VARCHAR(32)")
            indexes = await conn.run_sync(lambda db: inspect(db).get_indexes("raw_contents"))
            if not any(i["name"] == "ix_raw_contents_feed_filter" for i in indexes):
                await conn.exec_driver_sql(
                    "UPDATE raw_contents SET latest_category = "
                    "(SELECT category FROM content_versions WHERE id = raw_contents.latest_version_id)"
                )
                await conn.exec_driver_sql("CREATE INDEX ix_raw_contents_feed_filter ON raw_contents"
                                           "(community, hidden, raw_only, collected_at, latest_category, latest_version_id)")
            if not any(i["name"] == "ix_raw_contents_last_revision_at" for i in indexes):
                await conn.run_sync(backfill_revision_index)
                await conn.exec_driver_sql("CREATE INDEX ix_raw_contents_last_revision_at ON raw_contents(last_revision_at)")
            if not has_topics:
                from app.services.topic_index import backfill_topics

                await conn.run_sync(backfill_topics)


def main() -> None:
    settings = get_settings()
    asyncio.run(init_db())
    print("=" * 56)
    print("AniSignal 本地测试模式")
    print(f"  API       http://127.0.0.1:8000  (docs: /docs)")
    print(f"  Admin     http://localhost:3000/admin  (web: npm run dev)")
    print("  数据库    SQLite" if settings.database_url.startswith("sqlite") else "  数据库    MySQL")
    print("=" * 56)
    uvicorn.run("app.api.main:app", host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
