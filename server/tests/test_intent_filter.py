"""自然语言「语义意图过滤」端到端单元测试。"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.clock import utcnow
from app.models.bot import BotDelivery, BotTarget
from app.models.content import AiUsage, ContentReview, ContentVersion, RawContent
from app.models.custom_feed import CustomFeed, CustomFeedItem, CustomFeedSource, CustomSourceItem
from app.models.enums import ContentType, Platform
from app.models.intent import UserIntent, UserIntentMatch
from app.models.setting import SiteSetting
from app.models.source import Source
from app.models.user import NotificationDelivery, User, UserWebhook
from app.schemas.content import NormalizedAuthor, NormalizedContent
from app.services.auth import SESSION_COOKIE, create_session, hash_password
from app.services.custom_feeds import distribute_custom_feed
from app.services.intent_filter import (
    MAX_INTENTS_PER_USER,
    compile_intent,
    evaluate_cards_for_intent,
    heuristic_compile_intent,
    load_intent_candidate_cards,
    prefilter_cards,
    run_intent_evaluation_sweep,
)


async def _make_user(session, email: str, *, verified: bool = True, notify: bool = True) -> tuple[User, dict]:
    user = User(
        email=email,
        password_hash=hash_password("Pass12345!"),
        is_verified=verified,
        notification_enabled=notify,
        status="active",
    )
    session.add(user)
    await session.flush()
    token = await create_session(session, user)
    await session.commit()
    return user, {"Cookie": f"{SESSION_COOKIE}={token}"}


async def _enable_mock_ai(session) -> None:
    session.add(
        SiteSetting(
            key="ai",
            value={
                "base_url": "https://mock-llm.example/v1",
                "api_key": "sk-test-key",
                "model": "mock-fast-model",
                "task_models": {"intent_filter": "mock-intent-mini"},
            },
        )
    )
    await session.commit()


async def _seed_content(
    session,
    *,
    external_id: str,
    title: str,
    text: str,
    community: str = "ai",
    platform: str = "rss",
    identity: str = "official",
    source_name: str = "官方信源",
    hidden: bool = False,
    hours_ago: int = 2,
    review_news: dict | None = None,
) -> RawContent:
    src = await session.scalar(
        select(Source).where(Source.platform == platform, Source.external_id == f"src-{source_name}")
    )
    if src is None:
        src = Source(
            platform=platform,
            external_id=f"src-{source_name}",
            name=source_name,
            identity=identity,
        )
        session.add(src)
        await session.flush()

    pub = utcnow() - timedelta(hours=hours_ago)
    raw = RawContent(
        platform=platform,
        content_type="rss_item",
        external_id=external_id,
        community=community,
        source_id=src.id,
        url=f"https://example.com/articles/{external_id}",
        published_at=pub,
        collected_at=pub,
        hidden=hidden,
    )
    session.add(raw)
    await session.flush()
    ver = ContentVersion(
        raw_content_id=raw.id,
        version=1,
        title=title,
        text=text,
    )
    session.add(ver)
    await session.flush()
    raw.latest_version_id = ver.id
    if review_news is not None:
        session.add(
            ContentReview(
                raw_content_id=raw.id,
                relevant=True,
                promotional=False,
                quality_score=80,
                news=review_news,
                model="mock",
            )
        )
    await session.commit()
    return raw


def test_heuristic_compile_and_prefilter():
    spec = heuristic_compile_intent("关注大模型降价、新开源权重发布或 API 调整，忽略入门教程和测评水贴")
    assert spec["compiled_with_ai"] is False
    assert spec["recall_mode"] == "broad"
    assert "开源" in spec["recall_terms"] and "权重" in spec["recall_terms"]
    assert "源权" not in spec["recall_terms"]
    assert any("降价" in t or "大模型" in t for t in spec["recall_terms"])
    assert any("入门教程" in t or "教程" in t for t in spec["exclude_terms"])

    from app.services.intent_filter import normalize_compiled_spec

    # 验证编译器后处理：剔除已选分区游戏名、拆解长短语为原子锚点、过滤高误杀泛排除词
    cleaned = normalize_compiled_spec(
        {
            "summary": "Agent与推理更新",
            "recall_mode": "broad",
            "recall_terms": ["鸣潮", "原神", "开源 AI Agent", "本地大模型推理", "vLLM"],
            "exclude_terms": ["入门教程", "预告", "event", "抽卡记录"],
            "positive_criteria": ["开源 Agent 或推理框架发布"],
            "negative_criteria": ["入门教程"],
        },
        fallback_prompt="关注开源 Agent 与本地推理框架",
        communities=["wuwa", "genshin"],
    )
    assert "鸣潮" not in cleaned["recall_terms"]
    assert "原神" not in cleaned["recall_terms"]
    assert "Agent" in cleaned["recall_terms"] and "开源" in cleaned["recall_terms"] and "vLLM" in cleaned["recall_terms"]
    assert "预告" not in cleaned["exclude_terms"] and "event" not in cleaned["exclude_terms"]
    assert "入门教程" in cleaned["exclude_terms"] and "抽卡记录" in cleaned["exclude_terms"]

    cards = [
        {"id": 1, "title": "DeepSeek API 降价 50%", "summary": "即日起生效", "dedupe_key": "deepseekapi降价50"},
        {"id": 2, "title": "DeepSeek API 降价 50%！", "summary": "转载快讯", "dedupe_key": "deepseekapi降价50"},
        {"id": 3, "title": "大模型入门教程第一课", "summary": "降价后如何学 AI", "dedupe_key": "大模型入门教程第一课"},
        {"id": 4, "title": "周末去公园野餐照片", "summary": "天气真不错", "dedupe_key": "周末去公园野餐照片"},
    ]
    survivors, dropped = prefilter_cards(cards, spec)
    assert [c["id"] for c in survivors] == [1]
    assert {c["id"] for c in dropped} == {2, 3, 4}


@pytest.mark.asyncio
async def test_compile_and_judge_with_ai_and_grounding_and_negatives(session):
    await _enable_mock_ai(session)

    async def fake_compile_chat(_cfg, _system, _user, **_kwargs):
        return (
            json.dumps(
                {
                    "summary": "大模型降价与开源发布",
                    "recall_mode": "broad",
                    "recall_terms": ["降价", "定价", "开源", "weights", "API", "OpenAI"],
                    "exclude_terms": ["教程", "入门"],
                    "positive_criteria": ["价格下调或新开源权重发布"],
                    "negative_criteria": ["入门教程或常规体验贴"],
                },
                ensure_ascii=False,
            ),
            {"prompt_tokens": 120, "completion_tokens": 80},
        )

    compiled = await compile_intent(
        session,
        prompt="关注大模型降价和开源权重发布，忽略教程",
        communities=["ai"],
        chat_fn=fake_compile_chat,
    )
    assert compiled["compiled_with_ai"] is True
    assert compiled["summary"] == "大模型降价与开源发布"
    assert "weights" in compiled["recall_terms"]

    usage_rows = list(await session.scalars(select(AiUsage).where(AiUsage.task == "intent_filter")))
    assert len(usage_rows) == 1
    assert usage_rows[0].model == "mock-intent-mini"

    r1 = await _seed_content(
        session,
        external_id="ai-price-1",
        title="OpenAI 宣布 GPT-5 mini API 降价 60%",
        text="官方博客宣布输入价格即日起下调 60%。",
        review_news={"headline": "GPT-5 mini API 大幅降价", "summary": "输入单价下调 60%"},
    )
    r2 = await _seed_content(
        session,
        external_id="ai-weak-2",
        title="某厂商发布新版开源权重预览预告",
        text="下周将公布具体开源协议与权重下载方式。",
    )
    cards = await load_intent_candidate_cards(session, communities=["ai"])
    assert len(cards) == 2

    captured_user_prompt = []

    async def fake_judge_chat(_cfg, _system, user_prompt, **_kwargs):
        captured_user_prompt.append(user_prompt)
        return (
            json.dumps(
                {
                    "results": [
                        {
                            "id": r1.id,
                            "match": "strong",
                            "confidence": 92,
                            "reason": "官方正式下调 API 价格，高度匹配",
                            "quote": "输入单价下调 60%",
                        },
                        {
                            "id": r2.id,
                            "match": "weak",
                            "confidence": 72,
                            "reason": "仅为开源权重预告，尚未正式释放",
                            "quote": "模型编造的不存在片段",
                        },
                        {
                            "id": 999999,
                            "match": "strong",
                            "confidence": 99,
                            "reason": "注入伪造 ID 必须被忽略",
                            "quote": "",
                        },
                    ]
                },
                ensure_ascii=False,
            ),
            {"prompt_tokens": 200, "completion_tokens": 90},
        )

    strong, weak, ai_used = await evaluate_cards_for_intent(
        session,
        prompt="关注大模型降价和开源权重发布",
        compiled_spec=compiled,
        sensitivity="balanced",
        cards=cards,
        negative_examples=[{"raw_content_id": 10, "title": "旧版周报汇总", "summary": "非正式降价通知"}],
        chat_fn=fake_judge_chat,
    )
    assert ai_used is True
    assert "旧版周报汇总" in captured_user_prompt[0]
    assert [m["id"] for m in strong] == [r1.id]
    assert strong[0]["evidence_quote"] == "输入单价下调 60%"
    # r2 的伪造 quote 被清空并扣减 5 分（72 -> 67），仍在 balanced weak 区间 [55, 75)
    assert [m["id"] for m in weak] == [r2.id]
    assert weak[0]["evidence_quote"] is None
    assert weak[0]["confidence"] == 67

    # 严格灵敏度（阈值 85）下，r1 仍为强命中，r2 降为 weak（67 >= 65）
    strong_strict, weak_strict, _ = await evaluate_cards_for_intent(
        session,
        prompt="关注大模型降价和开源权重发布",
        compiled_spec=compiled,
        sensitivity="strict",
        cards=cards,
        chat_fn=fake_judge_chat,
    )
    assert [m["id"] for m in strong_strict] == [r1.id]
    assert [m["id"] for m in weak_strict] == [r2.id]


@pytest.mark.asyncio
async def test_intent_apis_preview_crud_feedback_and_isolation(client, session):
    _user_a, cookies_a = await _make_user(session, "alice@example.com")
    _user_b, cookies_b = await _make_user(session, "bob@example.com")

    visible_raw = await _seed_content(
        session,
        external_id="merch-preorder-1",
        title="鸣潮官方联名手办开启预售，附带特典立牌",
        text="官方周边旗舰店宣布手办即日起开启预售并公布发售排期。",
        community="wuwa",
        identity="official",
    )
    hidden_raw = await _seed_content(
        session,
        external_id="merch-hidden-2",
        title="鸣潮官方周边预售隐藏测试",
        text="该条内容已下架隐藏。",
        community="wuwa",
        identity="official",
        hidden=True,
    )

    # 1. 无 AI 配置时近 7 天试跑平滑降级到规则兜底，且过滤 hidden 内容
    resp = await client.post(
        "/api/account/intents/preview",
        headers=cookies_a,
        json={
            "prompt": "关注官方周边和手办预售，忽略玩家晒图",
            "communities": ["wuwa"],
            "identity_scope": "official",
            "sensitivity": "broad",
        },
    )
    assert resp.status_code == 200
    preview = resp.json()
    assert preview["ai_used"] is False
    assert preview["stats"]["scanned"] == 1
    assert preview["matches"][0]["raw_content_id"] == visible_raw.id
    assert all(m["raw_content_id"] != hidden_raw.id for m in preview["matches"])

    # 2. 创建语义意图（自动回填近 24h 强命中且不发推送）
    create_resp = await client.post(
        "/api/account/intents",
        headers=cookies_a,
        json={
            "name": "周边预售追踪",
            "prompt": "关注官方周边和手办预售，忽略玩家晒图",
            "communities": ["wuwa"],
            "identity_scope": "official",
            "sensitivity": "broad",
            "compiled_spec": preview["compiled"],
            "push_enabled": True,
            "backfill_24h": True,
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    intent_id = created["id"]
    assert created["match_count_7d"] == 1

    # 3. 命中流列表、概览统计与跨账号隔离
    matches_resp = await client.get("/api/account/intents/matches", headers=cookies_a)
    assert matches_resp.status_code == 200
    matches_data = matches_resp.json()
    assert matches_data["total"] == 1
    match_id = matches_data["items"][0]["id"]

    ov_resp = await client.get("/api/account/overview", headers=cookies_a)
    assert ov_resp.status_code == 200
    assert ov_resp.json()["intents_total"] == 1
    assert ov_resp.json()["intent_matches_7d"] == 1

    # User B 无法操作 User A 的意图或命中记录
    assert (await client.patch(f"/api/account/intents/{intent_id}", headers=cookies_b, json={"name": "窃取"})).status_code == 404
    assert (await client.post(f"/api/account/intents/matches/{match_id}/dismiss", headers=cookies_b)).status_code == 404

    # 4. 一键标记不相关 -> 隐藏命中 + 写入负样本；撤销 -> 恢复展示 + 移出负样本
    dismiss_resp = await client.post(f"/api/account/intents/matches/{match_id}/dismiss", headers=cookies_a)
    assert dismiss_resp.status_code == 200
    assert dismiss_resp.json()["negative_examples_count"] == 1
    assert (await client.get("/api/account/intents/matches", headers=cookies_a)).json()["total"] == 0

    restore_resp = await client.post(f"/api/account/intents/matches/{match_id}/restore", headers=cookies_a)
    assert restore_resp.status_code == 200
    assert restore_resp.json()["negative_examples_count"] == 0
    assert (await client.get("/api/account/intents/matches", headers=cookies_a)).json()["total"] == 1

    # 5. 配额上限校验（最多 MAX_INTENTS_PER_USER 个）
    for idx in range(MAX_INTENTS_PER_USER - 1):
        r = await client.post(
            "/api/account/intents",
            headers=cookies_a,
            json={"prompt": f"追踪测试主题编号 {idx} 更新动态", "backfill_24h": False},
        )
        assert r.status_code == 201
    over = await client.post(
        "/api/account/intents",
        headers=cookies_a,
        json={"prompt": "超额创建的语义意图测试", "backfill_24h": False},
    )
    assert over.status_code == 409

    # 6. Webhook 通道支持 intents 模式
    wh_resp = await client.post(
        "/api/account/webhooks",
        headers=cookies_a,
        json={
            "name": "语义专属推送",
            "provider": "generic",
            "url": "https://hooks.example.com/intent",
            "events_mode": "intents",
        },
    )
    assert wh_resp.status_code == 201
    assert wh_resp.json()["events_mode"] == "intents"

    # 7. 删除意图级联清理命中
    del_resp = await client.delete(f"/api/account/intents/{intent_id}", headers=cookies_a)
    assert del_resp.status_code == 204
    assert await session.scalar(select(UserIntentMatch.id).where(UserIntentMatch.intent_id == intent_id)) is None


@pytest.mark.asyncio
async def test_intent_sweep_advances_cursor_and_dispatches_email_and_webhook(session, monkeypatch):
    user, _cookies = await _make_user(session, "sweep@example.com", verified=True, notify=True)
    await _enable_mock_ai(session)

    old_raw = await _seed_content(
        session,
        external_id="old-before-intent",
        title="OpenAI API 降价旧闻",
        text="历史旧闻不应被新意图推送。",
    )
    intent = UserIntent(
        user_id=user.id,
        name="API 降价监控",
        prompt="关注大模型 API 降价通知",
        communities=["ai"],
        identity_scope="all",
        sensitivity="balanced",
        compiled_spec={
            "summary": "API 降价",
            "recall_mode": "broad",
            "recall_terms": ["API", "降价"],
            "exclude_terms": [],
            "positive_criteria": ["API 降价"],
            "negative_criteria": [],
            "compiled_with_ai": True,
        },
        enabled=True,
        push_enabled=True,
        daily_push_limit=1,
        cursor_content_id=old_raw.id,
    )
    wh = UserWebhook(
        user_id=user.id,
        name="飞书意图通道",
        provider="generic",
        url="https://hooks.example.com/ai-price",
        events_mode="intents",
        enabled=True,
    )
    session.add_all([intent, wh])
    await session.commit()

    new_1 = await _seed_content(
        session,
        external_id="new-price-1",
        title="Anthropic 宣布 Claude API 降价 40%",
        text="Claude 新定价立即生效。",
    )
    new_2 = await _seed_content(
        session,
        external_id="new-price-2",
        title="Gemini API 批量接口宣布降价 30%",
        text="Google 宣布批量接口大幅降价。",
    )

    sent_emails: list[str] = []
    sent_webhooks: list[dict] = []

    async def fake_send_email(to_email, subject, _body, **_kwargs):
        sent_emails.append(f"{to_email}:{subject}")
        return True

    async def fake_send_webhook(_provider, _url, _secret, payload):
        sent_webhooks.append(payload)
        return True, 200, None

    monkeypatch.setattr("app.services.intent_filter.send_email", fake_send_email)
    monkeypatch.setattr("app.services.intent_filter.send_webhook_http", fake_send_webhook)

    async def fake_judge(_cfg, _system, _user, **_kwargs):
        return (
            json.dumps(
                {
                    "results": [
                        {"id": new_1.id, "match": "strong", "confidence": 95, "reason": "Claude API 降价", "quote": "降价 40%"},
                        {"id": new_2.id, "match": "strong", "confidence": 90, "reason": "Gemini API 降价", "quote": "降价 30%"},
                    ]
                },
                ensure_ascii=False,
            ),
            {"prompt_tokens": 150, "completion_tokens": 60},
        )

    stats = await run_intent_evaluation_sweep(session, chat_fn=fake_judge)
    assert stats["strong"] == 2
    # 受 daily_push_limit=1 保护，两条强命中都写入关注流，但即时推送只发最置信的 1 条
    assert stats["emails"] == 1
    assert stats["webhooks"] == 1
    assert len(sent_emails) == 1
    assert len(sent_webhooks) == 1
    assert sent_webhooks[0]["type"] == "intent_match"
    assert sent_webhooks[0]["intent_name"] == "API 降价监控"

    refreshed_intent = await session.get(UserIntent, intent.id, populate_existing=True)
    assert refreshed_intent.cursor_content_id == new_2.id
    deliveries = list(await session.scalars(select(NotificationDelivery).where(NotificationDelivery.user_id == user.id)))
    assert any(d.kind == "intent" and d.status == "sent" for d in deliveries)
    assert any(d.kind == "webhook" and d.status == "sent" for d in deliveries)

    # 再次运行轮询不重复评估也不重复推送
    stats_again = await run_intent_evaluation_sweep(session, chat_fn=fake_judge)
    assert stats_again["strong"] == 0
    assert stats_again["emails"] == 0


@pytest.mark.asyncio
async def test_backfill_does_not_consume_day1_push_quota(client, session, monkeypatch):
    """新建意图静默回填 24 小时历史命中不写 notified_at，不占用首日 QQ/邮件/Webhook 推送配额。"""
    from app.services.bot_clients import create_user_client

    user, headers = await _make_user(session, "day1-quota@example.com", verified=True, notify=True)
    await _enable_mock_ai(session)

    bot_client, _token = await create_user_client(session, user, "首日配额测试机器人")
    target = BotTarget(
        client_id=bot_client.id,
        name="我的私聊",
        umo="qq:FriendMessage:88888",
        enabled=True,
        managed_by_plugin=True,
        config={"delivery_mode": "astrbot", "quiet_start": 0, "quiet_end": 0},
    )
    wh = UserWebhook(
        user_id=user.id,
        name="意图推送通道",
        provider="generic",
        url="https://hooks.example.com/day1",
        events_mode="intents",
        enabled=True,
    )
    session.add_all([target, wh])
    await session.commit()

    # 先写入 5 条近 24h 历史内容，确保创建时回填数量超过 daily_push_limit=2
    history_ids = []
    for idx in range(5):
        raw = await _seed_content(
            session,
            external_id=f"hist-api-price-{idx}",
            title=f"厂商 {idx} 宣布模型 API 降价公告",
            text=f"历史降价消息 {idx}。",
            community="ai",
            hours_ago=idx + 1,
        )
        history_ids.append(raw.id)

    async def fake_backfill_chat(_cfg, _system, _user, **_kwargs):
        return (
            json.dumps(
                {
                    "results": [
                        {"id": rid, "match": "strong", "confidence": 92, "reason": "历史 API 降价", "quote": "API 降价"}
                        for rid in history_ids
                    ]
                },
                ensure_ascii=False,
            ),
            {"prompt_tokens": 120, "completion_tokens": 60},
        )

    monkeypatch.setattr("app.services.ai.chat", fake_backfill_chat)

    create_resp = await client.post(
        "/api/account/intents",
        headers=headers,
        json={
            "name": "首日限额测试",
            "prompt": "关注模型 API 降价通知",
            "communities": ["ai"],
            "compiled_spec": {
                "summary": "API 降价",
                "recall_mode": "broad",
                "recall_terms": ["API", "降价"],
                "exclude_terms": [],
                "positive_criteria": ["API 降价"],
                "negative_criteria": [],
                "compiled_with_ai": True,
            },
            "push_enabled": True,
            "bot_target_ids": [target.id],
            "daily_push_limit": 2,
            "backfill_24h": True,
        },
    )
    assert create_resp.status_code == 201
    intent_id = create_resp.json()["id"]
    assert create_resp.json()["match_count_7d"] == 5

    # 回填的 5 条记录均应保留 notified_at=None，不计入当日已推配额
    backfilled_rows = list(
        await session.scalars(select(UserIntentMatch).where(UserIntentMatch.intent_id == intent_id))
    )
    assert len(backfilled_rows) == 5
    assert all(row.notified_at is None for row in backfilled_rows)

    # 同一天新入库 2 条消息，应当完整享有 daily_push_limit=2 的全部渠道推送额度
    new_1 = await _seed_content(
        session, external_id="new-day1-1", title="新厂商 A 宣布主力 API 降价 50%", text="即日起生效", community="ai"
    )
    new_2 = await _seed_content(
        session, external_id="new-day1-2", title="新厂商 B 宣布推理 API 降价 40%", text="即日起生效", community="ai"
    )

    sent_emails: list[str] = []
    sent_webhooks: list[dict] = []

    async def fake_send_email(to_email, subject, _body, **_kwargs):
        sent_emails.append(f"{to_email}:{subject}")
        return True

    async def fake_send_webhook(_provider, _url, _secret, payload):
        sent_webhooks.append(payload)
        return True, 200, None

    monkeypatch.setattr("app.services.intent_filter.send_email", fake_send_email)
    monkeypatch.setattr("app.services.intent_filter.send_webhook_http", fake_send_webhook)

    async def fake_sweep_chat(_cfg, _system, _user, **_kwargs):
        return (
            json.dumps(
                {
                    "results": [
                        {"id": new_1.id, "match": "strong", "confidence": 95, "reason": "新厂商 A API 降价", "quote": "API 降价 50%"},
                        {"id": new_2.id, "match": "strong", "confidence": 93, "reason": "新厂商 B API 降价", "quote": "API 降价 40%"},
                    ]
                },
                ensure_ascii=False,
            ),
            {"prompt_tokens": 120, "completion_tokens": 60},
        )

    stats = await run_intent_evaluation_sweep(session, chat_fn=fake_sweep_chat)
    assert stats["strong"] == 2
    assert stats["emails"] == 2
    assert stats["webhooks"] == 2
    assert stats["bot"] == 2
    assert len(sent_emails) == 2
    assert len(sent_webhooks) == 2

    # 当日第 3 条新消息到达时，daily_push_limit=2 正常生效，只入关注流不再推送
    new_3 = await _seed_content(
        session, external_id="new-day1-3", title="新厂商 C 宣布 API 降价 30%", text="即日起生效", community="ai"
    )

    async def fake_sweep_chat_3(_cfg, _system, _user, **_kwargs):
        return (
            json.dumps(
                {
                    "results": [
                        {"id": new_3.id, "match": "strong", "confidence": 91, "reason": "新厂商 C API 降价", "quote": "API 降价 30%"}
                    ]
                },
                ensure_ascii=False,
            ),
            {"prompt_tokens": 100, "completion_tokens": 45},
        )

    stats_3 = await run_intent_evaluation_sweep(session, chat_fn=fake_sweep_chat_3)
    assert stats_3["strong"] == 1
    assert stats_3["emails"] == 0
    assert stats_3["webhooks"] == 0
    assert stats_3["bot"] == 0


def test_intent_sweep_order_compiles_for_mysql():
    """确保轮询查询编译到 MySQL 8.4 方言时不包含 NULLS FIRST/LAST。"""
    from sqlalchemy.dialects import mysql

    stmt = (
        select(UserIntent)
        .where(UserIntent.enabled.is_(True))
        .order_by(
            UserIntent.last_evaluated_at.is_not(None).asc(),
            UserIntent.last_evaluated_at.asc(),
            UserIntent.id.asc(),
        )
    )
    compiled = str(stmt.compile(dialect=mysql.dialect()))
    assert "NULLS FIRST" not in compiled.upper()
    assert "NULLS LAST" not in compiled.upper()


@pytest.mark.asyncio
async def test_custom_feed_intent_prompt_filter_and_api(client, session):
    user, cookies = await _make_user(session, "custom-intent@example.com")
    source = CustomFeedSource(platform="rss", kind="feed", target_value="https://example.com/feed.xml")
    session.add(source)
    await session.flush()

    now = utcnow()
    items = [
        NormalizedContent(
            platform=Platform.RSS,
            content_type=ContentType.RSS_ITEM,
            external_id="rel-1",
            title="v2.0 重大架构升级与定价调整公告",
            text="本次发布包含破坏性变更与全新定价方案。",
            url="https://example.com/rel-1",
            author=NormalizedAuthor(name="官方博客"),
            published_at=now,
        ),
        NormalizedContent(
            platform=Platform.RSS,
            content_type=ContentType.RSS_ITEM,
            external_id="rel-2",
            title="新手入门安装步骤教程",
            text="手把手教你从零开始配置环境。",
            url="https://example.com/rel-2",
            author=NormalizedAuthor(name="官方博客"),
            published_at=now,
        ),
    ]
    for it in items:
        session.add(
            CustomSourceItem(
                source_id=source.id,
                external_id=it.external_id,
                normalized=it.model_dump(mode="json"),
            )
        )
    feed = CustomFeed(
        user_id=user.id,
        name="官方博客监控",
        platform="rss",
        kind="feed",
        target_value="https://example.com/feed.xml",
        source_id=source.id,
        interval_minutes=60,
        filters={"intent_prompt": "关注重大版本升级或定价调整，忽略新手入门教程"},
    )
    session.add(feed)
    await session.commit()

    # 无 AI 时也能通过编译后的确定性预筛保留 rel-1、过滤 rel-2
    added = await distribute_custom_feed(session, feed)
    assert added == 1
    stored = list(await session.scalars(select(CustomFeedItem).where(CustomFeedItem.feed_id == feed.id)))
    assert [row.external_id for row in stored] == ["rel-1"]

    # API 返回 filters 时隐藏内部 _compiled_* 缓存字段
    list_resp = await client.get("/api/account/custom-feeds", headers=cookies)
    assert list_resp.status_code == 200
    feed_row = list_resp.json()[0]
    assert feed_row["filters"]["intent_prompt"] == "关注重大版本升级或定价调整，忽略新手入门教程"
    assert "_compiled_intent" not in feed_row["filters"]

    # 校验过短 intent_prompt 返回 400
    bad_patch = await client.patch(
        f"/api/account/custom-feeds/{feed.id}",
        headers=cookies,
        json={"filters": {"intent_prompt": "太短"}},
    )
    assert bad_patch.status_code == 400


def test_alembic_0072_upgrade_and_downgrade(tmp_path):
    """验证 Alembic 0072 迁移在 SQLite 上可平滑升降级且幂等。"""
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, inspect

    from app.models.base import Base

    db_path = tmp_path / "m0072.db"
    eng = create_engine(f"sqlite:///{db_path}")
    # 先建依赖表 users 与 raw_contents
    Base.metadata.create_all(eng)
    mig_path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0072_user_semantic_intents.py"
    spec = importlib.util.spec_from_file_location("m0072", mig_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    with eng.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            # 模拟未升级前状态：先降级删除两张表，再验证 upgrade 与幂等重跑
            mod.downgrade()
            assert "user_intents" not in inspect(conn).get_table_names()
            assert "user_intent_matches" not in inspect(conn).get_table_names()

            mod.upgrade()
            tables = set(inspect(conn).get_table_names())
            assert {"user_intents", "user_intent_matches"} <= tables
            # 幂等重跑
            mod.upgrade()
            # 再次降级清理干净
            mod.downgrade()
            assert "user_intents" not in inspect(conn).get_table_names()
            assert "user_intent_matches" not in inspect(conn).get_table_names()
    eng.dispose()


@pytest.mark.asyncio
async def test_intent_qq_bot_target_binding_outbox_claim_and_detail(client, session):
    """验证语义意图绑定 QQ 机器人会话、防越权校验、outbox 领取、退订自动取消与详情展开。"""
    from app.services.bot_clients import create_user_client

    user_a, headers_a = await _make_user(session, "bot-a@example.com")
    user_b, _headers_b = await _make_user(session, "bot-b@example.com")
    await _enable_mock_ai(session)

    client_a, token_a = await create_user_client(session, user_a, "我的 QQ 机器人")
    client_b, _token_b = await create_user_client(session, user_b, "他人机器人")
    target_a = BotTarget(
        client_id=client_a.id,
        name="我的私聊",
        umo="qq:FriendMessage:10001",
        enabled=True,
        managed_by_plugin=True,
        config={
            "delivery_mode": "astrbot",
            "community": "wuwa",
            "updates_enabled": False,
            "quiet_start": 0,
            "quiet_end": 0,
            "tools": ["digest", "news"],
        },
    )
    target_b = BotTarget(
        client_id=client_b.id,
        name="他人的群",
        umo="qq:GroupMessage:20002",
        enabled=True,
        managed_by_plugin=True,
        config={"delivery_mode": "astrbot", "quiet_start": 0, "quiet_end": 0},
    )
    session.add_all([target_a, target_b])
    await session.commit()

    # 1. GET /api/account/intents 只返回本人绑定的启用机器人会话
    list_resp = await client.get("/api/account/intents", headers=headers_a)
    assert list_resp.status_code == 200
    bot_targets = list_resp.json()["bot_targets"]
    assert len(bot_targets) == 1
    assert bot_targets[0]["id"] == target_a.id
    assert bot_targets[0]["chat_type"] == "private"

    # 2. 尝试绑定他人的机器人会话 -> 400 拦截
    bad_create = await client.post(
        "/api/account/intents",
        headers=headers_a,
        json={"prompt": "关注大模型 API 降价", "bot_target_ids": [target_b.id], "backfill_24h": False},
    )
    assert bad_create.status_code == 400

    # 3. 绑定本人会话并执行轮询 -> 写入 BotDelivery(kind="intent")
    old_raw = await _seed_content(session, external_id="bot-old-0", title="历史内容", text="占位")
    create_resp = await client.post(
        "/api/account/intents",
        headers=headers_a,
        json={
            "name": "AI 降价快报",
            "prompt": "关注大模型 API 降价通知",
            "communities": ["ai"],
            "compiled_spec": {
                "summary": "AI 降价",
                "recall_mode": "broad",
                "recall_terms": ["API", "降价"],
                "exclude_terms": [],
                "positive_criteria": ["API 降价"],
                "negative_criteria": [],
                "compiled_with_ai": True,
            },
            "push_enabled": True,
            "bot_target_ids": [target_a.id],
            "backfill_24h": False,
        },
    )
    assert create_resp.status_code == 201
    intent_id = create_resp.json()["id"]
    assert create_resp.json()["bot_target_ids"] == [target_a.id]

    new_raw = await _seed_content(
        session,
        external_id="bot-ai-price-1",
        title="某大厂宣布主力模型 API 降价 50%",
        text="输入与输出价格即日起统一下调 50%。",
        community="ai",
    )

    async def fake_judge(_cfg, _system, _user, **_kwargs):
        return (
            json.dumps(
                {
                    "results": [
                        {"id": new_raw.id, "match": "strong", "confidence": 96, "reason": "主力模型 API 降价 50%", "quote": "下调 50%"}
                    ]
                },
                ensure_ascii=False,
            ),
            {"prompt_tokens": 120, "completion_tokens": 50},
        )

    assert old_raw.id < new_raw.id
    stats = await run_intent_evaluation_sweep(session, chat_fn=fake_judge)
    assert stats["bot"] == 1

    # 4. 机器人插件通过标准 /api/bot/outbox/claim 原生领取（无需插件更新、也不要求该会话订阅 ai 分区或开 updates_enabled）
    claim_resp = await client.post(
        "/api/bot/outbox/claim",
        headers={"X-Bot-Key": token_a},
        json={"version": "1.0.0"},
    )
    assert claim_resp.status_code == 200
    claimed = claim_resp.json()["delivery"]
    assert claimed is not None
    assert claimed["kind"] == "intent"
    assert "【语义命中 · AI 降价快报】" in claimed["body"]
    assert "主力模型 API 降价 50%" in claimed["body"]

    # 标记已接收后，/api/bot/detail (/展开 1) 可正常读取原文详情
    delivery_row = await session.get(BotDelivery, claimed["id"], populate_existing=True)
    delivery_row.status = "accepted"
    await session.commit()
    detail_resp = await client.post(
        "/api/bot/detail",
        headers={"X-Bot-Key": token_a},
        json={"umo": target_a.umo, "actor_id": "10001", "number": 1, "delivery_id": claimed["id"]},
    )
    assert detail_resp.status_code == 200
    assert "主力模型 API 降价 50%" in detail_resp.json()["text"]

    # 5. 若在机器人领取前用户取消勾选了该会话，prepare_delivery 自动取消积压投递
    new_raw_2 = await _seed_content(
        session,
        external_id="bot-ai-price-2",
        title="另一家模型 API 同步降价",
        text="开发者定价下调。",
        community="ai",
    )

    async def fake_judge_2(_cfg, _system, _user, **_kwargs):
        return (
            json.dumps(
                {
                    "results": [
                        {"id": new_raw_2.id, "match": "strong", "confidence": 94, "reason": "开发者 API 降价", "quote": "定价下调"}
                    ]
                },
                ensure_ascii=False,
            ),
            {"prompt_tokens": 110, "completion_tokens": 45},
        )

    assert (await run_intent_evaluation_sweep(session, chat_fn=fake_judge_2))["bot"] == 1
    patch_resp = await client.patch(
        f"/api/account/intents/{intent_id}",
        headers=headers_a,
        json={"bot_target_ids": []},
    )
    assert patch_resp.status_code == 200

    claim_resp_2 = await client.post(
        "/api/bot/outbox/claim",
        headers={"X-Bot-Key": token_a},
        json={"version": "1.0.0"},
    )
    assert claim_resp_2.status_code == 200
    assert claim_resp_2.json()["delivery"] is None


def test_alembic_0073_upgrade_and_downgrade(tmp_path):
    """验证 Alembic 0073 迁移在 SQLite 上可平滑升降级且幂等。"""
    import importlib.util
    from pathlib import Path
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from sqlalchemy import create_engine, inspect

    from app.models.base import Base

    db_path = tmp_path / "m0073.db"
    eng = create_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(eng)
    mig_path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0073_user_intent_bot_targets.py"
    spec = importlib.util.spec_from_file_location("m0073", mig_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    with eng.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mod.downgrade()
            cols = {c["name"] for c in inspect(conn).get_columns("user_intents")}
            assert "bot_target_ids" not in cols

            mod.upgrade()
            cols = {c["name"] for c in inspect(conn).get_columns("user_intents")}
            assert "bot_target_ids" in cols
            # 幂等重跑
            mod.upgrade()
            mod.downgrade()
            cols = {c["name"] for c in inspect(conn).get_columns("user_intents")}
            assert "bot_target_ids" not in cols
    eng.dispose()
