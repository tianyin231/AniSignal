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
