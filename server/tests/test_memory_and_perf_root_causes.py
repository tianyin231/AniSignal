"""内存与数据库大流量根因治理回归测试。"""

from __future__ import annotations

import ast
import importlib.util
import json
from datetime import timedelta
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import undefer

from app.api import main as api_main
from app.clock import utcnow
from app.models import (
    BotDelivery,
    BotTarget,
    ContentReview,
    ContentVersion,
    MetricSnapshot,
    NewsGrouping,
    Product,
    ProductSignal,
    ProductSignalEvidence,
    RawContent,
    Source,
)
from app.models.content import IMPORTED_SCORE_VERSION, extract_review_editorial_fields
from app.parsers.vndb import parse_release
from app.scheduler import loop as scheduler_loop
from app.services import bot, bot_news, columns, fulfillment_review_sweep as sweep, news_editorial, retention, similarity
from app.services.ai_news import pending_news_ids
from app.services.ingest import ingest_items
from app.services.memory import trim_process_memory
from app.services.public_cache import LocalTTLCache
from app.services.queue import LocalRedis
from tests.factories import DYNAMIC_RAW
from tests.test_news_editorial import add_news, configure, model
from tests.test_notifications import _content
from tests.test_vndb import _sample_release


async def test_vndb_overlapping_targets_produce_stable_hash_and_no_re_review(session) -> None:
    """VNDB 多预设目标（cn_original / zh_official）扫到同一发售时，author 与 content_hash 必须一致，不引发反复审核。"""
    cn_item = _sample_release("r990001", olang="zh-Hans", lang="zh-Hans", released="2026-12-20")
    cn_item["_target_mode"] = "cn_original"
    cn_item["_source_name"] = "VNDB · 国产原创"
    cn_item["_source_external_id"] = "vndb:cn_original"

    zh_item = _sample_release("r990001", olang="zh-Hans", lang="zh-Hans", released="2026-12-20")
    zh_item["_target_mode"] = "zh_official"
    zh_item["_source_name"] = "VNDB · 官方中文发售"
    zh_item["_source_external_id"] = "vndb:zh_official"

    assert parse_release(cn_item).author == parse_release(zh_item).author

    s1 = await ingest_items(session, "vndb_releases", [cn_item], community="galgame")
    assert s1.items_new == 1
    raw = await session.scalar(select(RawContent).where(RawContent.external_id == "vndb:r990001"))
    assert raw is not None
    initial_hash = raw.content_hash
    session.add(
        ContentReview(
            raw_content_id=raw.id,
            relevant=True,
            promotional=False,
            violation=False,
            quality_score=80,
            model="test",
            news={
                "newsworthy": True,
                "headline": "示例发售",
                "summary": "示例发售摘要",
                "kind": "release",
                "topics": ["VisualNovel"],
                "content_hash": initial_hash,
                "content_version": 1,
            },
        )
    )
    raw.hidden = False
    await session.commit()

    s2 = await ingest_items(session, "vndb_releases", [zh_item], community="galgame")
    assert s2.items_new == 0 and s2.items_updated == 0
    await session.refresh(raw)
    assert raw.content_hash == initial_hash
    assert await pending_news_ids(session, community="galgame") == []


async def test_non_content_hash_drift_syncs_review_and_grouping_without_requeue(session) -> None:
    """CDN 分片等非语义变化下规范化 content_hash 本身保持稳定；存量旧哈希升级也同步推进下游不触发重审。"""
    first = dict(
        DYNAMIC_RAW,
        id="dyn-hash-sync-1",
        text="AI 模型正式开源，附完整评测报告。",
        pics=["https://i0.hdslb.com/bfs/new_dyn/demo.jpg"],
    )
    await ingest_items(session, "bilibili_dynamics", [first], community="ai")
    raw = await session.scalar(select(RawContent).where(RawContent.external_id == "dyn-hash-sync-1"))
    assert raw is not None
    canonical_hash = raw.content_hash
    raw.hidden = False
    session.add(
        ContentReview(
            raw_content_id=raw.id,
            relevant=True,
            promotional=False,
            violation=False,
            quality_score=85,
            model="test",
            news={
                "newsworthy": True,
                "headline": "AI 模型正式开源",
                "summary": "官方开源模型并附完整评测报告。",
                "kind": "report",
                "topics": ["AI"],
                "content_hash": canonical_hash,
                "content_version": 1,
            },
        )
    )
    session.add(
        NewsGrouping(
            raw_content_id=raw.id,
            content_version=1,
            content_hash=canonical_hash,
            review_key="rk-1",
            relation="new",
            prompt_version="p1",
        )
    )
    await session.commit()

    # 1) 仅 CDN 分片变化时，规范化语义指纹完全不变，不写库也不重审。
    second = dict(first, pics=["https://i2.hdslb.com/bfs/new_dyn/demo.jpg"])
    stats = await ingest_items(session, "bilibili_dynamics", [second], community="ai")
    assert stats.items_new == 0 and stats.items_updated == 0
    await session.refresh(raw)
    assert raw.content_hash == canonical_hash
    assert await pending_news_ids(session, community="ai") == []

    # 2) 模拟升级前遗留的旧格式 content_hash：同正文再次入库平滑切到新指纹并同步下游，零重复审核。
    legacy_hash = "legacy-pre-canonical-hash"
    raw.content_hash = legacy_hash
    review = await session.get(ContentReview, raw.id)
    grouping = await session.get(NewsGrouping, raw.id)
    assert review is not None and grouping is not None
    review.news = {**review.news, "content_hash": legacy_hash}
    grouping.content_hash = legacy_hash
    await session.commit()

    stats_legacy = await ingest_items(session, "bilibili_dynamics", [second], community="ai")
    assert stats_legacy.items_new == 0 and stats_legacy.items_updated == 0
    await session.refresh(raw)
    await session.refresh(review)
    await session.refresh(grouping)
    assert raw.content_hash == canonical_hash
    assert review.news["content_hash"] == canonical_hash
    assert review.news_content_hash == canonical_hash
    assert grouping.content_hash == canonical_hash
    assert await pending_news_ids(session, community="ai") == []


async def test_pending_news_ids_sargable_probes_cover_published_null_and_recheck(session) -> None:
    """pending_news_ids 三路索引探测需准确覆盖近期发布、无发布时间近期入库及可重审平台新版修订。"""
    now = utcnow()
    source = Source(platform="x", external_id="probe-src", name="Probe", identity="official")
    session.add(source)
    await session.flush()

    async def _make(ext: str, *, platform: str, pub_at, col_at, versions: list[tuple[int, object]]):
        raw = RawContent(
            platform=platform,
            content_type="post",
            external_id=ext,
            community="ai",
            source_id=source.id,
            published_at=pub_at,
            collected_at=col_at,
            content_hash=f"h-{ext}",
            hidden=True,
        )
        session.add(raw)
        await session.flush()
        for ver, parsed_at in versions:
            session.add(
                ContentVersion(
                    raw_content_id=raw.id,
                    version=ver,
                    title=ext,
                    text="AI news body",
                    parsed_at=parsed_at,
                )
            )
        await session.flush()
        return raw

    recent_pub = await _make("recent-pub", platform="x", pub_at=now - timedelta(days=1), col_at=now - timedelta(days=10), versions=[(1, now - timedelta(days=10))])
    null_pub = await _make("null-pub", platform="x", pub_at=None, col_at=now - timedelta(hours=6), versions=[(1, now - timedelta(hours=6))])
    revised_web = await _make(
        "revised-web",
        platform="web_page",
        pub_at=now - timedelta(days=20),
        col_at=now - timedelta(days=20),
        versions=[(1, now - timedelta(days=20)), (2, now - timedelta(hours=2))],
    )
    old_x = await _make("old-x", platform="x", pub_at=now - timedelta(days=20), col_at=now - timedelta(days=20), versions=[(1, now - timedelta(days=20))])
    await session.commit()

    ids = await pending_news_ids(session, community="ai")
    assert set(ids) == {recent_pub.id, null_pub.id, revised_web.id}
    assert old_x.id not in ids


async def test_news_editorial_idle_fast_path_skips_full_body_load_but_catches_review_edits(
    session, monkeypatch
) -> None:
    """空闲 5 分钟巡检不得全量加载 30 天正文；人工或重审改动 review.news 时仍须准确触发重分组。"""
    await configure(session)
    await add_news(session, "idle-1", "Codex 进展 A", hours=4, official=True)
    second = await add_news(session, "idle-2", "Codex 进展 B", hours=3)
    model(monkeypatch, "UNRELATED", score=78)
    assert (await news_editorial.group_pending_news(session))["grouped"] == 2
    assert (await news_editorial.score_pending_news(session))["scored"] == 2

    loader_spy = AsyncMock(wraps=news_editorial.load_news_records)
    monkeypatch.setattr(news_editorial, "load_news_records", loader_spy)
    assert (await news_editorial.group_pending_news(session)) == {"grouped": 0, "deferred": 0}
    assert (await news_editorial.score_pending_news(session)) == {"scored": 0, "deferred": 0}
    assert loader_spy.await_count == 0

    review = await session.get(ContentReview, second.id)
    assert review is not None
    review.news = {**review.news, "headline": "Codex 进展 B（修订版）"}
    review.updated_at = utcnow() + timedelta(seconds=2)
    await session.commit()

    assert (await news_editorial.group_pending_news(session))["grouped"] == 1
    assert loader_spy.await_count >= 1


async def test_bot_empty_buffer_astrbot_and_non_news_dedupe_fast_paths(session, monkeypatch) -> None:
    """空合并缓冲不查历史去重键；astrbot 目标不直推；无未去重资讯的待发行跳过历史扫表。"""
    now = utcnow()
    target = BotTarget(
        name="astr-offline",
        umo="qq:group:999001",
        enabled=True,
        config={"delivery_mode": "astrbot", "communities": ["ai"]},
    )
    session.add(target)
    await session.flush()
    session.add(
        BotDelivery(
            target_id=target.id,
            kind="daily",
            dedupe_key="daily:test",
            status="pending",
            body="早报正文",
            brief={"items": [{"id": 1, "title": "非资讯通知"}]},
            created_at=now,
            updated_at=now,
        )
    )
    await session.commit()

    known_spy = AsyncMock(wraps=bot.known_notification_keys)
    monkeypatch.setattr(bot, "known_notification_keys", known_spy)
    await bot._flush_merge_buffer(
        session, target, {"items": [], "flush_at": None}, now, quiet=False, quiet_critical=False, max_images=3
    )
    known_spy.assert_not_awaited()

    assert await bot._deliver_pending_target_rows(session, target, now, quiet=False, quiet_critical=False) == 0

    dedupe_spy = AsyncMock(wraps=bot_news.select_novel_news)
    monkeypatch.setattr(bot_news, "select_novel_news", dedupe_spy)
    assert await bot_news.dedupe_pending_news(session, target.id, now) == {"checked": 0, "cancelled": 0}
    dedupe_spy.assert_not_awaited()


async def test_fulfillment_sweep_skips_unmatched_watch_terms_zombie_evidence(session, monkeypatch) -> None:
    """历史证据对应商品的 watch_terms 不再命中正文时，履约补偿必须跳过而非每 30 分钟死循环。"""
    monkeypatch.setattr(
        sweep,
        "get_ai_config",
        AsyncMock(return_value={"base_url": "https://test.invalid", "api_key": "test", "model": "test"}),
    )
    product = Product(slug="limited-fig", name="限定手办", watch_terms=["全新限定联名手办"], community="wuwa")
    session.add(product)
    await session.flush()
    raw = await _content(session, "普通开箱分享视频", identity="user")
    signal = ProductSignal(product_id=product.id, community="wuwa", signal_type="consumer_received", summary="到货")
    session.add(signal)
    await session.flush()
    session.add(ProductSignalEvidence(signal_id=signal.id, raw_content_id=raw.id, independent_source_key="u-zombie"))
    await session.commit()

    queue = AsyncMock(return_value="job")
    result = await sweep.enqueue_pending_fulfillment_reviews(session, LocalRedis(), queue)
    assert result == {"candidates": 0, "queued": 0, "skipped_reason": None}
    queue.assert_not_awaited()


async def test_chunked_thin_metric_snapshots_across_multiple_batches(session, monkeypatch) -> None:
    """分块抽稀指标快照须跨多个内容分块准确删除旧日重复点并保留单点与近期全量点。"""
    monkeypatch.setattr(retention, "_METRIC_CONTENT_CHUNK", 2)
    now = utcnow()
    old_day = (now - timedelta(days=retention.METRIC_FULL_DAYS + 5)).replace(hour=0, minute=0, second=0, microsecond=0)
    recent_day = now - timedelta(days=2)

    raws = []
    for idx in range(5):
        raw = RawContent(platform="bilibili", content_type="dynamic", external_id=f"chunk-{idx}", community="wuwa")
        session.add(raw)
        await session.flush()
        raws.append(raw)

    # 0 与 3 有同日多条旧快照（各删 2 留 1）；1 与 2 仅有单条旧快照（全留）；4 仅有近期快照（全留）。
    for idx in (0, 3):
        for hour in (1, 6, 12):
            session.add(MetricSnapshot(raw_content_id=raws[idx].id, metrics={"view": hour}, captured_at=old_day.replace(hour=hour)))
    for idx in (1, 2):
        session.add(MetricSnapshot(raw_content_id=raws[idx].id, metrics={"view": 1}, captured_at=old_day.replace(hour=8)))
    for hour in (2, 10):
        session.add(MetricSnapshot(raw_content_id=raws[4].id, metrics={"view": hour}, captured_at=recent_day.replace(hour=hour)))
    await session.commit()

    assert await retention.thin_metric_snapshots(session, now=now) == 4
    counts = dict(
        (
            await session.execute(
                select(MetricSnapshot.raw_content_id, func.count()).group_by(MetricSnapshot.raw_content_id)
            )
        ).all()
    )
    assert counts == {raws[0].id: 1, raws[1].id: 1, raws[2].id: 1, raws[3].id: 1, raws[4].id: 2}
    kept_hours = list(
        await session.scalars(
            select(MetricSnapshot.captured_at).where(MetricSnapshot.raw_content_id.in_([raws[0].id, raws[3].id]))
        )
    )
    assert [ts.hour for ts in kept_hours] == [12, 12]


def test_memory_trim_safe_and_scheduler_avoids_collector_import() -> None:
    """进程堆回收原语跨平台安全执行，且调度器顶层不再拖入重型采集编排模块。"""
    assert isinstance(trim_process_memory(), bool)

    loop_path = Path(__file__).resolve().parents[1] / "app" / "scheduler" / "loop.py"
    tree = ast.parse(loop_path.read_text(encoding="utf-8"), filename=str(loop_path))
    top_imports = {
        node.module
        for node in tree.body
        if isinstance(node, ast.ImportFrom) and node.module
    }
    assert "app.services.collect" not in top_imports
    assert "app.services.scheduler_support" in top_imports


async def test_columns_catalog_cache_reuses_across_filters_and_robots_blocks_column_queries(
    client, session, monkeypatch
) -> None:
    """专栏目录短时缓存须跨筛选参数复用并在隐藏变更时立即失效，robots.txt 同步拦截 /columns?*。"""
    source = Source(platform="bilibili", name="官方账号", external_id="col-cache-1", identity="official")
    session.add(source)
    await session.flush()
    item = RawContent(
        community="wuwa",
        source_id=source.id,
        external_id="col-item-1",
        platform="bilibili",
        content_type="post",
        hidden=False,
        published_at=utcnow() - timedelta(days=1),
    )
    session.add(item)
    await session.flush()
    session.add(ContentVersion(raw_content_id=item.id, title="4.8版本更新公告", version=1))
    await session.commit()

    columns.clear_catalog_cache()
    stored: dict[str, str] = {}
    redis = AsyncMock()
    redis.get.side_effect = stored.get
    redis.set.side_effect = lambda key, value, ex: stored.update({key: value})
    monkeypatch.setattr(api_main.app.state, "redis", redis, raising=False)
    catalog_spy = AsyncMock(wraps=columns._catalog)
    monkeypatch.setattr(columns, "_catalog", catalog_spy)

    assert (await client.get("/api/columns?community=wuwa")).json()["total"] == 1
    assert (await client.get("/api/columns?community=wuwa&q=公告")).json()["total"] == 1
    assert (await client.get("/api/columns?community=wuwa&limit=1")).json()["total"] == 1
    assert catalog_spy.await_count == 1

    item.hidden = True
    await session.commit()
    assert (await client.get("/api/columns?community=wuwa")).json()["columns"] == []
    assert catalog_spy.await_count == 2

    robots = await client.get("/api/robots.txt")
    assert robots.status_code == 200
    assert "Disallow: /columns?*" in robots.text


async def test_similarity_scopes_official_query_to_seed_community_and_window(session, monkeypatch) -> None:
    """match_official_contents 传入 content_ids 时必须仅加载同分区且 ±72h 窗口的轻量列，不扫他区与全表。"""
    now = utcnow()
    monkeypatch.setattr(
        similarity,
        "get_ai_config",
        AsyncMock(return_value={"base_url": "https://test.invalid", "api_key": "test", "model": "test"}),
    )

    async def _official(comm: str, platform: str, ext: str, pub_at):
        src = Source(platform=platform, external_id=f"{comm}-{ext}", name=ext, identity="official")
        session.add(src)
        await session.flush()
        raw = RawContent(
            platform=platform,
            content_type="post",
            external_id=ext,
            community=comm,
            source_id=src.id,
            published_at=pub_at,
            raw_json={"huge_blob": "x" * 1024},
            hidden=False,
        )
        session.add(raw)
        await session.flush()
        session.add(ContentVersion(raw_content_id=raw.id, version=1, title=f"{comm} {ext}", text="官方公告正文"))
        await session.flush()
        return raw

    seed = await _official("wuwa", "bilibili", "wuwa-bili", now - timedelta(hours=2))
    nearby = await _official("wuwa", "youtube", "wuwa-yt", now - timedelta(hours=1))
    far = await _official("wuwa", "youtube", "wuwa-old", now - timedelta(days=20))
    other_comm = await _official("hsr", "youtube", "hsr-yt", now - timedelta(hours=1))
    await session.commit()

    captured_rows: list[int] = []
    real_load = similarity._load_recent_official

    async def spy_load(*args, **kwargs):
        rows = await real_load(*args, **kwargs)
        captured_rows.extend(r.id for r in rows)
        return rows

    monkeypatch.setattr(similarity, "_load_recent_official", spy_load)
    monkeypatch.setattr(
        similarity,
        "chat",
        AsyncMock(
            return_value=(
                f'{{"matches":[{{"left_id":{min(seed.id, nearby.id)},"right_id":{max(seed.id, nearby.id)},'
                f'"same_event":true,"confidence":0.95,"reason":"同条公告"}}]}}',
                {"prompt_tokens": 10, "completion_tokens": 5},
            )
        ),
    )

    stats = await similarity.match_official_contents(session, [seed.id])
    assert stats.candidates == 1 and stats.positive == 1
    assert set(captured_rows) == {seed.id, nearby.id}
    assert far.id not in captured_rows
    assert other_comm.id not in captured_rows


async def test_native_editorial_columns_drive_pure_sql_probes_even_if_updated_at_newer(session, monkeypatch) -> None:
    """评分落库后原生 news_review_key 与 news_score_version 精准同步，即使 updated_at 更新也不会回流归组探针。"""
    await configure(session)
    raw = await add_news(session, "score-ts-1", "Codex 新进展", hours=2, official=True)
    model(monkeypatch, "UNRELATED", score=82)
    assert (await news_editorial.group_pending_news(session))["grouped"] == 1

    review = await session.get(ContentReview, raw.id)
    grouping = await session.get(NewsGrouping, raw.id)
    assert review is not None and grouping is not None
    assert review.news_review_key == grouping.review_key
    assert review.news_score_version is None

    assert (await news_editorial.score_pending_news(session))["scored"] == 1
    await session.refresh(review)
    assert review.news_review_key == grouping.review_key
    assert review.news_score_version is not None
    # 即使人为把 updated_at 推到 grouping.updated_at 之后，纯 SQL 探针仍按原生列精确跳过。
    review.updated_at = grouping.updated_at + timedelta(minutes=10)
    await session.commit()

    now = utcnow()
    since, until = now - timedelta(days=30), now + timedelta(seconds=1)
    assert await news_editorial._probe_pending_group_ids(session, since=since, until=until, community="ai") == []
    assert await news_editorial._probe_pending_score_ids(session, since=since, until=until, community="ai") == []


async def test_raw_content_raw_json_is_model_level_deferred_raiseload(session) -> None:
    """RawContent.raw_json 模型级默认延迟且 raiseload，必须显式 undefer 才允许在 ORM 实例上读取。"""
    raw = RawContent(
        platform="bilibili",
        content_type="dynamic",
        external_id="defer-guard-1",
        community="wuwa",
        raw_json={"payload": "big"},
    )
    session.add(raw)
    await session.commit()
    session.expire_all()

    loaded = await session.scalar(select(RawContent).where(RawContent.external_id == "defer-guard-1"))
    assert loaded is not None
    with pytest.raises(InvalidRequestError):
        _ = loaded.raw_json

    loaded_full = await session.scalar(
        select(RawContent)
        .options(undefer(RawContent.raw_json))
        .where(RawContent.external_id == "defer-guard-1")
    )
    assert loaded_full is not None and loaded_full.raw_json == {"payload": "big"}


def test_migration_0071_upgrade_backfill_idempotent_and_downgrade() -> None:
    """Alembic 0071 迁移须兼容 SQLite，准确回填 news_review_key / news_score_version 并支持幂等升级与降级。"""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0071_content_review_editorial_columns.py"
    spec = importlib.util.spec_from_file_location("mig_0071", path)
    assert spec and spec.loader
    mig = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mig)

    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "CREATE TABLE content_reviews ("
                "raw_content_id INTEGER PRIMARY KEY, "
                "news JSON, "
                "news_newsworthy BOOLEAN, "
                "news_content_hash VARCHAR(64), "
                "news_content_version INTEGER)"
            )
        )
        scored_news = {
            "newsworthy": True,
            "headline": "标题",
            "summary": "摘要",
            "kind": "report",
            "topics": ["AI"],
            "selection": {"prompt_version": "score-v2", "scores": [80, 82]},
        }
        imported_news = {
            "newsworthy": True,
            "headline": "旧导入",
            "summary": "旧摘要",
            "kind": "report",
            "topics": ["AI"],
            "imported_publication": {"selected": True, "score": 88},
        }
        conn.execute(
            sa.text("INSERT INTO content_reviews (raw_content_id, news) VALUES (:id, :news)"),
            [
                {"id": 1, "news": json.dumps(scored_news, ensure_ascii=False)},
                {"id": 2, "news": json.dumps(imported_news, ensure_ascii=False)},
                {"id": 3, "news": None},
            ],
        )

        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mig.upgrade()
            mig.upgrade()  # 幂等重跑

        fetched = conn.execute(
            sa.text("SELECT raw_content_id, news_review_key, news_score_version FROM content_reviews")
        ).fetchall()
        rows = {r[0]: (r[1], r[2]) for r in fetched}
        assert rows[1] == extract_review_editorial_fields(scored_news)
        assert rows[2] == (extract_review_editorial_fields(imported_news)[0], IMPORTED_SCORE_VERSION)
        assert rows[3] == (None, None)

        with Operations.context(ctx):
            mig.downgrade()
        cols = {col["name"] for col in sa.inspect(conn).get_columns("content_reviews")}
        assert "news_review_key" not in cols and "news_score_version" not in cols


async def test_scheduler_bucket_helper_and_local_ttl_cache() -> None:
    """调度器独立桶去重不依赖 worker keep_result；LocalTTLCache 具备有界淘汰与过期失效能力。"""

    class _BucketRedis:
        def __init__(self) -> None:
            self.keys: dict[str, str] = {}
            self.enqueued: list[tuple[str, dict]] = []

        async def get(self, key: str):
            return self.keys.get(key)

        async def set(self, key: str, value: str, **_):
            self.keys[key] = value
            return True

        async def enqueue_job(self, name: str, **kwargs):
            self.enqueued.append((name, kwargs))
            return type("Job", (), {"job_id": kwargs.get("_job_id")})()

    redis = _BucketRedis()
    first = await scheduler_loop._enqueue_bucket_job(
        redis, "brief_pending_contents", job_id="brief:1", bucket_key="k:brief:1", queue_name="ai"
    )
    second = await scheduler_loop._enqueue_bucket_job(
        redis, "brief_pending_contents", job_id="brief:1", bucket_key="k:brief:1", queue_name="ai"
    )
    assert first is True and second is False
    assert len(redis.enqueued) == 1

    cache = LocalTTLCache(ttl_seconds=60.0, max_entries=2)
    cache.set("a", 1)
    cache.set("b", 2)
    cache.set("c", 3)
    assert len(cache) == 2 and cache.get("a") is None and cache.get("c") == 3
    cache.set("expired", 9, ttl_seconds=0.0)
    assert cache.get("expired") is None


