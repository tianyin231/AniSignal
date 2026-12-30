"""事件/商品 API 测试（公开 + 管理）。"""

from datetime import timedelta

from sqlalchemy import func, select

from app.clock import utcnow
from app.models import CollectTarget, Event, Evidence, Product, RawContent, Source
from app.services.events import run_aggregation
from app.services.ingest import ingest_items

from tests.factories import VIDEO_RAW


async def _prepare(session):
    """两条官方延期公告 + 一个商品（watch 爱弥斯）+ 一条用户开箱。"""
    from app.services.classify import seed_defaults

    await seed_defaults(session)
    session.add(
        Product(slug="kb", name="爱弥斯联名键盘", watch_terms=["爱弥斯"], skus=["标准版"])
    )
    await session.commit()
    await ingest_items(
        session,
        "bilibili_search",
        [
            dict(VIDEO_RAW, bvid="BVe1", title="爱弥斯联名键盘延期发货公告", owner_mid=1955897084, owner_name="鸣潮"),
            dict(VIDEO_RAW, bvid="BVe2", title="爱弥斯键盘开箱体验", owner_mid=777, owner_name="用户A", description=""),
        ],
    )
    await ingest_items(
        session,
        "kuro_notices",
        [
            {
                "platform": "kuro_cn",
                "entry": {"id": "90001", "tabTitle": {"zh-Hans": "延期发货相关公告"}},
                "detail": None,
            }
        ],
    )
    user_source = await session.scalar(select(Source).where(Source.external_id == "777"))
    user_source.identity = "user"
    await run_aggregation(session)
    await session.commit()


async def _prepare_review_event(session):
    """生成一个确定含两条证据的官方事件，供人工审核操作测试。"""
    from app.services.classify import seed_defaults

    await seed_defaults(session)
    await ingest_items(
        session,
        "bilibili_search",
        [
            dict(
                VIDEO_RAW,
                bvid="BVreview1",
                title="人工审核测试延期说明",
                owner_mid=1955897084,
                owner_name="鸣潮",
            ),
            dict(
                VIDEO_RAW,
                bvid="BVreview2",
                title="人工审核测试延期公告更新",
                owner_mid=1955897084,
                owner_name="鸣潮",
            ),
        ],
    )
    await run_aggregation(session)
    await session.commit()


async def test_public_events_list_and_filter(client, session):
    await _prepare(session)
    resp = await client.get("/api/events")
    assert resp.status_code == 200
    body = resp.json()
    assert body["total"] >= 2
    categories = {item["category"] for item in body["items"]}
    assert "delay" in categories
    assert "unboxing" in categories
    # 事件带商品关联与证据来源
    unboxing = next(i for i in body["items"] if i["category"] == "unboxing")
    assert unboxing["product_slug"] == "kb"
    assert unboxing["evidence_count"] == 1
    assert unboxing["latest_evidence_at"] is not None
    assert unboxing["sources"][0]["platform"] == "bilibili"
    # 类目过滤
    resp = await client.get("/api/events", params={"category": "delay"})
    assert all(i["category"] == "delay" for i in resp.json()["items"])


async def test_public_events_order_by_latest_evidence(client, session):
    await _prepare(session)
    events = list(await session.scalars(select(Event).where(Event.is_active.is_(True))))
    unboxing = next(event for event in events if event.category == "unboxing")
    for event in events:
        links = list(await session.scalars(select(Evidence).where(Evidence.event_id == event.id)))
        for link in links:
            raw = await session.get(RawContent, link.raw_content_id)
            raw.published_at = utcnow() - timedelta(days=30)
    newest_link = await session.scalar(select(Evidence).where(Evidence.event_id == unboxing.id))
    newest_raw = await session.get(RawContent, newest_link.raw_content_id)
    newest_raw.published_at = utcnow() - timedelta(minutes=5)
    await session.commit()

    items = (await client.get("/api/events")).json()["items"]
    assert items[0]["id"] == unboxing.id


async def test_public_event_detail_with_corrections(client, session):
    await _prepare(session)
    events = resp = (await client.get("/api/events")).json()["items"]
    event_id = events[0]["id"]
    resp = await client.get(f"/api/events/{event_id}")
    assert resp.status_code == 200
    detail = resp.json()
    assert detail["corrections"], "引擎创建应写入修订记录"
    assert detail["corrections"][0]["actor"] == "engine"


async def test_public_products_with_stages(client, session):
    await _prepare(session)
    resp = await client.get("/api/products")
    body = resp.json()
    assert len(body["items"]) == 1
    product = body["items"][0]
    assert product["slug"] == "kb"
    assert product["current_stage"] == 0
    assert product["consumer_evidence_count"] == 0
    assert product["stage_source"] == "signals"
    assert product["fulfillment"]["consumer"]["state"] == "no_verified_receipt"
    assert product["fulfillment"]["consumer"]["candidate_count"] == 0
    assert product["fulfillment"]["official"]["verified_count"] >= 1

    resp = await client.get("/api/products/kb")
    assert resp.status_code == 200
    resp = await client.get("/api/products/nope")
    assert resp.status_code == 404


async def test_admin_event_edit_locks_and_revisions(client, session, admin_headers):
    await _prepare(session)
    events = (await client.get("/api/admin/events", headers=admin_headers)).json()["items"]
    event_id = events[0]["id"]

    resp = await client.put(
        f"/api/admin/events/{event_id}",
        json={"title": "人工修正后的标题", "importance": True},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["title"] == "人工修正后的标题"
    # 人工编辑自动锁定
    event = await session.get(Event, event_id)
    assert event.manual_locked is True
    assert any(r["actor"] == "admin" for r in (await client.get(f"/api/events/{event_id}")).json()["corrections"])


async def test_admin_split_event_moves_selected_evidence(client, session, admin_headers):
    await _prepare_review_event(session)
    items = (await client.get("/api/admin/events", headers=admin_headers)).json()["items"]
    source = next(item for item in items if item["evidence_count"] >= 2)
    content_id = source["sources"][0]["content_id"]

    resp = await client.post(
        f"/api/admin/events/{source['id']}/split",
        json={"content_ids": [content_id]},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    created = resp.json()
    assert created["id"] != source["id"]
    assert created["evidence_count"] == 1
    assert created["manual_locked"] is True
    assert created["summary"] is None

    items = (await client.get("/api/admin/events", headers=admin_headers)).json()["items"]
    original = next(item for item in items if item["id"] == source["id"])
    assert original["evidence_count"] == source["evidence_count"] - 1
    assert original["manual_locked"] is True
    assert original["summary"] is None


async def test_admin_remove_evidence_is_persistent(client, session, admin_headers):
    await _prepare_review_event(session)
    items = (await client.get("/api/admin/events", headers=admin_headers)).json()["items"]
    event = next(item for item in items if item["evidence_count"] >= 2)
    content_id = event["sources"][0]["content_id"]

    resp = await client.delete(
        f"/api/admin/events/{event['id']}/evidences/{content_id}",
        headers=admin_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["remaining_evidences"] == event["evidence_count"] - 1

    evidence = await session.scalar(
        select(Evidence).where(
            Evidence.event_id == event["id"],
            Evidence.raw_content_id == content_id,
        )
    )
    await session.refresh(evidence)
    assert evidence.role == "excluded"
    stored = await session.get(Event, event["id"])
    await session.refresh(stored)
    assert stored.manual_locked is True
    assert stored.summary is None

    await client.post("/api/admin/events/recompute", headers=admin_headers)
    visible_links = await session.scalar(
        select(func.count(Evidence.id)).where(
            Evidence.raw_content_id == content_id,
            Evidence.role != "excluded",
        )
    )
    assert visible_links == 0

    resp = await client.post(
        f"/api/admin/events/{event['id']}/summarize", headers=admin_headers
    )
    assert resp.status_code == 200
    await session.refresh(stored)
    assert f"{event['evidence_count'] - 1} 条来源证据" in stored.summary


async def test_admin_can_regenerate_summary_for_locked_event(
    client, session, admin_headers, monkeypatch
):
    from app.services import ai as ai_service
    from app.services.settings import set_setting

    await _prepare_review_event(session)
    event = await session.scalar(select(Event))
    event.manual_locked = True
    await set_setting(
        session,
        "ai",
        {"base_url": "https://api.example.com/v1", "model": "m", "api_key": "sk-x"},
    )

    async def fake_chat(config, system, user, *, json_mode=False):
        return '{"summary": "官方发布人工审核测试延期相关信息。"}', {}

    monkeypatch.setattr(ai_service, "chat", fake_chat)
    resp = await client.post(
        f"/api/admin/events/{event.id}/summarize", headers=admin_headers
    )
    assert resp.status_code == 200
    assert resp.json()["summary_status"] == "ai"
    await session.refresh(event)
    assert event.summary_status == "ai"
    assert event.summary_updated_at is not None
    assert event.manual_locked is True


async def test_admin_summary_uses_safe_fallback_without_ai_config(
    client, session, admin_headers
):
    await _prepare_review_event(session)
    event = await session.scalar(select(Event))

    resp = await client.post(
        f"/api/admin/events/{event.id}/summarize", headers=admin_headers
    )

    assert resp.status_code == 200
    assert resp.json()["summary_status"] == "fallback"
    await session.refresh(event)
    assert event.summary_status == "fallback"
    assert event.summary_updated_at is not None
    assert "条来源证据" in event.summary


async def test_admin_products_crud(client, session, admin_headers):
    resp = await client.post(
        "/api/admin/products",
        json={"slug": "new-p", "name": "测试商品", "watch_terms": ["测试"]},
        headers=admin_headers,
    )
    assert resp.status_code == 201
    pid = resp.json()["id"]
    target = await session.scalar(
        select(CollectTarget).where(CollectTarget.target_value == "测试商品")
    )
    assert target is not None
    resp = await client.put(
        f"/api/admin/products/{pid}", json={"stage_hint": 3}, headers=admin_headers
    )
    assert resp.status_code == 410
    resp = await client.delete(f"/api/admin/products/{pid}", headers=admin_headers)
    assert resp.status_code == 204


async def test_admin_product_quick_create_generates_slug(client, session, admin_headers):
    resp = await client.post(
        "/api/admin/products",
        json={"name": "快速创建商品", "watch_terms": ["快速商品"]},
        headers=admin_headers,
    )
    assert resp.status_code == 201
    assert resp.json()["slug"].startswith("product-")
    assert await session.scalar(
        select(CollectTarget).where(CollectTarget.target_value == "快速创建商品")
    )


async def test_admin_ai_stage_assessment_is_retired(client, session, admin_headers):
    await _prepare(session)
    product = await session.scalar(select(Product))
    resp = await client.post(
        f"/api/admin/products/{product.id}/assess", headers=admin_headers
    )
    assert resp.status_code == 410


async def test_admin_stage_override_is_retired(client, session, admin_headers):
    await _prepare(session)
    product = await session.scalar(select(Product))
    event = await session.scalar(
        select(Event).where(Event.product_id == product.id, Event.category == "unboxing")
    )
    evidence = await session.scalar(select(Evidence).where(Evidence.event_id == event.id))

    resp = await client.put(
        f"/api/admin/products/{product.id}",
        json={"stage_hint": 2, "stage_hint_reason": "", "stage_hint_evidence_ids": [evidence.raw_content_id]},
        headers=admin_headers,
    )
    assert resp.status_code == 410

    resp = await client.put(
        f"/api/admin/products/{product.id}",
        json={
            "stage_hint": 2,
            "stage_hint_reason": "已核对账号内容与商品实物一致",
            "stage_hint_evidence_ids": [evidence.raw_content_id],
        },
        headers=admin_headers,
    )
    assert resp.status_code == 410


async def test_admin_reviews_signal_before_public_receipt_advances(
    client, session, admin_headers
):
    await _prepare(session)
    product = await session.scalar(select(Product))
    response = await client.get(
        f"/api/admin/products/{product.id}/signals", headers=admin_headers
    )
    assert response.status_code == 200
    receipt = next(
        item
        for item in response.json()["items"]
        if item["signal_type"] == "consumer_received"
    )
    assert receipt["review_status"] == "candidate"

    response = await client.patch(
        f"/api/admin/products/{product.id}/signals/{receipt['id']}",
        headers=admin_headers,
        json={
            "review_status": "verified",
            "actor_type": "user",
            "acquisition_type": "self_purchase",
            "summary": "普通用户自购订单已到货",
            "claim_quote": "爱弥斯键盘开箱体验",
            "note": "核对账号历史与原文，确认为自购",
        },
    )
    assert response.status_code == 200
    assert response.json()["review_status"] == "verified"

    public_product = (await client.get("/api/products/kb")).json()
    assert public_product["fulfillment"]["consumer"]["state"] == "first_receipt"
    assert public_product["fulfillment"]["consumer"]["verified_count"] == 1
    assert public_product["consumer_evidence_count"] == 1
    public_signals = (await client.get("/api/products/kb/signals")).json()["items"]
    assert any(item["id"] == receipt["id"] for item in public_signals)


async def test_admin_rules_crud_and_recompute(client, session, admin_headers):
    await _prepare(session)
    resp = await client.get("/api/admin/classification-rules", headers=admin_headers)
    rules = resp.json()
    assert len(rules) >= 20  # 种子词典

    resp = await client.post(
        "/api/admin/classification-rules",
        json={"category": "quality", "pattern": "翻车", "priority": 5},
        headers=admin_headers,
    )
    assert resp.status_code == 201
    rule_id = resp.json()["id"]

    resp = await client.post("/api/admin/events/recompute", headers=admin_headers)
    assert resp.status_code == 200
    assert "events_created" in resp.json()

    resp = await client.delete(
        f"/api/admin/classification-rules/{rule_id}", headers=admin_headers
    )
    assert resp.status_code == 204


async def test_event_has_facts(client, session):
    await _prepare(session)
    events = (await client.get("/api/events?limit=5")).json()["items"]
    assert events
    labels = {f["label"] for f in events[0]["facts"]}
    assert "类目" in labels and "证据数" in labels
    from app.clock import format_beijing
    from datetime import datetime

    for event in events:
        facts = {f["label"]: f["value"] for f in event["facts"]}
        assert facts["首见时间"] == format_beijing(datetime.fromisoformat(event["first_seen_at"]))


async def test_public_events_recent_window_uses_evidence_publish_time(client, session):
    await _prepare(session)
    raws = list(await session.scalars(select(RawContent)))
    for raw in raws:
        raw.published_at = utcnow() - timedelta(days=10)

    unboxing = await session.scalar(
        select(Event).where(Event.category == "unboxing", Event.is_active.is_(True))
    )
    recent_raw_id = await session.scalar(
        select(Evidence.raw_content_id).where(Evidence.event_id == unboxing.id)
    )
    recent_raw = await session.get(RawContent, recent_raw_id)
    recent_raw.published_at = utcnow() - timedelta(hours=2)
    await session.commit()

    body = (await client.get("/api/events", params={"published_within_hours": 72})).json()
    assert body["total"] == 1
    assert body["items"][0]["category"] == "unboxing"


async def test_merge_rejects_other_partition_and_locks_both_events(client, session, admin_headers):
    raw = RawContent(platform="rss", content_type="rss_item", community="wuwa", external_id="announcement")
    source = Event(community="wuwa", title="来源", category="delay")
    target = Event(community="wuwa", title="合并到这里", category="delay")
    other = Event(community="nikke", title="另一分区", category="delay")
    session.add_all([raw, source, target, other])
    await session.flush()
    evidence = Evidence(raw_content_id=raw.id, event_id=source.id)
    session.add(evidence)
    await session.commit()

    async def merge(into):
        return await client.post("/api/admin/events/merge", headers=admin_headers,
                                 json={"source_id": source.id, "target_id": into.id})

    assert (await merge(other)).status_code == 400
    for row in (source, evidence, other):
        await session.refresh(row)
    assert source.is_active and evidence.event_id == source.id
    assert not other.manual_locked
    result = await merge(target)
    assert result.status_code == 200 and result.json()["moved_evidences"] == 1
    for row in (source, target, evidence):
        await session.refresh(row)
    assert evidence.event_id == target.id and not source.is_active
    assert source.manual_locked and target.manual_locked
    assert (await merge(target)).status_code == 409


async def test_admin_event_rejects_null_required_fields_but_clears_optional_notes(client, session, admin_headers):
    event = Event(community="wuwa", title="标题", category="activity", summary="旧摘要")
    session.add(event)
    await session.commit()
    for data in ({"title": None}, {"is_active": None}, {"importance": None}, {"confidence": None},
                 {"category": None}, {"title": "　"}, {"category": "  "}):
        resp = await client.put(f"/api/admin/events/{event.id}", json=data, headers=admin_headers)
        assert resp.status_code == 422
    resp = await client.put(f"/api/admin/events/{event.id}", json={"summary": None}, headers=admin_headers)
    assert resp.status_code == 200 and resp.json()["summary"] is None


async def test_public_events_ignore_legacy_cross_partition_and_excluded_evidence(client, session):
    from app.models import ContentVersion

    own = RawContent(platform="rss", content_type="rss_item", external_id="own", community="wuwa")
    removed = RawContent(platform="rss", content_type="rss_item", external_id="gone", community="wuwa")
    foreign = RawContent(platform="rss", content_type="rss_item", external_id="foreign", community="nikke")
    mixed = Event(community="wuwa", title="仍有本区证据", category="delay")
    wrong = Event(community="wuwa", title="只有外区证据", category="delay")
    session.add_all([own, removed, foreign, mixed, wrong])
    await session.flush()
    session.add_all([
        ContentVersion(raw_content_id=own.id, version=1, title="有效公告"),
        ContentVersion(raw_content_id=foreign.id, version=1, title="隔离样本"),
        ContentVersion(raw_content_id=removed.id, version=1, title="已排除"),
        Evidence(event_id=mixed.id, raw_content_id=own.id),
        Evidence(event_id=mixed.id, raw_content_id=removed.id, role="excluded"),
        Evidence(event_id=mixed.id, raw_content_id=foreign.id),
        Evidence(event_id=wrong.id, raw_content_id=foreign.id),
    ])
    await session.commit()
    url = "/api/events?community=wuwa"
    response = (await client.get(url)).json()
    assert response["total"] == 1 and response["items"][0]["id"] == mixed.id
    assert (await client.get(url + "&offset=2")).json() == {"items": [], "total": 1}
    assert (await client.get(url + "&q=隔离样本")).json()["total"] == 0
    assert (await client.get(f"/api/events/{wrong.id}")).status_code == 404
    detail = (await client.get(f"/api/events/{mixed.id}")).json()
    assert [s["content_id"] for s in detail["sources"]] == [own.id]
    for content in (removed, foreign):
        data = (await client.get(f"/api/contents/{content.id}")).json()
        assert data["event"] is None


async def test_admin_events_can_locate_older_entries_with_stable_pages(client, session, admin_headers):
    now = utcnow()
    events = [Event(community="wuwa", category="activity", title=f"同期公告 {i}", last_updated_at=now)
              for i in range(101)]
    events[0].title = "100% 特别公告"
    session.add_all(events)
    await session.commit()

    async def find(**params):
        res = await client.get("/api/admin/events", headers=admin_headers, params=params)
        assert res.status_code == 200
        return res.json()

    result = await find(offset=100, limit=1)
    assert result["total"] == 101 and result["items"][0]["id"] == events[0].id
    assert (await find(q=f"#{events[0].id}"))["total"] == 1
    assert (await find(q="%"))["total"] == 1
    assert (await find(q="特别公告", community="nikke"))["total"] == 0


async def test_merge_rejects_mismatched_product_and_skips_excluded_evidence(client, session, admin_headers):
    from app.models import ContentVersion, Product
    from app.services.events import exclude_evidence

    p1 = Product(slug="p1", name="周边一", community="wuwa")
    p2 = Product(slug="p2", name="周边二", community="wuwa")
    session.add_all([p1, p2])
    await session.flush()
    e1 = Event(community="wuwa", title="商品一事件", category="presale", product_id=p1.id)
    e2 = Event(community="wuwa", title="商品二事件", category="presale", product_id=p2.id)
    e1_dup = Event(community="wuwa", title="商品一重复事件", category="presale", product_id=p1.id)
    raw_ok = RawContent(platform="rss", content_type="rss_item", community="wuwa", external_id="m-ok")
    raw_excl = RawContent(platform="rss", content_type="rss_item", community="wuwa", external_id="m-excl")
    raw_hidden = RawContent(platform="rss", content_type="rss_item", community="wuwa", external_id="m-hid", hidden=True)
    session.add_all([e1, e2, e1_dup, raw_ok, raw_excl, raw_hidden])
    await session.flush()
    session.add_all([
        ContentVersion(raw_content_id=raw_ok.id, version=1, title="正常证据"),
        ContentVersion(raw_content_id=raw_excl.id, version=1, title="已排除证据"),
        ContentVersion(raw_content_id=raw_hidden.id, version=1, title="隐藏证据"),
        Evidence(event_id=e1_dup.id, raw_content_id=raw_ok.id, role="support"),
        Evidence(event_id=e1_dup.id, raw_content_id=raw_excl.id, role="excluded"),
        Evidence(event_id=e2.id, raw_content_id=raw_ok.id, role="support"),
        Evidence(event_id=e2.id, raw_content_id=raw_hidden.id, role="support"),
    ])
    await session.commit()

    # 不同商品的事件不能合并
    bad = await client.post("/api/admin/events/merge", headers=admin_headers,
                            json={"source_id": e1_dup.id, "target_id": e2.id})
    assert bad.status_code == 400

    # 合并同商品事件时跳过 excluded 证据
    ok = await client.post("/api/admin/events/merge", headers=admin_headers,
                           json={"source_id": e1_dup.id, "target_id": e1.id})
    assert ok.status_code == 200 and ok.json()["moved_evidences"] == 1
    target_evidences = list(await session.scalars(select(Evidence.raw_content_id).where(Evidence.event_id == e1.id)))
    assert target_evidences == [raw_ok.id]

    # 排除最后一条可见证据后，仅剩隐藏证据时事件停用且返回 deactivated=True
    remaining, deactivated = await exclude_evidence(session, e2.id, raw_ok.id)
    assert remaining == 0 and deactivated is True
    await session.refresh(e2)
    assert e2.is_active is False
