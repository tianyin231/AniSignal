"""站点配置 API 单测：SMTP 脱敏与保留密码、公告开关、文案白名单、公开端点。"""


async def test_smtp_masked_and_password_kept(client, admin_headers):
    # 保存 SMTP（带密码）
    resp = await client.put(
        "/api/admin/settings/smtp",
        json={"host": "smtp.example.com", "port": 587, "user": "noreply@example.com",
              "password": "secret-code", "from": "AniSignal <noreply@example.com>"},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["host"] == "smtp.example.com"
    assert "secret-code" not in str(body)  # 密码不回显
    assert body["password_set"] is True
    assert body["tls_mode"] == "starttls"

    # 密码为空保存 → 保留旧密码（password_set 仍 True）
    resp = await client.put(
        "/api/admin/settings/smtp",
        json={"host": "smtp2.example.com", "port": 465, "user": "noreply@example.com", "password": ""},
        headers=admin_headers,
    )
    assert resp.json()["host"] == "smtp2.example.com"
    assert resp.json()["password_set"] is True
    assert resp.json()["tls_mode"] == "tls"

    # 测试发信：未配置真实 SMTP → sent=False 但不报错
    resp = await client.post(
        "/api/admin/settings/smtp/test", json={"to": "someone@example.com"}, headers=admin_headers
    )
    assert resp.status_code == 200
    assert resp.json()["sent"] is False


async def test_onepush_config_masked_preserved_and_testable(client, admin_headers, monkeypatch):
    resp = await client.put(
        "/api/admin/settings/onepush",
        json={
            "enabled": True,
            "config_yaml": "provider: pushplus\ntoken: secret-token\n",
        },
        headers=admin_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body == {
        "enabled": True,
        "configured": True,
        "provider": "pushplus",
        "fields": ["token"],
    }
    assert "secret-token" not in str(body)

    # YAML 留空保存只更新开关，不清除已存 token。
    resp = await client.put(
        "/api/admin/settings/onepush",
        json={"enabled": False, "config_yaml": ""},
        headers=admin_headers,
    )
    assert resp.json()["provider"] == "pushplus"
    assert resp.json()["enabled"] is False

    async def fake_send(title, content, onepush, *, force=False):
        assert onepush["config"]["token"] == "secret-token"
        assert force is True
        return {"ok": True, "status": "sent", "message": "测试成功"}

    monkeypatch.setattr("app.services.notifier.send_onepush", fake_send)
    resp = await client.post("/api/admin/settings/onepush/test", headers=admin_headers)
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


async def test_onepush_rejects_smtp_provider(client, admin_headers):
    resp = await client.put(
        "/api/admin/settings/onepush",
        json={"enabled": True, "config_yaml": "provider: smtp\nhost: smtp.example.com\n"},
        headers=admin_headers,
    )
    assert resp.status_code == 400
    assert "独立 SMTP" in resp.json()["detail"]


async def test_announcement_toggle(client, admin_headers):
    resp = await client.put(
        "/api/admin/settings/announcement",
        json={"enabled": True, "level": "warning", "text": "系统维护公告：今晚 22:00-23:00", "link": "/about"},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["enabled"] is True

    # 公开端点可见
    resp = await client.get("/api/site-config")
    body = resp.json()
    assert body["announcement"]["text"].startswith("系统维护公告")
    assert body["announcement"]["level"] == "warning"
    # 公开端点不含 SMTP
    assert "smtp" not in body

    # 空文本自动关闭
    resp = await client.put(
        "/api/admin/settings/announcement",
        json={"enabled": True, "text": "  "},
        headers=admin_headers,
    )
    assert resp.json()["enabled"] is False


async def test_texts_whitelist_and_defaults(client, admin_headers):
    # 白名单内的 key 可改
    resp = await client.put(
        "/api/admin/settings/texts",
        json={"footer_note": "自定义页脚 · AniSignal"},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["footer_note"] == "自定义页脚 · AniSignal"

    # 未知 key 被拒
    resp = await client.put(
        "/api/admin/settings/texts", json={"evil_key": "x"}, headers=admin_headers
    )
    assert resp.status_code == 400

    # 公开端点合并默认值
    resp = await client.get("/api/site-config")
    texts = resp.json()["texts"]
    assert texts["footer_note"] == "自定义页脚 · AniSignal"
    assert set(texts) == {"footer_note", "contact_email", "source_url"}

    # 联系邮箱与开源仓库地址做格式/协议白名单校验
    assert (await client.put(
        "/api/admin/settings/texts", json={"contact_email": "not-an-email"}, headers=admin_headers
    )).status_code == 400
    assert (await client.put(
        "/api/admin/settings/texts", json={"source_url": "javascript:alert(1)"}, headers=admin_headers
    )).status_code == 400
    resp = await client.put(
        "/api/admin/settings/texts",
        json={"contact_email": "ops@example.com", "source_url": ""},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["contact_email"] == "ops@example.com"
    assert resp.json()["source_url"] == ""


async def test_ai_settings_masked_and_test(client, admin_headers):
    resp = await client.put(
        "/api/admin/settings/ai",
        json={"base_url": "https://api.example.com/v1", "model": "test-model", "api_key": "sk-secret"},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["api_key_set"] is True
    assert "sk-secret" not in str(body)

    # key 留空保留旧值
    resp = await client.put(
        "/api/admin/settings/ai", json={"base_url": "https://api.example.com/v1", "model": "m2"}, headers=admin_headers
    )
    assert resp.json()["api_key_set"] is True

    # 连通测试：配置的是假地址，应返回失败但不抛错
    resp = await client.post("/api/admin/settings/ai/test", headers=admin_headers)
    assert resp.status_code == 200
    assert resp.json()["ok"] is False


async def test_ai_put_preserves_pool_and_prices(client, admin_headers):
    resp = await client.put(
        "/api/admin/settings/ai",
        json={"base_url": "https://api.example.com/v1", "model": "m1", "api_key": "sk-secret-a",
              "api_keys": ["sk-secret-a", "sk-secret-b"], "price_in": 2, "price_out": 5},
        headers=admin_headers,
    )
    body = resp.json()
    assert body["api_keys_count"] == 2 and "sk-secret" not in str(body)

    # 旧调用方不带 api_keys / 定价：两条配置入口均不得抹掉池与定价
    for path in ("/api/admin/settings/ai", "/api/admin/ai/config"):
        resp = await client.put(
            path,
            json={"base_url": "https://api.example.com/v1", "model": "m2", "api_key": "sk-secret-a"},
            headers=admin_headers,
        )
        body = resp.json()
        assert body["api_keys_count"] == 2 and body["price_in"] == 2 and body["price_out"] == 5


async def test_ai_usage_recorded(client, session, admin_headers, monkeypatch):
    """AI 调用记账：usage 落库，费用按单价计算。"""
    from app.services import ai as ai_mod

    # 假 LLM 返回
    async def fake_chat(config, system, user, *, json_mode=False):
        return '{"summary": "测试摘要", "facts": [{"label": "测试", "value": "1"}]}', {
            "prompt_tokens": 100,
            "completion_tokens": 50,
            "total_tokens": 150,
        }

    monkeypatch.setattr(ai_mod, "chat", fake_chat)
    # 直接写 ai 配置（含定价）
    from app.services.settings import set_setting

    await set_setting(session, "ai", {
        "base_url": "https://api.example.com/v1",
        "model": "m",
        "api_key": "sk-x",
        "price_in": 2.0,
        "price_out": 8.0,
    })

    # 用新端点（/api/admin/ai/summarize-all 依赖事件存在）
    from app.services.events import run_aggregation
    from app.services.ingest import ingest_items
    from tests.factories import KURO_ITEM
    from sqlalchemy import select
    from app.models import AiUsage, Event

    await ingest_items(session, "kuro_notices", [KURO_ITEM])
    await run_aggregation(session)
    await session.commit()
    event_id = (await session.scalars(select(Event.id))).first()

    result = await ai_mod.summarize_event(session, event_id)
    assert result["status"] == "ok"

    usage = await session.scalar(select(AiUsage).order_by(AiUsage.id.desc()))
    assert usage is not None
    assert usage.prompt_tokens == 100
    assert usage.completion_tokens == 50
    assert usage.total_tokens == 150
    assert abs(usage.cost - (100 * 2.0 + 50 * 8.0) / 1e6) < 1e-9
    assert usage.task == "summarize_event"

    # 用量统计端点
    resp = await client.get("/api/admin/ai/usage", headers=admin_headers)
    body = resp.json()
    assert body["window"]["total_tokens"] >= 150
    assert any(t["task"] == "summarize_event" for t in body["by_task"])
    resp = await client.get("/api/admin/ai/calls", headers=admin_headers)
    assert resp.status_code == 200


async def test_ai_summary_uses_latest_plain_evidence_and_rejects_unsupported_game(
    session, monkeypatch
):
    """摘要只读最新证据；模型凭空换成其它游戏时使用可信回退文案。"""
    from sqlalchemy import select

    from app.models import ContentVersion, Event, RawContent
    from app.services import ai as ai_mod
    from app.services.events import run_aggregation
    from app.services.ingest import ingest_items
    from app.services.settings import set_setting
    from tests.factories import KURO_ITEM

    await set_setting(
        session,
        "ai",
        {"base_url": "https://api.example.com/v1", "model": "m", "api_key": "sk-x"},
    )
    await ingest_items(session, "kuro_notices", [KURO_ITEM])
    raw = await session.scalar(select(RawContent))
    session.add(
        ContentVersion(
            raw_content_id=raw.id,
            version=2,
            title="3.6版本活动说明",
            text="<p>活动时间：3.6版本更新后 ~ 2026年9月29日03:59</p>",
            parser_version="test",
            category="version_update",
        )
    )
    await run_aggregation(session)
    await session.commit()
    event = await session.scalar(select(Event).where(Event.is_active.is_(True)))
    deterministic_facts = list(event.facts)
    captured = {}

    async def fake_chat(config, system, user, *, json_mode=False):
        captured["system"] = system
        captured["user"] = user
        return '{"summary": "战双帕弥什推出全新回馈活动", "facts": [{"label": "时间", "value": "未知"}]}', {}

    monkeypatch.setattr(ai_mod, "chat", fake_chat)
    result = await ai_mod.summarize_event(session, event.id)
    await session.refresh(event)

    assert result["status"] == "ok"
    assert "2026年9月29日03:59" in captured["user"]
    assert "已核实身份=official" in captured["user"]
    assert "账号=Kuro Games" in captured["user"]
    assert "<p>" not in captured["user"]
    assert "战双帕弥什" not in event.summary
    assert event.summary_status == "fallback"
    assert event.summary_updated_at is not None
    assert result["summary_status"] == "fallback"
    assert event.facts == deterministic_facts
    assert ai_mod._summary_supported("《鸣潮》活动《先约电台》现已开启", "[先约电台]活动说明")

    async def wrong_identity(config, system, user, *, json_mode=False):
        return '{"summary": "消息来自B站，非官方直接公告。"}', {}

    monkeypatch.setattr(ai_mod, "chat", wrong_identity)
    result = await ai_mod.summarize_event(session, event.id)
    assert result["summary_status"] == "fallback"
    assert "非官方" not in event.summary


async def test_media_visibility_roundtrip_and_platform_exclusion(client, admin_headers, session):
    """媒体可见性策略：按平台配置图片/视频展示；双 hide 平台内容从公开列表排除。"""
    from sqlalchemy import select

    from app.models import CollectTarget, RawContent
    from app.services.ingest import ingest_items
    from tests.factories import VIDEO_RAW

    # bilibili 目标（bilibili 平台内容）
    session.add(
        CollectTarget(platform="bilibili", target_type="keyword_search", target_value="鸣潮")
    )
    await session.commit()
    await ingest_items(session, "bilibili_search", [dict(VIDEO_RAW, bvid="BVmedia1", title="鸣潮媒体测试")])

    # 默认：可见
    resp = await client.get("/api/contents")
    assert any(i["external_id"] == "BVmedia1" for i in resp.json()["items"])

    # bilibili 图片+视频都 hide → 公开列表排除
    resp = await client.put(
        "/api/admin/settings/media-visibility",
        json={"default": {"image": "show", "video": "show"}, "platforms": {"bilibili": {"image": "hide", "video": "hide"}}},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    resp = await client.get("/api/contents")
    assert not any(i["external_id"] == "BVmedia1" for i in resp.json()["items"])

    # 仅图片 hide（视频正常）→ 内容仍可见
    resp = await client.put(
        "/api/admin/settings/media-visibility",
        json={"platforms": {"bilibili": {"image": "hide", "video": "link"}}},
        headers=admin_headers,
    )
    assert resp.status_code == 200
    resp = await client.get("/api/contents")
    assert any(i["external_id"] == "BVmedia1" for i in resp.json()["items"])

    # 公开 site-config 暴露策略
    resp = await client.get("/api/site-config")
    assert resp.json()["media_visibility"]["platforms"]["bilibili"]["video"] == "link"

    # 清理：恢复默认
    await client.put(
        "/api/admin/settings/media-visibility",
        json={"default": {"image": "show", "video": "show"}, "platforms": {}},
        headers=admin_headers,
    )


async def test_announcement_link_rejects_dangerous_scheme(client, admin_headers):
    """公告 link 无鉴权下发给所有访客并直接进 href，javascript: 必须挡在写入侧。"""
    for bad in ("javascript:alert(1)", "data:text/html,x", "//evil.com", "/\\evil.com"):
        resp = await client.put(
            "/api/admin/settings/announcement",
            json={"enabled": True, "level": "info", "text": "维护通知", "link": bad},
            headers=admin_headers,
        )
        assert resp.status_code == 400, bad

    for good in ("/account", "https://example.com/notice"):
        resp = await client.put(
            "/api/admin/settings/announcement",
            json={"enabled": True, "level": "info", "text": "维护通知", "link": good},
            headers=admin_headers,
        )
        assert resp.status_code == 200, good
        assert resp.json()["link"] == good


async def test_ai_base_url_rejects_non_http_scheme(client, admin_headers):
    """AI base_url 是服务端出站目标：允许内网自托管地址，但不接受非 http(s)。"""
    for path in ("/api/admin/ai/config", "/api/admin/settings/ai"):
        for bad in ("javascript:alert(1)", "file:///etc/passwd", "https://evil.com\\@good.com"):
            resp = await client.put(
                path,
                json={"base_url": bad, "model": "x"},
                headers=admin_headers,
            )
            assert resp.status_code == 400, (path, bad)

        resp = await client.put(
            path,
            json={"base_url": "http://vllm:8000/v1", "model": "x", "api_key": "k"},
            headers=admin_headers,
        )
        assert resp.status_code == 200
        assert resp.json()["base_url"] == "http://vllm:8000/v1"


async def test_admin_call_filters_match_window_before_limit(session, client, admin_headers):
    from datetime import timedelta

    from app.clock import utcnow
    from app.models import AiUsage

    statuses = ("failed", "error", "unknown", "invalid", "partial", "fallback", "deferred", "pending", "ok")
    session.add(AiUsage(task="news_group", model="test", status="failed", created_at=utcnow() - timedelta(days=3)))
    session.add_all(AiUsage(task="news_group", model="test", status=value) for value in statuses)
    await session.commit()

    async def calls(**params):
        resp = await client.get("/api/admin/ai/calls", headers=admin_headers, params=params)
        assert resp.status_code == 200
        return [row["status"] for row in resp.json()]

    assert await calls() == [*reversed(statuses), "failed"]
    assert await calls(days=1, outcome="issues") == list(reversed(statuses[:6]))
    assert await calls(days=1, outcome="issues", limit=2) == ["fallback", "partial"]
    assert await calls(outcome="deferred") == ["deferred"]
    assert await calls(outcome="pending") == ["pending"]
    invalid = await client.get("/api/admin/ai/calls?outcome=other", headers=admin_headers)
    assert invalid.status_code == 422
    usage = (await client.get("/api/admin/ai/usage?days=1", headers=admin_headers)).json()
    assert usage["window"]["calls"] == 8
    assert usage["by_task"][0]["failed"] == 3
