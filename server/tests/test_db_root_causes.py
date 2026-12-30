"""Regression tests for DB root-cause optimizations (migration 0070, bot dedup, cache versioning)."""

from __future__ import annotations

import importlib.util
from datetime import timedelta
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.clock import utcnow
from app.models import (
    Base,
    BotDelivery,
    BotTarget,
    ContentMatch,
    ContentReview,
    ContentVersion,
    RawContent,
    SiteSetting,
    Source,
)
from app.services import bot, bot_news, collect, custom_policy, public_cache


def _load_migration_0070():
    path = Path(__file__).parents[1] / "alembic/versions/0070_db_perf_indexes.py"
    spec = importlib.util.spec_from_file_location("mig_0070", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, str] = {}

    async def get(self, key: str):
        return self.store.get(key)

    async def set(self, key: str, value: str, nx: bool = False, ex: int | None = None):
        if nx and key in self.store:
            return False
        self.store[key] = value
        return True

    async def delete(self, *keys: str):
        for key in keys:
            self.store.pop(key, None)


def _create_min_tables(conn, *, legacy_signal_index: bool) -> None:
    conn.execute(sa.text("CREATE TABLE raw_contents (id INTEGER PRIMARY KEY, platform VARCHAR(32), content_type VARCHAR(16), collected_at DATETIME, hidden BOOLEAN, community VARCHAR(16), published_at DATETIME)"))
    conn.execute(sa.text("CREATE TABLE content_versions (id INTEGER PRIMARY KEY, raw_content_id INTEGER, version INTEGER)"))
    conn.execute(sa.text("CREATE TABLE metric_snapshots (id INTEGER PRIMARY KEY, raw_content_id INTEGER, view_count INTEGER)"))
    conn.execute(sa.text("CREATE TABLE content_matches (id INTEGER PRIMARY KEY, is_same_event BOOLEAN, confidence FLOAT, left_raw_id INTEGER, right_raw_id INTEGER)"))
    conn.execute(sa.text("CREATE TABLE product_signals (id INTEGER PRIMARY KEY, product_id INTEGER)"))
    conn.execute(sa.text("CREATE TABLE product_signal_evidences (id INTEGER PRIMARY KEY, signal_id INTEGER)"))
    conn.execute(sa.text("CREATE TABLE evidences (id INTEGER PRIMARY KEY, event_id INTEGER)"))
    conn.execute(sa.text("CREATE TABLE bot_deliveries (id INTEGER PRIMARY KEY, target_id INTEGER, status VARCHAR(20), kind VARCHAR(20), created_at DATETIME, updated_at DATETIME)"))
    conn.execute(sa.text("CREATE TABLE content_reviews (raw_content_id INTEGER PRIMARY KEY, relevant BOOLEAN, promotional BOOLEAN, violation BOOLEAN, news JSON)"))

    conn.execute(sa.text("CREATE INDEX ix_raw_contents_hidden ON raw_contents (hidden)"))
    conn.execute(sa.text("CREATE INDEX ix_raw_contents_community ON raw_contents (community)"))
    conn.execute(sa.text("CREATE INDEX ix_content_versions_raw_content_id ON content_versions (raw_content_id)"))
    conn.execute(sa.text("CREATE INDEX ix_metric_snapshots_content_id ON metric_snapshots (raw_content_id, id)"))
    conn.execute(sa.text("CREATE INDEX ix_content_matches_same_confidence ON content_matches (is_same_event, confidence)"))
    conn.execute(sa.text("CREATE INDEX ix_product_signals_product_id ON product_signals (product_id)"))
    sig_idx = "ix_signal_evidences_signal_id" if legacy_signal_index else "ix_product_signal_evidences_signal_id"
    conn.execute(sa.text(f"CREATE INDEX {sig_idx} ON product_signal_evidences (signal_id)"))
    conn.execute(sa.text("CREATE INDEX ix_evidences_event_id ON evidences (event_id)"))
    conn.execute(sa.text("CREATE INDEX ix_bot_deliveries_target_id ON bot_deliveries (target_id)"))


@pytest.mark.parametrize("legacy_signal_index", [False, True])
def test_migration_0070_upgrade_idempotent_and_downgrade(legacy_signal_index: bool):
    mig = _load_migration_0070()
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        _create_min_tables(conn, legacy_signal_index=legacy_signal_index)
        conn.execute(
            sa.text(
                "INSERT INTO content_reviews (raw_content_id, relevant, promotional, violation, news) VALUES "
                "(1, 1, 0, 0, '{\"newsworthy\": true, \"content_hash\": \"abc\", \"content_version\": 3}'), "
                "(2, 1, 0, 0, '{\"newsworthy\": false, \"content_hash\": \"def\", \"content_version\": \"bad\"}'), "
                "(3, 0, 0, 0, NULL)"
            )
        )
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mig.upgrade()
            mig.upgrade()  # idempotent

        rows = conn.execute(
            sa.text(
                "SELECT raw_content_id, news_newsworthy, news_content_hash, news_content_version "
                "FROM content_reviews ORDER BY raw_content_id"
            )
        ).all()
        assert rows == [
            (1, 1, "abc", 3),
            (2, 0, "def", None),
            (3, None, None, None),
        ]

        insp = sa.inspect(conn)
        assert "ix_content_reviews_news_state" in {i["name"] for i in insp.get_indexes("content_reviews")}
        assert "ix_raw_contents_plat_type_collected" in {i["name"] for i in insp.get_indexes("raw_contents")}
        bd_idx = {i["name"] for i in insp.get_indexes("bot_deliveries")}
        assert {
            "ix_bot_deliveries_status_updated",
            "ix_bot_deliveries_target_status_kind_created",
            "ix_bot_deliveries_target_status_updated",
        }.issubset(bd_idx)
        assert "ix_bot_deliveries_target_id" not in bd_idx
        sig_idx = {i["name"] for i in insp.get_indexes("product_signal_evidences")}
        assert "ix_product_signal_evidences_signal_id" not in sig_idx
        assert "ix_signal_evidences_signal_id" not in sig_idx

        with Operations.context(ctx):
            mig.downgrade()
        insp = sa.inspect(conn)
        cols = {c["name"] for c in insp.get_columns("content_reviews")}
        assert not {"news_newsworthy", "news_content_hash", "news_content_version"} & cols
        assert "ix_bot_deliveries_target_id" in {i["name"] for i in insp.get_indexes("bot_deliveries")}
    engine.dispose()


@pytest.mark.asyncio
async def test_review_news_columns_sync_known_keys_and_release_split():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)

    now = utcnow()
    async with factory() as session:
        src = Source(platform="bilibili", external_id="1", name="官方", identity="official")
        session.add(src)
        await session.flush()
        raw1 = RawContent(platform="bilibili", content_type="dynamic", external_id="r1", community="wuwa", source_id=src.id, content_hash="h1")
        raw2 = RawContent(platform="bilibili", content_type="dynamic", external_id="r2", community="wuwa", source_id=src.id, content_hash="h2")
        session.add_all([raw1, raw2])
        await session.flush()
        v1 = ContentVersion(raw_content_id=raw1.id, version=1, parsed_at=now - timedelta(hours=2), title="t1", text="x")
        v2 = ContentVersion(raw_content_id=raw2.id, version=1, parsed_at=now - timedelta(hours=2), title="t2", text="y")
        session.add_all([v1, v2])
        session.add(ContentMatch(left_raw_id=raw1.id, right_raw_id=raw2.id, is_same_event=True, confidence=0.95, model="m"))
        review = ContentReview(raw_content_id=raw1.id, news={"newsworthy": True, "content_hash": "h1", "content_version": 1}, model="m")
        session.add(review)
        await session.commit()

        assert (review.news_newsworthy, review.news_content_hash, review.news_content_version) == (True, "h1", 1)
        review.news = {"newsworthy": False, "content_hash": "h1b", "content_version": 2}
        await session.commit()
        assert (review.news_newsworthy, review.news_content_hash, review.news_content_version) == (False, "h1b", 2)
        review.news = None
        await session.commit()
        assert (review.news_newsworthy, review.news_content_hash, review.news_content_version) == (None, None, None)

        # _with_release_keys matches regardless of whether item id is on left or right side.
        res = await bot._with_release_keys(session, [{"id": raw2.id, "identity": "official"}])
        assert res[0]["same_release_keys"] == [f"release:wuwa:{raw1.id}", f"release:wuwa:{raw2.id}"]

        target = BotTarget(name="t", umo="u1", enabled=True, config={})
        session.add(target)
        await session.flush()
        # Old (>7d) row with notification_keys + old legacy row without notification_keys + recent row.
        session.add_all([
            BotDelivery(
                target_id=target.id, dedupe_key=f"updates:{target.id}:oldkey1", kind="updates", body="b",
                status="accepted", created_at=now - timedelta(days=10), updated_at=now - timedelta(days=10),
                brief={"notification_keys": ["k-old", "topic:expired"], "items": []},
            ),
            BotDelivery(
                target_id=target.id, dedupe_key=f"daily:{target.id}:leg1", kind="daily", body="b",
                status="accepted", created_at=now - timedelta(days=12), updated_at=now - timedelta(days=12),
                brief={"items": [{"dedupe": "legacy-dedupe-1"}]},
            ),
            BotDelivery(
                target_id=target.id, dedupe_key=f"updates:{target.id}:recent1", kind="updates", body="b",
                status="accepted", created_at=now - timedelta(hours=1), updated_at=now - timedelta(hours=1),
                brief={"notification_keys": ["k-recent", "topic:fresh"], "items": []},
            ),
        ])
        await session.commit()

        known = await bot.known_notification_keys(session, target.id, now)
        assert {"k-old", "oldkey1", "legacy-dedupe-1", "k-recent", "topic:fresh", "recent1"}.issubset(known)
        assert "topic:expired" not in known

        # dedupe_pending_news returns immediately when no pending/failed rows exist.
        assert await bot_news.dedupe_pending_news(session, target.id, now) == {"checked": 0, "cancelled": 0}

        # insert_ignoring_duplicate skips redundant INSERT when row already exists.
        await custom_policy.insert_ignoring_duplicate(session, SiteSetting, key="collector_budget_bilibili", value={"total": 1})
        await session.commit()
        executed = []

        def _capture(_conn, _cursor, statement, *_args):
            executed.append(statement)

        sa.event.listen(engine.sync_engine, "before_cursor_execute", _capture)
        try:
            await custom_policy.insert_ignoring_duplicate(session, SiteSetting, key="collector_budget_bilibili", value={"total": 99})
        finally:
            sa.event.remove(engine.sync_engine, "before_cursor_execute", _capture)
        assert not any(stmt.lstrip().upper().startswith("INSERT") for stmt in executed)
    await engine.dispose()


@pytest.mark.asyncio
async def test_visibility_version_and_draw_backfill_throttle(session):
    from app.models import RawContent

    fake = _FakeRedis()
    raw = RawContent(platform="rss", external_id="cache-probe", content_type="notice")
    session.add(raw)
    await session.commit()
    raw_id = raw.id
    v0 = await public_cache.visibility_key(session)
    raw.hidden = True
    await session.flush()
    await session.rollback()
    assert await public_cache.visibility_key(session) == v0
    raw = await session.get(RawContent, raw_id)
    raw.last_seen_at = utcnow()
    await session.commit()
    assert await public_cache.visibility_key(session) == v0
    raw.hidden = True
    await session.commit()
    v1 = await public_cache.visibility_key(session)
    assert v1 != v0
    raw.last_seen_at = utcnow()
    await session.commit()
    assert await public_cache.visibility_key(session) == v1

    assert await collect._should_run_draw_backfill(fake) is True
    assert await collect._should_run_draw_backfill(fake) is False


def test_0074_to_0081_round_trip_visibility_revisions_and_latest_topics():
    from app.models import CollectRun, CollectTarget, ContentTopic, CustomFeed, CustomFeedItem, NewsArchive

    migrations = []
    for name in (
        "0074_content_revision_index", "0075_feed_category", "0076_page_alerts",
        "0077_delivery_diagnostics", "0078_source_change", "0079_revision_input",
        "0080_ai_daily_stats", "0081_content_topics",
    ):
        path = Path(__file__).parents[1] / f"alembic/versions/{name}.py"
        spec = importlib.util.spec_from_file_location(f"mig_{name}", path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        migrations.append(migration)
    engine = sa.create_engine("sqlite://")
    previous = utcnow() - timedelta(days=10)
    with engine.begin() as conn:
        Base.metadata.create_all(conn)
        conn.execute(sa.insert(RawContent), [
            dict(id=i, platform="rss", content_type="rss_item", external_id=f"story{i}",
                 community="ai", hidden=i == 1, raw_only=i == 2, latest_version_id=i * 2,
                 last_seen_at=previous) for i in (1, 2)
        ])
        conn.execute(sa.insert(ContentVersion), [
            dict(raw_content_id=1, version=1, title="MCP", text="first", normalized_json={"extra": {"topics": ["old"]}}),
            dict(raw_content_id=1, version=2, title="Mcp", text="first", normalized_json={"extra": {"topics": ["New", "NEW"]}}),
            dict(raw_content_id=2, version=1, title="MCP", text="first", normalized_json={}),
            dict(raw_content_id=2, version=2, title="MCP", text="first", normalized_json={}),
        ])
        conn.execute(sa.insert(CollectTarget).values(id=1, platform="rss", target_type="feed",
                                                    target_value="https://example.com/rss", last_success_at=utcnow()))
        conn.execute(sa.insert(CollectRun).values(target_id=1, status="success", items_updated=1, finished_at=previous))
        conn.execute(sa.insert(CustomFeed).values(id=1, name="变更", platform="web_page", kind="page_watch",
                                                 target_value="https://example.com/news"))
        conn.execute(sa.insert(CustomFeedItem).values(feed_id=1, platform="web_page", external_id="pw:main:init:1",
                                                     title="初始快照"))
        conn.execute(sa.insert(NewsArchive), [
            dict(kind="visibility", key="1", raw_content_id=1, payload={"hidden": False}, created_at=previous),
            dict(kind="visibility", key="2", raw_content_id=1, payload={"hidden": True}, created_at=utcnow()),
        ])
        with Operations.context(MigrationContext.configure(conn)):
            # create_all 建的是最新结构，按真实顺序先回退依赖这些列的后续索引。
            for migration in reversed(migrations):
                migration.downgrade()
            assert conn.scalar(sa.text("SELECT hidden FROM raw_contents WHERE id=2")) == 1
            for migration in migrations:
                # 模拟 MySQL 已提交 ADD COLUMN、回填前进程退出，再次启动必须补齐。
                if migration.revision == "0076":
                    conn.exec_driver_sql("ALTER TABLE custom_feed_items ADD COLUMN notify_eligible BOOLEAN NOT NULL DEFAULT 1")
                if migration.revision == "0078":
                    conn.exec_driver_sql("ALTER TABLE collect_targets ADD COLUMN last_change_at DATETIME")
                migration.upgrade()
                migration.upgrade()
        assert conn.scalar(sa.select(CustomFeedItem.notify_eligible)) is False
        assert conn.scalar(sa.select(CollectTarget.last_change_at)) == previous
        assert not conn.scalar(sa.select(sa.func.count()).select_from(RawContent).where(RawContent.raw_only))
        assert conn.execute(sa.select(ContentTopic.topic_key, ContentTopic.raw_content_id)).all() == [("new", 1)]
        assert conn.execute(sa.select(RawContent.id, RawContent.revision_count, RawContent.has_source_revision,
                                     RawContent.manual_hidden, RawContent.last_seen_at).order_by(RawContent.id)).all() == [
            (1, 1, True, True, previous), (2, 0, False, None, previous),
        ]
        assert conn.scalar(sa.select(sa.func.count(ContentVersion.id))) == 4
    engine.dispose()
