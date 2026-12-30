"""手动运行 python -m pytest tests/benchmark_public.py -q -s，使用内存库，不连接线上。"""
from collections import defaultdict
from datetime import timedelta
import json
from statistics import median
from time import perf_counter

from sqlalchemy import event, insert

from app.api import public_entities
from app.api.main import app
from app.clock import utcnow
from app.models import ContentVersion, NewsEdition, Product, RawContent, Source
from app.services import news_reports


class MemoryCache(dict):
    async def get(self, key):
        return super().get(key)

    async def set(self, key, value, *, ex):
        assert ex > 0
        self[key] = value


async def test_profile(client, session, engine, monkeypatch):
    now = utcnow()
    cache = MemoryCache()
    monkeypatch.setattr(app.state, "redis", cache, raising=False)
    for n, identity in enumerate(("official", "user"), 1):
        session.add(Source(id=n, platform="bilibili", external_id=str(n), name=identity, identity=identity))
    await session.flush()
    await session.execute(insert(RawContent), [
        dict(id=i, platform="bilibili", external_id=str(i), community="wuwa", content_type="video",
             source_id=1 + i % 2, published_at=now - timedelta(seconds=30 * i)) for i in range(1, 2001)])
    await session.execute(insert(ContentVersion), [
        dict(id=i, raw_content_id=i, title=f"动态{i}", text="内容" * 100) for i in range(1, 2001)])
    await session.execute(RawContent.__table__.update().values(latest_version_id=RawContent.id))
    for i in range(100):
        session.add(Product(name=f"商品{i}", slug=f"product-{i}", community="wuwa", skus=["普通版"]))
    for i in range(52):
        item = dict(id=3000 + i, headline="新闻", summary="简介", source_name="来源")
        session.add(NewsEdition(day=now.date() - timedelta(days=i), community="ai",
                                content={"items": [item]}, rule_version="test"))
    await session.commit()
    queries = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def capture(conn, cursor, statement, params, context, many):
        queries.append(statement)

    cards = hasattr(public_entities, "list_product_cards")
    paths = {
        "home": ["contents?published_within_hours=168&identity=official&limit=15",
                 "contents?published_within_hours=168&exclude_identity=official&limit=30",
                 "contents?published_within_hours=24&limit=1&count_only=true", "home-changes?"],
        "products": ["product-cards?" if cards else "products?"],
        "daily": [],
    }
    samples = defaultdict(list)
    # 交替场景顺序。每个进程先预热两轮，正式记录保留全部慢样本。
    for i in range(12):
        for name in (paths if i % 2 else reversed(paths)):
            cache.clear()
            for state in (["direct"] if name == "daily" else ["cold", "warm"]):
                queries.clear()
                start = perf_counter()
                if name == "daily":
                    result = await news_reports.request(session, "daily/latest-page")
                    elapsed = perf_counter() - start
                    assert result["report"]["issueNumber"] == 52
                    size = len(json.dumps(result, ensure_ascii=False).encode())
                else:
                    responses = [await client.get("/api/" + p + "&community=all") for p in paths[name]]
                    elapsed = perf_counter() - start
                    for r in responses:
                        r.raise_for_status()
                    assert len(responses[0].json()["items"]) == (100 if name == "products" else 15)
                    size = sum(len(r.content) for r in responses)
                if name == "home":
                    assert [r.json()["total"] for r in responses[:3]] == [1000, 1000, 2000]
                if i >= 2:
                    ms = round(elapsed * 1000, 3)
                    samples[name, state].append(ms)
                    print("PERF", name, state, ms, len(queries), size)
    for (name, state), values in samples.items():
        print(name, state, f"median={median(values):.2f}ms max={max(values):.2f}ms")


async def test_content_pages(client, session, monkeypatch):
    """对照两个版本时固定 240 条修订（低于旧实现截断点），同时校验排序与精确总数。"""
    now = utcnow()
    n, changed = 20_000, 240
    session.add(Source(id=1, platform="kuro_cn", external_id="notices", identity="official"))
    await session.flush()
    for start in range(1, n + 1, 1000):
        ids = range(start, start + 1000)
        await session.execute(insert(RawContent), [
            dict(id=i, platform="kuro_cn", external_id=str(i), community="wuwa", content_type="notice",
                 source_id=1, published_at=now - timedelta(minutes=i * 2), collected_at=now - timedelta(minutes=i),
                 latest_version_id=i) for i in ids
        ])
        await session.execute(insert(ContentVersion), [
            dict(id=i, raw_content_id=i, title=f"公告{i}", text="原公告内容" * 40) for i in ids
        ])
    session.add_all(ContentVersion(raw_content_id=i, version=2, title=f"修订公告{i}", text="新的安排" * 40)
                    for i in range(1, changed + 1))
    await session.commit()
    cache = MemoryCache()
    monkeypatch.setattr(app.state, "redis", cache, raising=False)
    samples = defaultdict(list)
    cases = {"list": "", "revised": "&identity=official&revised_only=true"}
    for run in range(9):
        for name in (cases if run % 2 else reversed(cases)):
            cache.clear()
            url = "/api/contents?community=all&limit=30&offset=0" + cases[name]
            for kind in ("cold", "warm"):
                start = perf_counter()
                response = await client.get(url)
                elapsed = (perf_counter() - start) * 1000
                response.raise_for_status()
                data = response.json()
                assert data["total"] == (changed if name == "revised" else n)
                assert [x["id"] for x in data["items"]] == list(range(1, 31))
                assert all(x["revision_count"] == 1 for x in data["items"])
                if run >= 2:
                    samples[name, kind].append(elapsed)
    for (name, kind), ms in sorted(samples.items()):
        print(f"{name} {kind} n={len(ms)} median={median(ms):.2f}ms min={min(ms):.2f}ms max={max(ms):.2f}ms")
