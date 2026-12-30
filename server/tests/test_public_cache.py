"""公开热点 API Redis 缓存单测：命中、内存上限保护、防 Key 爆炸、singleflight 与主动失效。"""

import asyncio
from datetime import timedelta

import pytest

from app.api import main as api_main
from app.api.public import visibility_key
from app.clock import utcnow
from app.models import CollectTarget, ContentSchedule, RawContent, RedeemCode
from app.services import public_cache
from app.services.auth import SESSION_COOKIE
from app.services.hidden_communities import HIDDEN_COOKIE
from app.services.public_cache import CACHE_PREFIX, SITE_CONFIG_KEY, cached_dict, register_cache_redis


class _FakeRedis:
    def __init__(self):
        self.store: dict[str, tuple[str, int | None]] = {}
        self.gets = 0
        self.sets = 0
        self.deletes = 0

    async def get(self, key: str):
        self.gets += 1
        item = self.store.get(key)
        return item[0] if item else None

    async def set(self, key: str, value: str, ex: int | None = None, nx: bool = False):
        if nx and key in self.store:
            return False
        self.sets += 1
        self.store[key] = (value, ex)
        return True

    async def delete(self, *keys: str):
        self.deletes += 1
        for key in keys:
            self.store.pop(key, None)


@pytest.fixture
def fake_redis():
    redis = _FakeRedis()
    prev = getattr(api_main.app.state, "redis", None)
    api_main.app.state.redis = redis
    register_cache_redis(redis)
    try:
        yield redis
    finally:
        api_main.app.state.redis = prev
        register_cache_redis(None)


async def test_site_config_caches_and_invalidates_on_admin_update(client, admin_headers, fake_redis):
    first = await client.get("/api/site-config")
    assert first.status_code == 200
    assert SITE_CONFIG_KEY in fake_redis.store
    assert fake_redis.store[SITE_CONFIG_KEY][1] == 60
    assert fake_redis.sets == 1

    # 第二次直接命中 Redis，不再重新写入
    second = await client.get("/api/site-config")
    assert second.status_code == 200
    assert second.json() == first.json()
    assert fake_redis.sets == 1

    # 管理端更新公告后，缓存立刻失效，公开侧立即可见新内容
    put = await client.put(
        "/api/admin/settings/announcement",
        headers=admin_headers,
        json={"enabled": True, "level": "info", "text": "维护完成", "link": ""},
    )
    assert put.status_code == 200
    assert SITE_CONFIG_KEY not in fake_redis.store

    refreshed = await client.get("/api/site-config")
    assert refreshed.status_code == 200
    assert refreshed.json()["announcement"]["text"] == "维护完成"
    assert fake_redis.sets == 2


async def test_hot_public_endpoints_cache_default_views_and_skip_high_cardinality_params(
    client, session, fake_redis
):
    now = utcnow()
    raw = RawContent(platform="kuro_cn", content_type="notice", external_id="cache-1", community="wuwa")
    session.add(raw)
    await session.flush()
    session.add(ContentSchedule(
        raw_content_id=raw.id, community="wuwa", title="版本活动", kind="activity",
        start_at=now - timedelta(hours=1), end_at=now + timedelta(days=2),
    ))
    session.add(RedeemCode(
        raw_content_id=raw.id, community="wuwa", code="CACHECODE1", status="active",
        expires_at=now + timedelta(days=1),
    ))
    session.add(CollectTarget(
        platform="kuro_cn", target_type="notices", target_value="default", community="wuwa", enabled=True,
    ))
    await session.commit()

    # 1. 标准公共视角命中缓存
    for path in (
        "/api/trending?community=wuwa&hours=24&limit=5",
        "/api/calendar?community=wuwa",
        "/api/codes?community=wuwa",
        "/api/sources?community=wuwa",
        "/api/sources/health?community=wuwa",
        "/api/statistics?days=7",
        "/api/events?community=wuwa&limit=6",
        "/api/products?community=wuwa",
        "/api/steam/pulse?community=wuwa&hours=168",
    ):
        r1 = await client.get(path)
        r2 = await client.get(path)
        assert r1.status_code == 200 and r2.status_code == 200
        assert r1.json() == r2.json()

    visibility = await visibility_key(session)
    expected_keys = {
        f"{CACHE_PREFIX}trending:wuwa:24:5:{visibility}",
        f"{CACHE_PREFIX}calendar:wuwa:{visibility}",
        f"{CACHE_PREFIX}codes:wuwa:{visibility}",
        f"{CACHE_PREFIX}sources:v2:wuwa",
        f"{CACHE_PREFIX}source-health:wuwa",
        f"{CACHE_PREFIX}statistics:v3:7:{visibility}",
        f"{CACHE_PREFIX}events:wuwa:6:{visibility}",
        f"{CACHE_PREFIX}products:wuwa:{visibility}",
        f"{CACHE_PREFIX}steam-pulse:wuwa:168:{visibility}",
    }
    assert expected_keys <= set(fake_redis.store)
    assert all((fake_redis.store[k][1] or 0) <= 60 for k in expected_keys)
    sets_before = fake_redis.sets

    # 2. 非白名单参数（任意 hours / 搜索词 q / 深分页 offset）绝不写入 Redis，防 Key 爆炸
    for path in (
        "/api/trending?community=wuwa&hours=17&limit=7",
        "/api/events?community=wuwa&q=test",
        "/api/events?community=wuwa&limit=6&offset=6",
        "/api/steam/pulse?community=wuwa&hours=37",
    ):
        resp = await client.get(path)
        assert resp.status_code == 200
    assert fake_redis.sets == sets_before

    # 3. 带用户屏蔽 cookie 时跳过写入 Redis，防 2^N cookie 组合撑爆内存
    resp = await client.get(
        "/api/highlights?community=all&limit=5",
        headers={"Cookie": f"{SESSION_COOKIE}=sess-token; {HIDDEN_COOKIE}=blhx"},
    )
    assert resp.status_code == 200
    assert fake_redis.sets == sets_before


async def test_oversized_payload_is_not_written_to_redis():
    redis = _FakeRedis()
    # 使用不可压缩高熵载荷确保即使压缩后仍超过 max_bytes 上限
    import os, base64

    big = {"blob": base64.b64encode(os.urandom(1200)).decode("ascii")}

    result = await cached_dict(redis, "pubcache:v1:big", 60, lambda: asyncio.sleep(0, result=big), max_bytes=512)
    assert result == big
    assert "pubcache:v1:big" not in redis.store


async def test_large_compressible_json_is_gzipped_and_roundtrips():
    redis = _FakeRedis()
    # 模拟 /api/products?community=all：原始 JSON 超过 120 KB，gzip 后远低于 96 KB 仍可安全缓存
    payload = {
        "items": [
            {"id": i, "slug": f"merch-{i}", "name": f"鸣潮 联名周边手办 #{i}", "community": "wuwa",
             "status": "active", "summary": "官方已公布预售安排，预计下季度陆续发货。"}
            for i in range(600)
        ]
    }
    calls = 0

    async def loader():
        nonlocal calls
        calls += 1
        return payload

    r1 = await cached_dict(redis, "pubcache:v1:products:all", 60, loader)
    r2 = await cached_dict(redis, "pubcache:v1:products:all", 60, loader)
    assert r1 == payload and r2 == payload
    assert calls == 1
    stored, ttl = redis.store["pubcache:v1:products:all"]
    assert ttl == 60
    assert stored.startswith("gz:")
    # 压缩 + base64 后远小于原始 ~110KB JSON
    assert len(stored.encode("utf-8")) < 20_000


async def test_legacy_uncompressed_cache_value_still_decodes():
    redis = _FakeRedis()
    redis.store["pubcache:v1:legacy"] = ('{"ok":true,"from":"legacy"}', 60)
    res = await cached_dict(redis, "pubcache:v1:legacy", 60, lambda: asyncio.sleep(0, result={"ok": False}))
    assert res == {"ok": True, "from": "legacy"}


async def test_singleflight_coalesces_concurrent_cache_misses():
    redis = _FakeRedis()
    calls = 0

    async def slow_loader():
        nonlocal calls
        calls += 1
        await asyncio.sleep(0.03)
        return {"ok": True, "calls": calls}

    results = await asyncio.gather(*(
        cached_dict(redis, "pubcache:v1:sf-test", 60, slow_loader)
        for _ in range(6)
    ))
    assert calls == 1
    assert all(r == {"ok": True, "calls": 1} for r in results)
    assert redis.sets == 1


async def test_redis_error_falls_back_gracefully():
    class _BrokenRedis:
        async def get(self, _key):
            raise ConnectionError("redis down")

        async def set(self, _key, _value, ex=None):
            raise ConnectionError("redis down")

    res = await public_cache.cached_dict(
        _BrokenRedis(), "pubcache:v1:broken", 60, lambda: asyncio.sleep(0, result={"alive": True})
    )
    assert res == {"alive": True}

async def test_home_cache_visibility_and_filters(client, session, fake_redis):
    from app.models import ContentVersion

    raw = RawContent(platform="kuro_cn", content_type="notice", external_id="pulse", community="wuwa",
                     published_at=utcnow() - timedelta(minutes=5))
    session.add(raw)
    await session.flush()
    version = ContentVersion(raw_content_id=raw.id, title="公告", text="内容")
    session.add(version)
    await session.flush()
    raw.latest_version_id = version.id
    await session.commit()
    path = "/api/contents?community=all&published_within_hours=24&limit=1"
    assert len((await client.get(path)).json()["items"]) == 1
    path += "&count_only=true"
    for url in [path, "/api/home-changes?community=all", "/api/product-cards?community=all"]:
        first = await client.get(url)
        assert first.status_code == 200
        assert (await client.get(url)).json() == first.json()
    assert fake_redis.sets == 3
    assert (await client.get(path)).json()["total"] == 1
    assert (await client.get(path)).json()["items"] == []
    headers = {"Cookie": f"{SESSION_COOKIE}=test; {HIDDEN_COOKIE}=wuwa"}
    assert (await client.get(path, headers=headers)).json()["total"] == 0
    assert (await client.get(path + "&topic=other")).json()["total"] == 0
    assert fake_redis.sets == 3
    for hidden in (True, False):
        raw.hidden = hidden
        await session.commit()
        assert (await client.get(path)).json()["total"] == int(not hidden)


async def test_product_card_matches_verified_detail(client, session, admin_headers, fake_redis):
    from sqlalchemy import select

    from tests.test_fulfillment_lifecycle import _verify_receipt

    await _verify_receipt(client, session, admin_headers)
    raw = await session.scalar(select(RawContent).where(RawContent.external_id == "BVe2"))
    for hidden in (False, True):
        raw.hidden = hidden
        await session.commit()
        detail = (await client.get("/api/products/kb")).json()
        response = await client.get("/api/product-cards?community=all")
        card = next(item for item in response.json()["items"] if item["slug"] == "kb")
        assert card["brief"]["unboxing_accounts"] == int(not hidden)
        assert card["brief"] == {k: detail["brief"][k] for k in card["brief"]}
        assert card["fulfillment"]["updated_at"] == detail["fulfillment"]["updated_at"]
        assert card["fulfillment"]["official_label"] == detail["fulfillment"]["official"]["state_label"]
        assert "evidences" not in card and "monitor" not in card


async def test_withdrawal_hides_warm_public_views_and_last_evidence(client, session, admin_headers, fake_redis):
    from app.models import ContentVersion, Event, Evidence, Source

    public_cache.rss_cache.clear()
    public_cache.sitemap_cache.clear()
    now = utcnow()
    source = Source(platform="kuro_cn", external_id="notice", identity="official")
    session.add(source)
    await session.flush()
    raw = RawContent(platform="kuro_cn", content_type="notice", external_id="moderate",
                     source_id=source.id, community="wuwa", published_at=now - timedelta(hours=1))
    event = Event(community="wuwa", title="AUDITMARK", category="activity", identity="official")
    session.add_all([raw, event])
    await session.flush()
    session.add_all([
        ContentVersion(raw_content_id=raw.id, version=1, title="原公告", text="最初的安排", category="activity"),
        ContentVersion(raw_content_id=raw.id, version=2, title="AUDITMARK", text="新安排", category="activity"),
        Evidence(raw_content_id=raw.id, event_id=event.id, role="primary"),
        ContentSchedule(raw_content_id=raw.id, community="wuwa", title="AUDITMARK", kind="activity",
                        start_at=now - timedelta(hours=1), end_at=now + timedelta(days=1)),
        RedeemCode(raw_content_id=raw.id, community="wuwa", code="AUDITMARK", status="active",
                   expires_at=now + timedelta(days=1)),
    ])
    await session.commit()
    feeds = ("contents?community=wuwa", "contents?community=wuwa&revised_only=true&limit=20",
             "rss.xml?community=wuwa", "rss.xml?community=wuwa&revised_only=true", "calendar?community=wuwa",
             "calendar.ics?community=wuwa", "codes?community=wuwa", "events?community=wuwa&limit=6",
             "feeds/overview?community=wuwa")
    try:
        for iteration, hidden in enumerate((False, True, False)):
            if iteration:
                res = await client.patch(f"/api/admin/contents/{raw.id}/visibility",
                                         json={"hidden": hidden}, headers=admin_headers)
                assert res.status_code == 200
            mismatches = []
            for path in feeds:
                response = await client.get("/api/" + path)
                assert response.status_code == 200
                if ("AUDITMARK" in response.text) == hidden:
                    mismatches.append(path)
            assert not mismatches
            if not hidden:
                for field in ("platform", "identity"):
                    filtered = await client.get(f"/api/{feeds[1]}&{field}=all")
                    assert filtered.json()["total"] == 0
            for path in (f"contents/{raw.id}", f"events/{event.id}"):
                assert (await client.get("/api/" + path)).status_code == (404 if hidden else 200)
            sitemap = (await client.get("/api/sitemap.xml")).text
            assert (f"/events/{event.id}</loc>" in sitemap) != hidden
    finally:
        public_cache.rss_cache.clear()
        public_cache.sitemap_cache.clear()


async def test_content_library_default_first_page_only_uses_cache(client, session, fake_redis, admin_headers):
    from app.models import ContentVersion

    row = RawContent(platform="kuro_cn", content_type="notice", community="wuwa", external_id="content-cache",
                     published_at=utcnow() - timedelta(hours=1))
    session.add(row)
    await session.flush()
    session.add(ContentVersion(raw_content_id=row.id, title="新公告", category="official_announce"))
    await session.commit()
    path = "/api/contents?community=all&limit=30"
    assert (await client.get(path)).json()["total"] == 1
    assert any("library:" in key for key in fake_redis.store)
    written = fake_redis.sets
    assert (await client.get(path)).json()["items"][0]["id"] == row.id
    for params in ({"q": "新公告"}, {"offset": 1}, {"topic": "模拟"}, {"include_chat": True}):
        assert (await client.get(path, params=params)).status_code == 200
    assert fake_redis.sets == written
    await client.patch(f"/api/admin/contents/{row.id}/visibility", json={"hidden": True}, headers=admin_headers)
    assert (await client.get(path)).json()["total"] == 0


async def test_withdrawal_during_cache_outage_cannot_reuse_old_response(client, session, admin_headers, fake_redis, monkeypatch):
    from unittest.mock import AsyncMock
    from app.models import ContentVersion

    raw = RawContent(community="wuwa", platform="kuro_cn", content_type="notice", external_id="coldkey")
    session.add(raw)
    await session.flush()
    session.add(ContentVersion(raw_content_id=raw.id, title="撤下的稿件", text="原文"))
    await session.commit()

    url = "/api/contents?community=wuwa"
    assert (await client.get(url)).json()["total"] == 1
    writes = fake_redis.sets
    assert (await client.get(url)).json()["total"] == 1 and fake_redis.sets == writes > 0
    with monkeypatch.context() as outage:
        outage.setattr(fake_redis, "set", AsyncMock(side_effect=ConnectionError("offline")))
        response = await client.patch(f"/api/admin/contents/{raw.id}/visibility",
                                      json={"hidden": True}, headers=admin_headers)
        assert response.status_code == 200
    assert (await client.get(url)).json()["total"] == 0


async def test_event_moderation_expires_public_list_and_sitemap(client, session, admin_headers, fake_redis):
    from app.models import ContentVersion, Event, Evidence

    raw = RawContent(platform="rss", content_type="rss_item", external_id="remove-proof", community="wuwa")
    event = Event(community="wuwa", title="待修正的消息", category="activity")
    session.add_all([raw, event])
    await session.flush()
    session.add_all([
        ContentVersion(raw_content_id=raw.id, version=1, title="可单独查阅的正文", text="一篇公告"),
        Evidence(raw_content_id=raw.id, event_id=event.id, role="support"),
    ])
    await session.commit()
    path = "/api/events?community=wuwa&limit=6"
    public_cache.sitemap_cache.clear()
    try:
        assert "待修正的消息" in (await client.get(path)).text
        assert f"/events/{event.id}</loc>" in (await client.get("/api/sitemap.xml")).text
        resp = await client.put(f"/api/admin/events/{event.id}", json={"title": "人工修正的消息"},
                                headers=admin_headers)
        assert resp.status_code == 200
        updated = (await client.get(path)).text
        resp = await client.delete(f"/api/admin/events/{event.id}/evidences/{raw.id}", headers=admin_headers)
        assert resp.status_code == 200 and resp.json()["deactivated"]
        assert (await client.get(f"/api/contents/{raw.id}")).status_code == 200
        assert (await client.get(f"/api/events/{event.id}")).status_code == 404
        assert f"/events/{event.id}</loc>" not in (await client.get("/api/sitemap.xml")).text
        assert (await client.get(path)).json()["items"] == []
        assert "人工修正的消息" in updated and "待修正的消息" not in updated
    finally:
        public_cache.sitemap_cache.clear()
