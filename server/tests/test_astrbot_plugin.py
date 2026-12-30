"""验证发送结果不明时不重发，以及工具操作者始终取自真实事件。"""
import importlib.util
import asyncio
import copy
import json
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import yaml

# 仓库入口借 __package__ 让相对导入落到 integrations 目录，Python 对此给出弃用提示。
pytestmark = pytest.mark.filterwarnings('ignore:__package__ != __spec__.parent:DeprecationWarning')


@pytest.fixture(params=['integrations/astrbot_plugin_anisignal/main.py'],
                ids=['standalone'])
def plugin(monkeypatch, request):
    class SavedConfig(dict):
        def save_config(self):
            self.saved = copy.deepcopy(dict(self))

    def module(name, **attrs):
        obj = ModuleType(name)
        obj.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, obj)
        return obj

    def decorator(*args, **kwargs):
        return lambda fn: fn

    class TextPart:
        """与 AstrBot 4.28.2+ 相同：mark_as_temp 标记仅本次请求使用、不写入会话历史。"""
        def __init__(self, text):
            self.text, self.temp = text, False

        def mark_as_temp(self):
            self.temp = True
            return self

    class Chain:
        def __init__(self):
            self.images = []
            self.parts = []
            self.image_url = None

        def message(self, text):
            self.text = text
            self.parts.append(('text', text))
            return self

        def url_image(self, url):
            self.image_url = url
            self.images.append(url)
            self.parts.append(('image', url))
            return self

        def file_image(self, path):
            self.image_url = path
            self.images.append(path)
            self.parts.append(('image', path))
            return self

    module('aiohttp', ClientError=ConnectionError)
    module('astrbot')
    module('astrbot.api', llm_tool=decorator,
        logger=SimpleNamespace(warning=lambda *a: None, info=lambda *a: None))
    module('astrbot.api.event', AstrMessageEvent=object,
        filter=SimpleNamespace(command=decorator, regex=decorator, on_llm_request=decorator, on_llm_response=decorator, event_message_type=decorator,
            on_decorating_result=decorator, after_message_sent=decorator,
            EventMessageType=SimpleNamespace(ALL='all')))
    module('astrbot.api.star', Context=object, Star=object, register=decorator)
    module('astrbot.api.message_components', Face=type('Face', (), {}),
        At=type('At', (), {'__init__': lambda self, qq=None: setattr(self, 'qq', qq)}),
        Reply=type('Reply', (), {'__init__': lambda self, sender_id=None: setattr(self, 'sender_id', sender_id)}),
        Plain=type('Plain', (), {'__init__': lambda self, text=None: setattr(self, 'text', text or '')}))
    module('astrbot.core')
    module('astrbot.core.agent')
    module('astrbot.core.agent.message', TextPart=TextPart)
    module('astrbot.core.provider')
    module('astrbot.core.provider.entities', ProviderRequest=object)
    module('astrbot.core.message')
    module('astrbot.core.message.message_event_result', MessageChain=Chain)
    path = Path(__file__).parents[2] / request.param
    # 与 AstrBot 相同：插件目录是包，入口以 __import__(..., fromlist=['main']) 导入。
    package = ModuleType('plugin_under_test')
    package.__path__ = [str(path.parent)]
    monkeypatch.setitem(sys.modules, package.__name__, package)
    request.addfinalizer(lambda: [sys.modules.pop(name) for name in list(sys.modules)
                                  if name.startswith('plugin_under_test.')])
    mod = __import__('plugin_under_test.main', fromlist=['main'])
    obj = mod.AniSignalPlugin.__new__(mod.AniSignalPlugin)
    obj.api = AsyncMock(return_value={'ok':True})
    obj.render_delivery = AsyncMock(side_effect=lambda row: mod.render_notification(row, {}, '人格播报'))
    obj.pending_ack = None
    obj.config = SavedConfig()
    obj.configuration_lock = asyncio.Lock()
    obj.configuration_ready = True
    obj.configuration_dirty = False
    obj.targets = {}
    obj.last_activity = {}
    obj.last_briefs = {}
    obj.recent_intros = {}
    obj.context = SimpleNamespace(get_platform_inst=lambda p: None, send_message=AsyncMock(return_value=True),
        conversation_manager=SimpleNamespace(
            get_curr_conversation_id=AsyncMock(return_value='cid-1'),
            new_conversation=AsyncMock(return_value='new-cid'),
            get_conversation=AsyncMock(return_value=SimpleNamespace(persona_id=None)),
            add_message_pair=AsyncMock()))
    return obj


def test_plugin_source_lists_the_current_release():
    """AstrBot 按插件源中的版本号提示更新，发布新版本时要同步。

    不提供 -md5.json：AstrBot 取不到 md5 时每次都重新读取插件源；md5 文件一旦漏改，反而会一直用旧缓存。
    """
    standalone = Path(__file__).parents[2] / 'integrations/astrbot_plugin_anisignal'
    meta = yaml.safe_load((standalone / 'metadata.yaml').read_text(encoding='utf-8'))
    registry = json.loads((standalone / 'astrbot-plugin-source.json').read_text(encoding='utf-8'))
    entries = {key: value for key, value in registry.items() if key != '$meta'}
    assert list(entries) == [f"{meta['author']}/{meta['name']}"]
    entry = next(iter(entries.values()))
    assert (entry['name'], entry['repo']) == (meta['name'], meta['repo'])
    assert entry['version'] == meta['version'].removeprefix('v'), '发布新版本时同步插件源中的 version'
    assert not (standalone / 'astrbot-plugin-source-md5.json').exists()


def implementation(plugin, name):
    """插件实现目录中的模块；仓库安装时它们位于 integrations/astrbot_plugin_anisignal。"""
    return importlib.import_module(f"{sys.modules[plugin.__class__.__module__].__package__}.{name}")


def test_plugin_entry_runs_once_under_astrbot_import(plugin):
    """入口被当作包时，fromlist 会再执行一遍实现，注册出没有实例的重复命令和工具。"""
    assert plugin.__class__.__module__ == 'plugin_under_test.main'
    assert 'plugin_under_test.main.main' not in sys.modules
    assert not hasattr(sys.modules['plugin_under_test.main'], '__path__')
    assert implementation(plugin, 'configuration').__file__.endswith(
        str(Path('integrations', 'astrbot_plugin_anisignal', 'configuration.py')))


def delivery():
    return {'id':1,'umo':'qq:FriendMessage:self','receipt':'lease','body':'原始资料'}


async def test_successful_send_with_lost_ack_is_only_acknowledged_again(plugin):
    plugin.api.side_effect = ConnectionError('offline')
    with pytest.raises(ConnectionError):
        await plugin.send_delivery(delivery())
    assert plugin.context.send_message.await_count == 1
    assert plugin.pending_ack[1]['status'] == 'accepted'
    plugin.api.side_effect = None
    await plugin.api(*plugin.pending_ack)
    assert plugin.context.send_message.await_count == 1


async def test_existing_sessions_are_imported_once_and_saved_before_sync(plugin):
    row = {'name': '已有会话', 'umo': 'qq:GroupMessage:existing', 'enabled': True,
           'community': 'wuwa', 'communities': None, 'daily_time': '09:15', 'keywords': ['角色']}
    plugin.configuration_ready = False
    plugin.api.side_effect = [{'targets': [row]}, {'targets': [row]}, {'targets': [row]}]
    await plugin.synchronize_configuration()
    assert plugin.config.saved['configuration_imported'] is True
    imported = plugin.config.saved['targets'][0]
    assert imported['subscription']['communities'] == ['wuwa']
    assert imported['subscription']['keywords'] == ['角色']
    assert imported['subscription']['scope_mode'] == 'legacy'
    assert imported['subscription']['inherit_preferences'] is False
    assert not imported['subscription']['channel_wuwa']
    assert imported['notifications']['daily_time'] == '09:15'
    assert plugin.configuration_ready and plugin.targets[row['umo']]['enabled']
    await plugin.synchronize_configuration()
    assert [call.args[0] for call in plugin.api.await_args_list] == ['/configuration'] * 3
    assert len(plugin.api.await_args_list[0].args) == 1
    assert all(len(call.args) == 2 for call in plugin.api.await_args_list[1:])
    plugin.context.send_message.assert_not_awaited()


async def test_clearing_plugin_targets_does_not_import_old_sessions_again(plugin):
    plugin.config.update(configuration_imported=True, targets=[])
    plugin.api.return_value = {'targets': []}
    await plugin.synchronize_configuration()
    assert plugin.api.await_count == 1 and plugin.api.call_args.args[1]['targets'] == []
    assert plugin.targets == {}


async def test_switching_user_token_clears_cached_briefs_and_shows_authenticated_account(plugin):
    plugin.config.update(configuration_imported=True, targets=[])
    plugin.identity = {'client_id': 'previous-account'}
    plugin.last_briefs = {'qq:FriendMessage:self': {'brief': {'items': [{'title': '旧账号资料'}]}}}
    plugin.api.return_value = {'targets': [], 'identity': {'client_id': 'new-account',
        'user': {'id': 5, 'display_name': 'tianyin231'}, 'legacy': False}}
    await plugin.synchronize_configuration()
    assert plugin.last_briefs == {} and plugin.identity['user']['id'] == 5
    current = SimpleNamespace(unified_msg_origin='qq:FriendMessage:self', get_sender_id=lambda: 'self', plain_result=lambda text: text)
    replies = [reply async for reply in plugin.session_info(current)]
    assert 'tianyin231' in replies[0] and '#5' in replies[0]


async def test_account_catalog_populates_choices_and_grouped_platform_selection_reaches_server(plugin):
    mod = sys.modules[plugin.__class__.__module__]
    path = Path(__file__).parents[2] / 'integrations/astrbot_plugin_anisignal/_conf_schema.json'
    plugin.config.schema = json.loads(path.read_text(encoding='utf-8'))
    target = mod.to_plugin_target({'name': '按平台定制', 'umo': 'qq:GroupMessage:g',
        'channels': ['wuwa:official:youtube'], 'inherit_preferences': True})
    target['subscription']['channel_wuwa'] = ['wuwa:official:bilibili']
    plugin.config.update(configuration_imported=True, targets=[target])
    plugin.api.return_value = {'targets': [], 'identity': {'user': {'id': 5, 'display_name': '我的账号'}},
        'catalog': {'channels': {'wuwa:official:bilibili': '鸣潮_官方_B'}, 'custom_presets': {},
                    'custom_feeds': [{'id': 10, 'name': '我的私有源', 'owned': True}]}}
    await plugin.synchronize_configuration()
    sent = plugin.api.call_args.args[1]['targets'][0]
    assert sent['channels'] == ['wuwa:official:bilibili']
    assert not any(key.startswith('channel_') for key in sent)
    items = plugin.config.schema['targets']['templates']['session']['items']
    assert items['subscription']['items']['custom_feed_ids']['options'] == [10]
    assert items['subscription']['items']['custom_feeds']['invisible'] is True
    assert '我的私有源' in str(items['notifications']['items']['daily_sources']['labels'])
    assert '我的账号' in plugin.config.schema['tools_key']['hint']


async def test_plugin_displays_server_quota_and_successful_sync(plugin):
    path = Path(__file__).parents[2] / 'integrations/astrbot_plugin_anisignal/_conf_schema.json'
    plugin.config.schema = json.loads(path.read_text(encoding='utf-8'))
    plugin.config.update(configuration_imported=True, targets=[])
    plugin.api.return_value = {'targets': [], 'identity': {'client_id': 'mine',
        'user': {'id': 5, 'display_name': '测试账号'}, 'quota': {
            'custom_feeds_used': 1, 'max_feeds': 3, 'min_interval_minutes': 60,
            'bot_clients_used': 1, 'max_bot_clients': 1, 'bot_targets_used': 2, 'max_bot_targets': 3,
            'notifications_used': 8, 'daily_notifications': 20}}}
    await plugin.synchronize_configuration()
    assert '今日通知 8/20' in plugin.config.schema['tools_key']['description']
    assert '启用会话 2/3' in plugin.config.schema['tools_key']['hint']
    assert '已同步' in plugin.config.schema['targets']['description']
    assert plugin.last_synced_at and not plugin.sync_error
    current = SimpleNamespace(unified_msg_origin='qq:FriendMessage:self', get_sender_id=lambda: 'self', plain_result=lambda text: text)
    result = [reply async for reply in plugin.session_info(current)]
    assert '自建监控 1/3' in result[0] and '今日通知 8/20' in result[0] and '上次同步' in result[0]


async def test_rejected_configuration_displays_error_and_last_accepted_server_state(plugin, monkeypatch):
    mod = sys.modules[plugin.__class__.__module__]
    path = Path(__file__).parents[2] / 'integrations/astrbot_plugin_anisignal/_conf_schema.json'
    plugin.config.schema = json.loads(path.read_text(encoding='utf-8'))
    plugin.config.update(configuration_imported=True, targets=[])
    row = {'name': '已接受会话', 'umo': 'qq:GroupMessage:existing', 'enabled': True}
    identity = {'client_id': 'mine', 'user': {'id': 5, 'display_name': '测试账号'}}
    plugin.api.side_effect = [ValueError('当前账号最多启用 3 个 Bot 会话'), {'targets': [row], 'identity': identity}]
    async def stop(_seconds):
        raise asyncio.CancelledError()
    monkeypatch.setattr(mod.asyncio, 'sleep', stop)
    with pytest.raises(asyncio.CancelledError):
        await plugin.refresh_targets()
    assert not plugin.configuration_ready
    assert plugin.targets[row['umo']]['name'] == '已接受会话'
    assert plugin.identity == identity
    assert '同步失败' in plugin.config.schema['targets']['description']
    assert '最多启用 3 个' in plugin.config.schema['targets']['hint']
    assert plugin.api.await_args_list[-1].args == ('/configuration',)


async def test_chat_subscription_changes_are_persisted_back_to_plugin_settings(plugin):
    mod = sys.modules[plugin.__class__.__module__]
    umo = 'telegram:GroupMessage:real'
    plugin.config.update(configuration_imported=True, targets=[mod.to_plugin_target({'name': '群聊', 'umo': umo})])
    changed = {'changed': True, 'communities': ['hsr'], 'keywords': ['角色'],
               'daily_enabled': True, 'daily_time': '09:30', 'updates_enabled': False}
    plugin.api.return_value = changed
    assert await plugin.actor_api(event(umo), '/subscription', action='community', value='hsr') == changed
    saved = plugin.config.saved['targets'][0]
    assert saved['subscription']['communities'] == ['hsr']
    assert saved['notifications']['daily_time'] == '09:30'
    plugin.context.send_message.assert_not_awaited()


async def test_failed_local_save_is_retried_before_claiming_configuration_ready(plugin):
    row = {'name': '已有会话', 'umo': 'qq:GroupMessage:existing', 'enabled': True}
    plugin.configuration_ready = False
    plugin.api.side_effect = [{'targets': [row]}, {'targets': [row]}]
    original_save = plugin.config.save_config
    def fail():
        raise PermissionError('readonly')
    plugin.config.save_config = fail
    with pytest.raises(PermissionError):
        await plugin.synchronize_configuration()
    assert not plugin.configuration_ready and plugin.configuration_dirty
    assert plugin.api.await_count == 1
    plugin.config.save_config = original_save
    await plugin.synchronize_configuration()
    assert plugin.configuration_ready and not plugin.configuration_dirty


def test_new_install_defaults_are_portable_and_mask_the_access_key():
    path = Path(__file__).parents[2] / 'integrations/astrbot_plugin_anisignal/_conf_schema.json'
    schema = json.loads(path.read_text(encoding='utf-8'))
    assert schema['tools_key']['secret'] is True
    assert schema['base_url']['default'] == 'https://anisignal.xyz'
    assert not any(key.startswith('cat_') or key == 'legacy_cat_behavior' for key in schema)
    assert 'card_font_path' in schema
    session=schema['targets']['templates']['session']['items']
    assert not {'ai_prompt','ai_provider_id'}.intersection(session['interaction']['items'])
    assert session['presentation']['items']['show_details_hint']['default'] is False
    notifications = session['notifications']['items']
    assert 'hourly_limit' not in notifications
    assert notifications['min_push_interval_minutes']['default'] == 0


def test_standalone_plugin_manifests_and_clean_repo_root(plugin):
    root = Path(__file__).parents[2]
    standalone = root / 'integrations/astrbot_plugin_anisignal'
    for legacy in ['main.py', 'metadata.yaml', '_conf_schema.json', 'logo.png', 'astrbot-plugin-source.json', 'views', '.astrbot-plugin']:
        assert not (root / legacy).exists(), f'根目录不应残留插件重复副本 {legacy}'
    for filename in ['metadata.yaml', '_conf_schema.json', 'logo.png', 'astrbot-plugin-source.json']:
        assert (standalone / filename).is_file()
    for folder in ['views', '.astrbot-plugin']:
        files = sorted(path.relative_to(standalone) for path in (standalone / folder).rglob('*') if path.is_file())
        assert files
    metadata = yaml.safe_load((standalone / 'metadata.yaml').read_text(encoding='utf-8'))
    assert metadata['version'] == 'v' + sys.modules[plugin.__class__.__module__].VERSION
    assert metadata['repo'] == 'https://github.com/tianyin231/AstrBot_Plugin_AniSignal'
    # 版本检查和设置页给出的插件源地址都要指向发布仓库，否则会读到停更仓库的版本号。
    raw = 'https://raw.githubusercontent.com/' + metadata['repo'].removeprefix('https://github.com/')
    assert sys.modules[plugin.__class__.__module__].LATEST_METADATA_URL == f'{raw}/HEAD/metadata.yaml'
    assert f'"{raw}/main/astrbot-plugin-source.json"' in (standalone / 'views/settings/app.js').read_text(encoding='utf-8')


def test_legacy_cleanup_keeps_connection_and_session_configuration(plugin):
    config = {'base_url':'http://example.test', 'tools_key':'test-key', 'targets':[{'umo':'qq:GroupMessage:g',
              'notifications':{'hourly_limit':2,'min_push_interval_minutes':15},
              'interaction':{'ai_prompt':'旧人格覆盖','ai_provider_id':'old-model','tools':['news']},
              'presentation':{'notification_template':'{content}'}}],
              'card_font_path':'/fonts/custom.ttf', 'legacy_cat_behavior':False, 'cat_reply_keywords':['猫']}
    clean = implementation(plugin, 'configuration').cleanup_legacy_configuration
    assert clean(config) is True
    assert config == {'base_url':'http://example.test', 'tools_key':'test-key',
                      'targets':[{'umo':'qq:GroupMessage:g','interaction':{'tools':['news']},
                                  'notifications':{'min_push_interval_minutes':15},
                                  'presentation':{'notification_template':'{content}'}}], 'card_font_path':'/fonts/custom.ttf'}
    assert clean(config) is False


@pytest.mark.parametrize('persona_id',['cat','catgirl','akashi','custom'])
async def test_unregistered_persona_history_and_media_are_untouched(plugin,persona_id):
    history=[{'role':'user','content':'原有聊天与图片'}]
    images=['file:///original.gif']
    req=SimpleNamespace(conversation=SimpleNamespace(persona_id=persona_id),system_prompt='原始人格',
                        contexts=history,image_urls=images,func_tool=None)
    await plugin.add_instructions(event('unregistered:GroupMessage:g'),req)
    assert req.system_prompt=='原始人格' and req.contexts is history and req.image_urls is images
    plugin.api.assert_not_awaited()


async def test_ordinary_chat_output_is_not_processed_by_anisignal(plugin):
    Plain = sys.modules['astrbot.api.message_components'].Plain
    Face = sys.modules['astrbot.api.message_components'].Face
    chain=[Plain('正常表情 😺 &&custom&&'),Face()]
    ev=event('qq:GroupMessage:g')
    ev.get_result=lambda:SimpleNamespace(is_llm_result=lambda:True,chain=chain)
    await plugin.strip_residual_emotion_markup(ev)
    assert chain[0].text=='正常表情 😺 &&custom&&' and len(chain)==2


async def test_model_failure_falls_back_to_original_and_timeout_is_unknown(plugin):
    plugin.render_delivery.side_effect = RuntimeError('model offline')
    plugin.context.send_message.side_effect = TimeoutError()
    await plugin.send_delivery(delivery())
    receipt = plugin.api.call_args.args[1]
    assert receipt['status'] == 'unknown' and receipt['rendered_body'] == '原始资料'
    assert 'TimeoutError' in receipt['error'] and '附图 0 张' in receipt['error']
    assert '准备' in receipt['error'] and 'model offline' not in receipt['error']
    assert plugin.context.send_message.await_count == 1


async def test_tool_identity_comes_from_message_not_arguments(plugin):
    event = SimpleNamespace(unified_msg_origin='qq:GroupMessage:real', get_sender_id=lambda:'real-user',
        message_obj=SimpleNamespace(message_id='real-message'))
    await plugin.reminder_tool(event, action='create', text='提醒', due_at='2026-10-01T08:00:00+08:00')
    payload = plugin.api.call_args.args[1]
    assert payload['umo'] == 'qq:GroupMessage:real' and payload['actor_id'] == 'real-user'
    assert payload['request_id'] == 'real-message'


async def test_failed_send_does_not_invent_success(plugin):
    plugin.context.send_message.return_value = False
    await plugin.send_delivery(delivery())
    assert plugin.api.call_args.args[1]['status'] == 'failed'


async def test_quota_429_is_distinguished_from_rate_limit_without_leaking_details(plugin):
    error = RuntimeError('account-private')
    error.status_code = 429
    error.body = {'error': {'message': 'account-private: insufficient balance'}}
    plugin.render_delivery.side_effect = error
    await plugin.send_delivery(delivery())
    receipt = plugin.api.call_args.args[1]
    assert receipt['status'] == 'accepted'
    assert receipt['error'] == '模型余额或额度不足，已使用原始资料'
    assert 'account-private' not in str(receipt)


def event(umo, targets=None):
    extras = {}
    return SimpleNamespace(unified_msg_origin=umo, get_sender_id=lambda: 'user',
        plain_result=lambda text: text, set_extra=extras.__setitem__, get_extra=lambda key: extras.get(key),
        request_llm=lambda **kwargs: SimpleNamespace(**kwargs),
        is_at_or_wake_command=True, stop_event=lambda: extras.__setitem__('stopped', True))


async def test_session_info_reports_registration_state(plugin):
    plugin.targets = {'qq:GroupMessage:real': {'name': '鸣潮群', 'enabled': True}}
    text = [r async for r in plugin.session_info(event('qq:GroupMessage:real'))][0]
    assert '注册为「鸣潮群」' in text and '已启用' in text

    plugin.targets['qq:GroupMessage:real']['enabled'] = False
    text = [r async for r in plugin.session_info(event('qq:GroupMessage:real'))][0]
    assert '已暂停' in text

    plugin.targets = {}
    text = [r async for r in plugin.session_info(event('qq:GroupMessage:other'))][0]
    assert '尚未注册' in text and 'qq:GroupMessage:other' in text


async def test_paused_session_does_not_activate_tools_or_provider(plugin):
    plugin.targets = {'qq:GroupMessage:paused': {'name': 'x', 'enabled': False, 'tools': ['digest'], 'provider_id': 'p'}}
    plugin.last_activity = {}
    paused = event('qq:GroupMessage:paused')
    assert plugin.session_target(paused) is None
    await plugin.track_activity(paused)
    plugin.targets['qq:GroupMessage:paused']['enabled'] = True
    assert plugin.session_target(paused) is not None


async def test_message_events_track_last_activity_per_session(plugin):
    plugin.targets = {}
    plugin.last_activity = {}
    await plugin.track_activity(event('qq:GroupMessage:g1'))
    await plugin.track_activity(event('qq:GroupMessage:g2'))
    assert set(plugin.last_activity) == {'qq:GroupMessage:g1', 'qq:GroupMessage:g2'}


async def test_delivery_cover_image_is_attached_to_chain(plugin):
    row = delivery()
    row['images'] = ['https://i0.hdslb.com/cover.jpg']
    await plugin.send_delivery(row)
    chain = plugin.context.send_message.call_args.args[1]
    assert chain.image_url == 'https://i0.hdslb.com/cover.jpg'

    row['images'] = []
    await plugin.send_delivery(row)
    chain = plugin.context.send_message.call_args.args[1]
    assert chain.image_url is None


async def test_accepted_broadcast_does_not_pollute_conversation_history(plugin):
    row = {**delivery(), 'brief': {'mode': 'daily', 'items': [{'title': '速报'}]}}
    await plugin.send_delivery(row)
    manager = plugin.context.conversation_manager
    manager.add_message_pair.assert_not_awaited()
    assert plugin.last_briefs[row['umo']]['delivery_id'] == row['id']
    receipt = plugin.api.call_args.args[1]
    assert receipt['status'] == 'accepted' and receipt['receipt'] == 'lease'


async def test_residual_emotion_markup_is_stripped_from_replies(plugin):
    Plain = sys.modules['astrbot.api.message_components'].Plain
    chain = [Plain('你好 &&reply&& 不错，&&happy&&')]
    ev = event('qq:GroupMessage:g')
    ev.set_extra('anisignal_reply', True)
    ev.get_result = lambda: SimpleNamespace(is_llm_result=lambda: True,
        get_plain_text=lambda: chain[0].text, chain=chain)
    await plugin.strip_residual_emotion_markup(ev)
    assert chain[0].text == '你好  不错，'

    chain = [Plain('正常回复没有标记')]
    ev.get_result = lambda: SimpleNamespace(is_llm_result=lambda: True,
        get_plain_text=lambda: chain[0].text, chain=chain)
    await plugin.strip_residual_emotion_markup(ev)
    assert chain[0].text == '正常回复没有标记'

    chain = [Plain('咪…  喵？\n呜—— &&confused&&')]
    ev.get_result = lambda: SimpleNamespace(is_llm_result=lambda: True,
        get_plain_text=lambda: chain[0].text, chain=chain)
    await plugin.strip_residual_emotion_markup(ev)
    assert chain[0].text == '咪…  喵？\n呜——'


async def test_raw_product_query_keeps_facts_for_followup(plugin):
    manager = plugin.context.conversation_manager
    manager.get_conversation.return_value = SimpleNamespace(persona_id='catgirl')
    ev = event('qq:FriendMessage:self')
    plugin.config['targets'] = [{'umo':ev.unified_msg_origin, 'presentation':{'reply_mode':'text'}}]
    body = '键盘：已出现3位独立用户到货证据。'
    replies = [reply async for reply in plugin.present_with_persona(ev, body, history_label='商品查询')]
    assert len(replies) == 1
    _, user_msg, assistant_msg = manager.add_message_pair.await_args.args
    assert user_msg['content'] == '（处理了商品查询）' and assistant_msg['content'] == body


async def test_notification_index_keeps_detail_reference_without_broadcast_body(plugin):
    umo = 'qq:FriendMessage:self'
    plugin.targets[umo] = {'enabled': True, 'tools': ['news']}
    plugin.api.return_value = {'recent_notifications': [{
        'id': 73, 'kind': 'updates', 'sent_at': '2026-10-09T15:00:00+08:00',
        'text': '完整播报正文不应反复注入' * 200,
        'brief': {'items': [{'title': '活动截止提醒', 'summary': '10月10日截止', 'community': 'wuwa'}]},
    }]}
    req = SimpleNamespace(conversation=SimpleNamespace(persona_id='catgirl'),
        system_prompt='猫娘', func_tool=None, extra_user_content_parts=[])
    await plugin.add_instructions(event(umo), req)
    [part] = req.extra_user_content_parts
    assert part.temp and '完整播报正文' not in part.text
    assert '"id": 73' in part.text and '10月10日截止' in part.text and '当前北京时间' in part.text
    assert 'anisignal_expand' in req.system_prompt and 'sent_at只是推送时间' in req.system_prompt
    # 时间和通知索引不进 system prompt，同一会话每次请求的 system prompt 完全相同，供应商缓存才能命中。
    assert '"id": 73' not in req.system_prompt and '2026' not in req.system_prompt
    plugin.api.return_value = {'recent_notifications': []}
    again = SimpleNamespace(conversation=req.conversation, system_prompt='猫娘', func_tool=None, extra_user_content_parts=[])
    await plugin.add_instructions(event(umo), again)
    assert again.system_prompt == req.system_prompt and len(again.extra_user_content_parts) == 1


async def test_notification_keeps_original_persona_actions_emoji_and_length(plugin):
    plugin._resolve_persona = AsyncMock(return_value=('model', '自定义会话人格', 'any-persona'))
    intro = '（放下手里的书）这份消息里有你一直关注的进展，我也一起看看。🙂'
    plugin.context.llm_generate = AsyncMock(return_value=SimpleNamespace(completion_text=intro))
    row = delivery()
    assert (await type(plugin).render_delivery(plugin, row)).text == intro+'\n\n'+row['body']
    prompt = plugin.context.llm_generate.await_args.kwargs['system_prompt']
    assert prompt.startswith('自定义会话人格') and '最多24字' not in prompt


async def test_notification_intro_is_one_short_line_and_varies_from_recent_ones(plugin):
    plugin._resolve_persona = AsyncMock(return_value=('model', '软糯小猫娘', 'catgirl'))
    retold = ('猫猫刚扒拉到一条快讯！' + '法美英等八国政府和OpenAI、Anthropic这些AI巨头在巴黎签了安全呼吁，'
              '说要建立模型关停机制还要独立审计，不过暂时不具备强制力哦。')
    plugin.context.llm_generate = AsyncMock(return_value=SimpleNamespace(completion_text=retold))
    row = delivery()
    assert (await type(plugin).render_delivery(plugin, row)).text == '猫猫刚扒拉到一条快讯！\n\n' + row['body']
    first = plugin.context.llm_generate.await_args.kwargs
    assert '不要复述正文' in first['system_prompt'] and '最近几次的开场' not in first['prompt']
    # 插件不替人格设定身份、语气或口吻偏好，也不禁用人格口头禅/动作。
    assert all(word not in first['system_prompt'] for word in ('群友', '30个字', '挖苦', '泼冷水', '催促', '简短自然'))
    plugin.context.llm_generate.return_value = SimpleNamespace(completion_text='这下维护前得赶紧收菜了。')
    await type(plugin).render_delivery(plugin, row)
    second = plugin.context.llm_generate.await_args.kwargs
    assert '最近几次的开场' in second['prompt'] and '猫猫刚扒拉到一条快讯！' in second['prompt']
    assert '口头禅' not in second['prompt'] and '[NO_REPLY]' in second['prompt']
    # 时间和近期开场都在 prompt 里，同一会话的 system prompt 不随每次推送变化。
    assert second['system_prompt'] == first['system_prompt'] and '当前北京时间' in second['prompt']
    plugin.context.llm_generate.return_value = SimpleNamespace(completion_text='哇' * 80)
    assert (await type(plugin).render_delivery(plugin, row)).text == row['body']


async def test_notification_intro_trim_works_for_any_language_and_respects_session_length(plugin):
    plugin._resolve_persona = AsyncMock(return_value=('model', 'An English-speaking persona.', 'en'))
    row = delivery()
    english = 'Oh nice, the maintenance window got moved up a bit, so plan your dailies early!'
    plugin.context.llm_generate = AsyncMock(return_value=SimpleNamespace(completion_text=english))
    assert (await type(plugin).render_delivery(plugin, row)).text == english + '\n\n' + row['body']
    retold = ('Heads up, folks. The event ends on October 10 at 04:00 and the rewards include '
              'a new outfit, 1600 currency and several upgrade materials for everyone who joins.')
    plugin.context.llm_generate.return_value = SimpleNamespace(completion_text=retold)
    assert (await type(plugin).render_delivery(plugin, row)).text == 'Heads up, folks.\n\n' + row['body']
    # 会话写了自己的篇幅要求时，插件不再用默认长度截掉人格的话。
    plugin.config['targets'] = [{'umo': row['umo'], 'presentation': {'instructions': '开场可以写两三句，带点分析'}}]
    assert (await type(plugin).render_delivery(plugin, row)).text == retold + '\n\n' + row['body']
    assert '篇幅以此为准' in plugin.context.llm_generate.await_args.kwargs['system_prompt']


@pytest.mark.parametrize('conversation_persona',[None,'previous-persona'])
async def test_notifications_resolve_native_session_rules_on_every_call(plugin,conversation_persona):
    manager=plugin.context.conversation_manager
    manager.get_conversation.return_value=SimpleNamespace(persona_id=conversation_persona)
    resolver=AsyncMock(side_effect=[('session-rule',{'prompt':'当前原生人格'},None,False),
                                    ('new-selection',{'prompt':'切换后的原生人格'},None,False)])
    plugin.context.persona_manager=SimpleNamespace(resolve_selected_persona=resolver)
    plugin.context.get_config=lambda umo:{'provider_settings':{}}
    plugin.context.get_current_chat_provider_id=AsyncMock(return_value='native-model')
    assert await plugin._resolve_persona('qq:FriendMessage:self')==('native-model','当前原生人格','session-rule')
    assert await plugin._resolve_persona('qq:FriendMessage:self')==('native-model','切换后的原生人格','new-selection')
    assert resolver.await_args.kwargs['conversation_persona_id']==conversation_persona
    assert resolver.await_args.kwargs['umo']=='qq:FriendMessage:self'
    manager.new_conversation.assert_not_awaited()


async def test_notifications_resolve_persona_with_astrbot_430_signature(plugin):
    calls = []

    async def resolver(*, umo, platform_name):
        calls.append((umo, platform_name))
        return ('catgirl', {'prompt': 'v4.30 原生人格'}, False)

    plugin.context.get_platform_inst = lambda _: SimpleNamespace(meta=lambda: SimpleNamespace(name='aiocqhttp'))
    plugin.context.persona_manager = SimpleNamespace(resolve_selected_persona=resolver)
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value='native-model')
    assert await plugin._resolve_persona('qq:GroupMessage:123') == ('native-model', 'v4.30 原生人格', 'catgirl')
    assert calls == [('qq:GroupMessage:123', 'aiocqhttp')]
    plugin.context.conversation_manager.get_curr_conversation_id.assert_not_awaited()


async def test_notifications_resolve_persona_falls_back_on_typeerror_wrapper(plugin):
    async def strict_resolver(*, umo, platform_name):
        return ('catgirl', {'prompt': '包装器回退人格'}, False)

    async def wrapped(**kwargs):
        return await strict_resolver(**kwargs)

    plugin.context.persona_manager = SimpleNamespace(resolve_selected_persona=wrapped)
    plugin.context.get_config = lambda umo: {'provider_settings': {}}
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value='native-model')
    assert await plugin._resolve_persona('qq:FriendMessage:self') == ('native-model', '包装器回退人格', 'catgirl')


async def test_notifications_do_not_retry_internal_persona_typeerror(plugin):
    resolver = AsyncMock(side_effect=TypeError('internal persona error'))
    plugin.context.persona_manager = SimpleNamespace(resolve_selected_persona=resolver)
    plugin.context.get_config = lambda umo: {'provider_settings': {}}

    with pytest.raises(TypeError, match='internal persona error'):
        await plugin._resolve_persona('qq:FriendMessage:self')

    resolver.assert_awaited_once()


async def test_omitting_intro_skips_persona_generation_and_follows_template(plugin):
    plugin._resolve_persona=AsyncMock()
    plugin.context.llm_generate=AsyncMock()
    row=delivery()
    plugin.config['targets']=[{'umo':row['umo'],'presentation':{'notification_template':'{body}'}}]
    assert (await type(plugin).render_delivery(plugin,row)).text=='原始资料'
    plugin._resolve_persona.assert_not_awaited()
    plugin.context.llm_generate.assert_not_awaited()


async def test_daily_card_hint_is_controlled_by_the_same_plugin_option(plugin,monkeypatch):
    render=Mock(return_value='/tmp/brief.png')
    monkeypatch.setattr(implementation(plugin, 'card'),'render_brief_card',render)
    umo='qq:FriendMessage:self'
    options={}
    plugin.config['targets']=[{'umo':umo,'presentation':options}]
    brief={'mode':'daily','items':[{'title':'消息','summary':'摘要','sources':[{'text':'有来源正文的完整消息'}]}]}
    await plugin.send_brief_message(umo,'摘要',brief,body='摘要')
    assert render.call_args.args[3]==''
    options['show_details_hint']=True
    await plugin.send_brief_message(umo,'摘要',brief,body='摘要')
    assert render.call_args.args[3]=='查看详情：/展开 1'


@pytest.mark.parametrize('kind', ['updates', 'critical', 'calendar', 'reminder'])
async def test_all_notification_kinds_follow_the_current_persona(plugin, kind):
    plugin._resolve_persona = AsyncMock(return_value=('current-model', '原有人格', 'custom'))
    plugin.context.llm_generate = AsyncMock(return_value=SimpleNamespace(completion_text='你的提醒到啦。'))
    row = {**delivery(), 'kind': kind, 'body': '09/30 10:00 维护开始\n原公告链接'}
    assert (await type(plugin).render_delivery(plugin, row)).text == '你的提醒到啦。\n\n'+row['body']
    assert plugin.context.llm_generate.await_args.kwargs['chat_provider_id']=='current-model'


@pytest.mark.parametrize('persona_id,prompt', [
    ('cat', '自定义纯猫语人格'), ('', '你扮演一只在群里生活的小猫。只通过猫叫回应。'),
])
async def test_notification_does_not_special_case_persona_names(plugin, persona_id, prompt):
    plugin._resolve_persona = AsyncMock(return_value=('model', prompt, persona_id))
    plugin.context.llm_generate = AsyncMock(return_value=SimpleNamespace(completion_text='喵。'))
    row = {**delivery(), 'kind': 'daily'}
    assert (await type(plugin).render_delivery(plugin, row)).text == '喵。\n\n'+row['body']
    assert plugin.context.llm_generate.await_args.kwargs['system_prompt'].startswith(prompt)


@pytest.mark.parametrize('reaction', [
    '', '</p><p>', '&lt;/p&gt;&lt;p&gt;', '[NO_REPLY]', '||meme_start||happy||meme_end||',
])
async def test_notification_drops_only_empty_or_control_output(plugin, reaction):
    plugin._resolve_persona = AsyncMock(return_value=('model', '软糯小猫娘', 'catgirl'))
    plugin.context.llm_generate = AsyncMock(return_value=SimpleNamespace(completion_text=reaction))
    row = delivery()
    assert (await type(plugin).render_delivery(plugin, row)).text == row['body']


async def test_notification_reaction_uses_snapshot_and_keeps_verified_body_unchanged(plugin):
    plugin._resolve_persona = AsyncMock(return_value=('model', '软糯小猫娘', 'catgirl'))
    plugin.context.llm_generate = AsyncMock(return_value=SimpleNamespace(
        completion_text='</p><p>尾巴上的灯还会跟着节奏亮呀。&happy&</p>'))
    body = '灯会新预告\n09/30 20:00 公布完整演出。\n想细看，发 /展开 1'
    row = {**delivery(), 'body': body, 'kind': 'daily', 'brief': {'items': [{
        'title': '灯会新预告', 'summary': '公开演出片段。', 'sources': [{
            'title': '灯会演出预告', 'source': '官方账号',
            'text': '<p>角色尾巴上的灯会随着音乐节奏点亮。</p>' + '背景资料' * 200,
        }],
    }]}}
    result = (await type(plugin).render_delivery(plugin, row)).text
    assert result == '尾巴上的灯还会跟着节奏亮呀。\n\n' + body
    kwargs = plugin.context.llm_generate.await_args.kwargs
    assert kwargs['system_prompt'].startswith('软糯小猫娘')
    snapshot = json.loads(kwargs['prompt'].split('对应来源快照（仅供理解）：\n', 1)[1])
    excerpt = snapshot[0]['sources'][0]['excerpt']
    assert '尾巴上的灯会随着音乐节奏点亮' in excerpt and len(excerpt) == 350
    assert '<p>' not in excerpt
    assert row['body'] == body and row['brief']['items'][0]['sources'][0]['text'].startswith('<p>')


@pytest.mark.parametrize('count', [1, 3])
async def test_daily_card_does_not_repeat_expansion_hint_in_caption(plugin, monkeypatch, count):
    card = implementation(plugin, 'card')
    monkeypatch.setattr(card, 'render_brief_card', lambda brief, path, font, hint: path)
    brief = {'mode': 'daily', 'items': [{'title': '动态', 'summary': '具体变化'}] * count}
    sent, text = await plugin.send_brief_message('qq:FriendMessage:self', '短反应\n\n正文', brief, body='正文')
    assert sent and text == '短反应'
    chain = plugin.context.send_message.await_args.args[1]
    assert chain.image_url.endswith('brief.png')
    plugin.context.send_message.assert_awaited_once()


async def test_daily_card_can_be_sent_without_a_forced_caption(plugin, monkeypatch):
    card = implementation(plugin, 'card')
    monkeypatch.setattr(card, 'render_brief_card', lambda brief, path, font, hint: path)
    brief = {'mode': 'daily', 'items': [{'title': '动态', 'summary': '具体变化'}]}
    sent, text = await plugin.send_brief_message('qq:FriendMessage:self', '正文', brief, body='正文')
    assert sent and text == ''
    chain = plugin.context.send_message.await_args.args[1]
    assert chain.image_url.endswith('brief.png') and not getattr(chain, 'text', '')
    plugin.context.send_message.assert_awaited_once()


async def test_original_notification_mode_skips_the_model_and_is_per_session(plugin):
    plugin._resolve_persona = AsyncMock()
    row = {**delivery(), 'kind': 'manual', 'brief': {'mode': 'updates'}, 'body': '鸣潮先约电台深夜频道更新啦。'}
    plugin.config['targets'] = [{'umo':row['umo'], 'presentation':{'notification_style':'original'}}]
    assert (await type(plugin).render_delivery(plugin, row)).text == row['body']
    plugin._resolve_persona.assert_not_awaited()
    assert plugin.presentation('other:GroupMessage:g') == {}


async def test_default_query_uses_native_conversation_without_replacing_its_persona(plugin):
    ev=event('qq:GroupMessage:g')
    ev.get_message_str=lambda:'/资讯 请用两段介绍'
    plugin.targets[ev.unified_msg_origin]={'enabled':True,'tools':['news'], 'instructions':'分为两段'}
    plugin.config['targets']=[{'umo':ev.unified_msg_origin,'presentation':{'instructions':'分为两段'}}]
    replies=[r async for r in plugin.present_brief(ev,{'text':'已核验的资料与来源'},'news')]
    request=replies[0]
    conversation=await plugin.context.conversation_manager.get_conversation('qq:GroupMessage:g','cid-1')
    assert request.conversation is conversation
    assert '已核验的资料与来源' in request.prompt and '分为两段' in request.prompt
    assert not hasattr(request,'system_prompt')
    plugin.context.send_message.assert_not_awaited()
    plugin.context.conversation_manager.add_message_pair.assert_not_awaited()


async def test_default_plugin_does_not_override_normal_chat_or_model(plugin):
    class Tools(list):
        def remove_tool(self,name):
            if name in self:self.remove(name)
    umo='qq:GroupMessage:g'
    plugin.targets[umo]={'enabled':True,'tools':['news'],'provider_id':'old-override','instructions':'旧的固定角色'}
    plugin.context.get_config=lambda **kwargs: {'provider_ltm_settings':{'active_reply':{'enable':True}}}
    ev=event(umo)
    await plugin.track_activity(ev)
    assert ev.get_extra('selected_provider') is None
    history=[{'role':'user','content':'原有聊天'}]
    req=SimpleNamespace(conversation=SimpleNamespace(persona_id='catgirl'),system_prompt='原有自定义人格',
                        contexts=history,func_tool=Tools(['web_search','anisignal_query','anisignal_reminder']),
                        extra_user_content_parts=[])
    await plugin.add_instructions(ev,req)
    assert req.system_prompt.startswith('原有自定义人格') and '旧的固定角色' not in req.system_prompt
    assert '不顺带建议' not in req.system_prompt and req.contexts is history
    assert '站点身份' not in req.system_prompt and '产品名 AniSignal' not in req.system_prompt
    assert 'web_search' in req.func_tool and ev.get_extra('anisignal_cat_chat') is None


async def test_notification_template_does_not_silently_restore_omitted_parts(plugin):
    row=delivery()
    plugin._resolve_persona=AsyncMock(return_value=('model','原人格','custom'))
    plugin.context.llm_generate=AsyncMock(return_value=SimpleNamespace(completion_text='自然引导语'))
    options={'notification_template':'【订阅消息】\n{body}\n---\n{intro}'}
    plugin.config['targets']=[{'umo':row['umo'],'presentation':options}]
    assert (await type(plugin).render_delivery(plugin,row)).text=='【订阅消息】\n原始资料\n---\n自然引导语'
    options['notification_template']='{intro}'
    assert (await type(plugin).render_delivery(plugin,row)).text=='自然引导语'
    options.update(notification_style='original', notification_template='【原文】\n{body}')
    plugin.context.llm_generate.reset_mock()
    assert (await type(plugin).render_delivery(plugin,row)).text=='【原文】\n原始资料'
    plugin.context.llm_generate.assert_not_awaited()


async def test_text_notification_does_not_render_daily_card(plugin,monkeypatch):
    card=implementation(plugin, 'card')
    render=Mock()
    monkeypatch.setattr(card,'render_brief_card',render)
    plugin.config['targets']=[{'umo':delivery()['umo'],'presentation':{'notification_format':'text'}}]
    await plugin.send_brief_message(delivery()['umo'],'完整文字',{'mode':'daily','items':[{'title':'消息'}]})
    render.assert_not_called()
    chain=plugin.context.send_message.await_args.args[1]
    assert chain.text=='完整文字' and chain.image_url is None


async def test_structured_notification_sends_real_image_in_template_order_without_card(plugin,monkeypatch):
    card=implementation(plugin, 'card')
    render=Mock()
    monkeypatch.setattr(card,'render_brief_card',render)
    row={**delivery(),'images':['https://example.test/cover.jpg'],'brief':{'mode':'daily','items':[
        {'title':'真实标题','sources':[{'text':'来源原文','published_at':'2026-10-25T04:00:00Z'}]}]}}
    plugin.config['targets']=[{'umo':row['umo'],'presentation':{'notification_style':'original',
        'notification_template':'{title}\n{content}\n{images}\n发布：{time}'}}]
    plugin.render_delivery=type(plugin).render_delivery.__get__(plugin)
    await plugin.send_delivery(row)
    chain=plugin.context.send_message.await_args.args[1]
    assert chain.parts==[('text','真实标题\n来源原文\n'),('image','https://example.test/cover.jpg'),
                         ('text','\n发布：2026-10-25 12:00')]
    render.assert_not_called()
    plugin.context.send_message.assert_awaited_once()
    assert plugin.api.await_args.args[1]['status']=='accepted'


async def test_structured_notification_without_images_placeholder_does_not_attach_covers(plugin):
    row={**delivery(),'images':['https://example.test/cover.jpg']}
    plugin.config['targets']=[{'umo':row['umo'],'presentation':{'notification_style':'original','notification_template':'{content}'}}]
    plugin.render_delivery=type(plugin).render_delivery.__get__(plugin)
    await plugin.send_delivery(row)
    assert plugin.context.send_message.await_args.args[1].images==[]


async def test_image_send_has_bounded_extra_time(plugin, monkeypatch):
    import asyncio

    deadlines = []

    async def record_send(awaitable, timeout):
        deadlines.append(timeout)
        return await awaitable

    monkeypatch.setattr(asyncio, "wait_for", record_send)
    for count in (0, 1, 9):
        await plugin.send_brief_message(delivery()["umo"], "动态", images=["cover"] * count, max_images=9)
    assert deadlines == [25, 50, 90]


async def test_structured_send_error_never_sends_a_second_fallback(plugin):
    row={**delivery(),'images':['https://example.test/cover.jpg']}
    plugin.config['targets']=[{'umo':row['umo'],'presentation':{'notification_style':'original','notification_template':'{content}\n{images}'}}]
    plugin.render_delivery=type(plugin).render_delivery.__get__(plugin)
    plugin.context.send_message.side_effect=TimeoutError()
    await plugin.send_delivery(row)
    plugin.context.send_message.assert_awaited_once()
    assert plugin.api.await_args.args[1]['status']=='unknown'
    assert '附图 1 张' in plugin.api.await_args.args[1]['error']


async def test_card_send_error_does_not_send_a_second_text_message(plugin, monkeypatch):
    card = implementation(plugin, 'card')
    monkeypatch.setattr(card, 'render_brief_card', lambda brief, path, font, hint: path)
    plugin.context.send_message.side_effect = TimeoutError()
    row = {**delivery(), 'brief': {'mode': 'daily', 'items': [{'title': '动态'}]}}
    await plugin.send_delivery(row)
    plugin.context.send_message.assert_awaited_once()
    assert plugin.api.call_args.args[1]['status'] == 'unknown'


async def test_expand_uses_sent_delivery_and_real_session_identity(plugin):
    umo = 'qq:GroupMessage:real'
    plugin.targets = {umo: {'enabled': True, 'tools': ['news']}}
    plugin.last_briefs[umo] = {'delivery_id': 12, 'brief': {'items': []}}
    plugin.api.return_value = {'text': '原来的第二条'}
    result = await plugin.detail(event(umo), 2)
    assert result['text'] == '原来的第二条'
    assert plugin.api.call_args.args == ('/detail', {'umo': umo, 'actor_id': 'user', 'number': 2, 'delivery_id': 12})
    plugin.targets[umo]['enabled'] = False
    assert 'error' in await plugin.detail(event(umo), 2)


@pytest.mark.parametrize('denied', [False, True])
async def test_query_expansion_always_checks_server_permissions(plugin, denied):
    umo = 'qq:GroupMessage:real'
    plugin.targets = {umo: {'enabled': True, 'tools': ['news']}}
    query_id = 'a' * 32
    plugin.last_briefs[umo] = {'query_id': query_id, 'brief': {'items': [{'title': '旧私有资料'}]}}
    if denied:
        plugin.api.side_effect = ValueError('此资料已不在订阅范围')
    else:
        plugin.api.return_value = {'text': '经过重新校验的原文'}
    result = await plugin.detail(event(umo))
    assert plugin.api.call_args.args == ('/detail', {'umo': umo, 'actor_id': 'user', 'number': 1, 'query_id': query_id})
    assert '旧私有资料' not in str(result)
    assert ('error' in result) == denied


async def test_legacy_cached_query_is_not_expanded_without_server_reference(plugin):
    umo = 'qq:GroupMessage:real'
    plugin.targets = {umo: {'enabled': True, 'tools': ['news']}}
    plugin.last_briefs[umo] = {'brief': {'items': [{'title': '旧私有资料'}]}}
    result = await plugin.detail(event(umo))
    assert 'error' in result and '旧私有资料' not in str(result)
    plugin.api.assert_not_awaited()


@pytest.mark.parametrize('original,expected', [
    ('http://anisignal.xyz/', 'https://anisignal.xyz'),
    ('http://www.anisignal.xyz', 'https://anisignal.xyz'),
    ('http://127.0.0.1:8090', 'http://127.0.0.1:8090'),
])
async def test_existing_public_http_configuration_is_upgraded_before_first_request(plugin, original, expected):
    plugin.config.update(base_url=original, configuration_imported=True, targets=[])
    async def verify_url(*args):
        assert plugin.config['base_url'] == expected
        return {'targets': []}
    plugin.api.side_effect = verify_url
    await plugin.synchronize_configuration()
    if original != expected:
        assert plugin.config.saved['base_url'] == expected


@pytest.mark.parametrize('changed', [False, True])
async def test_sync_only_keeps_query_references_for_unchanged_sessions(plugin, changed):
    umo = 'qq:GroupMessage:real'
    target = {'name': '测试', 'umo': umo, 'enabled': True, 'custom_feed_ids': [42]}
    plugin.identity = {'client_id': 'same-client'}
    plugin.targets = {umo: target}
    plugin.last_briefs[umo] = {'query_id': 'a' * 32}
    plugin.config.update(configuration_imported=True, targets=[])
    plugin.api.return_value = {'targets': [{**target, 'custom_feed_ids': []}] if changed else [target], 'identity': plugin.identity}
    await plugin.synchronize_configuration()
    assert (umo in plugin.last_briefs) != changed


async def test_delivery_uses_at_most_one_image(plugin):
    row = {**delivery(), 'images': ['first', 'second', 'third']}
    await plugin.send_delivery(row)
    assert plugin.context.send_message.call_args.args[1].image_url == 'first'
    assert plugin.context.send_message.call_args.args[1].images == ['first']


@pytest.mark.parametrize('max_images', [1, 3, 9])
async def test_delivery_honors_configured_image_limit(plugin, max_images):
    row = {**delivery(), 'images': [f'image-{i}' for i in range(10)], 'max_images': max_images}
    await plugin.send_delivery(row)
    assert plugin.context.send_message.call_args.args[1].images == row['images'][:max_images]
    plugin.context.send_message.assert_awaited_once()


async def test_daily_card_counts_toward_image_limit(plugin, monkeypatch):
    card = implementation(plugin, 'card')
    monkeypatch.setattr(card, 'render_brief_card', lambda brief, path, font, hint: path)
    row = {**delivery(), 'brief': {'mode': 'daily', 'items': [{'title': '今日消息'}]},
           'images': ['first', 'second', 'third'], 'max_images': 3}
    await plugin.send_delivery(row)
    images = plugin.context.send_message.call_args.args[1].images
    assert len(images) == 3 and images[0].endswith('brief.png')
    assert images[1:] == ['first', 'second']
    plugin.context.send_message.assert_awaited_once()


def view_ready(plugin, targets=None, identity=None):
    mod = sys.modules[plugin.__class__.__module__]
    plugin.config.update(base_url='https://anisignal.xyz', tools_key='user-token-abcd1234', card_font_path='',
                         configuration_imported=True, targets=targets if targets is not None else [
                             mod.to_plugin_target({'name': '鸣潮群', 'umo': 'qq:GroupMessage:100', 'enabled': True,
                                                   'channels': ['wuwa:official:bilibili'], 'scope_mode': 'channels'})])
    plugin.identity = identity or {}
    plugin.sync_error = ''
    plugin.last_synced_at = ''
    plugin.api.return_value = {'targets': [], 'identity': {'client_id': 'mine', 'user': {'id': 5, 'display_name': '测试账号'}}}
    return mod


async def test_settings_view_never_returns_the_token_and_suggests_unconfigured_sessions(plugin):
    view_ready(plugin)
    plugin.last_activity = {'qq:GroupMessage:100': '2026-11-09T10:00:00+00:00',
                            'qq:GroupMessage:200': '2026-11-09T11:00:00+00:00',
                            'qq:FriendMessage:300': '2026-11-09T12:00:00+00:00'}
    state = plugin.view_state()
    assert 'user-token-abcd1234' not in json.dumps(state, ensure_ascii=False)
    assert state['connection']['tools_key_set'] is True and state['connection']['tools_key_tail'] == '1234'
    assert [row['umo'] for row in state['recent_sessions']] == ['qq:FriendMessage:300', 'qq:GroupMessage:200']
    assert state['targets'][0]['subscription']['channel_wuwa'] == ['wuwa:official:bilibili']
    assert 'channel_wuwa' in state['schema']['session']['subscription']['items']
    assert state['providers'] == [] and state['sync']['state'] == 'pending'


async def test_settings_view_save_keeps_token_fills_defaults_and_syncs_at_once(plugin):
    view_ready(plugin)
    state = plugin.view_state()
    target = copy.deepcopy(state['targets'][0])
    target['subscription']['channel_wuwa'] = ['wuwa:official:bilibili', 'wuwa:product']
    target['notifications'] = {'daily_time': '09:30', 'merge_minutes': '15'}
    added = {'name': ' 新私聊 ', 'umo': 'qq:FriendMessage:300'}
    status, error = await plugin.save_view_configuration({'revision': state['revision'], 'config': {
        'base_url': 'https://anisignal.xyz/', 'targets': [target, added]}})
    assert (status, error) == (200, None)
    saved = plugin.config.saved
    assert saved['tools_key'] == 'user-token-abcd1234' and saved['base_url'] == 'https://anisignal.xyz'
    assert saved['configuration_imported'] is True
    first, second = saved['targets']
    assert first['notifications']['daily_time'] == '09:30' and first['notifications']['merge_minutes'] == 15
    assert first['notifications']['daily_enabled'] is True
    assert second['name'] == '新私聊' and second['__template_key'] == 'session' and second['enabled'] is False
    sent = plugin.api.call_args.args[1]['targets']
    assert sent[0]['channels'] == ['wuwa:official:bilibili', 'wuwa:product']
    assert plugin.configuration_ready and plugin.identity['user']['id'] == 5


@pytest.mark.parametrize('change, message', [
    (lambda t: t.update(umo='群号100'), '会话标识'),
    (lambda t: t.update(name=''), '缺少名称'),
    (lambda t: t['notifications'].update(daily_time='8点'), '早报时间'),
    (lambda t: t['notifications'].update(quiet_start=30), '超出范围'),
    (lambda t: t['interaction'].update(tools=['digest', 'shell']), '未知选项'),
    (lambda t: t['presentation'].update(reply_mode='voice'), '不是可选值'),
])
async def test_settings_view_rejects_invalid_sessions_without_saving(plugin, change, message):
    view_ready(plugin)
    state = plugin.view_state()
    target = copy.deepcopy(state['targets'][0])
    change(target)
    status, error = await plugin.save_view_configuration({'revision': state['revision'], 'config': {
        'base_url': 'https://anisignal.xyz', 'targets': [target]}})
    assert status == 400 and message in error
    assert not hasattr(plugin.config, 'saved')
    plugin.api.assert_not_awaited()


async def test_settings_view_rejects_duplicates_and_stale_revisions(plugin):
    view_ready(plugin)
    state = plugin.view_state()
    target = state['targets'][0]
    status, error = await plugin.save_view_configuration({'revision': state['revision'], 'config': {
        'base_url': 'https://anisignal.xyz', 'targets': [target, copy.deepcopy(target)]}})
    assert status == 400 and '重复' in error
    plugin.config['targets'][0]['subscription']['keywords'] = ['聊天里改的']
    status, error = await plugin.save_view_configuration({'revision': state['revision'], 'config': {
        'base_url': 'https://anisignal.xyz', 'targets': [target]}})
    assert status == 409 and '重新载入' in error
    assert plugin.config['targets'][0]['subscription']['keywords'] == ['聊天里改的']


async def test_settings_view_can_replace_or_clear_the_token(plugin):
    view_ready(plugin)
    state = plugin.view_state()
    config = {'base_url': 'https://anisignal.xyz', 'targets': state['targets'], 'tools_key': ' new-token-0000 '}
    assert await plugin.save_view_configuration({'revision': state['revision'], 'config': config}) == (200, None)
    assert plugin.config.saved['tools_key'] == 'new-token-0000'
    state = plugin.view_state()
    config = {'base_url': 'https://anisignal.xyz', 'targets': state['targets'], 'clear_tools_key': True}
    assert await plugin.save_view_configuration({'revision': state['revision'], 'config': config}) == (200, None)
    assert plugin.config.saved['tools_key'] == ''


async def test_settings_view_reports_rejected_sync_after_saving(plugin):
    view_ready(plugin)
    state = plugin.view_state()
    plugin.api.side_effect = [ValueError('当前账号最多启用 3 个 Bot 会话'), {'targets': [], 'identity': {}}]
    status, error = await plugin.save_view_configuration({'revision': state['revision'], 'config': {
        'base_url': 'https://anisignal.xyz', 'targets': state['targets']}})
    assert (status, error) == (200, None) and plugin.config.saved
    after = plugin.view_state()
    assert after['sync']['state'] == 'error' and '最多启用 3 个' in after['sync']['error']


class FakeResponse:
    def __init__(self, text, status=200):
        self.status, self.body = status, text

    async def text(self):
        return self.body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


@pytest.mark.parametrize('remote, latest, available', [
    ('name: astrbot_plugin_anisignal\nversion: v9.0.0\n', '9.0.0', True),
    ('version: "v1.2.0"\n', '1.2.0', False),
    ('没有版本号', '', False),
])
async def test_settings_view_compares_repository_version(plugin, monkeypatch, remote, latest, available):
    mod = view_ready(plugin)
    monkeypatch.setattr(sys.modules['aiohttp'], 'ClientTimeout', lambda **kwargs: None, raising=False)
    plugin.client = SimpleNamespace(get=lambda url, timeout=None: FakeResponse(remote))
    assert plugin.view_state()['update']['checked'] is False
    await plugin.check_latest_version()
    assert plugin.view_state()['update'] == {'current': mod.VERSION, 'latest': latest, 'available': available, 'checked': True}


async def test_unreachable_repository_does_not_break_the_settings_view(plugin, monkeypatch):
    view_ready(plugin)
    monkeypatch.setattr(sys.modules['aiohttp'], 'ClientTimeout', lambda **kwargs: None, raising=False)
    def offline(url, timeout=None):
        raise ConnectionError('github unreachable')
    plugin.client = SimpleNamespace(get=offline)
    await plugin.check_latest_version()
    assert plugin.view_state()['update']['available'] is False and plugin.latest_checked_at is not None


async def test_all_scope_query_passes_scope_all_for_interactive_queries_only(plugin, monkeypatch):
    monkeypatch.setattr(sys.modules['aiohttp'], 'ClientTimeout', lambda **kwargs: None, raising=False)
    calls = []

    class QueryResp:
        status = 200

        def raise_for_status(self):
            return None

        async def json(self):
            return {'text': '原神公告', 'items': [{'title': '原神更新'}]}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    def fake_post(url, headers=None, json=None, timeout=None):
        calls.append(json)
        return QueryResp()

    plugin.config['base_url'] = 'https://anisignal.xyz'
    plugin.client = SimpleNamespace(post=fake_post)
    plugin.catalog = {'features': {'all_scope_query': True}}
    ev = event('qq:GroupMessage:888')

    await plugin.query_tool(ev, query_type='news', search='原神')
    await plugin.query_tool(ev, query_type='codes', search='原神')
    await plugin.query_tool(ev, query_type='digest', search='')
    await plugin.query_tool(ev, query_type='digest', search='原神')
    assert calls[0]['scope'] == 'all'
    assert calls[1]['scope'] == 'all'
    assert 'scope' not in calls[2]
    assert calls[3]['scope'] == 'all'

    plugin.targets[ev.unified_msg_origin] = {'enabled': True, 'tools': ['digest', 'news']}
    plugin.actor_api = AsyncMock(return_value={'recent_notifications': []})
    req = SimpleNamespace(system_prompt='base', extra_user_content_parts=[], func_tool=None)
    await plugin.add_instructions(ev, req)
    assert '全站公开情报' in req.system_prompt and '联网核实' in req.system_prompt


async def test_compact_ai_news_renders_card_only_for_multi_item_batches(plugin, monkeypatch):
    card = implementation(plugin, 'card')
    render = Mock(side_effect=lambda brief, path, font, hint: path)
    monkeypatch.setattr(card, 'render_brief_card', render)
    umo = delivery()['umo']
    plugin.config['targets'] = [{'umo': umo, 'presentation': {'notification_format': 'card'}}]
    multi_brief = {
        'mode': 'updates',
        'compact_news': True,
        'title': 'AI 快讯',
        'date': '12/17',
        'omitted_count': 4,
        'items': [
            {'title': 'Meta 发布 Muse 更新', 'community': 'ai', 'source_label': 'TechCrunch · AI', 'published_label': '发布：12/17 09:09', 'news': {'kind': 'report'}},
            {'title': '某新模型传闻泄露', 'community': 'ai', 'source_label': 'X @test', 'published_label': '发布：12/17 08:30', 'news': {'kind': 'rumor'}},
        ],
    }
    await plugin.send_brief_message(umo, '开场\n\n正文', multi_brief, body='正文')
    render.assert_called_once()

    render.reset_mock()
    single_brief = {**multi_brief, 'items': multi_brief['items'][:1]}
    await plugin.send_brief_message(umo, '开场\n\n单条', single_brief, body='单条')
    render.assert_not_called()


async def test_astrbot_link_mode_validation_and_no_links_pipeline(plugin, monkeypatch):
    mod = view_ready(plugin)
    state = plugin.view_state()
    target = copy.deepcopy(state['targets'][0])
    assert target['presentation']['link_mode'] == 'default'

    # 校验拒绝非法 link_mode，接受 no_links 且不向服务端下发。
    bad_target = copy.deepcopy(target)
    bad_target['presentation']['link_mode'] = 'never'
    status, error = await plugin.save_view_configuration({'revision': state['revision'], 'config': {
        'base_url': 'https://anisignal.xyz', 'targets': [bad_target]}})
    assert status == 400 and '不是可选值' in error

    target['presentation']['link_mode'] = 'no_links'
    status, error = await plugin.save_view_configuration({'revision': state['revision'], 'config': {
        'base_url': 'https://anisignal.xyz', 'targets': [target]}})
    assert (status, error) == (200, None)
    assert plugin.config.saved['targets'][0]['presentation']['link_mode'] == 'no_links'
    assert 'link_mode' not in plugin.api.call_args.args[1]['targets'][0]

    umo = target['umo']
    plugin.targets[umo] = {'enabled': True, 'name': '鸣潮群', 'tools': ['digest', 'news', 'revisions']}
    plugin.render_delivery = mod.AniSignalPlugin.render_delivery.__get__(plugin, mod.AniSignalPlugin)
    plugin._resolve_persona = AsyncMock(return_value=('provider-1', '你是助手', 'persona-1'))
    plugin.context.llm_generate = AsyncMock(return_value=SimpleNamespace(completion_text='发现暗改 https://b23.tv/intro'))

    # 官方修订推送：正文与开场链接均被清除，实际图片组件保留。
    rev_row = {
        **delivery(),
        'umo': umo,
        'kind': 'revisions',
        'body': '【官方公告修订】鸣潮\n新：专题页：https://b23.tv/ZWBQeTo\n查看完整对比：https://anisignal.xyz/contents/58743#revisions',
        'images': ['https://img.example/rev.jpg'],
        'max_images': 1,
        'brief': {'mode': 'revisions', 'items': [{'title': '修订测试'}]},
    }
    await plugin.send_delivery(rev_row)
    sent_chain = plugin.context.send_message.call_args.args[1]
    assert 'http' not in sent_chain.text and 'b23.tv' not in sent_chain.text and 'anisignal.xyz' not in sent_chain.text
    assert '新：专题页' in sent_chain.text
    assert sent_chain.images == ['https://img.example/rev.jpg']
    ack_body = plugin.api.call_args.args[1]['rendered_body']
    assert 'http' not in ack_body and 'anisignal.xyz' not in ack_body

    # 查询工具、展开工具、上下文索引与 on_decorating_result 统一拦截链接。
    ev = event(umo)
    plugin._query = AsyncMock(return_value={
        'text': '星铁修订 https://b23.tv/abc',
        'items': [{'title': '星铁修订', 'url': 'https://b23.tv/abc', 'image': 'https://img.example/1.jpg'}],
    })
    q_json = json.loads(await plugin.query_tool(ev, query_type='revisions', search='星铁'))
    assert q_json['link_mode'] == 'no_links'
    assert 'http' not in json.dumps(q_json, ensure_ascii=False) and 'b23.tv' not in json.dumps(q_json, ensure_ascii=False)

    plugin.actor_api = AsyncMock(return_value={
        'recent_notifications': [{'id': 9, 'kind': 'revisions', 'sent_at': '2026-12-22', 'text': '对比 https://anisignal.xyz/contents/9#revisions'}],
    })
    req = SimpleNamespace(system_prompt='base', extra_user_content_parts=[], func_tool=None)
    await plugin.add_instructions(ev, req)
    assert '不发链接模式' in req.system_prompt
    assert 'anisignal.xyz' not in req.extra_user_content_parts[0].text

    plain_comp = mod.Plain(text='总结完毕，原文在 https://b23.tv/ZWBQeTo 与 78ai.me')
    ev.set_extra('anisignal_reply', True)
    ev.get_result = lambda: SimpleNamespace(is_llm_result=lambda: True, chain=[plain_comp])
    await plugin.strip_residual_emotion_markup(ev)
    assert 'http' not in plain_comp.text and 'b23.tv' not in plain_comp.text and '78ai.me' not in plain_comp.text
    assert '总结完毕' in plain_comp.text


async def test_periodic_configuration_only_skips_recent_success(plugin):
    mod = sys.modules[plugin.__class__.__module__]
    plugin.config.update(configuration_imported=True, targets=[], tools_key="first", base_url="https://example.test")
    registered = [{"umo": f"qq:GroupMessage:g{i}"} for i in range(1, 206)]
    plugin.api = AsyncMock(return_value={"targets": registered, "identity": {"client_id": "c1"}})
    await plugin.synchronize_configuration(periodic=True)
    await plugin.synchronize_configuration(periodic=True)
    assert plugin.api.await_count == 1
    plugin.config["tools_key"] = "second"
    await plugin.synchronize_configuration(periodic=True)
    plugin.configuration_ready = False
    await plugin.synchronize_configuration(periodic=True)
    plugin._next_configuration_sync -= 181
    await plugin.synchronize_configuration(periodic=True)
    await plugin.synchronize_configuration()
    assert plugin.api.await_count == 5
    now_iso = mod.datetime.now(mod.timezone.utc).isoformat()
    plugin.last_activity = {
        "qq:GroupMessage:unregistered": now_iso,
        **{f"qq:GroupMessage:g{i}": now_iso for i in range(1, 206)},
    }
    plugin.api.side_effect = [TimeoutError(), {}]
    await plugin.report_activity()
    await plugin.report_activity()
    await plugin.report_activity()
    assert plugin.api.await_count == 7
    assert plugin.api.await_args.args[0] == "/activity"
    sent = plugin.api.await_args.args[1]["activities"]
    assert "qq:GroupMessage:unregistered" not in sent and len(sent) == 200
