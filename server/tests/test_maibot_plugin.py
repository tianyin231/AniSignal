"""验证 MaiBot 插件的配置转换、模板与卡片渲染、投递幂等、工具隔离、钩子裁剪与 WebUI 协议。"""

from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

pytestmark = pytest.mark.filterwarnings("ignore:__package__ != __spec__.parent:DeprecationWarning")

PLUGIN_DIR = Path(__file__).parents[2] / "integrations" / "maibot_plugin_anisignal"


@pytest.fixture
def maibot_pkg(monkeypatch, request, tmp_path):
    """以假 maibot_sdk 加载 MaiBot 插件包，隔离宿主机环境。"""

    def make_module(name: str, **attrs):
        mod = ModuleType(name)
        mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, mod)
        return mod

    def decorator(*args, **kwargs):
        def wrap(fn):
            fn._decorator_args = (args, kwargs)
            return fn

        return wrap

    class BaseConfig:
        pass

    class DummyWidget:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    class DummyWidgetState:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    class DummyPlugin:
        def __init__(self):
            self.ctx = None
            self.config = SimpleNamespace(
                plugin=SimpleNamespace(enabled=True, config_version="1.0.0"),
                connection=SimpleNamespace(
                    base_url="https://anisignal.xyz",
                    tools_key="",
                    card_font_path="",
                    platforms=["qq"],
                ),
            )

    class DummyParamInfo:
        def __init__(self, **kwargs):
            self.__dict__.update(kwargs)

    make_module(
        "aiohttp",
        ClientError=ConnectionError,
        ClientSession=object,
        ClientTimeout=lambda **kw: kw,
        ThreadedResolver=object,
    )
    make_module(
        "maibot_sdk",
        API=decorator,
        Command=decorator,
        ConfigWidget=DummyWidget,
        ConfigWidgetState=DummyWidgetState,
        Field=lambda *a, **kw: kw.get("default"),
        HomeCard=decorator,
        HookHandler=decorator,
        MaiBotPlugin=DummyPlugin,
        PluginConfigBase=BaseConfig,
        Tool=decorator,
    )
    make_module(
        "maibot_sdk.types",
        ErrorPolicy=SimpleNamespace(SKIP="skip"),
        HookMode=SimpleNamespace(BLOCKING="blocking", OBSERVE="observe"),
        HookOrder=SimpleNamespace(EARLY="early", NORMAL="normal"),
        ToolParameterInfo=DummyParamInfo,
        ToolParamType=SimpleNamespace(STRING="string", INTEGER="integer", BOOLEAN="boolean"),
    )

    pkg_name = "maibot_plugin_under_test"
    package = ModuleType(pkg_name)
    package.__path__ = [str(PLUGIN_DIR)]
    monkeypatch.setitem(sys.modules, pkg_name, package)
    request.addfinalizer(
        lambda: [
            sys.modules.pop(name, None)
            for name in list(sys.modules)
            if name == pkg_name or name.startswith(pkg_name + ".")
        ]
    )

    cfg_mod = __import__(f"{pkg_name}.configuration", fromlist=["configuration"])
    tpl_mod = __import__(f"{pkg_name}.notification_template", fromlist=["notification_template"])
    card_mod = __import__(f"{pkg_name}.card", fromlist=["card"])
    client_mod = __import__(f"{pkg_name}.client", fromlist=["client"])
    plugin_mod = __import__(f"{pkg_name}.plugin", fromlist=["plugin"])

    plugin = plugin_mod.create_plugin()
    data_dir = tmp_path / "data"
    runtime_dir = tmp_path / "runtime"
    data_dir.mkdir(parents=True, exist_ok=True)
    runtime_dir.mkdir(parents=True, exist_ok=True)

    plugin.ctx = SimpleNamespace(
        paths=SimpleNamespace(data_dir=data_dir, runtime_dir=runtime_dir),
        logger=SimpleNamespace(
            info=lambda *a, **k: None,
            warning=lambda *a, **k: None,
            debug=lambda *a, **k: None,
            error=lambda *a, **k: None,
        ),
        send=SimpleNamespace(
            text=AsyncMock(return_value=True),
            image=AsyncMock(return_value=True),
            hybrid=AsyncMock(return_value=True),
        ),
        chat=SimpleNamespace(
            get_all_streams=AsyncMock(return_value=[]),
            get_stream_by_group_id=AsyncMock(return_value=None),
            get_stream_by_user_id=AsyncMock(return_value=None),
            open_session=AsyncMock(return_value=None),
        ),
        llm=SimpleNamespace(
            generate=AsyncMock(return_value={"response": "有新情报来啦！"}),
            get_available_models=AsyncMock(return_value=["utils-fast", "replyer-main"]),
        ),
        personality=SimpleNamespace(
            get_current=AsyncMock(return_value={"nickname": "麦麦", "group_prompt": "活泼直爽的群友语气"})
        ),
        maisaka=SimpleNamespace(
            reply=SimpleNamespace(generate=AsyncMock(return_value={"text": "麦麦帮你整理好啦～"}))
        ),
    )
    plugin.client = SimpleNamespace(
        start=AsyncMock(),
        close=AsyncMock(),
        api=AsyncMock(return_value={"ok": True}),
        query=AsyncMock(return_value=({"text": "今日速报正文", "items": [{"title": "新版本"}]}, True)),
        fetch_image_base64=AsyncMock(return_value=base64.b64encode(b"fake-img").decode("ascii")),
        fetch_latest_version=AsyncMock(return_value=cfg_mod.VERSION),
    )
    return SimpleNamespace(
        plugin=plugin,
        cfg=cfg_mod,
        tpl=tpl_mod,
        card=card_mod,
        client=client_mod,
        mod=plugin_mod,
    )


def test_manifest_and_webui_schema_contract(maibot_pkg):
    manifest = json.loads((PLUGIN_DIR / "_manifest.json").read_text(encoding="utf-8"))
    assert manifest["manifest_version"] == 2
    assert manifest["id"] == maibot_pkg.cfg.PLUGIN_ID
    assert manifest["version"] == maibot_pkg.cfg.VERSION
    assert manifest["host_application"]["min_version"] == "1.4.4"
    assert maibot_pkg.client.LATEST_MANIFEST_URL == (
        "https://raw.githubusercontent.com/tianyin231/MaiBot_Plugin_AniSignal/HEAD/_manifest.json"
    )
    assert (PLUGIN_DIR / manifest["changelog"]).is_file()
    icon = manifest["display"]["icon"]
    assert icon["type"] == "local"
    assert (PLUGIN_DIR / icon["value"]).read_bytes() == (PLUGIN_DIR.parents[1] / "web/public/icon.png").read_bytes()
    for required_cap in (
        "send.text",
        "send.image",
        "send.hybrid",
        "chat.get_all_streams",
        "chat.open_session",
        "llm.generate",
        "personality.get_current",
        "maisaka.reply.generate",
    ):
        assert required_cap in manifest["capabilities"]

    webui = json.loads((PLUGIN_DIR / "webui.json").read_text(encoding="utf-8"))
    assert webui["schema_version"] == 2
    assert "custom_pages" in webui["required_capabilities"]
    assert len(webui["pages"]) == 1
    page = webui["pages"][0]
    assert page["mode"] == "custom"
    assert "document" not in page
    html_path = PLUGIN_DIR / page["entry"]
    assert html_path.is_file()
    html_text = html_path.read_text(encoding="utf-8")
    # 严格符合 MaiBot 沙箱 CSP：不得引入外部脚本/样式或直连 fetch。
    assert "<script src=" not in html_text
    assert '<link rel="stylesheet"' not in html_text
    assert "window.maibot.query" in html_text
    assert "window.maibot.action" in html_text


def test_umo_helpers_and_configuration_roundtrip(maibot_pkg):
    cfg = maibot_pkg.cfg
    assert cfg.build_umo("qq", group_id="123456") == "maibot_qq:GroupMessage:123456"
    assert cfg.build_umo("maibot_qq", user_id="98765") == "maibot_qq:FriendMessage:98765"
    assert cfg.parse_umo("maibot_qq:GroupMessage:123456") == ("qq", "group", "123456")
    assert cfg.parse_umo("qq:FriendMessage:98765") == ("qq", "private", "98765")

    imported = cfg.to_plugin_target({"name": "旧群", "umo": "qq:GroupMessage:98765", "calendar_kinds": []})
    normalized, errors = cfg.normalize_view_target(imported, 0)
    assert errors == []
    restored = cfg.to_server_target(normalized)
    assert restored["communities"] is None and restored["community"] == "all"
    assert restored["calendar_kinds"] == []
    second = {**imported, "umo": "maibot_qq:GroupMessage:98765"}
    _, errors = cfg.normalize_view_configuration({"targets": [imported, second]}, cfg.default_config())
    assert any("会话标识重复" in error for error in errors)
    assert cfg.parse_umo("invalid") is None

    current = cfg.default_config()
    current["tools_key"] = "secret-token-1234567890"
    updates, errors = cfg.normalize_view_configuration(
        {
            "base_url": "http://anisignal.xyz/",
            "tools_key": "",
            "platforms": "qq, discord",
            "targets": [
                {
                    "name": "测试群",
                    "umo": "maibot_qq:GroupMessage:10001",
                    "enabled": True,
                    "subscription": {
                        "scope_mode": "channels",
                        "channels": ["wuwa:official:bilibili", "ai:news"],
                        "custom_feed_ids": [12],
                        "keywords": ["卡提希娅"],
                    },
                    "notifications": {
                        "daily_enabled": True,
                        "daily_time": "08:30",
                        "updates_enabled": True,
                        "revisions_enabled": True,
                        "max_images": 3,
                    },
                    "interaction": {
                        "tools": ["digest", "news", "revisions"],
                        "chat_controls": True,
                        "manager_ids": ["111222"],
                        "reminders_enabled": True,
                    },
                }
            ],
        },
        current,
    )
    assert errors == []
    assert updates["base_url"] == "https://anisignal.xyz"
    assert "tools_key" not in updates  # 留空不覆盖原密钥
    assert updates["platforms"] == ["qq", "discord"]

    server_target = cfg.to_server_target(updates["targets"][0])
    assert server_target["delivery_mode"] == "astrbot"
    assert server_target["channels"] == ["wuwa:official:bilibili", "ai:news"]
    assert server_target["revisions_enabled"] is True
    assert server_target["custom_feed_ids"] == [12]
    assert "presentation" not in server_target

    restored = cfg.to_plugin_target(server_target)
    assert restored["umo"] == "maibot_qq:GroupMessage:10001"
    assert restored["subscription"]["channels"] == ["wuwa:official:bilibili", "ai:news"]
    assert restored["notifications"]["revisions_enabled"] is True

    # 动态目录能自动识别服务端新建自定义分区。
    cat = cfg.build_catalog_view(
        {
            "channels": {
                "wuwa:official:bilibili": "鸣潮 · 官方 · B站",
                "mygame:official:web": "自建游戏 · 官方 · 官网",
            },
            "custom_feeds": [{"id": 9, "name": "官网更新", "kind": "page_watch", "owned": True}],
            "custom_presets": {},
        }
    )
    group_ids = [g["id"] for g in cat["channel_groups"]]
    assert "wuwa" in group_ids
    assert "mygame" in group_ids
    assert cat["custom_feeds"][0]["label"] == "官网更新 · 单页变更 · 我的监控"


def test_notification_template_and_card_rendering(maibot_pkg):
    tpl = maibot_pkg.tpl
    row = {
        "kind": "daily",
        "body": "正文含 {images} 字面量",
        "max_images": 2,
        "images": ["https://img.example/1.png", "https://img.example/2.png"],
        "brief": {
            "mode": "daily",
            "title": "今日速报",
            "date": "2026-12-10 08:00",
            "items": [
                {
                    "community": "wuwa",
                    "community_label": "鸣潮",
                    "title": "2.4 版本前瞻公布",
                    "summary": "官方公布前瞻直播时间与新角色。",
                    "published_label": "08:00",
                    "sources": [
                        {
                            "title": "2.4 前瞻",
                            "source": "B站官号",
                            "url": "https://example.com/1",
                            "text": "详细长文快照",
                            "image": "https://img.example/1.png",
                            "published_at": "2026-12-10T00:00:00+00:00",
                        }
                    ],
                }
            ],
        },
    }
    msg = tpl.render_notification(
        row,
        {
            "notification_template": "{intro}\n{items}\n{details_hint}",
            "notification_item_template": "{index}. {title}\n{images}",
            "show_details_hint": True,
        },
        intro="早安！",
    )
    assert msg.customized is True
    assert any(isinstance(p, tpl.NotificationImage) and p.url == "https://img.example/1.png" for p in msg.parts)
    assert "查看详情：/展开 1" in msg.text

    # 验证未转义的 {images} 不会被当作指令展开。
    default_msg = tpl.render_notification(row, {}, intro="早安")
    assert "{images}" in default_msg.text
    assert default_msg.customized is False

    # 若本机存在中文字体，验证卡片输出有效 PNG 字节流。
    font = maibot_pkg.card.find_chinese_font()
    if font:
        b64 = maibot_pkg.card.render_brief_card_base64(row["brief"], detail_hint="查看详情：/展开 1")
        raw = base64.b64decode(b64)
        assert raw.startswith(b"\x89PNG\r\n\x1a\n")


def test_discover_streams_and_outbox_delivery_idempotency(maibot_pkg):
    p = maibot_pkg.plugin
    p.ctx.chat.get_all_streams.return_value = [
        {
            "stream_id": "stream-group-1",
            "platform": "qq",
            "group_id": "888001",
            "group_name": "二游情报群",
            "is_group_session": True,
        },
        {
            "stream_id": "stream-dm-1",
            "platform": "qq",
            "user_id": "555001",
            "user_nickname": "小明",
            "is_group_session": False,
        },
    ]

    streams = asyncio.run(p.discover_streams())
    assert len(streams) == 2
    assert streams[0]["umo"] == "maibot_qq:GroupMessage:888001"
    assert streams[0]["name"] == "二游情报群"
    assert streams[1]["umo"] == "maibot_qq:FriendMessage:555001"
    assert streams[1]["name"] == "小明的私聊"

    # 测试正常推送：人格开场 + 文本 + 附图走 hybrid，回执 accepted。
    p.settings["targets"] = [
        maibot_pkg.cfg.default_target(
            {
                "name": "二游情报群",
                "umo": "maibot_qq:GroupMessage:888001",
                "enabled": True,
                "presentation": {"notification_style": "persona", "notification_format": "text"},
            }
        )
    ]
    delivery = {
        "id": 42,
        "receipt": "rcpt-42",
        "umo": "maibot_qq:GroupMessage:888001",
        "kind": "updates",
        "body": "鸣潮官方发布新 PV",
        "images": ["https://img.example/pv.png"],
        "max_images": 2,
        "brief": {"mode": "updates", "items": [{"title": "新 PV"}]},
    }
    asyncio.run(p.send_delivery(delivery))
    assert p.ctx.send.hybrid.await_count == 1
    sent_segments = p.ctx.send.hybrid.await_args.args[0]
    assert sent_segments[0]["type"] == "text"
    assert "有新情报来啦！" in sent_segments[0]["content"]
    assert sent_segments[1]["type"] == "image"
    complete_call = p.client.api.await_args_list[-1]
    assert complete_call.args[2] == "/outbox/42/complete"
    assert complete_call.args[3]["status"] == "accepted"
    assert p.pending_ack is None
    assert p.last_briefs["maibot_qq:GroupMessage:888001"]["delivery_id"] == 42

    # 测试发送中途抛异常：必须上报 unknown，绝不二次重发。
    p.ctx.send.hybrid.reset_mock()
    p.ctx.send.hybrid.side_effect = RuntimeError("socket closed mid-write")
    delivery_uncertain = {**delivery, "id": 43, "receipt": "rcpt-43"}
    asyncio.run(p.send_delivery(delivery_uncertain))
    assert p.ctx.send.hybrid.await_count == 1
    last_call = p.client.api.await_args_list[-1]
    assert last_call.args[2] == "/outbox/43/complete"
    assert last_call.args[3]["status"] == "unknown"
    error = last_call.args[3]["error"]
    assert "准备" in error and "附图 1 张" in error and "RuntimeError" in error
    assert "socket closed" not in error and "888001" not in error


def test_tool_actor_isolation_and_planner_hook_filtering(maibot_pkg):
    p = maibot_pkg.plugin
    umo = "maibot_qq:GroupMessage:777001"
    p.configuration_ready = True
    p.targets = {
        umo: {
            "umo": umo,
            "name": "测试群",
            "enabled": True,
            "tools": ["digest", "news"],
            "reminders_enabled": False,
        }
    }

    # 入站钩子记录 stream_id -> UMO 与真实 message_id。
    asyncio.run(
        p.hook_track_activity(
            {
                "session_id": "s-777",
                "platform": "qq",
                "message_id": "msg-real-99",
                "message_info": {
                    "group_info": {"group_id": "777001", "group_name": "测试群"},
                    "user_info": {"user_id": "20001", "user_nickname": "群友A"},
                },
            }
        )
    )
    assert umo in p.last_activity
    assert p._recent_actor_messages[("s-777", "20001")][1] == "msg-real-99"

    # 工具执行时，UMO 与 actor_id 严格取自宿主上下文。
    asyncio.run(
        p.tool_query(
            query_type="news",
            search="鸣潮",
            stream_id="s-777",
            platform="qq",
            group_id="777001",
            user_id="20001",
        )
    )
    q_call = p.client.query.await_args
    assert q_call.args[2] == umo
    assert q_call.args[3] == "20001"
    assert q_call.args[4] == "news"
    assert q_call.args[5] == "鸣潮"
    p.client.query.return_value = ({"text": "此会话尚未启用该工具"}, False)
    reply = asyncio.run(p.tool_query(stream_id="s-777", user_id="20001"))
    assert reply["success"] is False

    # 显式指定来源时才为本轮提供工具和上下文。
    p.client.api.return_value = {
        "recent_notifications": [
            {"id": 10, "kind": "daily", "sent_at": "2026-12-10T08:00:00+08:00", "brief": {"items": [{"title": "早报A"}]}}
        ]
    }
    tool_defs = [
        {"type": "function", "function": {"name": name}}
        for name in (
            "anisignal_query",
            "anisignal_expand",
            "anisignal_subscription",
            "anisignal_reminder",
            "anisignal_session_info",
            "anisignal_push",
            "web_search",
        )
    ]
    now = datetime.now()
    text = "去 AniSignal 里查一下鸣潮维护公告"
    asyncio.run(p.hook_track_activity({
        "session_id": "s-777", "platform": "qq", "timestamp": str(now.timestamp()), "message_id": "msg-100",
        "message_info": {"group_info": {"group_id": "777001"}, "user_info": {"user_id": "20001"}},
        "raw_message": [{"type": "at", "data": {"target_user_id": "bot"}}, {"type": "text", "data": text}],
    }))
    items = [
        {"item_type": "SystemMessageItem", "meta": {"item_id": "sys-1"}, "parts": [{"type": "text", "text": "base"}]},
        {"item_type": "UserMessageItem", "meta": {"timestamp": now.isoformat()}, "parts": [{"type": "text", "text": text}]},
    ]
    res = asyncio.run(
        p.hook_planner_before_request(
            session_id="s-777",
            items=items,
            tool_definitions=list(tool_defs),
        )
    )
    remaining = [d["function"]["name"] for d in res["modified_kwargs"]["tool_definitions"]]
    assert "anisignal_query" in remaining
    assert "anisignal_reminder" not in remaining
    assert "anisignal_push" not in remaining
    assert "anisignal_session_info" not in remaining
    assert "web_search" in remaining
    injected_text = "\n".join(part["text"] for part in res["modified_kwargs"]["items"][0]["parts"])
    assert "<anisignal_context>" in injected_text
    assert "早报A" in injected_text

    # 其他会话的历史消息不打开 AniSignal。
    res_unreg = asyncio.run(
        p.hook_planner_before_request(
            session_id="s-unknown",
            items=[],
            tool_definitions=list(tool_defs),
        )
    )
    remaining_unreg = [d["function"]["name"] for d in res_unreg["modified_kwargs"]["tool_definitions"]]
    assert remaining_unreg == ["web_search"]


@pytest.mark.parametrize("plain, expected_note", [
    ("最新的原神消息是什么", ""),
    ("朋友提到过 AniSignal", ""),
    ("别用 AniSignal，直接联网查", ""),
    ("去 AniSignal 里查最新的原神消息", "当前会话尚未开通 AniSignal 查询"),
])
def test_regular_questions_keep_native_web_search_without_binding_hints(maibot_pkg, plain, expected_note):
    plugin = maibot_pkg.plugin
    group = "maibot_qq:GroupMessage:777001"
    plugin.targets[group] = {"enabled": True, "tools": ["news"]}
    plugin.configuration_ready = True
    web = {"type": "function", "function": {"name": "web_search"}}
    tool_search = {"type": "function", "function": {"name": "tool_search"}}
    candidates = [web, tool_search, *({"name": name} for name in maibot_pkg.mod._ANISIGNAL_TOOLS)]
    now = datetime.now()
    old = now - timedelta(seconds=15)
    explicit = "用 AniSignal 查原神"
    session = "p-20001" if expected_note else "s-777"
    info = {"user_info": {"user_id": "20001"}}
    if not expected_note:
        info["group_info"] = {"group_id": "777001"}

    def inbound(timestamp, text, message_id):
        return {"session_id": session, "platform": "qq", "timestamp": str(timestamp.timestamp()),
                "message_id": message_id, "message_info": info,
                "raw_message": [{"type": "text", "data": text}]}

    asyncio.run(plugin.hook_track_activity(inbound(old, explicit, "old-message")))
    asyncio.run(plugin.hook_track_activity(inbound(now, plain, "current-message")))
    original_items = [
        {"item_type": "UserMessageItem", "meta": {"timestamp": timestamp.isoformat()},
         "parts": [{"type": "text", "text": text}]}
        for timestamp, text in [(old, explicit), (now, plain), (now + timedelta(seconds=1), "当前时间提示")]
    ]
    items = list(original_items)
    result = asyncio.run(plugin.hook_planner_before_request(session_id=session, items=items, tool_definitions=candidates))
    assert result["modified_kwargs"]["tool_definitions"] == [web, tool_search]
    plugin.client.api.assert_not_awaited()
    if expected_note:
        assert expected_note in items[0]["parts"][0]["text"]
        assert "绑定" not in items[0]["parts"][0]["text"]
    else:
        assert items == original_items


def test_numbered_followup_stays_with_default_chat_unless_addressed_to_anisignal(maibot_pkg):
    _, command = maibot_pkg.plugin.cmd_expand._decorator_args
    pattern = re.compile(command["pattern"])
    assert pattern.fullmatch("/展开 2")
    assert pattern.fullmatch("用 AniSignal 第2条展开")
    assert not pattern.fullmatch("第2条展开")
    assert not pattern.fullmatch("展开第二条")


def test_group_push_needs_supported_server_authorized_actor_and_explicit_original_request(maibot_pkg):
    plugin = maibot_pkg.plugin
    umo = "maibot_qq:GroupMessage:777001"
    plugin.targets[umo] = {"enabled": True, "tools": ["digest", "news"], "chat_push_enabled": True,
                           "manager_ids": ["20001"]}
    host = {"platform": "qq", "group_id": "777001", "user_id": "20001", "stream_id": "s-777"}
    trigger = {"addressed": True, "message_id": "incoming-1", "text": "给本群推送关于鸣潮的最新资讯"}
    assert asyncio.run(plugin.tool_push(**host, _anisignal_trigger=trigger))["success"] is False
    plugin.catalog = {"features": {"chat_push": True}}
    assert asyncio.run(plugin.tool_push(**host))["success"] is False
    assert asyncio.run(plugin.tool_push(**{**host, "user_id": "someone-else"}, _anisignal_trigger=trigger))["success"] is False
    for text in ("我想看看早报", "别把早报发给本群", "把早报发到其他群", "能用推送功能吗？", "引用「推送早报」"):
        assert asyncio.run(plugin.tool_push(**host, _anisignal_trigger={**trigger, "text": text}))["success"] is False
    plugin.client.api.assert_not_awaited()
    plugin.client.api.return_value = {"status": "pending", "delivery_id": 2}
    result = asyncio.run(plugin.tool_push(**host, _anisignal_trigger=trigger))
    assert result == {"success": True, "content": "已加入当前群的推送队列。"}
    assert plugin.client.api.await_args.args[2:] == (
        "/push", {"umo": umo, "actor_id": "20001", "tool": "news", "query": "鸣潮", "request_id": "incoming-1"},
    )
    trigger["text"] = "请把今天的早报发到本群"
    assert asyncio.run(plugin.tool_push(**host, _anisignal_trigger=trigger))["success"]
    assert plugin.client.api.await_args.args[3]["tool"] == "digest"


def test_comprehensive_query_summarizes_fixed_evidence_once_and_validates_citations(maibot_pkg):
    plugin = maibot_pkg.plugin
    plugin.catalog = {"features": {"search": True}}
    items = [{"id": number, "title": f"维护资料 {number}", "summary": f"维护细节 {number}" * 300, "source": "官方公告",
              "url": f"https://example.com/{number}"} for number in range(1, 13)]
    requests = []

    async def search_api(_base_url, _token, path, payload):
        assert path == "/search"
        requests.append(payload)
        return {"items": items, "evidence": items, "total": 126, "query": "维护", "range": "本周",
                "as_of": "2026-12-11T00:00:00", "next_offset": 12, "source_counts": {"official": 126}}

    plugin.client.api.side_effect = search_api
    async def generate(**kwargs):
        request = json.loads(kwargs["prompt"][1]["content"])
        assert request["total"] == 126 and len(request["evidence"]) == 12
        assert sum(len(message["content"].encode()) for message in kwargs["prompt"]) <= 8192
        assert kwargs["max_tokens"] == 650
        return {"response": json.dumps([{"text": "存在多条维护内容 https://invented.example/test", "refs": [1, 12, 999]}])}

    plugin.ctx.llm.generate.side_effect = generate
    context = {"platform": "qq", "group_id": "123", "user_id": "200", "stream_id": "group-session"}
    response = asyncio.run(plugin.tool_query(query_type="search", search="维护", days=7, summarize=True, **context))
    assert response["success"]
    report = json.loads(response["content"])
    assert requests == [{"umo": "maibot_qq:GroupMessage:123", "actor_id": "200", "query": "维护",
                         "days": 7, "offset": 0, "as_of": None, "limit": 12, "summarize": True}]
    plugin.ctx.llm.generate.assert_awaited_once()
    assert report["summarized"] and report["total"] == 126
    assert "汇总依据 12 条" in report["text"] and "https://example.com/12" in report["text"]
    assert "[999]" not in report["text"] and "invented.example" not in report["text"]
    plugin.ctx.llm.generate.side_effect = RuntimeError("暂时没有可用模型")
    response = asyncio.run(plugin.tool_query(query_type="search", search="维护", summarize=True, **context))
    result = json.loads(response["content"])
    assert not result["summarized"] and result["next_offset"] == len(result["items"]) == 12
    assert result["total"] == 126


def test_group_push_accepts_general_search_only_for_explicit_original_send(maibot_pkg):
    plugin = maibot_pkg.plugin
    umo = "maibot_qq:GroupMessage:777001"
    plugin.catalog = {"features": {"chat_push": True, "search": True}}
    plugin.targets[umo] = {"enabled": True, "tools": ["news"], "chat_push_enabled": True, "manager_ids": ["owner"]}
    host = {"platform": "qq", "group_id": "777001", "user_id": "owner", "stream_id": "group-session"}
    trigger = {"addressed": True, "message_id": "group-request-1"}
    for text in ("查近三天的维护消息，别发到本群", "请把维护相关的信息发到另一个群", "讨论一下「汇总后发到本群」"):
        response = asyncio.run(plugin.tool_push(search="维护", **host, _anisignal_trigger={**trigger, "text": text}))
        assert not response["success"]
    plugin.client.api.assert_not_awaited()

    plugin.client.api.return_value = {"delivery_id": 10, "status": "pending"}
    response = asyncio.run(plugin.tool_push(
        search="鸣潮 维护|鸣潮 补偿", days=7, source_type="official", summarize=True, **host,
        _anisignal_trigger={**trigger, "text": "用 AniSignal 查过去一周鸣潮的维护或补偿公告，汇总后发到本群"},
    ))
    assert response["success"]
    assert plugin.client.api.await_args.args[2:] == (
        "/push", {"umo": umo, "actor_id": "owner", "tool": "search", "query": "鸣潮 维护|鸣潮 补偿",
                  "days": 7, "source_type": "official", "summarize": True, "request_id": "group-request-1"},
    )


def test_command_patterns_and_webui_save_conflict(maibot_pkg):
    p = maibot_pkg.plugin
    # 核心查询/展开/订阅/提醒工具必须声明 visibility="visible"，否则在 MaiBot 默认关闭
    # tool_search_inject_top_level 时不会进入顶层 tools，OpenAI Responses 模型无法直接调用。
    for method in (p.tool_query, p.tool_expand, p.tool_subscription, p.tool_reminder):
        assert method._decorator_args[1].get("visibility") == "visible"

    # 确认 /资讯 无参数不触发本插件（避免与 MaiBot 其他资讯插件冲突），带关键词与 /情报资讯 正常触发。
    news_pattern = p.cmd_news._decorator_args[1]["pattern"]
    assert re.match(news_pattern, "/资讯") is None
    assert re.match(news_pattern, "/资讯 鸣潮") is not None
    assert re.match(news_pattern, "/情报资讯") is not None
    assert re.match(news_pattern, "/情报资讯 终末地") is not None

    # 命令回复走 Maisaka Replyer（bot 模式）。
    p.settings["targets"] = [
        maibot_pkg.cfg.default_target(
            {
                "name": "测试群",
                "umo": "maibot_qq:GroupMessage:30001",
                "enabled": True,
                "presentation": {"reply_mode": "bot"},
            }
        )
    ]
    asyncio.run(
        p.cmd_digest(
            stream_id="s-30001",
            platform="qq",
            group_id="30001",
            user_id="9001",
            text="/早报",
        )
    )
    assert p.ctx.maisaka.reply.generate.await_count == 1
    assert p.ctx.send.text.await_args.args[0] == "麦麦帮你整理好啦～"

    # WebUI 读取脱敏密钥 + 保存乐观并发冲突拦截。
    p.settings["tools_key"] = "tok_abcdefgh1234"
    state = asyncio.run(p.api_settings_load())
    assert state["connection"]["tools_key_set"] is True
    assert state["connection"]["tools_key_tail"] == "1234"
    assert "tok_abcdefgh1234" not in json.dumps(state)

    conflict = asyncio.run(
        p.api_settings_save(
            json.dumps({"revision": "stale-rev", "config": {"base_url": "https://anisignal.xyz", "targets": []}})
        )
    )
    assert conflict["saved"] is False
    assert conflict["status"] == 409

    p.client.api.side_effect = [{"targets": []}, {"targets": [], "identity": {"client_id": "mai"}}]
    ok = asyncio.run(
        p.api_settings_save(
            json.dumps(
                {
                    "revision": state["revision"],
                    "config": {
                        "base_url": "https://anisignal.xyz",
                        "tools_key": "",
                        "platforms": ["qq"],
                        "targets": [
                            {
                                "name": "保存测试群",
                                "umo": "maibot_qq:GroupMessage:40001",
                                "enabled": True,
                            }
                        ],
                    },
                }
            )
        )
    )
    assert ok["saved"] is True
    assert ok["sync"]["ready"] is True
    assert len(p.settings["targets"]) == 1
    assert p.settings["tools_key"] == "tok_abcdefgh1234"
    assert (p.ctx.paths.data_dir / "settings.json").is_file()


def test_stream_open_fallback_subscription_writeback_and_reminder_idempotency(maibot_pkg):
    p = maibot_pkg.plugin
    umo = "maibot_qq:GroupMessage:50001"
    p.settings["configuration_imported"] = True
    p.settings["targets"] = [
        maibot_pkg.cfg.default_target({"name": "新群", "umo": umo, "enabled": True})
    ]

    # 缓存未命中且 get_stream_by_group_id 返回 None 时，退回 chat.open_session 打开真实会话。
    p.ctx.chat.get_stream_by_group_id.return_value = None
    p.ctx.chat.open_session.return_value = {"stream_id": "opened-stream-50001"}
    resolved = asyncio.run(p.resolve_stream_id(umo))
    assert resolved == "opened-stream-50001"
    p.ctx.chat.open_session.assert_awaited_once_with(
        platform="qq",
        chat_type="group",
        group_id="50001",
        user_id="",
    )

    # 聊天修改订阅成功后同步写回本地 settings.json，防止下次同步覆盖。
    p.client.api.return_value = {
        "changed": True,
        "daily_enabled": True,
        "daily_time": "09:30",
        "updates_enabled": True,
        "revisions_enabled": True,
        "keywords": ["今汐"],
    }
    res_sub = asyncio.run(
        p.tool_subscription(
            action="daily",
            value="09:30",
            stream_id="opened-stream-50001",
            platform="qq",
            group_id="50001",
            user_id="10086",
        )
    )
    assert res_sub["success"] is True
    assert p.settings["targets"][0]["notifications"]["daily_time"] == "09:30"
    assert p.settings["targets"][0]["notifications"]["revisions_enabled"] is True
    persisted = maibot_pkg.cfg.load_settings_file(p.ctx.paths.data_dir / "settings.json")
    assert persisted["targets"][0]["notifications"]["daily_time"] == "09:30"

    # 定时提醒使用真实入站消息 ID 作为幂等 request_id。
    for user_id, message_id in [("10086", "real-msg-456"), ("20001", "another-actor-457")]:
        asyncio.run(p.hook_track_activity({
            "session_id": "opened-stream-50001",
            "platform": "qq",
            "message_id": message_id,
            "message_info": {"group_info": {"group_id": "50001"}, "user_info": {"user_id": user_id}},
        }))
    p.client.api.return_value = {"reminder": {"id": 7, "body": "付尾款"}}
    asyncio.run(
        p.tool_reminder(
            action="create",
            text="付尾款",
            due_at=(datetime.now(timezone.utc) + timedelta(hours=1)).isoformat(),
            stream_id="opened-stream-50001",
            platform="qq",
            group_id="50001",
            user_id="10086",
        )
    )
    rem_call = p.client.api.await_args
    assert rem_call.args[2] == "/reminders"
    assert rem_call.args[3]["request_id"] == "real-msg-456"
    assert rem_call.args[3]["actor_id"] == "10086"

    # [NO_REPLY] 与模型失败时均优雅保留原始正文。
    p.ctx.llm.generate.return_value = {"response": "[NO_REPLY]"}
    msg = asyncio.run(
        p.render_delivery({"umo": umo, "kind": "updates", "body": "原始快讯正文", "images": [], "max_images": 1})
    )
    assert msg.text == "原始快讯正文"


def test_webui_save_preserves_current_settings_on_write_failure(maibot_pkg):
    p = maibot_pkg.plugin
    p.settings["tools_key"] = "previous-token"
    revision = asyncio.run(p.build_view_state())["revision"]
    p.settings["tools_key"] = "rotated-token"
    payload = json.dumps({"revision": revision, "config": {"targets": [], "tools_key": "incoming-token"}})
    assert asyncio.run(p.api_settings_save(payload))["status"] == 409

    revision = asyncio.run(p.build_view_state())["revision"]
    payload = json.dumps({"revision": revision, "config": {"base_url": "https://new.example", "targets": []}})
    refused = asyncio.run(p.api_settings_save(payload))
    assert refused["status"] == 400 and "Token" in refused["error"]

    p.save_settings = AsyncMock(side_effect=OSError("write failed"))
    payload = json.dumps({"revision": revision, "config": {"targets": [], "tools_key": "incoming-token"}})
    assert asyncio.run(p.api_settings_save(payload))["status"] == 500
    assert p.settings["tools_key"] == "rotated-token"
    p.client.api.assert_not_awaited()


def test_cleared_webui_token_stays_cleared_on_reload(maibot_pkg):
    p = maibot_pkg.plugin
    p.settings["tools_key"] = "original-token"
    p.config.connection.tools_key = "native-token"
    revision = asyncio.run(p.build_view_state())["revision"]
    payload = json.dumps({"revision": revision, "config": {"clear_tools_key": True}})
    saved = asyncio.run(p.api_settings_save(payload))
    assert saved["saved"] and not saved["connection"]["tools_key_set"]

    p.settings = maibot_pkg.cfg.load_settings_file(p.ctx.paths.data_dir / "settings.json")
    p._merge_toml_connection(initial=True)
    assert p.settings["tools_key"] == ""
    p.client.api.assert_not_awaited()


def test_first_sync_preserves_other_plugin_sessions(maibot_pkg):
    p = maibot_pkg.plugin
    p.settings["tools_key"] = "test-token"
    p.client.api.return_value = {"targets": [{"umo": "dsh_onebot:GroupMessage:123"}]}
    asyncio.run(p.sync_now())
    assert "单独签发 Token" in p.sync_error
    assert not p.settings["configuration_imported"]
    assert p.client.api.await_count == 1
    assert p.client.api.await_args.args[2:] == ("/configuration", None)


def test_legacy_umo_uses_the_cached_host_stream_and_registered_identifier(maibot_pkg):
    p = maibot_pkg.plugin
    legacy = "qq:GroupMessage:12345"
    p.targets[legacy] = {"enabled": True, "tools": ["digest"]}
    p.settings["targets"] = [maibot_pkg.cfg.default_target({"umo": legacy})]
    p.ctx.chat.get_all_streams.return_value = [
        {"platform": "qq", "group_id": "12345", "session_id": "stream-1"},
        {"platform": "qq", "group_id": "12345", "session_id": "stream-2"},
    ]
    streams = asyncio.run(p.discover_streams())
    assert [row["stream_id"] for row in streams] == ["stream-1"]
    assert asyncio.run(p.resolve_stream_id(legacy)) == "stream-1"
    p.ctx.chat.get_stream_by_group_id.assert_not_awaited()
    state = asyncio.run(p.build_view_state())
    assert state["discovered_streams"] == []
    asyncio.run(p.tool_query(stream_id="stream-1", user_id="speaker"))
    assert p.client.query.await_args.args[2:4] == (legacy, "speaker")

    p.client.query.reset_mock()
    p.ctx.chat.get_all_streams.return_value = [{"platform": "qq", "user_id": "speaker", "session_id": "dm"}]
    asyncio.run(p.discover_streams())
    reply = asyncio.run(p.tool_query(stream_id="dm"))
    assert reply["success"] is False
    p.client.query.assert_not_awaited()


def test_http_client_keeps_api_errors_retryable_and_rejects_invalid_success(maibot_pkg):
    client = maibot_pkg.client.AniSignalClient()
    response = SimpleNamespace(status=503, raise_for_status=Mock(side_effect=ConnectionError("busy")))

    class Request:
        async def __aenter__(self):
            return response

        async def __aexit__(self, *_):
            return None

    calls = []

    def request(*args, **kwargs):
        calls.append((args, kwargs))
        return Request()

    client._session = SimpleNamespace(closed=False, request=request)
    with pytest.raises(ConnectionError):
        asyncio.run(client.api("https://example.com", "fixture-token", "/outbox/1/complete", {}))
    assert calls[-1][1]["allow_redirects"] is False

    response.status = 200
    response.text = AsyncMock(return_value="<html>maintenance</html>")
    with pytest.raises(ValueError, match="有效的 JSON"):
        asyncio.run(client.api("https://example.com", "fixture-token", "/configuration"))


def test_activity_hook_is_nonblocking_with_generous_timeout(maibot_pkg):
    """活跃度记录钩子应采用非阻塞观察模式与宽松超时，避免宿主机高负载抖动连带触发插件熔断。"""
    p = maibot_pkg.plugin
    track_args, track_kwargs = p.hook_track_activity._decorator_args
    assert track_args == ("chat.receive.before_process",)
    assert track_kwargs["mode"] == "observe"
    assert track_kwargs["timeout_ms"] >= 10000

    planner_args, planner_kwargs = p.hook_planner_before_request._decorator_args
    assert planner_args == ("maisaka.planner.before_request",)
    assert planner_kwargs["mode"] == "blocking"
    assert planner_kwargs["timeout_ms"] >= 10000


def test_sent_delivery_syncs_to_maisaka_history_and_unlocks_tools_on_quote_followup(maibot_pkg):
    """推送与卡片必须同步进 Maisaka 历史并记录消息 ID；群友直接引用推送追问时自动解锁展开工具。"""
    p = maibot_pkg.plugin
    umo = "maibot_qq:GroupMessage:900001"
    stream_id = "stream-hsr-group"
    p.configuration_ready = True
    p._umo_to_stream[umo] = stream_id
    p._stream_to_info[stream_id] = {
        "umo": umo, "platform": "qq", "group_id": "900001", "user_id": "", "name": "测试群A",
    }
    p.targets = {
        umo: {
            "umo": umo, "name": "测试群A", "enabled": True,
            "tools": ["digest", "news", "revisions"], "reminders_enabled": True,
        }
    }
    p.settings["targets"] = [
        maibot_pkg.cfg.default_target(
            {
                "name": "测试群A", "umo": umo, "enabled": True,
                "presentation": {"notification_style": "persona", "notification_format": "text"},
            }
        )
    ]
    p.ctx.send.hybrid.return_value = {"success": True, "sent": True, "message_id": "msg-delivery-1"}
    delivery = {
        "id": 3992,
        "receipt": "rcpt-3992",
        "umo": umo,
        "kind": "updates",
        "body": "1. 开发者电台新期发布\n包含5星角色兑换和玩法更新预告",
        "images": ["https://img.example/hsr-long.jpg"],
        "max_images": 1,
        "brief": {"mode": "updates", "items": [{"title": "开发者电台新期发布"}]},
    }
    asyncio.run(p.send_delivery(delivery))

    hybrid_kwargs = p.ctx.send.hybrid.await_args.kwargs
    assert hybrid_kwargs["sync_to_maisaka_history"] is True
    assert hybrid_kwargs["maisaka_source_kind"] == "guided_reply"
    assert hybrid_kwargs["return_details"] is True
    assert "开发者电台新期发布" in hybrid_kwargs["processed_plain_text"]

    # 已发通知映射应持久化落盘，模拟重启后重新加载仍能匹配。
    assert (p.ctx.paths.data_dir / "sent_deliveries.json").is_file()
    p._sent_deliveries = p._load_sent_deliveries_sync()
    assert p._sent_deliveries[stream_id]["msg-delivery-1"]["delivery_id"] == 3992

    # 群友直接引用该推送问「解读一下 太长不看」（未写 AniSignal），自动解锁展开与检索工具并带出 delivery_id。
    now = datetime.now()
    asyncio.run(
        p.hook_track_activity(
            {
                "session_id": stream_id, "platform": "qq", "timestamp": str(now.timestamp()),
                "message_id": "msg-quote-1",
                "message_info": {"group_info": {"group_id": "900001"}, "user_info": {"user_id": "20002"}},
                "raw_message": [
                    {"type": "reply", "data": {"target_message_id": "msg-delivery-1"}},
                    {"type": "text", "data": "解读一下 太长不看"},
                ],
            }
        )
    )
    tool_defs = [
        {"type": "function", "function": {"name": name}}
        for name in ("web_search", *maibot_pkg.mod._ANISIGNAL_TOOLS)
    ]
    base_items = [
        {"item_type": "SystemMessageItem", "meta": {"item_id": "sys"}, "parts": [{"type": "text", "text": "base"}]},
        {
            "item_type": "UserMessageItem",
            "meta": {"timestamp": (now - timedelta(seconds=60)).isoformat()},
            "parts": [{"type": "text", "text": '<message msg_id="msg-delivery-1" user="助手" is_self_message="true">\n1. 开发者电台新期发布'}],
        },
        {
            "item_type": "UserMessageItem",
            "meta": {"timestamp": now.isoformat()},
            "parts": [{"type": "text", "text": '<message msg_id="msg-quote-1" quote="msg-delivery-1" user="群友">\n解读一下 太长不看'}],
        },
    ]
    res = asyncio.run(
        p.hook_planner_before_request(session_id=stream_id, items=list(base_items), tool_definitions=list(tool_defs))
    )
    names = [d["function"]["name"] for d in res["modified_kwargs"]["tool_definitions"]]
    assert "anisignal_expand" in names
    assert "anisignal_query" in names
    assert "anisignal_push" not in names
    assert "anisignal_subscription" not in names
    sys_text = "\n".join(part["text"] for part in res["modified_kwargs"]["items"][0]["parts"])
    assert "delivery_id=3992" in sys_text
    assert "不要用外部网页搜索去搜「AniSignal」" in sys_text

    # 同一轮多步工具调用（Round 2 出现 anisignal_expand 返回）期间必须继续保留工具。
    round2_items = [
        *base_items,
        {"item_type": "FunctionCallItem", "tool_name": "anisignal_expand"},
        {"item_type": "FunctionCallOutputItem", "tool_name": "anisignal_expand", "output": "{}"},
    ]
    res_r2 = asyncio.run(
        p.hook_planner_before_request(session_id=stream_id, items=round2_items, tool_definitions=list(tool_defs))
    )
    names_r2 = [d["function"]["name"] for d in res_r2["modified_kwargs"]["tool_definitions"]]
    assert "anisignal_query" in names_r2 and "anisignal_expand" in names_r2

    # 本轮 reply 完成后进入下一轮普通聊天，不再误解锁。
    next_turn_items = [
        *round2_items,
        {"item_type": "FunctionCallOutputItem", "tool_name": "reply", "output": "ok"},
        {
            "item_type": "UserMessageItem",
            "meta": {"timestamp": (now + timedelta(seconds=10)).isoformat()},
            "parts": [{"type": "text", "text": '<message msg_id="msg-2" user="路人">\n今天晚饭吃啥'}],
        },
    ]
    res_next = asyncio.run(
        p.hook_planner_before_request(session_id=stream_id, items=next_turn_items, tool_definitions=list(tool_defs))
    )
    assert [d["function"]["name"] for d in res_next["modified_kwargs"]["tool_definitions"]] == ["web_search"]


def test_group_interjection_preserves_pending_anisignal_request_and_card_preserves_full_text(maibot_pkg):
    """群聊中旁人插话不得清除上一位群友的 AniSignal 请求；早报卡片须保留完整正文给 Maisaka。"""
    p = maibot_pkg.plugin
    umo = "maibot_qq:GroupMessage:900002"
    stream_id = "stream-group-b"
    p.configuration_ready = True
    p._umo_to_stream[umo] = stream_id
    p._stream_to_info[stream_id] = {
        "umo": umo, "platform": "qq", "group_id": "900002", "user_id": "", "name": "测试群B",
    }
    p.targets = {umo: {"umo": umo, "name": "测试群B", "enabled": True, "tools": ["digest", "news"]}}

    now = datetime.now()
    t1 = now - timedelta(seconds=3)
    # 群友 A 用口语请求 AniSignal，群友 B 紧接着插话。
    asyncio.run(p.hook_track_activity({
        "session_id": stream_id, "platform": "qq", "timestamp": str(t1.timestamp()), "message_id": "m-a",
        "message_info": {"group_info": {"group_id": "900002"}, "user_info": {"user_id": "userA"}},
        "raw_message": [{"type": "text", "data": "anisignal找一下今天的鸣潮公告"}],
    }))
    asyncio.run(p.hook_track_activity({
        "session_id": stream_id, "platform": "qq", "timestamp": str(now.timestamp()), "message_id": "m-b",
        "message_info": {"group_info": {"group_id": "900002"}, "user_info": {"user_id": "userB"}},
        "raw_message": [{"type": "text", "data": "哈哈哈笑死"}],
    }))
    tool_defs = [{"type": "function", "function": {"name": n}} for n in ("web_search", "anisignal_query", "anisignal_expand")]
    items = [
        {"item_type": "SystemMessageItem", "meta": {"item_id": "sys"}, "parts": [{"type": "text", "text": "base"}]},
        {"item_type": "UserMessageItem", "meta": {"timestamp": t1.isoformat()}, "parts": [{"type": "text", "text": "anisignal找一下今天的鸣潮公告"}]},
        {"item_type": "UserMessageItem", "meta": {"timestamp": now.isoformat()}, "parts": [{"type": "text", "text": "哈哈哈笑死"}]},
    ]
    res = asyncio.run(p.hook_planner_before_request(session_id=stream_id, items=items, tool_definitions=list(tool_defs)))
    assert "anisignal_query" in [d["function"]["name"] for d in res["modified_kwargs"]["tool_definitions"]]

    # 早报 PNG 卡片发送时，processed_plain_text 应保留完整早报正文（而非只剩开场白）。
    p.settings["targets"] = [
        maibot_pkg.cfg.default_target(
            {"name": "测试群B", "umo": umo, "enabled": True, "presentation": {"notification_format": "card"}}
        )
    ]
    p.ctx.send.hybrid.reset_mock()
    p.ctx.send.hybrid.return_value = {"success": True, "sent": True, "message_id": "msg-card-1"}
    brief = {"mode": "daily", "title": "今日速报", "date": "2026-12-14 08:00", "items": [{"title": "鸣潮4.0前瞻"}]}
    body = "1. 鸣潮4.0前瞻\n详细前瞻摘要"
    full_text = f"早安喵～\n\n{body}"
    orig_render = maibot_pkg.mod.render_brief_card_base64
    maibot_pkg.mod.render_brief_card_base64 = lambda *a, **k: base64.b64encode(b"\x89PNGfake").decode("ascii")
    try:
        sent, _ = asyncio.run(p.send_brief_message(umo, full_text, stream_id=stream_id, brief=brief, body=body))
    finally:
        maibot_pkg.mod.render_brief_card_base64 = orig_render
    assert sent is True
    assert "鸣潮4.0前瞻" in p.ctx.send.hybrid.await_args.kwargs["processed_plain_text"]
    assert p.ctx.send.hybrid.await_args.kwargs["sync_to_maisaka_history"] is True


def test_prefer_anisignal_opt_in_default_off_cache_stable_and_all_scope_query(maibot_pkg):
    """优先查询 AniSignal 默认关闭；开启后以静态提示词暴露只读查询工具，支持全站公开检索与拒绝回退。"""
    cfg = maibot_pkg.cfg
    p = maibot_pkg.plugin
    umo = "maibot_qq:GroupMessage:900001"
    stream_id = "stream-prefer"

    # 默认关闭，保存配置时校验并持久化，但不向服务端发送本地交互开关。
    base_target = cfg.default_target({"name": "测试群", "umo": umo, "enabled": True})
    assert base_target["interaction"]["prefer_anisignal"] is False
    norm, errs = cfg.normalize_view_target({**base_target, "interaction": {"prefer_anisignal": True}}, 0)
    assert errs == [] and norm["interaction"]["prefer_anisignal"] is True
    assert "prefer_anisignal" not in cfg.to_server_target(norm)
    assert "prefer_anisignal" in (PLUGIN_DIR / "webui" / "settings.html").read_text(encoding="utf-8")

    # 配置开启「优先查询 AniSignal」且服务端支持 all_scope_query。
    p.configuration_ready = True
    p.catalog = {"features": {"search": True, "all_scope_query": True}}
    p._umo_to_stream[umo] = stream_id
    p._stream_to_info[stream_id] = {
        "umo": umo, "platform": "qq", "group_id": "900001", "user_id": "", "name": "测试群",
    }
    p.targets = {
        umo: {
            "umo": umo, "name": "测试群", "enabled": True,
            "tools": ["digest", "news", "codes", "calendar"], "reminders_enabled": True,
            "chat_push_enabled": True, "manager_ids": ["20001"],
        }
    }
    p.settings["targets"] = [norm]

    tool_defs = [
        {"type": "function", "function": {"name": name}}
        for name in ("web_search", *maibot_pkg.mod._ANISIGNAL_TOOLS)
    ]
    now = datetime.now()
    items_t1 = [
        {"item_type": "SystemMessageItem", "meta": {"item_id": "sys"}, "parts": [{"type": "text", "text": "base"}]},
        {"item_type": "UserMessageItem", "meta": {"timestamp": now.isoformat()}, "parts": [{"type": "text", "text": "原神什么时候更新"}]},
    ]
    res1 = asyncio.run(p.hook_planner_before_request(session_id=stream_id, items=items_t1, tool_definitions=list(tool_defs)))
    names1 = [d["function"]["name"] for d in res1["modified_kwargs"]["tool_definitions"]]
    assert set(names1) == {"web_search", "anisignal_query", "anisignal_expand"}
    # 自动模式绝不发 /context 请求，避免增加延迟或破坏 Prompt Cache。
    p.client.api.assert_not_awaited()
    sys1 = "\n".join(part["text"] for part in res1["modified_kwargs"]["items"][0]["parts"])
    assert "优先查询 AniSignal" in sys1 and "web_search" in sys1 and "全站公开情报" in sys1

    # 下一轮常规对话注入的系统提示词必须逐字节一致（不含变动时间），保护 Prompt Cache。
    items_t2 = [
        {"item_type": "SystemMessageItem", "meta": {"item_id": "sys"}, "parts": [{"type": "text", "text": "base"}]},
        {"item_type": "UserMessageItem", "meta": {"timestamp": (now + timedelta(minutes=5)).isoformat()}, "parts": [{"type": "text", "text": "鸣潮今天有啥新消息"}]},
    ]
    res2 = asyncio.run(p.hook_planner_before_request(session_id=stream_id, items=items_t2, tool_definitions=list(tool_defs)))
    sys2 = "\n".join(part["text"] for part in res2["modified_kwargs"]["items"][0]["parts"])
    assert sys2 == sys1

    # 用户明确拒绝 AniSignal 时，即使开启优先查询也要完全隐藏 AniSignal 工具并保持原 items 不变。
    items_declined = [
        {"item_type": "SystemMessageItem", "meta": {"item_id": "sys"}, "parts": [{"type": "text", "text": "base"}]},
        {"item_type": "UserMessageItem", "meta": {"timestamp": now.isoformat()}, "parts": [{"type": "text", "text": "别用 AniSignal，直接联网查原神"}]},
    ]
    res_declined = asyncio.run(
        p.hook_planner_before_request(session_id=stream_id, items=list(items_declined), tool_definitions=list(tool_defs))
    )
    assert [d["function"]["name"] for d in res_declined["modified_kwargs"]["tool_definitions"]] == ["web_search"]
    assert res_declined["modified_kwargs"]["items"] == items_declined

    # 用户明确用 AniSignal 设提醒时，自动升级为完整显式模式（开放 reminder 与上下文）。
    t_explicit = now + timedelta(seconds=2)
    asyncio.run(p.hook_track_activity({
        "session_id": stream_id, "platform": "qq", "timestamp": str(t_explicit.timestamp()), "message_id": "m-rem",
        "message_info": {"group_info": {"group_id": "900001"}, "user_info": {"user_id": "20001"}},
        "raw_message": [{"type": "text", "data": "用 AniSignal 明天早上 8 点提醒我领原石"}],
    }))
    p.client.api.return_value = {"recent_notifications": []}
    items_exp = [
        {"item_type": "SystemMessageItem", "meta": {"item_id": "sys"}, "parts": [{"type": "text", "text": "base"}]},
        {"item_type": "UserMessageItem", "meta": {"timestamp": t_explicit.isoformat()}, "parts": [{"type": "text", "text": "用 AniSignal 明天早上 8 点提醒我领原石"}]},
    ]
    res_exp = asyncio.run(p.hook_planner_before_request(session_id=stream_id, items=items_exp, tool_definitions=list(tool_defs)))
    assert "anisignal_reminder" in [d["function"]["name"] for d in res_exp["modified_kwargs"]["tool_definitions"]]
    assert "<anisignal_context>" in "\n".join(part["text"] for part in res_exp["modified_kwargs"]["items"][0]["parts"])

    # 验证全站公开检索透传 scope="all"，空命中给出 web_search 回退提示；无参数早报保持订阅范围。
    host = {"platform": "qq", "group_id": "900001", "user_id": "20001", "stream_id": stream_id}
    p.client.api.reset_mock()
    p.client.api.return_value = {
        "items": [], "total": 0, "query": "冷门游戏", "range": "近7天",
        "as_of": "2026-12-14T14:00:00", "next_offset": None, "source_counts": {},
    }
    empty_search = json.loads(asyncio.run(p.tool_query(query_type="search", search="冷门游戏", **host))["content"])
    assert p.client.api.await_args.args[2] == "/search"
    assert p.client.api.await_args.args[3]["scope"] == "all"
    assert "web_search" in empty_search["notice"]

    p.client.query.reset_mock()
    asyncio.run(p.tool_query(query_type="codes", search="原神", **host))
    assert p.client.query.await_args.kwargs == {"scope": "all"}
    p.client.query.reset_mock()
    asyncio.run(p.tool_query(query_type="digest", search="", **host))
    assert p.client.query.await_args.kwargs == {}


def test_quoted_bot_reply_after_anisignal_query_keeps_query_tools_when_opt_in_off(maibot_pkg):
    """默认关闭自动检索时，引用机器人刚查完 AniSignal 后的常规 reply 追问仍自动保留查询工具。"""
    p = maibot_pkg.plugin
    umo = "maibot_qq:GroupMessage:900001"
    stream_id = "stream-followup"
    p.configuration_ready = True
    p._umo_to_stream[umo] = stream_id
    p._stream_to_info[stream_id] = {
        "umo": umo, "platform": "qq", "group_id": "900001", "user_id": "", "name": "测试群A",
    }
    p.targets = {
        umo: {
            "umo": umo, "name": "测试群A", "enabled": True,
            "tools": ["digest", "news"], "reminders_enabled": True,
        }
    }
    p.client.api.return_value = {"recent_notifications": []}
    tool_defs = [
        {"type": "function", "function": {"name": name}}
        for name in ("web_search", *maibot_pkg.mod._ANISIGNAL_TOOLS)
    ]
    now = datetime.now()
    items = [
        {"item_type": "SystemMessageItem", "meta": {"item_id": "sys"}, "parts": [{"type": "text", "text": "base"}]},
        {"item_type": "UserMessageItem", "meta": {"timestamp": (now - timedelta(seconds=40)).isoformat()}, "parts": [{"type": "text", "text": "去 AniSignal 查查原神更新"}]},
        {"item_type": "FunctionCallItem", "tool_call": {"call_id": "c1", "func_name": "anisignal_query"}},
        {"item_type": "FunctionCallOutputItem", "tool_name": "anisignal_query", "output": '{"total":0}'},
        {"item_type": "FunctionCallItem", "tool_call": {"call_id": "c2", "func_name": "reply"}},
        {"item_type": "FunctionCallOutputItem", "tool_name": "reply", "output": "ok"},
        {"item_type": "UserMessageItem", "meta": {"timestamp": (now - timedelta(seconds=30)).isoformat()}, "parts": [{"type": "text", "text": '<message msg_id="1901479701" user="助手" is_self_message="true">\n没查到哦'}]},
        {"item_type": "UserMessageItem", "meta": {"timestamp": now.isoformat()}, "parts": [{"type": "text", "text": '<message msg_id="1901479800" quote="1901479701" user="群友甲">\n那原神的最新动态是哪个，原样发一下'}]},
    ]
    res = asyncio.run(p.hook_planner_before_request(session_id=stream_id, items=list(items), tool_definitions=list(tool_defs)))
    names = [d["function"]["name"] for d in res["modified_kwargs"]["tool_definitions"]]
    assert set(names) == {"web_search", "anisignal_query", "anisignal_expand"}

    # 引用非 AniSignal 轮次的普通回复不得误解锁。
    unrelated = [
        *items[:-1],
        {"item_type": "UserMessageItem", "meta": {"timestamp": (now - timedelta(seconds=15)).isoformat()}, "parts": [{"type": "text", "text": "晚饭吃啥"}]},
        {"item_type": "FunctionCallItem", "tool_call": {"call_id": "c3", "func_name": "reply"}},
        {"item_type": "FunctionCallOutputItem", "tool_name": "reply", "output": "ok"},
        {"item_type": "UserMessageItem", "meta": {"timestamp": (now - timedelta(seconds=10)).isoformat()}, "parts": [{"type": "text", "text": '<message msg_id="1901479999" user="助手" is_self_message="true">\n吃炸鸡'}]},
        {"item_type": "UserMessageItem", "meta": {"timestamp": now.isoformat()}, "parts": [{"type": "text", "text": '<message msg_id="1901480000" quote="1901479999" user="群友甲">\n我也想吃'}]},
    ]
    res_unrelated = asyncio.run(
        p.hook_planner_before_request(session_id=stream_id, items=unrelated, tool_definitions=list(tool_defs))
    )
    assert [d["function"]["name"] for d in res_unrelated["modified_kwargs"]["tool_definitions"]] == ["web_search"]


def test_image_send_has_bounded_extra_time(maibot_pkg, monkeypatch):
    """图文发送按附图数量动态延长超时上限（25s / 50s / 90s），超时后仍不重发。"""
    p = maibot_pkg.plugin
    umo = "maibot_qq:GroupMessage:900001"
    p._umo_to_stream[umo] = "stream-img-timeout"
    p.settings["targets"] = [
        maibot_pkg.cfg.default_target(
            {"name": "图群", "umo": umo, "enabled": True, "presentation": {"notification_format": "text"}}
        )
    ]
    deadlines: list[float] = []
    real_wait_for = asyncio.wait_for

    async def record_wait_for(awaitable, timeout):
        deadlines.append(timeout)
        return await real_wait_for(awaitable, timeout=timeout)

    monkeypatch.setattr(maibot_pkg.mod.asyncio, "wait_for", record_wait_for)
    for count in (0, 1, 9):
        asyncio.run(
            p.send_brief_message(umo, "动态正文", images=[f"https://img.example/{i}.jpg" for i in range(count)], max_images=9)
        )
    assert deadlines == [25, 50, 90]


def test_tool_query_and_expand_deliver_native_anisignal_format_without_links_by_default(maibot_pkg):
    """news 等推送型查询默认按 AniSignal 原生图文格式直发（不含链接、无点评）；search 查具体问题默认不直发以免发错。"""
    p = maibot_pkg.plugin
    umo = "maibot_qq:GroupMessage:900001"
    stream_id = "stream-direct"
    p.configuration_ready = True
    p.catalog = {"features": {"search": True, "all_scope_query": True, "query_limit": True}}
    p._umo_to_stream[umo] = stream_id
    p._stream_to_info[stream_id] = {
        "umo": umo, "platform": "qq", "group_id": "900001", "user_id": "", "name": "测试群A",
    }
    p.targets = {
        umo: {
            "umo": umo, "name": "测试群A", "enabled": True,
            "tools": ["digest", "news", "codes", "calendar"], "reminders_enabled": True,
        }
    }
    p.settings["targets"] = [
        maibot_pkg.cfg.default_target(
            {"name": "测试群A", "umo": umo, "enabled": True, "notifications": {"max_images": 2}}
        )
    ]
    host = {"platform": "qq", "group_id": "900001", "user_id": "20001", "stream_id": stream_id}

    # 1. query_type="news" 查 AI 最新消息：自动传 limit=5，按原生推送格式直发且默认去掉链接，记录 query_id。
    ai_body = "\n\n".join(
        [
            "AI 快讯 · 5 条",
            *[
                f"{'①②③④⑤'[i - 1]} {'[传闻] ' if i == 2 else ''}AI 动态标题 {i}\n摘要内容 {i}。\n媒体{i} · 12/14 10:0{i}\nhttps://news.example/ai/{i}"
                for i in range(1, 6)
            ],
        ]
    )
    p.client.query.return_value = (
        {
            "text": ai_body,
            "items": [{"id": i, "title": f"AI 动态标题 {i}"} for i in range(1, 6)],
            "brief": {"mode": "updates", "items": [{"id": i, "title": f"AI 动态标题 {i}"} for i in range(1, 6)]},
            "query_id": "a" * 32,
            "images": [],
        },
        True,
    )
    p.ctx.send.text.reset_mock()
    p.ctx.send.text.return_value = {"success": True, "sent": True, "message_id": "msg-ai-1"}

    res_ai = json.loads(asyncio.run(p.tool_query(query_type="news", search="AI", **host))["content"])
    assert p.client.query.await_args.kwargs == {"scope": "all", "limit": 5}
    assert res_ai["delivered"] is True
    assert res_ai["delivered_count"] == 5
    assert res_ai["include_links"] is False
    assert "stop" in res_ai["notice"]
    p.ctx.send.text.assert_awaited_once()
    sent_ai = p.ctx.send.text.await_args.args[0]
    assert sent_ai.startswith("AI 快讯 · 5 条\n")
    assert "⑤ AI 动态标题 5" in sent_ai
    assert "http" not in sent_ai
    assert p.ctx.send.text.await_args.kwargs["sync_to_maisaka_history"] is True
    assert p._sent_deliveries[stream_id]["msg-ai-1"]["query_id"] == "a" * 32

    # 2. query_type="news" 带官方配图时走 send_brief_message / ctx.send.hybrid 图文合发（原生推送格式）。
    p.client.query.return_value = (
        {
            "text": "崩坏星穹铁道｜4.8版本「来自胶卷的旅客」前瞻回顾长图\nB站官号 · 12/11 20:20\nhttps://t.bilibili.com/1280556963345727510",
            "items": [{"id": 99, "title": "4.8版本前瞻回顾长图", "image": "https://img.example/hsr-48.jpg"}],
            "images": ["https://img.example/hsr-48.jpg"],
            "brief": {"mode": "updates", "items": [{"id": 99, "title": "4.8版本前瞻回顾长图"}]},
            "query_id": "b" * 32,
        },
        True,
    )
    p.ctx.send.hybrid.reset_mock()
    p.ctx.send.hybrid.return_value = {"success": True, "sent": True, "message_id": "msg-hsr-img"}
    res_game = json.loads(asyncio.run(p.tool_query(query_type="news", search="崩铁 4.8", **host))["content"])
    assert res_game["delivered"] is True and res_game["delivered_images"] == 1
    p.ctx.send.hybrid.assert_awaited_once()
    hybrid_segs = p.ctx.send.hybrid.await_args.args[0]
    assert hybrid_segs[0]["type"] == "text" and "4.8版本" in hybrid_segs[0]["content"]
    assert "http" not in hybrid_segs[0]["content"]
    assert hybrid_segs[1]["type"] == "image"

    # include_links=True 时保留真实链接；send_direct=False 不直发。
    p.ctx.send.hybrid.reset_mock()
    res_links = json.loads(
        asyncio.run(p.tool_query(query_type="news", search="崩铁 4.8", include_links=True, **host))["content"]
    )
    assert res_links["delivered"] is True and res_links["include_links"] is True
    assert "https://t.bilibili.com/1280556963345727510" in p.ctx.send.hybrid.await_args.args[0][0]["content"]

    p.ctx.send.hybrid.reset_mock()
    p.ctx.send.text.reset_mock()
    res_nodirect = json.loads(
        asyncio.run(p.tool_query(query_type="news", search="崩铁 4.8", send_direct=False, **host))["content"]
    )
    assert res_nodirect["delivered"] is False
    p.ctx.send.hybrid.assert_not_awaited()
    p.ctx.send.text.assert_not_awaited()

    # 3. query_type="search" 默认 send_direct=False（用于查档案回答「崩铁什么时候更新」等具体问题，不盲目直发无关条目）。
    p.client.api.return_value = {
        "items": [
            {
                "id": 99,
                "title": "《崩坏：星穹铁道》4.8版本更新公告",
                "summary": "将于2026年12月23日上线，补偿300星琼 https://t.bilibili.com/1280556963345727510",
                "community": "hsr",
                "community_label": "崩坏星穹铁道",
                "source": "B站 崩坏星穹铁道",
                "url": "https://t.bilibili.com/1280556963345727510",
                "identity": "official",
                "published_label": "发布：12/11 20:15",
            }
        ],
        "total": 1, "query": "崩铁 更新", "range": "近7天",
        "as_of": "2026-12-14T15:00:00", "next_offset": None, "source_counts": {"official": 1},
    }
    p.ctx.send.text.reset_mock()
    res_search = json.loads(asyncio.run(p.tool_query(query_type="search", search="崩铁 更新", **host))["content"])
    assert res_search["delivered"] is False and res_search["total"] == 1
    p.ctx.send.text.assert_not_awaited()

    # 显式传 send_direct=True 时 search 也可按无链接格式直发。
    res_search_direct = json.loads(
        asyncio.run(p.tool_query(query_type="search", search="崩铁 更新", send_direct=True, **host))["content"]
    )
    assert res_search_direct["delivered"] is True
    assert "http" not in p.ctx.send.text.await_args.args[0]

    # 4. 空结果（检索 0 条 / 空兑换码）绝不直发，便于 Planner 无缝回退 web_search。
    p.ctx.send.text.reset_mock()
    p.client.api.return_value = {
        "items": [], "total": 0, "query": "不存在", "range": "近7天",
        "as_of": "2026-12-14T15:00:00", "next_offset": None, "source_counts": {},
    }
    res_empty = json.loads(asyncio.run(p.tool_query(query_type="search", search="不存在", **host))["content"])
    assert res_empty["delivered"] is False and "web_search" in res_empty["notice"]
    p.ctx.send.text.assert_not_awaited()

    p.client.query.return_value = ({"text": "全站 · 可用兑换码\n更新于 2026/12/14 15:00\n当前没有可用的兑换码。", "items": []}, True)
    res_empty_codes = json.loads(asyncio.run(p.tool_query(query_type="codes", search="原神", **host))["content"])
    assert res_empty_codes["delivered"] is False and "web_search" in res_empty_codes["notice"]
    p.ctx.send.text.assert_not_awaited()

    # 5. 展开工具支持 1–8 条、带图时图文直发且默认不附链接；显式 include_links=True 才附原文链接。
    p.client.api.return_value = {
        "text": "4.8版本更新公告\n详细公告正文\n来源：B站官号 · 发布：12/11 20:15\nhttps://t.bilibili.com/1280556963345727510",
        "item": {"title": "4.8版本更新公告", "image": "https://img.example/hsr-48.jpg"},
    }
    p.ctx.send.hybrid.reset_mock()
    res_exp = json.loads(asyncio.run(p.tool_expand(number=4, delivery_id=3992, **host))["content"])
    assert res_exp["delivered"] is True and res_exp["include_links"] is False and res_exp["delivered_images"] == 1
    assert "http" not in p.ctx.send.hybrid.await_args.args[0][0]["content"]
    assert "详细公告正文" in p.ctx.send.hybrid.await_args.args[0][0]["content"]
    assert p.ctx.send.hybrid.await_args.args[0][1]["type"] == "image"

    p.ctx.send.hybrid.reset_mock()
    res_exp_link = json.loads(
        asyncio.run(p.tool_expand(number=4, delivery_id=3992, include_links=True, **host))["content"]
    )
    assert res_exp_link["delivered"] is True and res_exp_link["include_links"] is True
    assert "https://t.bilibili.com/1280556963345727510" in p.ctx.send.hybrid.await_args.args[0][0]["content"]


def test_anisignal_format_phrase_triggers_and_mid_turn_direct_send_keeps_round2_tools(maibot_pkg):
    """「按照 AniSignal 的格式发」触发显式模式；工具直发写入自身历史后不打断同一轮 Round 2 缓存与工具列表。"""
    req = maibot_pkg.mod._ANISIGNAL_REQUEST
    assert req.search("@助手 按照AniSignal 的格式发")
    assert req.search("按 AniSignal 格式重发一下")
    assert req.search("AniSignal 的原文发出来")
    assert not req.search("朋友提到过 AniSignal")

    p = maibot_pkg.plugin
    umo = "maibot_qq:GroupMessage:900001"
    stream_id = "stream-midturn"
    p.configuration_ready = True
    p._umo_to_stream[umo] = stream_id
    p._stream_to_info[stream_id] = {
        "umo": umo, "platform": "qq", "group_id": "900001", "user_id": "", "name": "测试群A",
    }
    p.targets = {umo: {"umo": umo, "name": "测试群A", "enabled": True, "tools": ["digest", "news"]}}
    p.client.api.return_value = {"recent_notifications": []}

    now = datetime.now()
    asyncio.run(p.hook_track_activity({
        "session_id": stream_id, "platform": "qq", "timestamp": str(now.timestamp()), "message_id": "m-fmt",
        "message_info": {"group_info": {"group_id": "900001"}, "user_info": {"user_id": "20001"}},
        "raw_message": [{"type": "text", "data": "按照AniSignal 的格式发星铁最新动态"}],
    }))
    tool_defs = [{"type": "function", "function": {"name": n}} for n in ("web_search", "anisignal_query", "anisignal_expand")]
    round2_items = [
        {"item_type": "SystemMessageItem", "meta": {"item_id": "sys"}, "parts": [{"type": "text", "text": "base"}]},
        {"item_type": "UserMessageItem", "meta": {"timestamp": now.isoformat()}, "parts": [{"type": "text", "text": "按照AniSignal 的格式发星铁最新动态"}]},
        {"item_type": "FunctionCallItem", "tool_call": {"call_id": "c1", "func_name": "anisignal_query"}},
        {"item_type": "UserMessageItem", "meta": {"timestamp": (now + timedelta(seconds=1)).isoformat()}, "parts": [{"type": "text", "text": '<message msg_id="m-direct" user="助手" is_self_message="true">\n崩坏：星穹铁道｜4.8版本更新公告'}]},
        {"item_type": "FunctionCallOutputItem", "tool_name": "anisignal_query", "output": '{"delivered":true}'},
    ]
    res_r2 = asyncio.run(p.hook_planner_before_request(session_id=stream_id, items=round2_items, tool_definitions=list(tool_defs)))
    assert "anisignal_query" in [d["function"]["name"] for d in res_r2["modified_kwargs"]["tool_definitions"]]

    # 本轮 stop 后进入下一轮普通聊天，恢复关闭状态。
    next_turn = [
        *round2_items,
        {"item_type": "FunctionCallOutputItem", "tool_name": "stop", "output": "ok"},
        {"item_type": "UserMessageItem", "meta": {"timestamp": (now + timedelta(seconds=10)).isoformat()}, "parts": [{"type": "text", "text": "今天吃啥"}]},
    ]
    res_next = asyncio.run(p.hook_planner_before_request(session_id=stream_id, items=next_turn, tool_definitions=list(tool_defs)))
    assert [d["function"]["name"] for d in res_next["modified_kwargs"]["tool_definitions"]] == ["web_search"]


def test_continuous_followup_window_when_prefer_anisignal_off(maibot_pkg):
    """默认关闭融入时：同发言人刚用过 AniSignal 的 120 秒内 @ 追问自动开放只读工具；未 @、旁人、超 3 条插话、超时或拒绝均不触发。"""
    p = maibot_pkg.plugin
    umo = "maibot_qq:GroupMessage:900001"
    stream_id = "stream-cont-followup"
    p.configuration_ready = True
    p.catalog = {"features": {"search": True, "all_scope_query": True, "query_limit": True}}
    p._umo_to_stream[umo] = stream_id
    p._stream_to_info[stream_id] = {
        "umo": umo, "platform": "qq", "group_id": "900001", "user_id": "", "name": "测试群A",
    }
    p.targets = {
        umo: {
            "umo": umo, "name": "测试群A", "enabled": True,
            "tools": ["digest", "news"], "reminders_enabled": True,
            "chat_push_enabled": True, "manager_ids": ["20001"],
        }
    }
    p.settings["targets"] = [
        maibot_pkg.cfg.default_target({"name": "测试群A", "umo": umo, "enabled": True})
    ]
    assert p._prefer_anisignal(umo) is False

    tool_defs = [
        {"type": "function", "function": {"name": name}}
        for name in ("web_search", *maibot_pkg.mod._ANISIGNAL_TOOLS)
    ]
    host = {"platform": "qq", "group_id": "900001", "user_id": "20001", "stream_id": stream_id}
    p.client.query.return_value = ({"text": "碧蓝航线动态正文", "items": [{"id": 1, "title": "碧蓝活动"}]}, True)
    p.ctx.send.text.return_value = {"success": True, "sent": True, "message_id": "msg-blhx-1"}

    # 1. 用户 A 成功调用一次 anisignal_query，建立短时连续追问窗口。
    res_q = asyncio.run(p.tool_query(query_type="news", search="碧蓝", **host))
    assert res_q["success"] is True
    assert (stream_id, "20001") in p._recent_anisignal_turns

    now = datetime.now()

    def inbound(ts, user_id, text, msg_id, *, at_target=None):
        raw = []
        if at_target:
            raw.append({"type": "at", "data": {"target_user_id": at_target}})
        raw.append({"type": "text", "data": text})
        return {
            "session_id": stream_id, "platform": "qq", "account_id": "bot-10000",
            "timestamp": str(ts.timestamp()), "message_id": msg_id,
            "message_info": {"group_info": {"group_id": "900001"}, "user_info": {"user_id": user_id}},
            "raw_message": raw,
        }

    def run_planner(ts, text):
        items = [
            {"item_type": "SystemMessageItem", "meta": {"item_id": "sys"}, "parts": [{"type": "text", "text": "base"}]},
            {"item_type": "UserMessageItem", "meta": {"timestamp": ts.isoformat()}, "parts": [{"type": "text", "text": text}]},
        ]
        res = asyncio.run(p.hook_planner_before_request(session_id=stream_id, items=items, tool_definitions=list(tool_defs)))
        names = [d["function"]["name"] for d in res["modified_kwargs"]["tool_definitions"]]
        sys_txt = "\n".join(part["text"] for part in res["modified_kwargs"]["items"][0]["parts"])
        return names, sys_txt

    # 2. 用户 A 未 @ 机器人、或 @ 了别人、或旁人用户 B @ 机器人，均不触发连续追问。
    p.client.api.reset_mock()
    for idx, (uid, txt, target_at) in enumerate([
        ("20001", "崩铁的呢", None),
        ("20001", "崩铁的呢", "other-999"),
        ("20002", "崩铁的呢", "bot-10000"),
    ], 1):
        ts = now + timedelta(seconds=idx)
        asyncio.run(p.hook_track_activity(inbound(ts, uid, txt, f"m-neg-{idx}", at_target=target_at)))
        names, _ = run_planner(ts, txt)
        assert names == ["web_search"]
    p.client.api.assert_not_awaited()

    # 3. 以上恰好穿插了 3 条消息（<= 3 上限），此时用户 A 紧接着 @ 机器人追问「崩铁的呢」仍自动开放只读查询工具，且不查 /context。
    ts_hit = now + timedelta(seconds=20)
    asyncio.run(p.hook_track_activity(inbound(ts_hit, "20001", "崩铁的呢", "m-hit-1", at_target="bot-10000")))
    names_hit, sys_hit = run_planner(ts_hit, "@助手 崩铁的呢")
    assert set(names_hit) == {"web_search", "anisignal_query", "anisignal_expand"}
    assert "2 分钟内使用过 AniSignal" in sys_hit
    p.client.api.assert_not_awaited()

    # 4. 穿插 >= 4 条其他消息后，窗口自动失效，不再开放 AniSignal 工具。
    p._record_anisignal_turn(stream_id, "20001")
    for idx in range(1, 5):
        asyncio.run(p.hook_track_activity(inbound(now + timedelta(seconds=30 + idx), "20002", f"闲聊{idx}", f"m-chat-{idx}")))
    ts_over = now + timedelta(seconds=40)
    asyncio.run(p.hook_track_activity(inbound(ts_over, "20001", "原神的呢", "m-over", at_target="bot-10000")))
    names_over, _ = run_planner(ts_over, "@助手 原神的呢")
    assert names_over == ["web_search"]

    # 5. 超过 120 秒后窗口失效。
    p._record_anisignal_turn(stream_id, "20001")
    p._recent_anisignal_turns[(stream_id, "20001")]["mono"] -= maibot_pkg.mod.FOLLOWUP_WINDOW_SECONDS + 1
    ts_exp = now + timedelta(seconds=150)
    asyncio.run(p.hook_track_activity(inbound(ts_exp, "20001", "鸣潮的呢", "m-exp", at_target="bot-10000")))
    names_exp, _ = run_planner(ts_exp, "@助手 鸣潮的呢")
    assert names_exp == ["web_search"]

    # 6. 用户明确说「别用 AniSignal」立即清除窗口，后续追问不再触发。
    p._record_anisignal_turn(stream_id, "20001")
    ts_dec = now + timedelta(seconds=160)
    asyncio.run(p.hook_track_activity(inbound(ts_dec, "20001", "别用 AniSignal", "m-dec", at_target="bot-10000")))
    assert (stream_id, "20001") not in p._recent_anisignal_turns
    ts_after_dec = now + timedelta(seconds=165)
    asyncio.run(p.hook_track_activity(inbound(ts_after_dec, "20001", "原神的呢", "m-after-dec", at_target="bot-10000")))
    names_after_dec, _ = run_planner(ts_after_dec, "@助手 原神的呢")
    assert names_after_dec == ["web_search"]


def test_maibot_calendar_items_fallback_and_compact_ai_news_card(maibot_pkg):
    tpl = maibot_pkg.tpl
    p = maibot_pkg.plugin
    cal_body = "接下来 24 小时，有 3 项活动或卡池截止：\n· 碧蓝航线 今天 23:59 截止：满赠活动"
    cal_row = {
        "kind": "calendar",
        "body": cal_body,
        "images": [],
        "brief": {
            "mode": "calendar",
            "title": "日程提醒",
            "items": [{
                "title": "日程提醒",
                "summary": "3 项活动或卡池截止",
                "calendar_entries": [{"title": "满赠活动", "kind": "activity", "stage_at": "2026-12-16T15:59:00"}],
                "sources": [{"title": "满赠活动", "kind": "activity", "stage_at": "2026-12-16T15:59:00"}],
            }],
        },
    }
    msg = tpl.render_notification(
        cal_row,
        {
            "notification_template": "{intro}\n\n{items}",
            "notification_item_template": "{index}. {title}\n{summary}\n发布时间：{time}\n来源：{source}\n{images}",
        },
        intro="顺手看眼到期项。",
    )
    assert msg.text == "顺手看眼到期项。\n\n" + cal_body
    assert "发布时间：" not in msg.text and "来源：" not in msg.text

    # 紧凑 AI 快讯合集（2~6 条）支持情报笺卡片渲染；单条走轻文本。
    ai_brief = {
        "mode": "updates",
        "compact_news": True,
        "title": "AI 快讯",
        "date": "12/17",
        "omitted_count": 5,
        "items": [
            {"title": f"AI 快讯标题 {i}", "community": "ai", "source_label": "TechCrunch · AI",
             "published_label": f"发布：12/17 09:0{i}", "news": {"kind": "rumor" if i == 2 else "report"}}
            for i in range(1, 7)
        ],
    }
    assert tpl.is_card_brief(ai_brief) is True
    assert tpl.is_card_brief({**ai_brief, "items": ai_brief["items"][:1]}) is False
    font = maibot_pkg.card.find_chinese_font()
    if font:
        b64 = maibot_pkg.card.render_brief_card_base64(ai_brief, detail_hint="查看详情：/展开 2")
        raw = base64.b64decode(b64)
        assert raw.startswith(b"\x89PNG\r\n\x1a\n")

    # send_brief_message 对多条紧凑 AI 快讯走 hybrid（开场 + 卡片），单条走纯文本。
    umo = "maibot_qq:GroupMessage:607017290"
    p.settings["targets"] = [{"umo": umo, "presentation": {"notification_format": "card"}}]
    p._umo_to_stream[umo] = "stream-ai-group"
    p.ctx.send.text.reset_mock()
    p.ctx.send.hybrid.reset_mock()
    p.ctx.send.text.return_value = {"sent": True, "message_id": "m-single"}
    p.ctx.send.hybrid.return_value = {"sent": True, "message_id": "m-card"}

    sent_single, _ = asyncio.run(
        p.send_brief_message(umo, "开场\n\n单条快讯", brief={**ai_brief, "items": ai_brief["items"][:1]}, body="单条快讯")
    )
    assert sent_single is True
    p.ctx.send.text.assert_awaited_once()
    p.ctx.send.hybrid.assert_not_awaited()

    if font:
        sent_card, _ = asyncio.run(
            p.send_brief_message(umo, "开场\n\n多条清单", brief=ai_brief, body="多条清单")
        )
        assert sent_card is True
        p.ctx.send.hybrid.assert_awaited_once()
        segs = p.ctx.send.hybrid.await_args.args[0]
        assert any(seg.get("type") == "image" for seg in segs)


def test_maibot_link_mode_config_and_unified_no_links_enforcement(maibot_pkg):
    """不发链接模式应统一拦住修订/动态/汇总/卡片/命令/工具与上下文索引中的全部网址，同时不影响实际图片与卡片发送。"""
    cfg = maibot_pkg.cfg
    p = maibot_pkg.plugin
    umo = "maibot_qq:GroupMessage:875802534"
    stream_id = "stream-no-links"

    # 1. 配置归一化、默认值与设置页选项校验（link_mode 留在本插件，不下发服务端）。
    base_target = cfg.default_target({"name": "测试群", "umo": umo, "enabled": True})
    assert base_target["presentation"]["link_mode"] == "default"
    norm, errs = cfg.normalize_view_target(
        {**base_target, "presentation": {**base_target["presentation"], "link_mode": "no_links"}}, 0
    )
    assert errs == [] and norm["presentation"]["link_mode"] == "no_links"
    assert "link_mode" not in cfg.to_server_target(norm)
    _, bad_errs = cfg.normalize_view_target(
        {**base_target, "presentation": {**base_target["presentation"], "link_mode": "block_all"}}, 0
    )
    assert any("链接发送模式" in e for e in bad_errs)
    html_src = (PLUGIN_DIR / "webui" / "settings.html").read_text(encoding="utf-8")
    assert "pres-link-mode" in html_src and "no_links" in html_src

    p.configuration_ready = True
    p.catalog = {"features": {"search": True, "all_scope_query": True, "query_limit": True}}
    p._umo_to_stream[umo] = stream_id
    p._stream_to_info[stream_id] = {
        "umo": umo, "platform": "qq", "group_id": "875802534", "user_id": "", "name": "测试群",
    }
    p.targets = {
        umo: {
            "umo": umo, "name": "测试群", "enabled": True,
            "tools": ["digest", "news", "products", "revisions"], "reminders_enabled": True,
        }
    }
    p.settings["targets"] = [norm]

    # 2. 官方公告修订推送（带 b23.tv 与 anisignal.xyz 对比链接）：文本与回执均不含链接，但附图仍正常发送。
    p.ctx.llm.generate.return_value = "暗改提醒，点 https://b23.tv/intro 看"
    p.ctx.send.hybrid.reset_mock()
    p.ctx.send.hybrid.return_value = {"success": True, "sent": True, "message_id": "msg-rev-1"}
    p.client.api.reset_mock()
    revision_delivery = {
        "id": 5001,
        "receipt": "rcpt-5001",
        "umo": umo,
        "kind": "revisions",
        "body": (
            "【官方公告修订】崩坏星穹铁道\n"
            "新：3.8版本周边专题页：https://b23.tv/ZWBQeTo\n"
            "查看完整对比：https://anisignal.xyz/contents/58743#revisions"
        ),
        "images": ["https://img.example/rev.jpg"],
        "max_images": 1,
        "brief": {"mode": "revisions", "items": [{"title": "3.8周边修订"}]},
    }
    asyncio.run(p.send_delivery(revision_delivery))
    p.ctx.send.hybrid.assert_awaited_once()
    rev_segs = p.ctx.send.hybrid.await_args.args[0]
    rev_text = rev_segs[0]["content"]
    assert "http" not in rev_text and "b23.tv" not in rev_text and "anisignal.xyz" not in rev_text
    assert "新：3.8版本周边专题页" in rev_text
    assert rev_segs[1]["type"] == "image"
    assert "http" not in p.ctx.send.hybrid.await_args.kwargs["processed_plain_text"]
    ack_payload = p.client.api.await_args.args[3]
    assert "http" not in ack_payload["rendered_body"] and "anisignal.xyz" not in ack_payload["rendered_body"]

    # 3. 检索汇总推送（mode=search, summarize=True）在 no_links 模式下不输出引用 URL。
    p.ctx.llm.generate.return_value = '[{"text": "已确认补偿方案 https://evil.test/x", "refs": [1]}]'
    p.ctx.send.text.reset_mock()
    p.ctx.send.text.return_value = {"success": True, "sent": True, "message_id": "msg-search-sum"}
    search_delivery = {
        "id": 5002,
        "receipt": "rcpt-5002",
        "umo": umo,
        "kind": "manual",
        "body": "原检索正文 https://anisignal.xyz/search",
        "images": [],
        "brief": {
            "mode": "search",
            "summarize": True,
            "query": "补偿",
            "range": "近7天",
            "total": 1,
            "items": [{"title": "维护补偿公告 https://b23.tv/x", "summary": "补偿300星琼", "url": "https://t.bilibili.com/123"}],
        },
    }
    asyncio.run(p.send_delivery(search_delivery))
    sum_text = p.ctx.send.text.await_args.args[0]
    assert "已确认补偿方案" in sum_text
    assert "http" not in sum_text and "b23.tv" not in sum_text and "bilibili.com" not in sum_text

    # 4. 卡片模式：卡片 brief 经脱链处理，且卡外 lead 仅保留开场语，不会把脱链后的正文重复发一遍。
    captured_brief = {}
    orig_render = maibot_pkg.mod.render_brief_card_base64

    def fake_render(brief, *args, **kwargs):
        captured_brief["brief"] = brief
        return base64.b64encode(b"\x89PNGfake").decode("ascii")

    maibot_pkg.mod.render_brief_card_base64 = fake_render
    try:
        p.ctx.send.hybrid.reset_mock()
        daily_body = "1. 鸣潮前瞻 https://b23.tv/wuwa\n详情见 anisignal.xyz/events/1"
        daily_brief = {
            "mode": "daily",
            "title": "今日速报",
            "date": "2026-12-22 08:30",
            "items": [{"title": "鸣潮前瞻 https://b23.tv/wuwa", "summary": "前瞻摘要 78ai.me", "url": "https://b23.tv/wuwa"}],
        }
        msg = p.notification_message({"umo": umo, "kind": "daily", "body": daily_body, "brief": daily_brief}, intro="早安")
        asyncio.run(p.send_brief_message(umo, msg.text, stream_id=stream_id, brief=daily_brief, body=daily_body, notification=msg))
    finally:
        maibot_pkg.mod.render_brief_card_base64 = orig_render
    assert "http" not in str(captured_brief["brief"]) and "78ai.me" not in str(captured_brief["brief"])
    card_segs = p.ctx.send.hybrid.await_args.args[0]
    assert card_segs[0] == {"type": "text", "content": "早安"}
    assert card_segs[1]["type"] == "image"

    # 5. 指令链路（/修订、/展开、/情报订阅）：即便 Replyer 或服务端返回链接也全部剥离。
    host = {"platform": "qq", "group_id": "875802534", "user_id": "20001", "stream_id": stream_id}
    p.client.query.return_value = ({"text": "修订记录：新链接 https://b23.tv/rev", "items": [{"title": "修订"}]}, True)
    p.ctx.maisaka.reply.generate.return_value = "这里改了文案，原帖在 https://t.bilibili.com/777"
    p.ctx.send.text.reset_mock()
    ok, ret_rev, _ = asyncio.run(p.cmd_revisions(**host))
    assert ok is True
    assert "http" not in ret_rev and "b23.tv" not in ret_rev
    sent_rev_cmd = p.ctx.send.text.await_args.args[0]
    assert "http" not in sent_rev_cmd and "bilibili.com" not in sent_rev_cmd

    p.client.api.return_value = {
        "name": "测试群", "community": "all", "keywords": [], "exclude_keywords": [],
        "daily_enabled": True, "daily_time": "08:30", "updates_enabled": True, "revisions_enabled": True,
    }
    p.ctx.send.text.reset_mock()
    _, sub_msg, _ = asyncio.run(p.cmd_subscriptions(**host))
    assert "链接模式：不发链接模式" in sub_msg

    # 6. LLM 工具与 Planner Hook：强制忽略 include_links=True、剥离工具返回 JSON 链接与上下文索引链接。
    p.client.query.return_value = (
        {
            "text": "星铁公告\nhttps://t.bilibili.com/999\n详情见 anisignal.xyz/contents/1",
            "items": [{"id": 1, "title": "星铁公告", "url": "https://t.bilibili.com/999", "image": "https://img.example/a.jpg"}],
            "images": ["https://img.example/a.jpg"],
            "brief": {"mode": "updates", "items": [{"id": 1, "title": "星铁公告"}]},
        },
        True,
    )
    p.ctx.send.hybrid.reset_mock()
    q_out = json.loads(asyncio.run(p.tool_query(query_type="news", search="星铁", include_links=True, **host))["content"])
    assert q_out["delivered"] is True and q_out["include_links"] is False and q_out["delivered_images"] == 1
    assert q_out["link_mode"] == "no_links"
    assert "http" not in json.dumps(q_out, ensure_ascii=False)
    assert "anisignal.xyz" not in json.dumps(q_out, ensure_ascii=False)
    q_segs = p.ctx.send.hybrid.await_args.args[0]
    assert "http" not in q_segs[0]["content"] and "anisignal.xyz" not in q_segs[0]["content"]
    assert q_segs[1]["type"] == "image"

    p.client.api.return_value = {
        "text": "展开正文 https://b23.tv/exp",
        "item": {"title": "展开", "url": "https://b23.tv/exp", "image": "https://img.example/exp.jpg"},
    }
    p.ctx.send.hybrid.reset_mock()
    e_out = json.loads(asyncio.run(p.tool_expand(number=1, delivery_id=5001, include_links=True, **host))["content"])
    assert e_out["delivered"] is True and e_out["include_links"] is False and e_out["link_mode"] == "no_links"
    assert "http" not in json.dumps(e_out, ensure_ascii=False)
    assert "http" not in p.ctx.send.hybrid.await_args.args[0][0]["content"]

    # Planner 显式上下文与最近通知索引在 no_links 模式下不含 URL 且声明不发链接规则。
    now = datetime.now()
    asyncio.run(p.hook_track_activity({
        "session_id": stream_id, "platform": "qq", "timestamp": str(now.timestamp()), "message_id": "m-nl",
        "message_info": {"group_info": {"group_id": "875802534"}, "user_info": {"user_id": "20001"}},
        "raw_message": [{"type": "text", "data": "用 AniSignal 查一下修订"}],
    }))
    p.client.api.return_value = {
        "recent_notifications": [
            {"id": 5001, "kind": "revisions", "sent_at": "2026-12-22", "text": "修订对比 https://anisignal.xyz/contents/58743#revisions"}
        ]
    }
    items = [
        {"item_type": "SystemMessageItem", "meta": {"item_id": "sys"}, "parts": [{"type": "text", "text": "base"}]},
        {"item_type": "UserMessageItem", "meta": {"timestamp": now.isoformat()}, "parts": [{"type": "text", "text": "用 AniSignal 查一下修订"}]},
    ]
    tool_defs = [{"type": "function", "function": {"name": n}} for n in ("web_search", "anisignal_query", "anisignal_expand")]
    plan = asyncio.run(p.hook_planner_before_request(session_id=stream_id, items=items, tool_definitions=tool_defs))
    sys_txt = "\n".join(part["text"] for part in plan["modified_kwargs"]["items"][0]["parts"])
    assert "不发链接模式" in sys_txt
    assert "anisignal.xyz" not in sys_txt and "http" not in sys_txt


async def test_periodic_configuration_only_skips_recent_success(maibot_pkg):
    plugin = maibot_pkg.plugin
    mod = sys.modules[plugin.__class__.__module__]
    assert mod._published_short({"published_at": "2026-12-30T04:00:00Z"}) == "12/30 12:00"
    plugin.settings.update(configuration_imported=True, targets=[], tools_key="first", base_url="https://example.test")
    registered = [{"umo": f"qq:GroupMessage:g{i}"} for i in range(1, 206)]
    plugin.api = AsyncMock(return_value={"targets": registered, "identity": {"client_id": "c1"}})
    await plugin.synchronize_configuration(periodic=True)
    await plugin.synchronize_configuration(periodic=True)
    assert plugin.api.await_count == 1
    plugin.settings["tools_key"] = "second"
    await plugin.synchronize_configuration(periodic=True)
    plugin.configuration_ready = False
    await plugin.synchronize_configuration(periodic=True)
    plugin._next_configuration_sync -= 181
    await plugin.synchronize_configuration(periodic=True)
    await plugin.synchronize_configuration()
    assert plugin.api.await_count == 5
    now_iso = datetime.now(timezone.utc).isoformat()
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

    # 同步失败后清空过期 targets，避免继续向对话暴露过期工具
    plugin.record_sync_failure(RuntimeError("down"))
    assert plugin.targets == {} and plugin.identity == {} and plugin.configuration_ready is False
