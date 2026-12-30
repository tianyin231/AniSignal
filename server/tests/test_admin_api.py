"""Admin API 单测：鉴权、CRUD、重复冲突、手动触发（队列注入桩）。"""

import pytest

from app.api import main as api_main
from app.models import CollectTarget
from tests.factories import FakeQueue as _FakeQueue  # noqa: F401 - 兼容导出


async def test_healthz_open(client):
    resp = await client.get("/api/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


async def test_admin_requires_token(client):
    resp = await client.get("/api/admin/collect-targets")
    assert resp.status_code == 401
    resp = await client.get("/api/admin/collect-targets", headers={"X-Admin-Token": "wrong"})
    assert resp.status_code == 401


@pytest.mark.parametrize("configured_token", ["", "change-me"])
async def test_admin_rejects_missing_or_default_configuration(client, monkeypatch, configured_token):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "admin_token", configured_token)
    resp = await client.get(
        "/api/admin/collect-targets", headers={"X-Admin-Token": configured_token}
    )
    assert resp.status_code == 401


async def test_target_crud_flow(client, admin_headers, session):
    payload = {
        "platform": "bilibili",
        "target_type": "keyword_search",
        "target_value": "鸣潮",
        "interval_minutes": 30,
    }
    resp = await client.post("/api/admin/collect-targets", json=payload, headers=admin_headers)
    assert resp.status_code == 201
    created = resp.json()
    assert created["platform"] == "bilibili"
    assert created["next_run_at"] is not None

    # 重复创建 → 409
    resp = await client.post("/api/admin/collect-targets", json=payload, headers=admin_headers)
    assert resp.status_code == 409

    # 列表
    resp = await client.get("/api/admin/collect-targets", headers=admin_headers)
    assert resp.status_code == 200
    assert len(resp.json()) == 1

    # 更新频率与启停
    resp = await client.put(
        f"/api/admin/collect-targets/{created['id']}",
        json={"interval_minutes": 60, "enabled": False},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["interval_minutes"] == 60
    assert resp.json()["enabled"] is False

    # 删除
    resp = await client.delete(
        f"/api/admin/collect-targets/{created['id']}", headers=admin_headers
    )
    assert resp.status_code == 204
    assert await session.get(CollectTarget, created["id"]) is None


async def test_recent_target_warnings(client, admin_headers, session):
    from datetime import timedelta

    from app.clock import utcnow
    from app.models import CollectRun

    target = CollectTarget(platform="bilibili", target_type="keyword_search", target_value="test", interval_minutes=30)
    session.add(target)
    await session.flush()
    for days in (1, 2, 3, 8):
        session.add(CollectRun(target_id=target.id, status="success", started_at=utcnow() - timedelta(days=days),
                               items_fetched=10, items_filtered=10 if days < 7 else 0, duration_ms=24500))
    await session.commit()
    data = (await client.get("/api/admin/collect-targets", headers=admin_headers)).json()[0]
    assert data["weekly_filtered_all"] == 30
    assert data["weekly_slow_seconds"] == 24


async def test_target_week_and_total_use_daily_stats_after_run_cleanup(client, admin_headers, session):
    from datetime import timedelta

    from app.clock import beijing_date
    from app.models import CollectionDailyStat, CollectRun

    target = CollectTarget(platform="rss", target_type="rss_feed", target_value="https://example.org")
    session.add(target)
    await session.flush()
    for days, state, quantity in [(60, "success", 56), (6, "success", 5), (0, "partial", 2)]:
        session.add(CollectionDailyStat(target_id=target.id, stat_date=beijing_date() - timedelta(days=days),
                                        status=state, runs=3, detailed_runs=3, items_fetched=8,
                                        items_new=quantity, items_updated=1, duration_ms=63000))
    session.add(CollectRun(target_id=target.id, status="partial", items_new=2, items_fetched=8))
    await session.commit()
    data = (await client.get("/api/admin/collect-targets", headers=admin_headers)).json()[0]
    assert data["total_items_new"] == 63
    assert data["weekly_runs"] == 6 and data["weekly_fetched"] == 16
    assert data["weekly_new"] == 7 and data["weekly_updated"] == 2
    assert data["weekly_slow_seconds"] == 21
    assert not data["weekly_unchanged"]


async def test_trigger_run(client, admin_headers, fake_queue):
    resp = await client.post(
        "/api/admin/collect-targets",
        json={"platform": "bilibili", "target_type": "keyword_search", "target_value": "鸣潮"},
        headers=admin_headers,
    )
    target_id = resp.json()["id"]
    resp = await client.post(
        f"/api/admin/collect-targets/{target_id}/run", headers=admin_headers
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["job_enqueued"] is True
    assert body["job_id"] == "fake-job-id"
    assert fake_queue.enqueued == [target_id]


async def test_overview_and_contents_empty(client, admin_headers, fake_queue):
    resp = await client.get("/api/admin/overview", headers=admin_headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["queue"]["pending_jobs"] == 3
    assert body["total_contents"] == 0

    resp = await client.get("/api/admin/contents", headers=admin_headers)
    assert resp.status_code == 200
    assert resp.json() == {"items": [], "total": 0}


async def test_contents_listing_after_ingest(client, admin_headers, session):
    from app.services.ingest import ingest_items
    from tests.factories import VIDEO_RAW

    await ingest_items(session, "bilibili_search", [VIDEO_RAW])
    resp = await client.get("/api/admin/contents", headers=admin_headers)
    body = resp.json()
    assert body["total"] == 1
    item = body["items"][0]
    assert item["external_id"] == "BV1Mcgp6ME1x"
    assert item["title"] == "视频标题"
    assert item["source_name"] == "UP主名称"
    assert item["latest_metrics"]["view"] == 680


async def test_content_metrics_keep_latest_snapshot_on_each_page(client, admin_headers, session):
    from datetime import timedelta

    from app.clock import utcnow
    from app.models import MetricSnapshot, RawContent

    now = utcnow()
    rows = [RawContent(platform="bilibili", content_type="video", external_id=f"metrics-{i}",
                       collected_at=now - timedelta(minutes=i)) for i in range(3)]
    session.add_all(rows)
    await session.flush()
    session.add_all([
        MetricSnapshot(raw_content_id=rows[0].id, metrics={"view": 50}, captured_at=now),
        MetricSnapshot(raw_content_id=rows[2].id, metrics={"view": 90}, captured_at=now),
        MetricSnapshot(raw_content_id=rows[0].id, metrics={"view": 49, "like": 3}, captured_at=now),
    ])
    await session.commit()

    for offset, expected in [(0, [{"view": 49, "like": 3}, None]), (2, [{"view": 90}]), (4, [])]:
        response = await client.get("/api/admin/contents", headers=admin_headers,
                                    params={"limit": 2, "offset": offset})
        assert response.status_code == 200
        page = response.json()
        assert page["total"] == 3
        assert [item["latest_metrics"] for item in page["items"]] == expected


async def test_content_moderation_flow(client, admin_headers, session):
    """管理端内容治理：下架/恢复、公开侧过滤、修订产生新版本、删除、重审入队。"""
    from sqlalchemy import select

    from app.models import RawContent, ContentVersion
    from app.services.ingest import ingest_items
    from tests.factories import VIDEO_RAW

    await ingest_items(session, "bilibili_search", [dict(VIDEO_RAW, bvid="BVmod", title="鸣潮联动活动情报")])
    raw = await session.scalar(select(RawContent).where(RawContent.external_id == "BVmod"))
    assert raw is not None

    # 管理列表带 hidden 与审核字段
    resp = await client.get("/api/admin/contents", headers=admin_headers)
    item = next(i for i in resp.json()["items"] if i["id"] == raw.id)
    assert item["hidden"] is False
    assert item["review"] is None

    # 公开侧可见
    resp = await client.get("/api/contents")
    assert any(i["id"] == raw.id for i in resp.json()["items"])

    # 下架 → 公开列表与详情都排除
    resp = await client.patch(
        f"/api/admin/contents/{raw.id}/visibility", json={"hidden": True}, headers=admin_headers
    )
    assert resp.status_code == 200 and resp.json()["hidden"] is True
    resp = await client.get("/api/contents")
    assert not any(i["id"] == raw.id for i in resp.json()["items"])
    resp = await client.get(f"/api/contents/{raw.id}")
    assert resp.status_code == 404

    # 管理端筛选 hidden=true
    resp = await client.get("/api/admin/contents", params={"hidden": "true"}, headers=admin_headers)
    assert any(i["id"] == raw.id for i in resp.json()["items"])

    # 恢复
    await client.patch(
        f"/api/admin/contents/{raw.id}/visibility", json={"hidden": False}, headers=admin_headers
    )
    resp = await client.get(f"/api/contents/{raw.id}")
    assert resp.status_code == 200

    # 修订标题 → 新版本，公开详情展示新标题
    resp = await client.patch(
        f"/api/admin/contents/{raw.id}",
        json={"title": "鸣潮联动活动情报（已修订）", "text": None},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    new_version = resp.json()["version"]
    assert new_version >= 2
    versions = await session.scalars(
        select(ContentVersion).where(ContentVersion.raw_content_id == raw.id)
    )
    assert len(list(versions)) == new_version  # 旧版本保留
    resp = await client.get(f"/api/contents/{raw.id}")
    assert resp.json()["title"] == "鸣潮联动活动情报（已修订）"

    # MySQL 的 parser_version 只有 16 字符；连续人工修订不应反复累加标记。
    for n in range(4):
        response = await client.patch(f"/api/admin/contents/{raw.id}", headers=admin_headers,
                                      json={"title": f"人工修订 {n}"})
        assert response.status_code == 200
    last = await session.scalar(select(ContentVersion).where(ContentVersion.raw_content_id == raw.id)
                                .order_by(ContentVersion.version.desc()).limit(1))
    assert last.parser_version.count("+admin") == 1 and len(last.parser_version) <= 16
    assert last.normalized_json["title"] == last.title
    conflict = await client.patch(f"/api/admin/contents/{raw.id}", headers=admin_headers,
                                  json={"title": "过时草稿", "base_version": last.version - 1})
    assert conflict.status_code == 409
    current = await client.get(f"/api/admin/contents/{raw.id}/detail", headers=admin_headers)
    assert current.json()["title"] == "人工修订 3"

    # 重审：强制重新判定，不预先删除旧结果
    resp = await client.post(f"/api/admin/contents/{raw.id}/review", headers=admin_headers)
    assert resp.status_code == 200
    from tests.factories import FakeQueue as _FakeQueue

    fake = api_main.app.state.queue
    assert raw.id in fake.reviewed

    # 删除 → 管理端与公开侧都消失
    resp = await client.delete(f"/api/admin/contents/{raw.id}", headers=admin_headers)
    assert resp.status_code == 204
    remaining = await session.scalar(
        select(RawContent.id).where(RawContent.id == raw.id)
    )
    assert remaining is None
    resp = await client.get("/api/admin/contents", headers=admin_headers)
    assert not any(i["id"] == raw.id for i in resp.json()["items"])


async def test_target_update_applies_thresholds(client, admin_headers):
    """更新端点应生效 min_views/co_terms（分级策略依赖的门槛配置）。"""
    resp = await client.post(
        "/api/admin/collect-targets",
        json={
            "platform": "bilibili",
            "target_type": "keyword_search",
            "target_value": "门槛测试词",
            "min_views": 0,
            "tier": "general",
        },
        headers=admin_headers,
    )
    target_id = resp.json()["id"]
    resp = await client.put(
        f"/api/admin/collect-targets/{target_id}",
        json={"min_views": 10000, "co_terms": ["版本", "共鸣"]},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["min_views"] == 10000
    assert body["co_terms"] == ["版本", "共鸣"]


async def test_contents_tier_and_runs_fields(client, admin_headers, session):
    """内容列表带来源分级与筛选；运行端点带过滤细分字段。"""
    from sqlalchemy import select

    from app.models import CollectRun, CollectTarget, RawContent
    from app.services.ingest import ingest_items
    from tests.factories import VIDEO_RAW

    session.add(
        CollectTarget(
            platform="bilibili",
            target_type="keyword_search",
            target_value="爱弥斯",
            tier="core",
        )
    )
    await session.commit()
    await ingest_items(
        session,
        "bilibili_search",
        [dict(VIDEO_RAW, bvid="BVtier1", title="爱弥斯键盘实拍", matched_keywords=None)],
    )
    raw = await session.scalar(select(RawContent).where(RawContent.external_id == "BVtier1"))
    raw.matched_keywords = ["爱弥斯"]
    await session.commit()

    resp = await client.get("/api/admin/contents", headers=admin_headers)
    item = next(i for i in resp.json()["items"] if i["id"] == raw.id)
    assert item["tier"] == "core"
    assert "爱弥斯" in item["matched_keywords"]

    resp = await client.get("/api/admin/contents", params={"tier": "core"}, headers=admin_headers)
    assert any(i["id"] == raw.id for i in resp.json()["items"])
    resp = await client.get("/api/admin/contents", params={"tier": "general"}, headers=admin_headers)
    assert not any(i["id"] == raw.id for i in resp.json()["items"])

    # runs 端点带过滤细分字段
    session.add(
        CollectRun(
            target_id=(await session.scalar(select(CollectTarget.id).limit(1))),
            started_at=__import__("app.clock", fromlist=["utcnow"]).utcnow(),
            status="success",
            items_found=20,
            items_new=5,
            items_fetched=25,
            items_filtered=5,
        )
    )
    await session.commit()
    resp = await client.get("/api/admin/runs?limit=5", headers=admin_headers)
    run = resp.json()[0]
    assert "items_fetched" in run and "items_filtered" in run


async def test_contents_review_filter_accuracy(client, admin_headers, session):
    """审核结果筛选必须精确：violation 只返回违规内容，不产生笛卡尔积膨胀。"""
    from sqlalchemy import select

    from app.models import ContentReview, RawContent
    from app.services.ingest import ingest_items
    from tests.factories import VIDEO_RAW

    await ingest_items(
        session,
        "bilibili_search",
        [
            dict(VIDEO_RAW, bvid="BVfilt-v", title="违规测试内容"),
            dict(VIDEO_RAW, bvid="BVfilt-ok", title="正常测试内容"),
            dict(VIDEO_RAW, bvid="BVfilt-nr", title="无审核内容"),
        ],
    )
    rows = {r.external_id: r.id for r in await session.scalars(select(RawContent))}
    session.add(
        ContentReview(
            raw_content_id=rows["BVfilt-v"], relevant=True, promotional=False,
            violation=True, quality_score=10, model="test",
        )
    )
    session.add(
        ContentReview(
            raw_content_id=rows["BVfilt-ok"], relevant=True, promotional=False,
            violation=False, quality_score=80, model="test",
        )
    )
    # 无审核内容不给 review 行
    await session.commit()

    resp = await client.get(
        "/api/admin/contents", params={"review": "violation", "limit": 200}, headers=admin_headers
    )
    items = resp.json()["items"]
    assert resp.json()["total"] == 1
    assert items[0]["external_id"] == "BVfilt-v"
    assert items[0]["review"]["violation"] is True

    resp = await client.get(
        "/api/admin/contents", params={"review": "ok", "limit": 200}, headers=admin_headers
    )
    assert resp.json()["total"] == 1
    assert resp.json()["items"][0]["external_id"] == "BVfilt-ok"

    # 无审核行的内容不被 ok/violation 命中
    resp = await client.get(
        "/api/admin/contents", params={"review": "irrelevant", "limit": 200}, headers=admin_headers
    )
    assert resp.json()["total"] == 0


async def test_email_codes_endpoint_only_returns_register_codes(session, client, admin_headers):
    """验证码排障端点保留注册码明文，密码重置码不返回。"""
    from datetime import timedelta

    from app.clock import utcnow
    from app.models import EmailCode, User

    user = User(email="codes@example.com", password_hash="scrypt$x")
    session.add(user)
    await session.commit()

    register_code = "123456"
    reset_code = "654321"
    session.add_all(
        [
            EmailCode(
                user_id=user.id,
                purpose="register",
                code_hash="h1",
                code_plain=register_code,
                expires_at=utcnow() + timedelta(minutes=10),
            ),
            EmailCode(
                user_id=user.id,
                purpose="reset",
                code_hash="h2",
                code_plain=reset_code,
                expires_at=utcnow() + timedelta(minutes=10),
            ),
        ]
    )
    await session.commit()

    resp = await client.get("/api/admin/email-codes", headers=admin_headers)
    assert resp.status_code == 200
    rows = resp.json()
    blob = resp.text

    # 重置码等于账号接管凭证：整类不列、更不能出现在响应里
    assert reset_code not in blob
    assert {row["purpose"] for row in rows} == {"register"}
    # 注册码仍可查（没配 SMTP 的自托管实例靠它完成首次注册）
    assert [row["code"] for row in rows] == [register_code]


@pytest.mark.parametrize(
    "payload",
    [
        {"platform": "bilibili", "target_type": "keyword_search", "target_value": "-o"},
        {"platform": "bilibili", "target_type": "keyword_search", "target_value": "  "},
        {"platform": "bilibili", "target_type": "account_videos", "target_value": "12ab"},
        {"platform": "kuro_cn", "target_type": "notices", "target_value": "../x"},
        {"platform": "bilibili", "target_type": "keyword_search", "target_value": "a\tb"},
    ],
)
async def test_create_target_rejects_injectable_value(client, admin_headers, payload):
    """target_value 会进 bili CLI argv，且历史上被直接入库。"""
    resp = await client.post("/api/admin/collect-targets", json=payload, headers=admin_headers)
    assert resp.status_code == 422, resp.text


async def test_update_target_rejects_injectable_value(client, admin_headers):
    created = await client.post(
        "/api/admin/collect-targets",
        json={"platform": "bilibili", "target_type": "keyword_search", "target_value": "鸣潮"},
        headers=admin_headers,
    )
    assert created.status_code == 201
    target_id = created.json()["id"]

    for bad in ("--type", "-o", "a\nb"):
        resp = await client.put(
            f"/api/admin/collect-targets/{target_id}",
            json={"target_value": bad},
            headers=admin_headers,
        )
        assert resp.status_code == 400, (bad, resp.text)


async def test_update_target_accepts_valid_value(client, admin_headers):
    created = await client.post(
        "/api/admin/collect-targets",
        json={"platform": "bilibili", "target_type": "keyword_search", "target_value": "鸣潮"},
        headers=admin_headers,
    )
    target_id = created.json()["id"]
    resp = await client.put(
        f"/api/admin/collect-targets/{target_id}",
        json={"target_value": "  鸣潮 2.0  "},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["target_value"] == "鸣潮 2.0"


async def test_admin_youtube_target_accepts_handle(client, admin_headers, monkeypatch):
    """F53：管理员 YouTube 目标也接受 @handle，创建时解析为 UC 频道 ID。"""
    import app.collectors.youtube_rss as yt

    async def fake_resolve(_session, handle):
        assert handle == "@SomeChannel"
        return "UC" + "c" * 22

    monkeypatch.setattr(yt, "resolve_youtube_handle", fake_resolve)
    resp = await client.post(
        "/api/admin/collect-targets", headers=admin_headers,
        json={"platform": "youtube", "target_type": "channel_rss", "target_value": "youtube.com/@SomeChannel",
              "display_name": "某频道", "interval_minutes": 60, "community": "wuwa"},
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["target_value"] == "UC" + "c" * 22


def test_youtube_handle_parsing_and_page_extraction():
    from app.collectors.youtube_rss import _CANONICAL_RE, youtube_handle

    assert youtube_handle("@Some.Name_1") == "@Some.Name_1"
    assert youtube_handle("https://m.youtube.com/@x-y-z?si=1") == "@x-y-z"
    assert youtube_handle("https://example.com/@x-y-z") is None
    assert youtube_handle("UC" + "a" * 22) is None
    html = ('<script>{"channelId":"UC' + "z" * 22 + '"}</script>'
            '<link rel="canonical" href="https://www.youtube.com/channel/UC' + "d" * 22 + '">')
    assert _CANONICAL_RE.search(html).group(1) == "UC" + "d" * 22


async def test_content_tier_paginates_all_and_separates_communities(client, admin_headers, session):
    from sqlalchemy import insert

    from app.models import CollectTarget, RawContent

    session.add(CollectTarget(platform="bilibili", target_type="keyword_search",
                              target_value="同名词", tier="core", community="wuwa"))
    await session.execute(insert(RawContent), [
        dict(platform="bilibili", content_type="video", external_id=f"V{index}",
             community="ai" if index == 1 else "wuwa", matched_keywords=["同名词"] if index < 2 else [])
        for index in range(2005)
    ])
    await session.commit()
    for tier, offset, total, ids in [("core", 0, 1, ["V0"]), ("general", 0, 1, ["V1"]),
                                     ("none", 2000, 2003, ["V4", "V3", "V2"])]:
        data = (await client.get("/api/admin/contents", params={"tier": tier, "offset": offset},
                                 headers=admin_headers)).json()
        assert data["total"] == total
        assert [item["external_id"] for item in data["items"]] == ids
        assert all(item["tier"] == tier for item in data["items"])


async def test_restore_auto_keeps_state_until_next_review(client, admin_headers, session):
    from app.models import RawContent, NewsArchive
    from sqlalchemy import select

    locked = RawContent(platform="rss", community="ai", external_id="auto", content_type="article", hidden=True)
    untouched = RawContent(platform="rss", community="ai", external_id="other", content_type="article")
    session.add_all([locked, untouched])
    await session.commit()
    base = "/api/admin/contents"
    path = f"{base}/{locked.id}/visibility"
    await client.patch(path, json={"hidden": True}, headers=admin_headers)
    pinned = (await client.get(base, params={"manual": True}, headers=admin_headers)).json()
    assert pinned["total"] == 1 and pinned["items"][0]["manual_hidden"] is True
    restored = await client.patch(path, json={"hidden": None}, headers=admin_headers)
    assert restored.json() == {"id": locked.id, "hidden": True, "manual_hidden": None}
    assert (await client.get(base, params={"manual": True}, headers=admin_headers)).json()["total"] == 0
    last = await session.scalar(select(NewsArchive).where(NewsArchive.raw_content_id == locked.id)
                                .order_by(NewsArchive.key.desc()).limit(1))
    assert last.payload["hidden"] is None


async def test_readiness_checks_database_and_only_required_redis(client, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from app.db import get_session

    settings = SimpleNamespace(local_mode=False)
    monkeypatch.setattr(api_main, "get_settings", lambda: settings)
    ping = AsyncMock(return_value=True)
    monkeypatch.setattr(api_main.app.state, "redis", SimpleNamespace(ping=ping), raising=False)
    assert (await client.get("/api/readyz")).json() == {"status": "ok"}
    ping.side_effect = ConnectionError("internal address must not be returned")
    down = await client.get("/api/readyz")
    assert down.status_code == 503 and down.json() == {"status": "unavailable"}
    assert down.headers["cache-control"] == "no-store"
    settings.local_mode = True
    assert (await client.get("/api/readyz")).status_code == 200
    assert ping.await_count == 2
    fake_db = SimpleNamespace(scalar=AsyncMock(side_effect=TimeoutError("internal database")))
    monkeypatch.setitem(api_main.app.dependency_overrides, get_session, lambda: fake_db)
    response = await client.get("/api/readyz")
    assert response.status_code == 503 and response.json() == {"status": "unavailable"}
    assert (await client.get("/api/healthz")).status_code == 200


async def test_local_lifespan_never_waits_for_external_redis(session_factory, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock

    from fastapi import FastAPI
    from app.api import main as api_main
    from app.services.public_cache import get_cache_redis

    local = FastAPI()
    connect = Mock(return_value=SimpleNamespace(aclose=AsyncMock()))
    monkeypatch.setattr(api_main, "get_settings", lambda: SimpleNamespace(local_mode=True, redis_url="redis://localhost"))
    monkeypatch.setattr(api_main.Redis, "from_url", connect)
    monkeypatch.setattr("app.db.SessionLocal", session_factory)
    monkeypatch.setattr("app.scheduler.loop.local_loop", AsyncMock())
    monkeypatch.setattr("app.communities.sync_communities", AsyncMock())
    async with api_main.lifespan(local):
        assert local.state.queue is not None
    connect.assert_not_called()
    assert get_cache_redis() is None
