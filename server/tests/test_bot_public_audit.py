"""公开接入的查询成本、详情权限与积压领取回归。"""

from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.clock import beijing_date, utcnow
from app.models import BotDelivery, BotTarget, ContentVersion, RawContent, Source
from app.services import bot_briefs
from app.services.account_limits import notification_day
from app.services.settings import get_setting, set_setting
from tests.test_bot_channels import content
from tests.test_bot_companion import HEADERS, setup
from tests.test_bot_preferences import connect, feed
from tests.test_user_bot_tokens import account, issue


@pytest.mark.parametrize("tool", ["digest", "news"])
async def test_manual_queries_return_sources_without_spending_site_ai(client, session, monkeypatch, tool):
    raw = await content(session, "版本更新公告")
    user, key, target = await connect(client, session, communities=["wuwa"])
    await set_setting(session, f"notification_budget_{user.id}", {"day": notification_day(utcnow()), "used": 200})
    config = AsyncMock(side_effect=AssertionError("手动查询不能读取站点模型凭据"))
    model = AsyncMock(side_effect=AssertionError("手动查询不能调用站点模型"))
    monkeypatch.setattr(bot_briefs, "get_ai_config", config)
    monkeypatch.setattr(bot_briefs, "chat", model)
    actor = {"umo": target.umo, "actor_id": "member"}
    query_ids = []
    for _ in range(3):
        response = await client.post("/api/bot/query", headers=key, json={**actor, "tool": tool})
        assert response.status_code == 200, response.text
        payload = response.json()
        assert "版本更新公告" in payload["text"]
        assert payload["brief"]["items"][0]["sources"][0]["url"]
        query_ids.append(payload["query_id"])
    config.assert_not_awaited()
    model.assert_not_awaited()
    assert (await get_setting(session, f"notification_budget_{user.id}"))["used"] == 200
    detail = await client.post("/api/bot/detail", headers=key, json={**actor, "query_id": query_ids[-1]})
    assert detail.status_code == 200 and "版本更新公告" in detail.json()["text"]
    assert (await client.post("/api/bot/detail", headers=key, json={**actor, "query_id": query_ids[0]})).status_code == 404
    raw.hidden = True
    await session.commit()
    assert (await client.post("/api/bot/detail", headers=key, json={**actor, "query_id": query_ids[-1]})).status_code == 404


async def test_chat_push_is_opt_in_scoped_deduplicated_and_delivered(client, session):
    await content(session, "主动推送的官方公告")
    await content(session, "应排除的社区内容", identity="community")
    _, key, group = await connect(client, session, manager_ids=["owner"], channels=["wuwa:official:bilibili"])
    path = "/api/bot/push"
    request = {"umo": group.umo, "actor_id": "owner", "tool": "digest", "request_id": "group-msg-1"}
    assert (await client.post(path, json=request)).status_code == 401
    assert (await client.post(path, headers=key, json=request)).status_code == 403
    config = (await client.get("/api/bot/configuration", headers=key)).json()
    assert config["catalog"]["features"]["chat_push"] is True
    target = {**config["targets"][0], "chat_push_enabled": True, "updates_enabled": False}
    other = {**target, "umo": "qq:FriendMessage:owner"}
    assert (await client.post("/api/bot/configuration", headers=key, json={"targets": [target, other]})).status_code == 200
    for overrides in ({"actor_id": "member"}, {"umo": other["umo"]}, {"umo": "qq:GroupMessage:unregistered"}):
        assert (await client.post(path, headers=key, json={**request, **overrides})).status_code == 403
    _, other_cookie = await account(session, "other-push@example.com")
    _, other_key = await issue(client, other_cookie)
    assert (await client.post(path, headers=other_key, json=request)).status_code == 403
    assert (await client.post(path, headers=key, json={**request, "tool": "codes"})).status_code == 422
    empty = await client.post(path, headers=key, json={**request, "query": "无匹配内容"})
    assert empty.json() == {"delivery_id": None, "status": "empty"}
    response = await client.post(path, headers=key, json=request)
    assert response.status_code == 200, response.text
    delivery_id = response.json()["delivery_id"]
    assert response.json()["status"] == "pending"
    duplicate = await client.post(path, headers=key, json={**request, "tool": "news"})
    assert duplicate.json()["delivery_id"] == delivery_id
    claim = (await client.post("/api/bot/outbox/claim", headers=key, json={})).json()["delivery"]
    assert (claim["id"], claim["umo"], claim["kind"]) == (delivery_id, group.umo, "chat_push")
    assert "主动推送的官方公告" in claim["body"] and "应排除的社区内容" not in claim["body"]
    receipt = {"receipt": claim["receipt"], "status": "accepted"}
    assert (await client.post(f"/api/bot/outbox/{delivery_id}/complete", headers=key, json=receipt)).status_code == 200
    assert (await client.post(path, headers=key, json=request)).json() == {"delivery_id": delivery_id, "status": "accepted"}
    assert (await client.post("/api/bot/outbox/claim", headers=key, json={})).json()["delivery"] is None


@pytest.mark.parametrize("change", ["switch_off", "manager_removed", "hidden"])
async def test_chat_push_rechecks_permissions_and_source_visibility(client, session, change):
    source = await content(session, "待投递的公告")
    _, key, group = await connect(client, session, chat_push_enabled=True, manager_ids=["owner"])
    request = {"umo": group.umo, "actor_id": "owner", "tool": "news", "request_id": "group-msg-2"}
    response = await client.post("/api/bot/push", headers=key, json=request)
    assert response.status_code == 200, response.text
    delivery_id = response.json()["delivery_id"]
    if change == "hidden":
        source.hidden = True
        await session.commit()
    else:
        target = (await client.get("/api/bot/configuration", headers=key)).json()["targets"][0]
        target.update({"chat_push_enabled": False} if change == "switch_off" else {"manager_ids": []})
        assert (await client.post("/api/bot/configuration", headers=key, json={"targets": [target]})).status_code == 200
    assert (await client.post("/api/bot/outbox/claim", headers=key, json={})).json()["delivery"] is None
    delivery = await session.get(BotDelivery, delivery_id)
    assert delivery.status == "cancelled" and delivery.attempts == 0


async def test_search_paginates_all_matching_facts_beyond_notification_caps(client, session):
    published = utcnow() - timedelta(hours=2)
    source = Source(platform="bilibili", external_id="search-official", identity="official", name="测试官方")
    session.add(source)
    await session.flush()
    raws = [RawContent(platform="bilibili", external_id=f"search-{index}", community="wuwa",
                       content_type="notice", source_id=source.id, published_at=published,
                       collected_at=published, url=f"https://example.com/{index}", hidden=index == 205)
            for index in range(206)]
    session.add_all(raws)
    await session.flush()
    session.add_all(ContentVersion(raw_content_id=raw.id, version=1, title=f"服务记录 {raw.external_id}",
                                   text="公告开头。" * 180 + ("维护安排变更" if index % 2 else "补偿已经公布"),
                                   category="announcement") for index, raw in enumerate(raws))
    await session.commit()
    await content(session, "社区维护转载", identity="community")
    await content(session, "过期维护公告", when=published - timedelta(days=2))
    _, key, group = await connect(client, session, communities=["wuwa"], chat_push_enabled=True, manager_ids=["owner"])
    day = beijing_date(published).isoformat()
    body = {"umo": group.umo, "actor_id": "member", "query": "鸣潮 维护|鸣潮 补偿", "source_type": "official",
            "since": day, "until": day, "limit": 120}
    first = await client.post("/api/bot/search", headers=key, json=body)
    assert first.status_code == 200, first.text
    page = first.json()
    assert page["total"] == 205 and page["next_offset"] == 120
    assert all("维护安排变更" in item["summary"] or "补偿已经公布" in item["summary"] for item in page["items"])
    second = (await client.post("/api/bot/search", headers=key,
                               json={**body, "offset": page["next_offset"], "as_of": page["as_of"]})).json()
    assert second["total"] == 205 and second["next_offset"] is None
    assert {item["id"] for item in page["items"] + second["items"]} == {raw.id for raw in raws[:-1]}
    bounded = (await client.post("/api/bot/search", headers=key,
                                 json={**body, "limit": 12, "summarize": True})).json()
    assert bounded["total"] == 205 and bounded["source_counts"] == {"official": 205}
    assert len(bounded["items"]) == len(bounded["evidence"]) == 12
    assert {item["matched_condition"] for item in bounded["evidence"]} == {"鸣潮 维护", "鸣潮 补偿"}
    request = {**body, "actor_id": "owner", "tool": "search", "summarize": True, "request_id": "large-search"}
    queued = (await client.post("/api/bot/push", headers=key, json=request)).json()
    assert queued["status"] == "pending"
    delivery = await session.get(BotDelivery, queued["delivery_id"])
    assert delivery.brief["total"] == 205 and len(delivery.brief["items"]) == 12
    denied = await client.post("/api/bot/search", headers=key, json={**body, "umo": "qq:GroupMessage:other"})
    assert denied.status_code == 403
    invalid = await client.post("/api/bot/search", headers=key, json={**body, "days": 32})
    assert invalid.status_code == 422


async def test_search_push_claim_refreshes_the_complete_authorized_snapshot(client, session):
    visible = [await content(session, f"维护项目 {index}") for index in range(6)]
    _, key, group = await connect(client, session, chat_push_enabled=True, manager_ids=["owner"], communities=["wuwa"])
    body = {"umo": group.umo, "actor_id": "owner", "tool": "search", "query": "维护",
            "request_id": "search-request", "summarize": True}
    denied = await client.post("/api/bot/push", headers=key, json={**body, "actor_id": "member"})
    assert denied.status_code == 403
    queued = await client.post("/api/bot/push", headers=key, json=body)
    assert queued.status_code == 200, queued.text
    visible[0].hidden = True
    await session.commit()
    claim = (await client.post("/api/bot/outbox/claim", headers=key, json={})).json()["delivery"]
    assert claim["umo"] == group.umo and claim["id"] == queued.json()["delivery_id"]
    assert claim["brief"]["mode"] == "search" and claim["brief"]["summarize"]
    assert claim["brief"]["total"] == 5 and {row["id"] for row in claim["brief"]["items"]} == {raw.id for raw in visible[1:]}


@pytest.mark.parametrize("change", ["disabled", "unsubscribed", "other_target", "other_client", "expired"])
async def test_query_details_recheck_private_monitor_access(client, session, change):
    user, key, target = await connect(client, session, scope_mode="custom")
    private = await feed(session, user.id, "私人监控条目")
    settings = (await client.get("/api/bot/configuration", headers=key)).json()["targets"][0]
    settings["custom_feed_ids"] = [private.id]
    assert (await client.post("/api/bot/configuration", headers=key, json={"targets": [settings]})).status_code == 200
    actor = {"umo": target.umo, "actor_id": "member"}
    query = (await client.post("/api/bot/query", headers=key, json={**actor, "tool": "news"})).json()
    body = {**actor, "query_id": query["query_id"]}
    detail = await client.post("/api/bot/detail", headers=key, json=body)
    assert detail.status_code == 200 and "私人监控条目" in detail.json()["text"]
    if change == "disabled":
        private.enabled = False
        await session.commit()
    elif change == "unsubscribed":
        settings["custom_feed_ids"] = []
        assert (await client.post("/api/bot/configuration", headers=key, json={"targets": [settings]})).status_code == 200
    elif change == "other_target":
        settings["umo"] = "qq:GroupMessage:another"
        assert (await client.post("/api/bot/configuration", headers=key, json={"targets": [settings]})).status_code == 200
        body["umo"] = settings["umo"]
    elif change == "other_client":
        _, cookie = await account(session, "other@example.com")
        _, key = await issue(client, cookie)
        settings["custom_feed_ids"] = []
        assert (await client.post("/api/bot/configuration", headers=key, json={"targets": [settings]})).status_code == 200
    else:
        snapshot = await get_setting(session, f"bot_query_{target.id}")
        await set_setting(session, f"bot_query_{target.id}", {**snapshot, "created_at": (utcnow() - timedelta(days=8)).isoformat()})
    assert (await client.post("/api/bot/detail", headers=key, json=body)).status_code == 404


@pytest.mark.parametrize("blocked_by", ["reminders_disabled", "quiet", "interval"])
async def test_claim_reaches_other_session_beyond_blocked_first_page(client, session, monkeypatch, blocked_by):
    now = utcnow().replace(hour=16, minute=0, second=0, microsecond=0)
    monkeypatch.setattr("app.api.bot_companion.utcnow", lambda: now)
    blocked = await setup(session, updates_enabled=True, quiet_start=0, quiet_end=0)
    enabled = BotTarget(name="正常会话", umo="qq:GroupMessage:eligible", enabled=True, config=dict(blocked.config))
    session.add(enabled)
    await session.commit()
    if blocked_by == "reminders_disabled":
        blocked.config = {**blocked.config, "reminders_enabled": False}
    elif blocked_by == "quiet":
        blocked.config = {**blocked.config, "quiet_start": 23, "quiet_end": 8}
    else:
        blocked.config = {**blocked.config, "min_push_interval_minutes": 20}
        session.add(BotDelivery(target_id=blocked.id, kind="updates", body="刚发过", status="accepted",
                                dedupe_key="interval-used", created_at=now, updated_at=now))
    kind = "reminder" if blocked_by == "reminders_disabled" else "updates"
    session.add_all([BotDelivery(target_id=blocked.id, kind=kind, body="暂不可投递", dedupe_key=f"blocked:{i}",
                                created_at=now, updated_at=now) for i in range(101)])
    await session.commit()
    eligible = BotDelivery(target_id=enabled.id, kind="reminder", body="正常提醒", dedupe_key="eligible", created_at=now)
    session.add(eligible)
    await session.commit()
    response = await client.post("/api/bot/outbox/claim", headers=HEADERS, json={})
    assert response.status_code == 200, response.text
    assert response.json()["delivery"]["id"] == eligible.id
    assert response.json()["delivery"]["umo"] == enabled.umo
    pending = list(await session.scalars(select(BotDelivery).where(BotDelivery.target_id == blocked.id, BotDelivery.status == "pending")))
    assert len(pending) == 101 and all(row.attempts == 0 for row in pending)
