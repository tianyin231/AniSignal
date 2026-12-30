"""通知时效、插件可选间隔、并发领取与消息去重回归。"""

import asyncio
import json
from datetime import timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.clock import utcnow
from app.models import BotDelivery, BotTarget, ContentSchedule, Event, Evidence, RawContent, RedeemCode
from app.services import bot
from app.services.bot_calendar import calendar_brief, upcoming_entries
from app.services.bot_policy import delivery_congested, reserve_delivery as _reserve_delivery
from app.services.extract import _push_to_targets
from app.services.settings import set_setting


async def reserve_delivery(session, target_row, row, **kwargs):
    return await _reserve_delivery(session, target_row, row, prepare=bot.prepare_delivery, **kwargs)


async def test_empty_editor_does_not_lose_fresh_official_costume_news(session, monkeypatch):
    now = utcnow().replace(hour=4, minute=0, second=0, microsecond=0)
    row = await target(session, now, community='arknights')
    item = await bot.identify_item(session, {
        'id': 9580, 'community': 'arknights', 'identity': 'official', 'title': '【新增服饰】',
        'text': '【新增服饰】\n//夜行烛火 - 烛煌\n国家图书馆合作服装/夜行烛火。煌在游历炎国各方异域时所穿的服装。',
        'published_at': now, 'url': 'https://example.com/costume',
    })
    monkeypatch.setattr('app.services.bot_briefs.get_ai_config', AsyncMock(return_value={
        'api_key': 'fake', 'base_url': 'http://model', 'model': 'test',
    }))
    monkeypatch.setattr('app.services.bot_briefs.chat', AsyncMock(return_value=('{"items":[]}', {})))
    buffer = {'items': [{**bot._source(item), 'buffered_at': now.isoformat()}], 'flush_at': now.isoformat()}
    await bot._flush_merge_buffer(session, row, buffer, now, quiet=False, quiet_critical=False,
                                  max_images=1)
    deliveries = list(await session.scalars(select(BotDelivery).where(BotDelivery.target_id == row.id)))
    assert len(deliveries) == 1 and deliveries[0].status == 'pending'
    assert '夜行烛火' in deliveries[0].body and '烛煌' in deliveries[0].body
    assert (await bot.load_merge_buffer(session, row.id))['items'] == []


async def test_merge_retains_news_not_selected_in_this_batch(session, monkeypatch):
    now = utcnow().replace(hour=4, minute=0, second=0, microsecond=0)
    row = await target(session, now)
    items = [await bot.identify_item(session, {
        'id': index, 'community': 'wuwa', 'identity': 'official', 'title': f'新增活动{index}',
        'text': f'活动{index}将于10月15日开启。', 'published_at': now,
    }) for index in (1, 2, 3)]

    async def one_item(session, candidates, *args, **kwargs):
        return {'mode': 'updates', 'items': bot.fallback_items(candidates[:1], limit=1)}

    monkeypatch.setattr(bot, 'build_shared_brief', one_item)
    buffer = {'items': [{**bot._source(item), 'buffered_at': now.isoformat()} for item in items],
              'flush_at': now.isoformat()}
    for index in range(3):
        await bot._flush_merge_buffer(session, row, buffer, now + timedelta(minutes=index * 5),
                                      quiet=False, quiet_critical=False, max_images=1)
        buffer = await bot.load_merge_buffer(session, row.id)
        assert len(buffer['items']) == 2 - index
    deliveries = list(await session.scalars(select(BotDelivery).where(BotDelivery.target_id == row.id)))
    sent_ids = [cid for delivery in deliveries for item in delivery.brief['items'] for cid in item['content_ids']]
    assert sorted(sent_ids) == [1, 2, 3]


async def test_empty_editor_does_not_force_community_news_or_followups(session, monkeypatch):
    now = utcnow().replace(hour=4, minute=0, second=0, microsecond=0)
    row = await target(session, now)
    items = [await bot.identify_item(session, {
        'id': index, 'community': 'wuwa', 'identity': identity, 'title': '活动体验',
        'text': '活动体验有所变化。', 'published_at': now, 'is_followup': followup,
    }) for index, identity, followup in [(1, 'user', False), (2, 'official', True)]]

    async def empty(*args, **kwargs):
        return {'mode': 'updates', 'items': []}

    monkeypatch.setattr(bot, 'build_shared_brief', empty)
    buffer = {'items': [{**bot._source(item), 'buffered_at': now.isoformat()} for item in items],
              'flush_at': now.isoformat()}
    await bot._flush_merge_buffer(session, row, buffer, now, quiet=False, quiet_critical=False,
                                  max_images=1)
    assert not list(await session.scalars(select(BotDelivery).where(BotDelivery.target_id == row.id)))
    assert (await bot.load_merge_buffer(session, row.id))['items'] == []


@pytest.mark.parametrize('empty_editor', [False, True])
async def test_shared_news_is_edited_once_and_dispatched_immediately(session, monkeypatch, empty_editor):
    now = utcnow().replace(hour=4, minute=0, second=0, microsecond=0)
    targets = [await target(session, now, community='arknights', umo=f'qq:GroupMessage:shared-{i}') for i in range(3)]
    item = {
        'id': 9580, 'community': 'arknights', 'identity': 'official', 'title': '【新增服饰】',
        'text': '【新增服饰】\n//夜行烛火 - 烛煌\n国家图书馆合作服装/夜行烛火。煌在游历炎国各方异域时所穿的服装。',
        'published_at': now, 'url': 'https://example.com/costume',
    }

    async def query(*args, **kwargs):
        return {'items': [item]}

    response = {'items': [] if empty_editor else [{
        'indices': [1], 'title': '夜行烛火新服饰',
        'summary': '明日方舟公布烛煌的国家图书馆合作服饰「夜行烛火」。',
    }]}
    chat = AsyncMock(side_effect=[(json.dumps(response, ensure_ascii=False), {}), ('{"items":[]}', {})])
    monkeypatch.setattr(bot, 'query_target', query)
    monkeypatch.setattr('app.services.bot_briefs.get_ai_config', AsyncMock(return_value={
        'api_key': 'fake', 'base_url': 'http://model', 'model': 'test',
    }))
    monkeypatch.setattr('app.services.bot_briefs.chat', chat)
    await bot.run_bot_notifications(session, now)
    deliveries = list(await session.scalars(select(BotDelivery).order_by(BotDelivery.id)))
    assert chat.await_count == 1
    assert [d.target_id for d in deliveries] == [t.id for t in targets]
    assert all(d.kind == 'updates' and d.status == 'pending' for d in deliveries)
    assert len({d.body for d in deliveries}) == 1
    assert '夜行烛火' in deliveries[0].body and '烛煌' in deliveries[0].body
    await bot.run_bot_notifications(session, now + timedelta(minutes=1))
    assert chat.await_count == 1
    assert len(list(await session.scalars(select(BotDelivery)))) == 3


async def test_new_merge_items_are_persisted_before_the_scan_advances(session, session_factory, monkeypatch):
    now = utcnow().replace(hour=4, minute=0, second=0, microsecond=0)
    row = await target(session, now, merge_minutes=10)
    count = 0

    async def query(*args, **kwargs):
        nonlocal count
        count += 1
        return {'items': [{'id': count, 'community': 'wuwa', 'identity': 'official',
                           'title': f'新增活动{count}', 'text': f'活动{count}将于10月15日开启。',
                           'published_at': now}]}

    monkeypatch.setattr(bot, 'query_target', query)
    await bot.run_bot_notifications(session, now)
    await bot.run_bot_notifications(session, now + timedelta(minutes=1))
    async with session_factory() as restarted:
        buffer = await bot.load_merge_buffer(restarted, row.id)
        assert [item['id'] for item in buffer['items']] == [1, 2]
        assert (await restarted.get(BotTarget, row.id)).last_scan_at == now + timedelta(minutes=1)
    assert not list(await session.scalars(select(BotDelivery)))


async def target(session, now, *, umo="qq:GroupMessage:test", **config):
    row = BotTarget(name="测试", umo=umo, enabled=True, created_at=now - timedelta(days=1),
                    last_scan_at=now, config={"updates_enabled": True, "daily_enabled": False,
                    "delivery_mode": "astrbot", "community": "wuwa", "quiet_start": 23, "quiet_end": 8,
                    "min_push_interval_minutes": 0, **config})
    session.add(row)
    await session.commit()
    return row


async def schedule(session, now, *, title="活动", kind="activity", end=None):
    raw = RawContent(platform="kuro_cn", content_type="notice", external_id=title, community="wuwa", url="https://example.com/source")
    session.add(raw)
    await session.flush()
    row = ContentSchedule(raw_content_id=raw.id, community="wuwa", title=title, kind=kind,
                          start_at=now + timedelta(hours=5) if kind in {"maintenance", "deadline"} else now - timedelta(days=1),
                          end_at=end or now + timedelta(hours=8))
    session.add(row)
    await session.commit()
    return row


async def test_calendar_one_short_digest_deduplicates_actual_titles_and_has_full_detail(session):
    now = utcnow().replace(hour=12, minute=0, second=0, microsecond=0)
    row = await target(session, now)
    titles = ["若梦仍有回声", "[若梦仍有回声]限时联机战斗活动", "雾隐阁特别勘察",
              "雾隐阁特别勘察限时探索活动", "声骸材料限时双倍活动", "[声弦涤荡]声骸材料限时双倍活动"]
    for title in titles:
        await schedule(session, now, title=title)
    await schedule(session, now, title="已经结束", end=now - timedelta(minutes=1))
    await schedule(session, now, title="直播结束", kind="broadcast")
    await schedule(session, now, title="更新维护", kind="maintenance")
    await schedule(session, now, title="报名截止", kind="deadline")
    await bot.run_bot_notifications(session, now)
    await bot.run_bot_notifications(session, now + timedelta(minutes=1))
    deliveries = list(await session.scalars(select(BotDelivery)))
    assert len(deliveries) == 1 and deliveries[0].kind == "calendar"
    delivery = deliveries[0]
    entries = delivery.brief["items"][0]["calendar_entries"]
    assert len(entries) == 5
    assert {entry["title"] for entry in entries} == {titles[0], titles[2], titles[4], "更新维护", "报名截止"}
    assert sum(len(entry["schedule_ids"]) for entry in entries) == 8
    assert len(delivery.body) <= 190 and "/展开" not in delivery.body
    assert delivery.brief['truncated'] is True
    assert '想参与的' not in delivery.body
    assert "未领取" not in delivery.body and "已经结束" not in delivery.body
    assert all(entry["url"] and entry["expires_at"] for entry in entries)


async def test_calendar_never_pierces_quiet_and_expired_legacy_is_cancelled(session):
    now = utcnow().replace(hour=17, minute=0, second=0, microsecond=0)  # 北京次日 01:00
    row = await target(session, now, quiet_critical=True, calendar_time="01:00")
    entry = await schedule(session, now)
    await bot.run_bot_notifications(session, now)
    assert not list(await session.scalars(select(BotDelivery)))
    legacy = await bot.create_delivery(session, row, "calendar", "旧提醒", f"calendar:{row.id}:{entry.id}:activity")
    assert not await reserve_delivery(session, row, legacy, now=now)
    assert legacy.status == "pending" and legacy.attempts == 0
    entry.end_at = now - timedelta(seconds=1)
    await session.commit()
    assert not await reserve_delivery(session, row, legacy, now=now)
    assert legacy.status == "cancelled"


async def test_calendar_refresh_removes_expired_and_changed_items(session):
    now = utcnow().replace(hour=12, minute=0, second=0, microsecond=0)
    row = await target(session, now)
    expired = await schedule(session, now, title="先结束", end=now + timedelta(minutes=1))
    changed = await schedule(session, now, title="时间调整")
    await schedule(session, now, title="仍可参加")
    text, brief = calendar_brief(await upcoming_entries(session, "wuwa", now), now)
    delivery = await bot.create_delivery(session, row, "calendar", text, "calendar-digest:test", brief=brief)
    changed.end_at += timedelta(days=1)
    await session.commit()
    assert await reserve_delivery(session, row, delivery, now=now + timedelta(minutes=2))
    assert [e["title"] for e in delivery.brief["items"][0]["calendar_entries"]] == ["仍可参加"]
    assert "先结束" not in delivery.body and "时间调整" not in delivery.body


async def test_plugin_interval_applies_to_critical_but_legacy_hourly_cap_is_ignored(session):
    now = utcnow().replace(hour=12, minute=0, second=0, microsecond=0)
    row = await target(session, now, min_push_interval_minutes=20)
    previous = await bot.create_delivery(session, row, "updates", "之前已发", "previous")
    previous.status = "accepted"
    previous.created_at = now - timedelta(days=2)
    previous.updated_at = now - timedelta(minutes=3)
    await session.commit()
    critical = await bot.create_delivery(session, row, "critical", "重要", "important")
    assert not await reserve_delivery(session, row, critical, now=now)
    manual = await bot.create_delivery(session, row, "manual", "手工", "manual")
    assert await reserve_delivery(session, row, manual, now=now)
    row.config = {**row.config, "min_push_interval_minutes": 0, "hourly_limit": 1}
    await session.commit()
    assert await reserve_delivery(session, row, critical, now=now)


@pytest.mark.parametrize("gap,expected", [(0, [True, True]), (20, [False, True])])
async def test_concurrent_claims_follow_only_the_plugin_interval(session, session_factory, monkeypatch, gap, expected):
    now = utcnow().replace(hour=12, minute=0, second=0, microsecond=0)
    row = await target(session, now, min_push_interval_minutes=gap)
    monkeypatch.setattr("app.services.bot_policy._target_locks", {row.id: asyncio.Lock()})
    first = await bot.create_delivery(session, row, "updates", "第一条", "concurrent1")
    second = await bot.create_delivery(session, row, "critical", "第二条", "concurrent2")

    async def reserve(delivery):
        async with session_factory() as other:
            return await reserve_delivery(other, row, delivery, now=now, receipt=str(delivery.id))

    assert sorted(await asyncio.gather(reserve(first), reserve(second))) == expected
    rows = list(await session.scalars(select(BotDelivery).execution_options(populate_existing=True)))
    assert sum(r.status == "sending" for r in rows) == sum(expected)


def news_item(index, published_at):
    news = {"newsworthy": True, "headline": f"资讯{index}", "summary": f"资讯{index}的摘要。", "kind": "report", "topics": ["行业动态"]}
    return {"id": index, "content_ids": [index], "community": "ai", "identity": "official", "news": news,
            "title": f"资讯{index}", "text": f"资讯{index}的摘要。", "source": "来源", "platform": "rss",
            "published_at": published_at, "url": f"https://example.com/{index}"}


async def test_quiet_night_keeps_updates_in_buffer_and_morning_sends_latest_batch(session, monkeypatch):
    # 北京时间 02:00 起产生 9 条：夜里不入队，早上合并精选 6 条成一条紧凑清单，超量旧条目不再 5 分钟连发。
    night = utcnow().replace(hour=18, minute=0, second=0, microsecond=0) - timedelta(days=1)
    row = await target(session, night - timedelta(hours=1), community="ai", merge_minutes=60)
    items = [news_item(index, night + timedelta(minutes=index)) for index in range(1, 10)]
    remaining = list(items)

    async def query(*args, **kwargs):
        batch = list(remaining)
        remaining.clear()
        return {"items": batch}

    monkeypatch.setattr(bot, "query_target", query)
    await bot.run_bot_notifications(session, night + timedelta(minutes=10))
    assert list(await session.scalars(select(BotDelivery))) == []
    assert len((await bot.load_merge_buffer(session, row.id))["items"]) == 9

    morning = night + timedelta(hours=6, minutes=5)  # 北京时间 08:05
    await bot.run_bot_notifications(session, morning)
    rows = list(await session.scalars(select(BotDelivery)))
    assert len(rows) == 1 and rows[0].kind == "updates"
    assert [item["id"] for item in rows[0].brief["items"]] == [9, 8, 7, 6, 5, 4]
    assert rows[0].brief["omitted_count"] == 3 and "另有 3 条未列出。" in rows[0].body
    assert (await bot.load_merge_buffer(session, row.id))["items"] == []

    # 缓冲已清空，5 分钟后不会再次刷屏吐出剩余隔夜条目。
    await bot.run_bot_notifications(session, morning + timedelta(minutes=6))
    assert len(list(await session.scalars(select(BotDelivery)))) == 1


async def test_merge_remaining_respects_merge_minutes_window(session, monkeypatch):
    """官方动态超过单批上限时，剩余条目须遵守会话配置的 merge_minutes，不再写死 5 分钟连发。"""
    now = utcnow().replace(hour=4, minute=0, second=0, microsecond=0)
    row = await target(session, now, merge_minutes=60)
    items = [await bot.identify_item(session, {
        'id': index, 'community': 'wuwa', 'identity': 'official', 'title': f'新增活动{index}',
        'text': f'活动{index}将于10月15日开启。', 'published_at': now - timedelta(minutes=index),
    }) for index in (1, 2, 3)]

    async def two_items(session, candidates, *args, **kwargs):
        return {'mode': 'updates', 'items': bot.fallback_items(candidates[:2], limit=2)}

    monkeypatch.setattr(bot, 'build_shared_brief', two_items)
    buffer = {'items': [{**bot._source(item), 'buffered_at': now.isoformat()} for item in items],
              'flush_at': now.isoformat()}
    await bot._flush_merge_buffer(session, row, buffer, now, quiet=False, quiet_critical=False, max_images=1)
    saved = await bot.load_merge_buffer(session, row.id)
    assert len(saved['items']) == 1
    assert saved['flush_at'] == (now + timedelta(minutes=60)).isoformat()

    # 5 分钟后未到下一轮合并窗口，不能提前发；60 分钟后再发。
    await bot._flush_merge_buffer(session, row, saved, now + timedelta(minutes=5), quiet=False, quiet_critical=False, max_images=1)
    assert len(list(await session.scalars(select(BotDelivery).where(BotDelivery.target_id == row.id)))) == 1
    await bot._flush_merge_buffer(session, row, saved, now + timedelta(minutes=60), quiet=False, quiet_critical=False, max_images=1)
    assert len(list(await session.scalars(select(BotDelivery).where(BotDelivery.target_id == row.id)))) == 2
    assert (await bot.load_merge_buffer(session, row.id))['items'] == []


@pytest.mark.parametrize("gap", [0, 20])
async def test_plugin_interval_controls_whether_new_update_waits(session, monkeypatch, gap):
    now = utcnow().replace(hour=4, minute=0, second=0, microsecond=0)
    row = await target(session, now, min_push_interval_minutes=gap)
    sent = await bot.create_delivery(session, row, "updates", "刚发过", "sent")
    sent.status, sent.updated_at = "accepted", now - timedelta(minutes=5)
    await session.commit()
    pool = [{"id": 1, "content_ids": [1], "title": "新的活动公告", "text": "新的活动将于10月15日开启。", "identity": "official",
             "community": "wuwa", "published_at": now, "url": "https://example.com/1"}]

    async def query(*args, **kwargs):
        batch = list(pool)
        pool.clear()
        return {"items": batch}

    monkeypatch.setattr(bot, "query_target", query)
    await bot.run_bot_notifications(session, now)
    assert len(list(await session.scalars(select(BotDelivery)))) == (1 if gap else 2)
    assert len((await bot.load_merge_buffer(session, row.id))["items"]) == (1 if gap else 0)
    await bot.run_bot_notifications(session, now + timedelta(minutes=16))
    rows = list(await session.scalars(select(BotDelivery).order_by(BotDelivery.id)))
    assert len(rows) == 2 and rows[-1].status == "pending"
    assert (await bot.load_merge_buffer(session, row.id))["items"] == []


async def test_expired_failed_row_does_not_block_the_queue_forever(session):
    now = utcnow().replace(hour=4, minute=0, second=0, microsecond=0)
    row = await target(session, now, min_push_interval_minutes=0)
    stale = await bot.create_delivery(session, row, "updates", "九月的失败消息", "stale")
    stale.status, stale.created_at, stale.updated_at = "failed", now - timedelta(days=30), now - timedelta(days=30)
    await session.commit()
    assert await delivery_congested(session, row, now) is False
    await bot.create_delivery(session, row, "updates", "待发", "waiting")
    assert await delivery_congested(session, row, now) is True


async def test_notification_sweep_expires_backlog_without_plugin_claim(session):
    now = utcnow().replace(hour=17, minute=0, second=0, microsecond=0)
    offline = await target(session, now)
    disabled = await target(session, now, umo="qq:GroupMessage:disabled")
    disabled.enabled = False
    legacy = await schedule(session, now, end=now - timedelta(minutes=1))
    closed_window = (now - timedelta(hours=2)).isoformat()

    def queued(key, kind, *, hours_old=0, status="pending", attempts=0, brief=None, target_id=offline.id):
        return BotDelivery(target_id=target_id, dedupe_key=key, kind=kind, body=key,
                           created_at=now - timedelta(hours=hours_old), updated_at=now,
                           status=status, attempts=attempts, brief=brief)

    expired = [
        queued("stale-update", "updates", hours_old=12, status="failed", attempts=1),
        queued("stale-daily", "daily", brief={"scheduled_at": closed_window}),
        queued("legacy-daily", "daily", hours_old=24),
        queued("stale-calendar", "calendar", target_id=disabled.id, brief={
            "mode": "calendar", "scheduled_at": closed_window,
            "expires_at": (now + timedelta(hours=1)).isoformat(),
        }),
        queued(f"calendar:{offline.id}:{legacy.id}:activity", "calendar"),
        queued("stale-critical", "critical", brief={"expires_at": now.isoformat()}),
    ]
    retained = [
        queued("fresh-update", "updates", hours_old=1),
        queued("future-daily", "daily", brief={"scheduled_at": (now + timedelta(minutes=30)).isoformat()}),
        queued("manual", "manual", hours_old=24),
        queued("reminder", "reminder", hours_old=24),
        queued("in-flight", "updates", hours_old=12, status="sending", attempts=1),
        queued("unconfirmed", "updates", hours_old=12, status="unknown", attempts=1),
        queued("exhausted", "updates", hours_old=12, status="failed", attempts=3),
    ]
    waiting_statuses = {row.dedupe_key: row.status for row in retained}
    session.add_all(expired + retained)
    await session.commit()

    await bot.run_bot_notifications(session, now)
    await bot.run_bot_notifications(session, now + timedelta(minutes=1))

    for row in expired:
        await session.refresh(row)
        assert row.status == "cancelled" and row.error
        assert row.updated_at == now
    for row in retained:
        await session.refresh(row)
        assert row.status == waiting_statuses[row.dedupe_key]


async def test_claim_turns_lock_conflict_into_empty_poll(client, session, monkeypatch):
    now = utcnow()
    row = await target(session, now, quiet_start=0, quiet_end=0)
    delivery = await bot.create_delivery(session, row, "manual", "内容", "conflict")
    await set_setting(session, "bot_bridge", {"tools_key": "plugin-key"})

    async def deadlock(*args, **kwargs):
        raise OperationalError("SELECT 1", {}, Exception("Deadlock found"))

    monkeypatch.setattr("app.api.bot_companion.reserve_delivery", deadlock)
    response = await client.post("/api/bot/outbox/claim", headers={"X-Bot-Key": "plugin-key"}, json={})
    assert response.status_code == 200 and response.json() == {"delivery": None}
    monkeypatch.undo()
    response = await client.post("/api/bot/outbox/claim", headers={"X-Bot-Key": "plugin-key"}, json={})
    assert response.json()["delivery"]["id"] == delivery.id


async def test_pending_disabled_and_expired_messages_are_cancelled_on_claim(client, session, monkeypatch):
    now = utcnow().replace(hour=12, minute=0, second=0, microsecond=0)
    monkeypatch.setattr("app.api.bot_companion.utcnow", lambda: now)
    await set_setting(session, "bot_bridge", {"tools_key": "test"})
    row = await target(session, now)
    old = await bot.create_delivery(session, row, "critical", "过期积压", "old")
    old.created_at = now - timedelta(hours=13)
    daily = await bot.create_delivery(session, row, "daily", "晚到的早报", "old-daily",
        brief={"scheduled_at": (now - timedelta(hours=4)).isoformat(), "items": [{"title": "早报"}]})
    row.config = {**row.config, "daily_enabled": True}
    await session.commit()
    assert (await client.post("/api/bot/outbox/claim", headers={"X-Bot-Key": "test"}, json={})).json()["delivery"] is None
    await session.refresh(old)
    await session.refresh(daily)
    assert old.status == daily.status == "cancelled"
    pending = await bot.create_delivery(session, row, "updates", "关闭后不补", "disabled")
    row.config = {**row.config, "updates_enabled": False}
    await session.commit()
    assert not await reserve_delivery(session, row, pending, now=now)
    assert pending.status == "cancelled"


async def test_cross_window_only_source_changes_create_a_followup(session, monkeypatch):
    now = utcnow().replace(hour=4, minute=0, second=0, microsecond=0)
    row = await target(session, now, merge_minutes=1, min_push_interval_minutes=20)
    event = Event(title="官方合作影像", category="announcement", conclusion="合作影像已发布")
    session.add(event)
    await session.commit()
    count = 0
    source_text = "新的合作影像已发布。"

    async def query(*args, **kwargs):
        nonlocal count
        count += 1
        return {"items": [{"id": count, "content_ids": [count], "event_id": event.id,
                           "title": "官方合作影像", "text": source_text, "identity": "official",
                           "community": "wuwa", "published_at": now, "url": "https://example.com/new"}]}

    monkeypatch.setattr(bot, "query_target", query)
    for minute in (0, 2, 5, 7):
        await bot.run_bot_notifications(session, now + timedelta(minutes=minute))
    rows = list(await session.scalars(select(BotDelivery)))
    assert len(rows) == 1
    assert rows[0].brief["notification_keys"] and rows[0].brief["items"][0]["event_id"] == event.id
    rows[0].status, rows[0].updated_at = 'accepted', now + timedelta(minutes=7)
    event.conclusion = "合作影像增加了正式上线日期"
    await session.commit()
    for minute in (10, 12):
        await bot.run_bot_notifications(session, now + timedelta(minutes=minute))
    assert len(list(await session.scalars(select(BotDelivery)))) == 1
    source_text += '视频追加10月10日上线时间。'
    # 上一条在第 7 分钟发出，20 分钟间隔内先留在缓冲，到点后才生成续报。
    for minute in (15, 17):
        await bot.run_bot_notifications(session, now + timedelta(minutes=minute))
    assert len(list(await session.scalars(select(BotDelivery)))) == 1
    await bot.run_bot_notifications(session, now + timedelta(minutes=28))
    rows = list(await session.scalars(select(BotDelivery).order_by(BotDelivery.id)))
    assert len(rows) == 2 and rows[-1].brief['items'][0]['is_followup']
    assert '补充' in rows[-1].body and '10月10日' in rows[-1].body
    assert '新的合作影像已发布' not in rows[-1].body


async def test_empty_and_late_daily_never_backfill(session):
    now = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    await target(session, now, daily_enabled=True, updates_enabled=False)
    await bot.run_bot_notifications(session, now)
    await bot.run_bot_notifications(session, now + timedelta(hours=5))
    assert not list(await session.scalars(select(BotDelivery)))


async def test_legacy_brief_dedupe_sources_and_content_event_mapping(session):
    now = utcnow().replace(hour=12, minute=0, second=0, microsecond=0)
    row = await target(session, now)
    event = Event(title="合作影像", category="announcement", conclusion="合作影像发布")
    raw = RawContent(platform="kuro_cn", content_type="notice", external_id="legacy", community="wuwa")
    session.add_all([event, raw])
    await session.flush()
    session.add(Evidence(event_id=event.id, raw_content_id=raw.id, role="supporting"))
    await session.commit()
    old = await bot.create_delivery(session, row, "updates", "旧短讯", "updates:legacy-window",
        brief={"items": [{"title": "旧短讯", "sources": [{"content_ids": [raw.id]}, {"dedupe": "exact-fingerprint"}]}]})
    old.status = "accepted"
    await session.commit()
    known = await bot.known_notification_keys(session, row.id)
    assert "exact-fingerprint" in known
    assert bot.item_was_notified(await bot.identify_item(session, {"id": raw.id + 1, "event_id": event.id}), known)


async def test_extract_target_dedupe_and_expiry_guard(session):
    now = utcnow().replace(hour=12, minute=0, second=0, microsecond=0)
    first = await target(session, now)
    second = BotTarget(name="另一目标", umo="qq:FriendMessage:other", enabled=True, config=first.config)
    session.add(second)
    await session.commit()
    for _ in range(2):
        await _push_to_targets(session, "wuwa", "critical", "新码 TESTCODE", "code:wuwa:TESTCODE",
            brief={"mode": "notice", "code": "TESTCODE", "expires_at": (now + timedelta(hours=1)).isoformat(), "items": []})
    rows = list(await session.scalars(select(BotDelivery)))
    assert len(rows) == 2 and {r.target_id for r in rows} == {first.id, second.id}
    raw = RawContent(platform="kuro_cn", content_type="notice", external_id="code", community="wuwa")
    session.add(raw)
    await session.flush()
    session.add(RedeemCode(raw_content_id=raw.id, community="wuwa", code="TESTCODE", status="active", expires_at=now - timedelta(minutes=1)))
    await session.commit()
    assert not await reserve_delivery(session, first, rows[0], now=now)
    assert rows[0].status == "cancelled"


async def test_real_video_dynamic_repost_dedupes_legacy_raw_title_for_72_hours(session):
    now = utcnow()
    row = await target(session, now)
    title = "鸣潮云游中国特别合作影像  | 观潮览胜，入梦山河"
    old = await bot.create_delivery(session, row, "updates", "云游中国", "old-window",
        brief={"items": [{"title": "AI 短标题", "sources": [{"id": 6716, "content_ids": [6716],
            "identity": "official", "community": "wuwa", "title": title, "published_at": now.isoformat()}]}]})
    old.status = "accepted"
    await session.commit()
    new = await bot.identify_item(session, {"id": 6758, "title": title.replace("  |", "|"), "identity": "official", "community": "wuwa"})
    assert bot.item_was_notified(new, await bot.known_notification_keys(session, row.id, now))
    assert not bot.item_was_notified(new, await bot.known_notification_keys(session, row.id, now + timedelta(hours=73)))
    assert not bot.notification_topic({"identity": "official", "title": "◆活动时间注意◆", "community": "wuwa"})
    assert not bot.notification_topic({**new, "identity": "community"})


def test_history_keys_only_record_actual_selected_sources():
    items = [{"id": 1, "dedupe": "selected", "identity": "official", "title": "这个标题属于真的入选消息", "community": "wuwa"},
             {"id": 2, "dedupe": "not-selected", "identity": "official", "title": "这个标题是未入选候选消息", "community": "wuwa"}]
    brief = {"items": [{"title": "AI 改写标题", "sources": [{**items[0], "content_ids": [1]}]}]}
    keys = bot.notification_brief(brief, items)["notification_keys"]
    assert "selected" in keys and "not-selected" not in keys
    assert bot.notification_topic(items[0]) in keys and bot.notification_topic(items[1]) not in keys


async def test_calendar_skips_date_only_and_maintenance_copy_is_relevant(session):
    now = utcnow().replace(hour=12, minute=0, second=0, microsecond=0)
    await target(session, now)
    date_only = await schedule(session, now, title="只写了日期的活动")
    date_only.all_day = True
    await session.commit()
    await schedule(session, now, title="3.7版本更新维护", kind="maintenance")
    entries = await upcoming_entries(session, "wuwa", now)
    text, brief = calendar_brief(entries, now)
    assert len(entries) == 1 and entries[0]["kind"] == "maintenance"
    assert "开始维护" in text and '3.7版本更新维护' in text
    assert '想参与' not in text and '/展开' not in text and brief['truncated'] is False


def test_calendar_lists_groups_with_relative_days():
    from datetime import datetime
    due = datetime(2026, 11, 10, 12)  # 北京时间 20:00 发出

    def entry(title, community, stage, kind="activity"):
        return {"title": title, "kind": kind, "community": community, "stage_at": stage.isoformat(),
                "expires_at": stage.isoformat(), "url": "", "schedule_ids": [len(title)], "content_ids": [1]}
    deadline = datetime(2026, 11, 10, 19, 59)
    entries = [entry("花藏繁生", "hsr", deadline, "pool"), entry("踏潮探历", "wuwa", deadline),
               entry("声骸材料限时双倍活动", "wuwa", deadline), entry("「沉晦执明」挑战", "wuwa", deadline),
               entry("港区维护", "blhx", datetime(2026, 11, 11, 2), "maintenance")]
    text, brief = calendar_brief(entries, due)
    assert text.splitlines() == [
        "接下来 24 小时，有 4 项活动或卡池截止、1 次维护：",
        "· 崩坏星穹铁道 明天 03:59 截止：花藏繁生",
        "· 鸣潮 明天 03:59 截止：踏潮探历、声骸材料限时双倍活动 等 3 项",
        "· 碧蓝航线 明天 10:00 开始维护：港区维护",
    ]
    assert brief["title"] == "日程提醒" and brief["truncated"] is True


async def test_queued_daily_uses_current_fact_template_without_rewriting_accepted_history(session):
    now=utcnow().replace(hour=0,minute=0,second=0,microsecond=0)
    row=await target(session,now,daily_enabled=True,daily_time='08:00')
    brief={'mode':'daily','title':'今日速报','date':'10/25','scheduled_at':now.isoformat(),
           'items':[{'title':'官方新公告','community':'wuwa','summary':'活动将开放',
                     'sources':[{'text':'官方新公告：活动将开放。','community':'wuwa'}]}]}
    pending=BotDelivery(target_id=row.id,kind='daily',body='旧正文\n想细看，发 /展开 1',
                        brief=brief,dedupe_key='queued-before-template-upgrade',created_at=now)
    history=BotDelivery(target_id=row.id,kind='daily',body='历史正文\n想细看，发 /展开 1',
                        brief=brief,status='accepted',dedupe_key='accepted-before-template-upgrade',
                        created_at=now-timedelta(days=1),updated_at=now-timedelta(days=1))
    session.add_all([pending,history]);await session.commit()
    assert await reserve_delivery(session,row,pending,now=now)
    assert '官方新公告' in pending.body and '/展开' not in pending.body
    await session.refresh(history)
    assert history.body=='历史正文\n想细看，发 /展开 1'


async def test_same_window_video_dynamic_repost_enters_buffer_once(session, monkeypatch):
    now = utcnow().replace(hour=12, minute=0, second=0, microsecond=0)
    row = await target(session, now, merge_minutes=1)
    title = "鸣潮云游中国特别合作影像 | 观潮览胜，入梦山河"

    async def query(*args, **kwargs):
        return {"items": [{"id": cid, "content_ids": [cid], "title": title, "text": "特别合作影像已发布。",
                           "identity": "official", "community": "wuwa", "published_at": now} for cid in (6716, 6758)]}

    monkeypatch.setattr(bot, "query_target", query)
    await bot.run_bot_notifications(session, now)
    assert len((await bot.load_merge_buffer(session, row.id))["items"]) == 1
    await bot.run_bot_notifications(session, now + timedelta(minutes=2))
    rows = list(await session.scalars(select(BotDelivery)))
    assert len(rows) == 1 and len(rows[0].brief["items"]) == 1


async def test_source_age_is_checked_when_flushing_and_claiming_without_resetting_it(session):
    now = utcnow().replace(hour=4, minute=0, second=0, microsecond=0)
    row = await target(session, now, quiet_start=0, quiet_end=0)
    session.add_all(RawContent(id=i, platform="youtube", content_type="video", external_id=str(i)) for i in (1, 2, 3))
    await session.commit()
    old = {'id': 1, 'title': '旧版预告', 'text': '预告已经发布。', 'dedupe': 'old-source',
           'community': 'wuwa', 'published_at': (now - timedelta(hours=25)).isoformat(), 'buffered_at': now.isoformat()}
    fresh = {**old, 'id': 2, 'title': '新版预告', 'dedupe': 'fresh-source', 'published_at': now.isoformat()}
    unknown = {**old, 'id': 3, 'title': '未知时间', 'dedupe': 'unknown-source', 'published_at': None}
    buffer = {'items': [old, unknown, fresh], 'flush_at': now.isoformat()}
    await bot._flush_merge_buffer(session, row, buffer, now, quiet=False, quiet_critical=False, max_images=1)
    merged = await session.scalar(select(BotDelivery))
    assert [i['id'] for i in merged.brief['items']] == [2]
    assert '旧版' not in merged.body and '未知时间' not in merged.body
    stale = await bot.create_delivery(session, row, 'critical', '旧预告', 'stale', brief=bot.single_item_brief(old))
    missing = await bot.create_delivery(session, row, 'updates', '未知时间', 'missing', brief=bot.single_item_brief(unknown))
    for delivery in (stale, missing):
        assert not await reserve_delivery(session, row, delivery, now=now)
        assert delivery.status == 'cancelled' and delivery.attempts == 0
    # 排队仍在 12 小时内，也不能把超过发布时间窗口的内容继续推送。
    almost_old = {**old, 'published_at': (now - timedelta(hours=23)).isoformat()}
    queued = await bot.create_delivery(session, row, 'updates', '排队中的预告', 'queued', brief=bot.single_item_brief(almost_old))
    queued.created_at = now
    await session.commit()
    assert not await reserve_delivery(session, row, queued, now=now + timedelta(hours=2))
    assert queued.status == 'cancelled'
    # 删掉合并快照里的旧条目，图片、正文、去重键都必须跟着刷新。
    mixed = await bot.create_delivery(session, row, 'updates', '旧版预告和新版预告', 'mixed',
        brief={'mode': 'updates', 'items': [old, fresh], 'notification_keys': ['old-source', 'fresh-source']})
    assert await reserve_delivery(session, row, mixed, now=now)
    assert '旧版' not in mixed.body and mixed.brief['notification_keys'] == ['fresh-source']
    # 带明确早报刊期和有效期的补充项可以在早报窗口内发送。
    row.config = {**row.config, 'daily_enabled': True, 'updates_enabled': False}
    daily_part = await bot.create_delivery(session, row, 'updates', '补充 · 旧版预告', 'daily:part',
        brief={**bot.single_item_brief(old), 'scheduled_at': now.isoformat(),
               'expires_at': (now + timedelta(hours=2)).isoformat()})
    assert await reserve_delivery(session, row, daily_part, now=now)
    assert daily_part.status == 'sending'


async def test_followup_history_is_scoped_to_delivered_messages_in_the_same_group(session):
    now = utcnow().replace(hour=4, minute=0, second=0, microsecond=0)
    first = await target(session, now)
    second = BotTarget(name='另一群', umo='qq:GroupMessage:second', enabled=True, config=first.config)
    session.add(second)
    await session.commit()
    original = {'id': 10, 'event_id': 77, 'community': 'wuwa', 'identity': 'official', 'title': '限时活动',
                'text': '活动10月12日18:00截止。奖励包含500星声。', 'published_at': now}
    new = {**original, 'id': 11, 'text': '活动10月15日18:00截止。奖励包含500星声。'}
    failed = await bot.create_delivery(session, first, 'updates', '旧消息', 'old-failed', brief=bot.single_item_brief(original))
    failed.status = 'failed'
    await session.commit()
    prepared = await bot.prepare_update_items(session, first.id, [new], now, set())
    assert not prepared[0].get('is_followup')
    failed.status, failed.updated_at = 'accepted', now
    await session.commit()
    prepared = await bot.prepare_update_items(session, first.id, [new], now, set())
    assert prepared[0]['is_followup'] and prepared[0]['new_points'] == ['活动10月15日18:00截止。']
    assert not (await bot.prepare_update_items(session, second.id, [new], now, set()))[0].get('is_followup')
    other_game = {**new, 'community': 'blhx'}
    assert not (await bot.prepare_update_items(session, first.id, [other_game], now, set()))[0].get('is_followup')
    assert await bot.prepare_update_items(session, first.id, [original], now, set()) == []


async def test_unsent_merge_buffer_keeps_latest_facts_once(session, monkeypatch):
    now = utcnow().replace(hour=4, minute=0, second=0, microsecond=0)
    row = await target(session, now, merge_minutes=5)
    event = Event(title='测试活动', category='announcement', conclusion='官方活动公告')
    session.add(event)
    await session.commit()
    current = {'id': 10, 'event_id': event.id, 'community': 'wuwa', 'identity': 'official', 'title': '测试活动',
               'text': '活动10月12日截止。', 'published_at': now}
    async def query(*args, **kwargs):
        return {'items': [current]}
    monkeypatch.setattr(bot, 'query_target', query)
    await bot.run_bot_notifications(session, now)
    current = {**current, 'id': 11, 'text': '活动10月15日截止。', 'published_at': now + timedelta(minutes=1)}
    await bot.run_bot_notifications(session, now + timedelta(minutes=1))
    buffer = await bot.load_merge_buffer(session, row.id)
    assert len(buffer['items']) == 1 and '10月15日' in buffer['items'][0]['text']
    await bot.run_bot_notifications(session, now + timedelta(minutes=6))
    rows = list(await session.scalars(select(BotDelivery)))
    assert len(rows) == 1 and '10月12日' not in rows[0].body and '10月15日' in rows[0].body
    assert not rows[0].brief['items'][0]['is_followup']


async def test_followup_remembers_earlier_reward_after_a_date_only_notice(session):
    from app.services.bot_briefs import fallback_items

    now = utcnow().replace(hour=4, minute=0, second=0, microsecond=0)
    row = await target(session, now)
    first = {'id': 1, 'event_id': 42, 'community': 'wuwa', 'title': '测试活动',
             'text': '活动10月12日截止。奖励包含500星声。', 'published_at': now - timedelta(hours=2)}
    second = {**first, 'id': 2, 'text': '活动10月15日截止。', 'published_at': now - timedelta(hours=1)}
    for item in [first, second]:
        delivery = await bot.create_delivery(session, row, 'updates', '历史消息', f'history-{item["id"]}', brief=bot.single_item_brief(item))
        delivery.status, delivery.updated_at = 'accepted', item['published_at']
    await session.commit()
    new = {**first, 'id': 3, 'text': '活动10月15日截止。奖励包含500星声。', 'published_at': now}
    prepared = await bot.prepare_update_items(session, row.id, [new], now, set())
    assert '奖励包含500星声。' in prepared[0]['previous_points']
    assert fallback_items(prepared) == []


@pytest.fixture
async def bili_reposts(session):
    now = utcnow().replace(hour=4, minute=0, second=0, microsecond=0)
    text = ('“如果月亮不愿再照亮未来的黑暗，那就由我来指引命运！”\n'
            '2026年10月30日18:00，尤诺1/7手办预售开启。\n'
            '产品售价899元，预计2027年9月出货。')
    items = []
    for external, original, title in [
        ('1264580967053393942', None, '“如果月亮不愿再照亮未来的黑暗，那就由我来指引命运！”'),
        ('1264588854738812936', '1264580967053393942', '尤诺手办预售即将开启，关注库洛游戏周边查看。'),
        ('1264588854738812937', '1264580967053393942', '尤诺手办预售情报来了，前往官方店铺查看。'),
    ]:
        raw = RawContent(platform='bilibili', content_type='dynamic', external_id=external,
                         community='wuwa', raw_json={'orig_id': original}, published_at=now)
        session.add(raw)
        await session.flush()
        items.append({'id': raw.id, 'community': 'wuwa', 'platform': 'bilibili', 'content_type': 'dynamic',
                      'identity': 'official', 'title': title, 'source_title': title,
                      'text': (title + '\n\n' if original else '') + text, 'published_at': now,
                      'url': f'https://t.bilibili.com/{external}'})
    await session.commit()
    return now, items


@pytest.mark.parametrize('old_index,new_index', [(0, 1), (1, 0), (1, 2)])
async def test_original_and_reposts_share_facts_in_legacy_delivery_history(session, bili_reposts, old_index, new_index):
    now, items = bili_reposts
    row = await target(session, now)
    old = await bot.create_delivery(session, row, 'updates', '历史消息', 'legacy-repost',
                                    brief=bot.single_item_brief(items[old_index]))
    old.status, old.updated_at = 'accepted', now
    await session.commit()
    known = await bot.known_notification_keys(session, row.id, now)
    assert await bot.prepare_update_items(session, row.id, [items[new_index]], now, known) == []
    linked = await bot._with_repost_keys(session, [items[new_index]])
    assert (await bot.identify_item(session, linked[0]))['dedupe'] in known


async def test_original_and_reposts_collected_together_only_enqueue_once(session, bili_reposts, monkeypatch):
    now, items = bili_reposts
    row = await target(session, now, merge_minutes=0)
    monkeypatch.setattr(bot, 'query_target', AsyncMock(return_value={'items': items}))
    monkeypatch.setattr('app.services.bot_briefs.get_ai_config', AsyncMock(return_value={}))
    await bot.run_bot_notifications(session, now)
    rows = list(await session.scalars(select(BotDelivery).where(BotDelivery.target_id == row.id)))
    assert len(rows) == 1
    assert rows[0].brief['items'][0]['sources'][0]['repost_key'].endswith('1264580967053393942')


async def test_repost_link_keeps_existing_cross_platform_title_deduplication(session, bili_reposts):
    now, items = bili_reposts
    row = await target(session, now)
    video = {**items[0], 'id': 99999, 'platform': 'youtube', 'content_type': 'video'}
    old = await bot.create_delivery(session, row, 'updates', '视频消息', 'old-video', brief=bot.single_item_brief(video))
    old.status = 'pending'
    await session.commit()
    known = await bot.known_notification_keys(session, row.id, now)
    linked = await bot._with_repost_keys(session, [items[0]])
    assert bot.item_was_notified(await bot.identify_item(session, linked[0]), known)


async def test_repost_with_new_price_still_reports_only_the_change_in_same_group(session, bili_reposts):
    now, items = bili_reposts
    row = await target(session, now)
    other = await target(session, now, umo='qq:GroupMessage:other-repost')
    old = await bot.create_delivery(session, row, 'updates', '旧售价', 'old-price', brief=bot.single_item_brief(items[0]))
    old.status, old.updated_at = 'accepted', now
    await session.commit()
    changed = {**items[1], 'text': items[1]['text'].replace('899元', '869元')}
    known = await bot.known_notification_keys(session, row.id, now)
    prepared = await bot.prepare_update_items(session, row.id, [changed], now, known)
    assert len(prepared) == 1 and prepared[0]['is_followup']
    assert prepared[0]['new_points'] == ['产品售价869元，预计2027年9月出货。']
    assert '899元' in ' '.join(prepared[0]['previous_points'])
    assert not (await bot.prepare_update_items(session, other.id, [items[1]], now, set()))[0].get('is_followup')
    queued = await bot.create_delivery(session, row, 'updates', '新售价', 'new-price', brief=bot.single_item_brief(prepared[0]))
    assert await bot.prepare_delivery(session, queued, target=row, now=now)


@pytest.mark.parametrize('status', ['pending', 'accepted', 'unknown'])
async def test_queued_repost_is_cancelled_before_sending_without_cancelling_original(session, bili_reposts, status):
    now, items = bili_reposts
    row = await target(session, now)
    original = await bot.create_delivery(session, row, 'updates', '原帖', 'queued-original', brief=bot.single_item_brief(items[0]))
    duplicate = await bot.create_delivery(session, row, 'updates', '转发', 'queued-repost', brief=bot.single_item_brief(items[1]))
    original.status, original.updated_at = status, now
    await session.commit()
    if status == 'pending':
        assert await bot.prepare_delivery(session, original, target=row, now=now)
    assert not await bot.prepare_delivery(session, duplicate, target=row, now=now)
    assert duplicate.status == 'cancelled' and '同一原帖' in duplicate.error


async def test_merge_buffer_skips_redundant_writes_when_empty_or_congested(session, monkeypatch):
    """空缓冲或免打扰/积压稳态期间不反复回写 site_settings，避免每分钟写放大刷爆 binlog。"""
    now = utcnow().replace(hour=4, minute=0, second=0, microsecond=0)
    row = await target(session, now, merge_minutes=0)
    writes = []
    real_save = bot.save_merge_buffer

    async def spy_save(sess, target_id, buf):
        writes.append((target_id, len(buf.get('items', [])), buf.get('flush_at')))
        return await real_save(sess, target_id, buf)

    monkeypatch.setattr(bot, 'save_merge_buffer', spy_save)
    monkeypatch.setattr(bot, 'query_target', AsyncMock(return_value={'items': []}))

    # 1. 原本为空缓冲时，不应产生无意义的空写
    await bot.run_bot_notifications(session, now)
    assert writes == []

    # 2. 积压状态下（merge_minutes=0），稳态轮询不应反复改写 flush_at 和重写整块 JSON
    await bot.create_delivery(session, row, 'updates', '未领走', 'congested-pending')
    item = await bot.identify_item(session, {
        'id': 101, 'content_ids': [101], 'title': '新的官方活动公告',
        'text': '活动明天开启，奖励丰厚。', 'identity': 'official',
        'community': 'wuwa', 'published_at': now, 'url': 'https://example.com/101',
    })
    await real_save(session, row.id, {
        'items': [{**bot._source(item), 'buffered_at': now.isoformat()}],
        'flush_at': now.isoformat(),
    })
    writes.clear()
    await bot.run_bot_notifications(session, now + timedelta(minutes=1))
    await bot.run_bot_notifications(session, now + timedelta(minutes=2))
    assert writes == []


@pytest.mark.parametrize("reverse", [False, True])
async def test_official_bili_video_and_dynamic_share_delivery_but_keep_new_facts(session, reverse):
    from app.models import Source

    now = utcnow()
    group = await target(session, now)
    author = Source(platform="bilibili", external_id="official-chan", identity="official")
    session.add(author)
    await session.flush()
    posts = []
    bvid = "BV1xx411c7mD"
    for kind, external, extra in [("dynamic", "dyn-video", {"video_bvid": bvid}), ("video", bvid, {})]:
        raw = RawContent(platform="bilibili", content_type=kind, external_id=external, community="wuwa",
                         source_id=author.id, raw_json=extra, published_at=now)
        session.add(raw)
        await session.flush()
        posts.append(dict(id=raw.id, community="wuwa", identity="official", platform="bilibili", content_type=kind,
                          title="预告上线" if kind == "dynamic" else "全新预告片", text="活动时间为周五。", published_at=now))
    if reverse:
        posts.reverse()
    first, second = posts
    await session.commit()
    single, = await bot._collapse_releases(session, posts)
    assert set(single["content_ids"]) == {first["id"], second["id"]}
    # 历史投递没有视频关联键，也应能从源记录恢复。
    sent = await bot.create_delivery(session, group, "updates", "预告", "preview-video", brief=bot.single_item_brief(first))
    sent.status, sent.updated_at = "accepted", now
    await session.commit()
    known = await bot.known_notification_keys(session, group.id, now)
    assert await bot.prepare_update_items(session, group.id, [second], now, known) == []
    changed = {**second, "text": "活动时间为周五。活动延期到下周一。"}
    followup, = await bot.prepare_update_items(session, group.id, [changed], now, known)
    assert followup["new_points"] == ["活动延期到下周一。"]
    other = {**second, "community": "hsr"}
    assert not (await bot.prepare_update_items(session, group.id, [other], now, known))[0].get("is_followup")


@pytest.mark.parametrize("action", ["hidden", "raw_only", "deleted"])
@pytest.mark.parametrize("kind", ["updates", "manual"])
async def test_legacy_delivery_rechecks_all_sources_before_send(session, action, kind):
    """未指定细分频道的旧配置也不能补发已撤回的来源，包括多来源摘要。"""
    now = utcnow()
    row = await target(session, now)
    first = RawContent(platform="youtube", content_type="video", external_id="first", community="wuwa")
    second = RawContent(platform="youtube", content_type="video", external_id="second", community="wuwa")
    session.add_all([first, second])
    await session.flush()
    brief = bot.single_item_brief({
        "id": first.id, "content_ids": [first.id, second.id], "title": "合并公告",
        "published_at": now, "platform": "youtube", "content_type": "video", "community": "wuwa",
    })
    queued = await bot.create_delivery(session, row, kind, "含已撤下内容的消息", "visibility", brief=brief)
    await session.commit()
    assert await bot.prepare_delivery(session, queued, target=row, now=now)
    if action == "deleted":
        await session.delete(second)
    else:
        setattr(second, action, True)
    await session.commit()
    assert not await bot.prepare_delivery(session, queued, target=row, now=now)
    assert queued.status == "cancelled"


async def test_legacy_code_delivery_without_source_list_checks_withdrawal(session):
    now = utcnow()
    row = await target(session, now)
    raw = RawContent(platform="kuro_cn", content_type="notice", external_id="withdrawn-code", hidden=True)
    session.add(raw)
    await session.flush()
    session.add(RedeemCode(raw_content_id=raw.id, community="wuwa", code="EXAMPLE"))
    queued = await bot.create_delivery(session, row, "critical", "已撤回的兑换码", "code:wuwa:EXAMPLE",
                                       brief={"mode": "notice", "code": "EXAMPLE", "items": []})
    assert not await bot.prepare_delivery(session, queued, target=row, now=now)
    assert queued.status == "cancelled"


async def test_manual_delivery_keeps_full_scope_and_retry_blocked_checks_plugin_state(session):
    from app.models import BotClient, CustomFeed, CustomFeedItem, CustomFeedSource, Source, User
    from app.services import bot_custom, bot_diagnostics

    now = utcnow()
    row = await target(
        session, now,
        channels=["wuwa:official:web", "ai:news"],
        updates_sources=["ai:news"],
    )
    src_off = Source(platform="kuro_cn", external_id="kuro-off", name="鸣潮官号", identity="official")
    session.add(src_off)
    await session.flush()
    raw = RawContent(
        source_id=src_off.id, platform="kuro_cn", content_type="notice",
        external_id="manual-wuwa", community="wuwa",
    )
    session.add(raw)
    await session.flush()
    brief = bot.single_item_brief({
        "id": raw.id, "content_ids": [raw.id], "title": "鸣潮手动简报",
        "published_at": now, "platform": "kuro_cn", "content_type": "notice",
        "community": "wuwa", "identity": "official",
    })
    manual = await bot.create_delivery(session, row, "manual", "鸣潮手动简报", "manual-scope", brief=brief)
    await session.commit()
    # updates_sources 仅含 ai:news，但手动发送必须按完整订阅范围核对，不能误取消
    assert await bot.prepare_delivery(session, manual, target=row, now=now) is True

    # retry_blocked 拦截未开启提醒、已从插件移除的会话与已停用接入
    rem = await bot.create_delivery(session, row, "reminder", "提醒", "rem-1")
    rem.status = "failed"
    row.config = {**row.config, "reminders_enabled": False}
    await session.commit()
    assert await bot_diagnostics.retry_blocked(session, rem, row) == "会话未开启提醒推送"

    manual.status = "failed"
    row.config = {**row.config, "reminders_enabled": True, "_plugin_configured": False}
    await session.commit()
    assert await bot_diagnostics.retry_blocked(session, manual, row) == "该会话已从插件配置中移除"

    # 他人公开的 page_watch 监控不向其他登录用户暴露创建者私有 notify_eligible 规则，仅跳过初始基线快照
    owner = User(email="owner-pw@t.com", password_hash="x", is_verified=True, status="active")
    guest = User(email="guest-pw@t.com", password_hash="x", is_verified=True, status="active")
    session.add_all([owner, guest])
    await session.flush()
    guest_client = BotClient(id="usr_guest", user_id=guest.id, name="访客插件", token_hash="h" * 64, token_tail="1234")
    session.add(guest_client)
    src = CustomFeedSource(platform="web_page", kind="page_watch", target_value="https://example.com/pw")
    session.add(src)
    await session.flush()
    feed = CustomFeed(
        user_id=owner.id, source_id=src.id, name="公开页面监控",
        platform="web_page", kind="page_watch", target_value="https://example.com/pw",
        is_public=True, enabled=True, status="active",
        filters={"alert_when": "appears", "alert_terms": ["秘密词"]},
    )
    session.add(feed)
    await session.flush()
    session.add_all([
        CustomFeedItem(feed_id=feed.id, platform="web_page", external_id="pw:abc:init:1",
                       title="[初始快照] 页面", published_at=now, notify_eligible=False),
        CustomFeedItem(feed_id=feed.id, platform="web_page", external_id="pw:abc:2",
                       title="[页面变更] 普通更新", published_at=now, notify_eligible=False),
    ])
    await session.commit()
    guest_target = await target(session, now, umo="qq:GroupMessage:guest", custom_feed_ids=[feed.id])
    guest_target.client_id = guest_client.id
    await session.commit()
    items = await bot_custom.candidates(
        session, guest_target, [], now - timedelta(hours=1), now + timedelta(minutes=1), alerts_only=True,
    )
    assert [it["title"] for it in items] == ["[页面变更] 普通更新"]
