"""由 CI 在临时 MySQL 完成迁移后单独运行，覆盖 SQLite 无法模拟的全文索引、行锁和一致性读。"""

import asyncio
import runpy
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest
from sqlalchemy import create_engine, event, func, inspect, select

from app.db import SessionLocal, engine
from app.models import ContentDailyStat, ContentVersion, MetricSnapshot, RawContent
from app.services import ingest
from tests.factories import VIDEO_RAW


async def _collect(rows):
    async with SessionLocal() as session:
        result = await ingest.ingest_items(session, "bilibili_user_videos", rows)
        assert not result.errors
        assert result.community_items + result.official_items == len(rows)
        assert result.items_new + result.items_updated == len(set(result.touched_content_ids))
        return result


def _ci_url():
    url = engine.url
    if url.get_backend_name() != "mysql" or url.host != "127.0.0.1" or url.database != "anisignal_ci":
        raise RuntimeError("仅允许在本机临时 MySQL anisignal_ci 测试库执行")
    return url


@contextmanager
def _isolated_migration(name):
    upgrade = runpy.run_path(str(Path(__file__).parents[1] / f"alembic/versions/{name}.py"))["upgrade"]
    database = f"anisignal_ci_{uuid4().hex}"
    sync = create_engine(_ci_url().set(drivername="mysql+pymysql"))
    try:
        with sync.connect() as conn:
            run = conn.exec_driver_sql
            run(f"CREATE DATABASE {database} CHARACTER SET utf8mb4")
            try:
                run(f"USE {database}")
                with Operations.context(MigrationContext.configure(conn)):
                    yield conn, upgrade
            finally:
                run(f"DROP DATABASE {database}")
    finally:
        sync.dispose()


def _interrupt_after_alter(conn, upgrade):
    class Interrupted(Exception):
        pass

    def interrupt(_conn, _cursor, statement, *_):
        if statement.startswith("ALTER TABLE"):
            raise Interrupted

    event.listen(conn, "after_cursor_execute", interrupt)
    try:
        with pytest.raises(Interrupted):
            upgrade()
    finally:
        event.remove(conn, "after_cursor_execute", interrupt)


def test_0079_recovers_ngram_after_interruption():
    with _isolated_migration("0079_revision_input") as (conn, upgrade):
        run = conn.exec_driver_sql
        run("CREATE TABLE content_versions (id INT PRIMARY KEY, title TEXT, text MEDIUMTEXT, "
            "FULLTEXT INDEX ft_content_versions_title_text (title, text) WITH PARSER ngram) ENGINE=InnoDB")
        run("INSERT INTO content_versions VALUES (1, '网页监测', '采集记录')")
        conn.commit()
        _interrupt_after_alter(conn, upgrade)
        assert not inspect(conn).get_indexes("content_versions")
        assert "source_json" not in {col["name"] for col in inspect(conn).get_columns("content_versions")}
        upgrade()
        upgrade()
        assert run("SELECT id, source_json FROM content_versions WHERE "
                   "MATCH(title,text) AGAINST ('网页' IN BOOLEAN MODE)").all() == [(1, None)]
        index, = inspect(conn).get_indexes("content_versions")
        assert index["dialect_options"]["mysql_with_parser"] == "ngram"
        assert index["name"] == "ft_content_versions_title_text"


def test_0082_repairs_only_legacy_columns_and_resumes_ngram():
    with _isolated_migration("0082_legacy_mysql") as (conn, upgrade):
        run = conn.exec_driver_sql
        run("CREATE TABLE content_translations (raw_content_id INT PRIMARY KEY, text TEXT, updated_at DATETIME, "
            "FULLTEXT INDEX ft_content_translations_text (text) WITH PARSER ngram) ENGINE=InnoDB")
        run("CREATE TABLE content_versions (id INT PRIMARY KEY, parsed_at DATETIME NOT NULL)")
        run("CREATE TABLE events (id INT PRIMARY KEY, regions JSON, last_updated_at DATETIME)")
        run("CREATE TABLE merch_scans (id INT PRIMARY KEY, result JSON)")
        run("CREATE TABLE raw_contents (id INT PRIMARY KEY, matched_keywords JSON, note TEXT)")
        run("CREATE TABLE custom_feed_items (id INT PRIMARY KEY, feed_id INT)")
        run("CREATE TABLE product_signal_evidences (id INT PRIMARY KEY, raw_content_id INT, "
            "INDEX ix_signal_evidences_raw_content_id (raw_content_id))")
        run("CREATE TABLE product_signal_revisions (id INT PRIMARY KEY, signal_id INT, "
            "INDEX ix_signal_revisions_signal_id (signal_id))")
        run("INSERT INTO content_translations VALUES (1, '网页监测', UTC_TIMESTAMP())")
        run("INSERT INTO events VALUES (1, NULL, NULL)")
        run("INSERT INTO merch_scans VALUES (1, NULL)")
        run("INSERT INTO raw_contents VALUES (1, NULL, NULL), (2, JSON_ARRAY('保留'), '原文')")
        conn.commit()
        original = run("SELECT updated_at FROM content_translations").scalar_one()
        with pytest.raises(RuntimeError, match=r"events\.last_updated_at"):
            upgrade()
        assert run("SELECT matched_keywords FROM raw_contents WHERE id=1").scalar_one() is None
        assert inspect(conn).get_indexes("content_translations")[0]["type"] == "FULLTEXT"
        run("UPDATE events SET last_updated_at = UTC_TIMESTAMP()")
        conn.commit()
        _interrupt_after_alter(conn, upgrade)
        assert inspect(conn).get_indexes("content_translations")[0]["name"] == "_restore_0082_ngram"
        upgrade()
        upgrade()
        assert run("SELECT updated_at FROM content_translations WHERE "
                   "MATCH(text) AGAINST ('网页' IN BOOLEAN MODE)").scalar_one() == original
        inspector = inspect(conn)
        index, = inspector.get_indexes("content_translations")
        assert index["dialect_options"]["mysql_with_parser"] == "ngram"
        assert not inspector.get_indexes("events")
        assert run("SELECT regions FROM events").scalar_one() == "[]"
        assert run("SELECT result FROM merch_scans").scalar_one() == "{}"
        assert run("SELECT matched_keywords, note FROM raw_contents ORDER BY id").all() == [
            ("[]", None), ('["保留"]', "原文"),
        ]
        columns = {c["name"]: c["nullable"] for c in inspector.get_columns("raw_contents")}
        assert not columns["matched_keywords"] and columns["note"]
        for table, col in (("custom_feed_items", "feed_id"), ("product_signal_evidences", "raw_content_id"),
                           ("product_signal_revisions", "signal_id")):
            index, = inspector.get_indexes(table)
            assert index["name"] == f"ix_{table}_{col}" and index["column_names"] == [col]


async def test_concurrent_targets_preserve_keywords_and_versions(monkeypatch):
    _ci_url()
    prefix = uuid4().hex[:12]
    keys = [f"{prefix}-{i}" for i in range(3)]
    rows = [
        dict(VIDEO_RAW, bvid=f"BV{prefix}{i}", owner_mid=int(prefix, 16) + i)
        for i in range(8)
    ]
    ids = select(RawContent.id).where(RawContent.external_id.in_([row["bvid"] for row in rows]))
    try:
        assert (await _collect(rows)).items_new == len(rows)
        # 强制 4 个目标都先读到同一批旧快照，再交错写入。其中 2 个用的是同一关键词。
        original = ingest._read_items
        barrier = asyncio.Barrier(4)
        reads = 0

        async def read_together(*args, **kwargs):
            nonlocal reads
            data = await original(*args, **kwargs)
            reads += 1
            if reads <= barrier.parties:
                await asyncio.wait_for(barrier.wait(), timeout=15)
            return data

        with monkeypatch.context() as patch:
            patch.setattr(ingest, "_read_items", read_together)
            await asyncio.gather(*(
                _collect([dict(row, view_count=888, _matched_keywords=[key])
                          for row in (rows if i % 2 else rows[::-1])])
                for i, key in enumerate([*keys, keys[0]])
            ))
        async with SessionLocal() as session:
            matches = list(await session.scalars(select(RawContent.matched_keywords).where(RawContent.id.in_(ids))))
            assert len(matches) == len(rows) and all(sorted(words) == keys for words in matches)
            daily = await session.execute(select(ContentDailyStat.keyword, ContentDailyStat.contents_new)
                                          .where(ContentDailyStat.keyword.in_(keys)))
            assert dict(daily.all()) == {key: len(rows) for key in keys}
            assert await session.scalar(select(func.count(MetricSnapshot.id))
                                        .where(MetricSnapshot.raw_content_id.in_(ids))) == len(rows) * 2

        # 两端各有一条独有内容。回滚若丢弃整段，重叠部分仍在，独有内容会漏存。
        changed = [dict(row, title="修订", view_count=888) for row in rows]
        runs = await asyncio.gather(_collect(changed[:-1]), _collect(changed[:0:-1]))
        assert sum(run.items_updated for run in runs) == len(rows)
        async with SessionLocal() as session:
            counts = await session.scalars(select(func.count(ContentVersion.id))
                                           .where(ContentVersion.raw_content_id.in_(ids))
                                           .group_by(ContentVersion.raw_content_id))
            assert counts.all() == [2] * len(rows)
    finally:
        await engine.dispose()
