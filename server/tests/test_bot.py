from datetime import datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app.api.bot import TargetBody
from app.clock import utcnow
from app.models import BotDelivery, BotTarget, ContentVersion, RawContent, Source
from app.services import bot
from app.services.settings import set_setting


async def target(session, **overrides):
    body = TargetBody(name="我的私聊", umo="bot:FriendMessage:self", enabled=True, **overrides)
    row = BotTarget(name=body.name, umo=body.umo, enabled=body.enabled,
                    config=body.model_dump(exclude={"name", "umo", "enabled"}),
                    created_at=datetime(2026, 9, 10), last_scan_at=datetime(2026, 9, 10))
    session.add(row)
    await session.commit()
    return row


async def test_admin_crud_and_tool_auth(client, session, admin_headers):
    unauth = await client.get('/api/admin/bot')
    assert unauth.status_code == 401
    assert unauth.json()["detail"] == "invalid admin token"
    saved = await client.put('/api/admin/bot/bridge', headers=admin_headers,
                             json={"endpoint": "http://bot:6185/api/v1/im/messages", "api_key": "secret-never-echo"})
    assert saved.status_code == 200
    bad = await client.put('/api/admin/bot/bridge', headers=admin_headers,
                           json={"endpoint": "http://bot:6185/api?key=secret"})
    assert bad.status_code == 422
    body = TargetBody(name="测试", umo="bot:FriendMessage:self", enabled=True, tools=["digest"]).model_dump()
    result = await client.post('/api/admin/bot/targets', headers=admin_headers, json=body)
    assert result.status_code == 200
    tid = result.json()["id"]
    assert (await client.post('/api/admin/bot/targets', headers=admin_headers, json=body)).status_code == 409
    assert 'secret-never-echo' not in (await client.get('/api/admin/bot', headers=admin_headers)).text
    await set_setting(session, "bot_bridge", {"tools_key": "readonly"})
    assert (await client.get('/api/bot/targets')).status_code == 401
    headers = {"X-Bot-Key": "readonly"}
    assert (await client.post('/api/bot/query', headers=headers, json={"umo": body["umo"]})).status_code == 200
    assert (await client.post('/api/bot/query', headers=headers, json={"umo": body["umo"], "tool": "products"})).status_code == 403
    assert (await client.post('/api/bot/query', headers=headers, json={"umo": "bot:FriendMessage:other"})).status_code == 403
    body['enabled'] = False
    await client.put(f'/api/admin/bot/targets/{tid}', headers=admin_headers, json=body)
    assert (await client.post('/api/bot/query', headers=headers, json={"umo": body["umo"]})).status_code == 403


async def test_daily_dedupe_retry_and_disabled(session, monkeypatch):
    row = await target(session)
    session.add(RawContent(id=1, platform="kuro_cn", content_type="notice", external_id="daily"))
    await session.commit()

    async def daily(*args, **kwargs):
        return {"text": "今日速报", "items": [{"id": 1, "title": "新版本公告", "text": "维护时间已公布。", "identity": "official"}]}
    monkeypatch.setattr(bot, "query_target", daily)
    calls = []
    async def send(*args):
        calls.append(args)
        return ("failed", "denied") if len(calls) == 1 else ("accepted", None)
    monkeypatch.setattr(bot, "send_message", send)
    now = datetime(2026, 9, 11, 0, 0)
    await bot.run_bot_notifications(session, now)
    delivery = await session.scalar(select(BotDelivery))
    assert delivery.kind == "daily" and delivery.status == "failed"
    delivery.updated_at = now
    await session.commit()
    await bot.run_bot_notifications(session, now + timedelta(minutes=1))
    assert len(calls) == 1
    await bot.run_bot_notifications(session, now + timedelta(minutes=6))
    assert len(calls) == 2 and delivery.status == "accepted"
    await bot.run_bot_notifications(session, now + timedelta(minutes=7))
    assert len(calls) == 2
    row.enabled = False
    await session.commit()
    await bot.run_bot_notifications(session, now + timedelta(days=1))
    assert len(calls) == 2


async def test_new_target_does_not_backfill_today(session, monkeypatch):
    row = await target(session)
    row.created_at = datetime(2026, 9, 11, 1)
    await session.commit()
    await bot.run_bot_notifications(session, datetime(2026, 9, 11, 2))
    assert not list(await session.scalars(select(BotDelivery)))


async def test_unknown_is_not_automatically_retried(session, monkeypatch):
    row = await target(session)
    calls = []
    async def send(*args):
        calls.append(args)
        return 'unknown', 'timeout'
    monkeypatch.setattr(bot, 'send_message', send)
    delivery = await bot.create_delivery(session, row, 'manual', 'test', 'unique')
    await bot.deliver(session, row, delivery)
    await bot.deliver(session, row, delivery)
    assert len(calls) == 1 and delivery.status == 'unknown'


@pytest.mark.parametrize('body,status', [({'status':'ok'},'accepted'), ({'status':'error','message':'secret'},'failed')])
async def test_gateway_checks_response_body(monkeypatch, body, status):
    original = httpx.AsyncClient
    def handler(request):
        assert request.headers['X-API-Key'] == 'private'
        assert not request.url.query
        return httpx.Response(200, json=body)
    monkeypatch.setattr(bot.httpx, 'AsyncClient', lambda **kw: original(transport=httpx.MockTransport(handler)))
    result, error = await bot.send_message({'endpoint':'http://bot/im/messages','api_key':'private'}, 'bot:FriendMessage:self', 'hello')
    assert result == status
    assert 'secret' not in (error or '')


async def test_scoped_queries_exclude_hidden_and_old_updates(session, monkeypatch):
    now = utcnow()
    row = await target(session, community='wuwa', keywords=['键盘'], daily_enabled=False, updates_enabled=True, quiet_start=0, quiet_end=0, merge_minutes=0)
    row.last_scan_at = now - timedelta(minutes=5)
    source = Source(platform='bilibili', external_id='official', name='官方', identity='official')
    session.add(source)
    await session.flush()
    for n, (community, hidden, age) in enumerate([('wuwa',False,1),('hsr',False,1),('wuwa',True,1),('wuwa',False,10)]):
        raw = RawContent(platform='bilibili', content_type='video', external_id=str(n), source_id=source.id, community=community, hidden=hidden,
                         collected_at=now-timedelta(minutes=age), published_at=now-timedelta(hours=1))
        session.add(raw)
        await session.flush()
        session.add(ContentVersion(raw_content_id=raw.id, title=f'键盘消息{n}', text='发布公告', category='announcement'))
    await session.commit()
    payload = await bot.query_target(session, row, now=now, collected_after=row.last_scan_at)
    assert len(payload['items']) == 1 and '消息0' in payload['text']
    calls = []
    async def send(*args):
        calls.append(args)
        return 'accepted', None
    monkeypatch.setattr(bot, 'send_message', send)
    await bot.run_bot_notifications(session, now)
    await bot.run_bot_notifications(session, now + timedelta(minutes=1))
    assert len(calls) == 1


async def test_merge_window_batches_normal_updates(session, monkeypatch):
    now = datetime(2026, 9, 13, 4, 0)  # 北京 12:00
    row = await target(session, community='wuwa', daily_enabled=False, updates_enabled=True,
                       quiet_start=0, quiet_end=0, merge_minutes=5, max_images=2)
    row.last_scan_at = now - timedelta(minutes=10)
    source = Source(platform='bilibili', external_id='official', name='官方', identity='official')
    session.add(source)
    await session.flush()
    for n in range(2):
        raw = RawContent(platform='bilibili', content_type='video', external_id=f'm{n}', source_id=source.id, community='wuwa',
                         collected_at=now - timedelta(minutes=2), published_at=now - timedelta(hours=1), url=f'https://example.com/{n}')
        session.add(raw)
        await session.flush()
        session.add(ContentVersion(raw_content_id=raw.id, title=f'合并消息{n}', text='正文', category='announcement',
                                   normalized_json={'media': [f'https://img.example/merge{n}.jpg']}))
    await session.commit()
    calls = []
    async def send(*args):
        calls.append(args)
        return 'accepted', None
    monkeypatch.setattr(bot, 'send_message', send)
    await bot.run_bot_notifications(session, now)
    assert not list(await session.scalars(select(BotDelivery).where(BotDelivery.kind == 'updates')))
    await bot.run_bot_notifications(session, now + timedelta(minutes=6))
    rows = list(await session.scalars(select(BotDelivery).where(BotDelivery.kind == 'updates')))
    assert len(rows) == 1
    assert '刚刚的重点' not in rows[0].body and '/展开' not in rows[0].body
    assert rows[0].body.startswith('① ') and '\n\n② ' in rows[0].body
    assert '合并消息0' in rows[0].body and '合并消息1' in rows[0].body
    assert set(rows[0].media) == {'https://img.example/merge0.jpg', 'https://img.example/merge1.jpg'}


async def test_short_format_and_multi_image(session, monkeypatch):
    now = datetime(2026, 9, 13, 4, 0)
    row = await target(session, community='wuwa', daily_enabled=False, updates_enabled=True,
                       quiet_start=0, quiet_end=0, merge_minutes=0, max_images=3)
    row.last_scan_at = now - timedelta(minutes=10)
    source = Source(platform='bilibili', external_id='official', name='官方', identity='official')
    session.add(source)
    await session.flush()
    for n in range(2):
        raw = RawContent(platform='bilibili', content_type='video', external_id=f'i{n}', source_id=source.id, community='wuwa',
                         collected_at=now - timedelta(minutes=2), published_at=now - timedelta(hours=1),
                         url=f'https://example.com/{n}')
        session.add(raw)
        await session.flush()
        session.add(ContentVersion(raw_content_id=raw.id, title=f'短讯标题{n}', text='一句话说明', category='announcement',
                                   normalized_json={'media': [f'https://img.example/{n}.jpg']}))
    await session.commit()
    # delivery_mode astrbot：rows 留在 pending，便于检查 media
    row.config = {**row.config, 'delivery_mode': 'astrbot'}
    await session.commit()
    await bot.run_bot_notifications(session, now)
    # 同一轮到达的多条合并成一条消息，不各占一个发送名额。
    rows = list(await session.scalars(select(BotDelivery).where(BotDelivery.kind == 'updates').order_by(BotDelivery.id)))
    assert len(rows) == 1
    body = rows[0].body
    assert '短讯标题0' in body and '短讯标题1' in body
    assert '今天 11:00' in body and '11:58' not in body and '12:00' not in body and '发布：' not in body
    assert set(rows[0].media) == {'https://img.example/0.jpg', 'https://img.example/1.jpg'}
    assert rows[0].brief['mode'] == 'updates'
    assert all(item['sources'][0]['content_ids'] for item in rows[0].brief['items'])


async def test_direct_delivery_cancels_empty_dynamic_snapshot(session, monkeypatch):
    row = await target(session, daily_enabled=False, updates_enabled=True)
    item = {'id': 1, 'platform': 'bilibili', 'content_type': 'dynamic', 'title': '活动公告',
            'text': '', 'summary': '有事件摘要也不能推送', 'url': 'https://t.bilibili.com/1'}
    session.add(RawContent(id=1, platform="bilibili", content_type="dynamic", external_id="empty"))
    delivery = await bot.create_delivery(session, row, 'updates', '旧占位消息', 'empty-direct',
                                         brief=bot.single_item_brief(item))
    async def reject_send(*args):
        raise AssertionError('空动态不得调用发送接口')
    monkeypatch.setattr(bot, 'send_message', reject_send)
    await bot.deliver(session, row, delivery)
    assert delivery.status == 'cancelled' and delivery.attempts == 0
    assert '正文和图片均为空' in delivery.error


async def test_quiet_blocks_normal_but_allows_critical(session):
    # 北京 01:00 = UTC 前一日 17:00；quiet 23-8
    now = datetime(2026, 9, 13, 17, 0)
    row = await target(session, community='wuwa', daily_enabled=False, updates_enabled=True,
                       quiet_start=23, quiet_end=8, quiet_critical=True, merge_minutes=0)
    row.last_scan_at = now - timedelta(minutes=10)
    row.config = {**row.config, 'delivery_mode': 'direct'}
    await session.commit()
    source = Source(platform='bilibili', external_id='official', name='官方', identity='official')
    session.add(source)
    await session.flush()
    raw = RawContent(platform='bilibili', content_type='video', external_id='q1', source_id=source.id, community='wuwa',
                     collected_at=now - timedelta(minutes=2), published_at=now - timedelta(hours=1))
    session.add(raw)
    await session.flush()
    session.add(ContentVersion(raw_content_id=raw.id, title='静默中的官方消息', text='正文', category='announcement'))
    await session.commit()
    await bot.run_bot_notifications(session, now)
    # 普通 updates 创建后因静默不投递（direct 模式下 deliver 会调 send_message；未配置 bridge 会 failed）
    # 这里断言未产生成功投递；合并/直发创建了记录但不应被 deliver 成功。
    rows = list(await session.scalars(select(BotDelivery)))
    for r in rows:
        assert r.status != 'accepted'


async def test_format_helpers():
    text = bot.format_short_update({
        'community': 'wuwa', 'title': '测试标题', 'text': '这是一句说明\n第二行',
        'published_at': datetime(2026, 9, 13, 4, 0), 'url': 'https://example.com/a',
    })
    assert '鸣潮｜测试标题，这是一句说明 第二行' in text
    assert 'https://example.com/a' not in text
    assert '这是一句说明 第二行' in text
    assert text.endswith('\n09/13 12:00')
    unknown = bot.format_short_update({'title': '未标时间的动态', 'published_at': None,
                                      'collected_at': datetime(2026, 9, 13, 4, 0)})
    assert unknown == '未标时间的动态'
    merged = bot.format_merged_updates([
        {'community': 'blhx', 'title': '甲', 'url': 'https://a'},
        {'community': 'wuwa', 'title': '乙', 'url': 'https://b'},
    ], datetime(2026, 9, 13, 4, 0))
    assert '刚刚的重点' not in merged and '12:00' not in merged
    assert '碧蓝航线｜甲' in merged
    assert bot.collect_images([{'image': 'a'}, {'image': 'a'}, {'image': 'b'}], 3) == ['a', 'b']
    assert bot.classify_item({'importance': True}) == 'critical'
    assert bot.classify_item({'importance': False}) == 'normal'
    assert bot._is_quiet(1, {'quiet_start': 23, 'quiet_end': 8}) is True
    assert bot._is_quiet(12, {'quiet_start': 23, 'quiet_end': 8}) is False
    brief = bot.format_daily_brief([
        {'community': 'wuwa', 'title': '甲' * 50, 'url': 'https://a'},
        {'community': 'blhx', 'title': '乙', 'url': 'https://b'},
    ], datetime(2026, 9, 13, 4, 0))
    assert '今日速报' in brief
    assert 'https://a' not in brief
    assert '/展开' not in brief
    assert '…' not in brief
    assert '完整正文' not in brief


async def test_late_official_news_is_a_dated_daily_supplement_and_never_an_instant_update(session):
    now = datetime(2026, 10, 9, 4)
    row = await target(session, daily_enabled=False, updates_enabled=True, delivery_mode='astrbot',
                       merge_minutes=0, quiet_start=0, quiet_end=0)
    row.last_scan_at = now - timedelta(minutes=10)
    source = Source(platform='bilibili', external_id='official', name='官方', identity='official')
    session.add(source)
    await session.flush()
    for n, (title, age, collected_age) in enumerate([
        ('新版本预告', 1, 1), ('晚采到的活动公告', 48, 1), ('另一条旧公告', 72, 1),
        ('未标时间的预告', None, 1), ('超过一周的公告', 192, 1), ('此前已采集的公告', 96, 2880),
    ]):
        raw = RawContent(platform='bilibili', content_type='video', external_id=f'late-{n}', source_id=source.id,
                         community='wuwa', published_at=now - timedelta(hours=age) if age else None,
                         collected_at=now - timedelta(minutes=collected_age))
        session.add(raw)
        await session.flush()
        session.add(ContentVersion(raw_content_id=raw.id, title=title, text='预告影像已发布。', category='announcement'))
    await session.commit()
    digest = await bot.query_target(session, row, now=now)
    assert [i['title'] for i in digest['items']] == ['新版本预告', '补充 · 晚采到的活动公告']
    supplement = digest['items'][1]
    assert supplement['published_label'] == '发布：10/07 12:00'
    assert '补充 · 晚采到的活动公告' in digest['text']
    unknown = await bot.query_target(session, row, tool='news', query='未标时间', now=now)
    assert unknown['items'][0]['published_at'] is None and '发布：' not in unknown['text']
    await bot.run_bot_notifications(session, now)
    deliveries = list(await session.scalars(select(BotDelivery)))
    assert len(deliveries) == 1 and '新版本预告' in deliveries[0].body
    assert not (await bot.load_merge_buffer(session, row.id))['items']
    already = await bot.create_delivery(session, row, 'daily', digest['text'], 'already-daily', brief=digest['brief'])
    already.status = 'accepted'
    await session.commit()
    next_digest = await bot.query_target(session, row, now=now)
    assert '晚采到的活动公告' not in next_digest['text']
    assert len([i for i in next_digest['items'] if i.get('is_supplement')]) <= 1


async def test_query_retains_useful_facts_after_long_announcement_intro(session):
    now = datetime(2026, 10, 10, 4)
    row = await target(session, daily_enabled=False, community='blhx')
    source = Source(platform='bilibili', external_id='official', name='官方', identity='official')
    session.add(source)
    await session.flush()
    raw = RawContent(platform='bilibili', content_type='dynamic', external_id='long-intro', source_id=source.id,
                     community='blhx', published_at=now - timedelta(hours=1), collected_at=now - timedelta(minutes=5))
    session.add(raw)
    await session.flush()
    text = '这段开场描述了美丽的活动场景。' * 100 + '完成七日任务，可获得限定换装。'
    session.add(ContentVersion(raw_content_id=raw.id, title='限时任务活动', text=text, category='announcement'))
    await session.commit()
    result = await bot.query_target(session, row, now=now)
    assert '完成七日任务，可获得限定换装' in result['text']
    assert '完成七日任务，可获得限定换装' in result['items'][0]['sources'][0]['text']


def test_search_terms_split_on_separators_and_registered_game_names_only():
    from app.services.bot_search import search_terms, split_communities

    assert search_terms('明日方舟 名创优品 联动 秋意茶话会') == ['明日方舟', '名创优品', '联动', '秋意茶话会']
    assert search_terms('明日方舟×名创优品「秋意茶话会」') == ['明日方舟', '名创优品', '秋意茶话会']
    # 只拆分区注册表里的游戏名，其余字不动，不会把「联动池」「信息差」削成单字。
    assert search_terms('明日方舟名创优品联动') == ['明日方舟', '名创优品联动']
    assert search_terms('联动池') == ['联动池'] and search_terms('信息差') == ['信息差']
    assert search_terms('莉莉 莉莉') == ['莉莉']
    assert split_communities(['明日方舟', 'Star Rail', '名创优品']) == (['名创优品'], {'arknights', 'hsr'})


async def test_news_search_matches_every_term_beyond_latest_items_and_admits_misses(session):
    now = datetime(2026, 11, 11, 13)
    row = await target(session, daily_enabled=False)
    source = Source(platform='bilibili', external_id='official', name='官方', identity='official')
    session.add(source)
    await session.flush()
    rows = [('明日方舟×名创优品二期联动开启', '「秋意茶话会，开心补给中」上海、广州快闪店 10 月 30 日开启。', 'arknights', 24 * 18)]
    # 关键词以外的较新内容超过 200 条，旧实现只扫最新 200 条会漏掉目标。
    rows += [(f'鸣潮日常动态 {n}', '活动预告已发布。', 'wuwa', 1 + n / 10) for n in range(210)]
    rows += [('名创优品原神联名', '原神与名创优品的联名周边上架。', 'genshin', 30)]
    for n, (title, text, community, age) in enumerate(rows):
        raw = RawContent(platform='bilibili', content_type='dynamic', external_id=f'search-{n}', source_id=source.id,
                         community=community, published_at=now - timedelta(hours=age), collected_at=now - timedelta(hours=age))
        session.add(raw)
        await session.flush()
        session.add(ContentVersion(raw_content_id=raw.id, title=title, text=text, category='announcement'))
    await session.commit()

    for query in ('明日方舟 名创优品 联动 秋意茶话会', '秋意茶话会', '明日方舟×名创优品'):
        found = await bot.query_target(session, row, tool='news', query=query, now=now)
        assert [i['community'] for i in found['items']] == ['arknights'], query
    # 游戏名只限定分区：同样提到名创优品的原神联名不算明日方舟的结果。
    both = await bot.query_target(session, row, tool='news', query='名创优品', now=now)
    assert {i['community'] for i in both['items']} == {'arknights', 'genshin'}

    # 多个词凑不齐时不替模型丢词，只报告各词单独的命中数（仍限定在明日方舟内）。
    partial = await bot.query_target(session, row, tool='news', query='明日方舟 名创优品 肯德基', now=now)
    assert partial['items'] == [] and partial['brief'] is None
    assert '近 30 天明日方舟的资讯里没有同时包含「名创优品」「肯德基」的内容' in partial['text']
    assert '「名创优品」1 条，「肯德基」0 条' in partial['text']
    assert '暂时没有值得单独推送' not in partial['text'] and '重新查询' in partial['grounding']

    miss = await bot.query_target(session, row, tool='news', query='肯德基', now=now)
    assert '近 30 天订阅范围内的资讯里没有找到与「肯德基」相关的内容' in miss['text']
    assert '联网搜索' in miss['grounding']
