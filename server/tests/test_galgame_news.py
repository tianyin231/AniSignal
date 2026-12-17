"""多资讯分区（galgame + ai）隔离、R18 保护、通用资讯接口与 Bot 紧凑推送单测。"""

from datetime import timedelta

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.api.main import app
from app.clock import utcnow
from app.communities import COMMUNITIES
from app.db import get_session
from app.models import ContentReview, ContentVersion, Event, NewsGrouping, RawContent, Source
from app.services import bot_channels
from app.services.ai_news import (
    GROUP_VERSION,
    constrain_news,
    load_bot_news,
    news_review_identity,
    parse_news,
    pending_news_ids,
)
from app.services.bot_briefs import build_shared_brief, format_brief
from app.services.editorial_calls import fingerprint
from app.services.news_editorial import group_pending_news, load_news_records, recall
from app.services.news_profiles import get_news_profile


async def _seed_news_item(
    session,
    *,
    community: str,
    platform: str = "vndb",
    external_id: str,
    title: str,
    text: str,
    headline: str,
    summary: str,
    topics: list[str],
    media: list[str] | None = None,
    extra: dict | None = None,
    nsfw_media: bool = False,
    reviewed: bool = True,
    hours_ago: int = 2,
) -> RawContent:
    now = utcnow() - timedelta(hours=hours_ago)
    source = await session.scalar(
        select(Source).where(Source.platform == platform, Source.external_id == f"{community}:{platform}")
    )
    if source is None:
        source = Source(
            platform=platform,
            external_id=f"{community}:{platform}",
            name=f"{community}-{platform}",
            identity="media",
        )
        session.add(source)
        await session.flush()

    raw = RawContent(
        platform=platform,
        content_type="release" if platform == "vndb" else "rss_item",
        external_id=external_id,
        community=community,
        source_id=source.id,
        url=f"https://example.com/{external_id}",
        published_at=now,
        collected_at=now,
        last_seen_at=now,
        raw_json={"id": external_id},
        content_hash=f"hash-{external_id}",
        hidden=not reviewed,
    )
    session.add(raw)
    await session.flush()

    version = ContentVersion(
        raw_content_id=raw.id,
        version=1,
        parsed_at=now,
        title=title,
        text=text,
        normalized_json={"media": media or [], "extra": extra or {}},
        parser_version="1",
        category="ai_news",
    )
    session.add(version)
    await session.flush()
    raw.latest_version_id = version.id

    if reviewed:
        news_payload = {
            "newsworthy": True,
            "headline": headline,
            "summary": summary,
            "kind": "report",
            "topics": topics,
            "content_hash": raw.content_hash,
            "content_version": 1,
        }
        if nsfw_media:
            news_payload["nsfw_media"] = True
        session.add(
            ContentReview(
                raw_content_id=raw.id,
                relevant=True,
                promotional=False,
                violation=False,
                quality_score=82,
                category_hint="ai_news",
                reason="ok",
                links=[],
                news=news_payload,
                model="test-model",
                updated_at=now,
            )
        )
    await session.commit()
    return raw


def test_galgame_community_and_profile_contracts() -> None:
    assert "galgame" in COMMUNITIES
    assert COMMUNITIES["galgame"].domain == "news"
    assert "vndb" in COMMUNITIES["galgame"].platforms
    assert "galgame:news" in bot_channels.channel_options()

    parsed = parse_news(
        {
            "newsworthy": True,
            "headline": "Key 新作定档 2027 年发售",
            "summary": "VNDB 收录 Key 新作官方发售信息，支持简体中文。",
            "kind": "report",
            "topics": ["日厂新作", "官中发售", "OpenAI"],
            "nsfw_media": True,
        },
        community="galgame",
    )
    assert parsed is not None
    assert parsed["topics"] == ["日厂新作", "官中发售"]
    assert parsed["nsfw_media"] is True

    constrained = constrain_news(
        {
            "newsworthy": True,
            "headline": "某作品官方中文发售",
            "summary": "VNDB 显示该 18+ 作品公开中文版。",
            "kind": "report",
            "topics": ["官中发售"],
            "nsfw_media": False,
        },
        {
            "community": "galgame",
            "platform": "vndb",
            "title": "[官方中文发售] 某作品",
            "text": "分级：18+（成人向）",
            "_r18": True,
        },
    )
    assert constrained is not None
    assert constrained["newsworthy"] is True
    assert constrained["nsfw_media"] is True


@pytest.mark.asyncio
async def test_news_editorial_never_merges_across_communities(session) -> None:
    ai_raw = await _seed_news_item(
        session,
        community="ai",
        platform="rss",
        external_id="shared-headline-ai",
        title="同名重大发布公告",
        text="详细发布公告内容",
        headline="同名重大发布公告",
        summary="同名重大发布公告的详细摘要说明。",
        topics=["行业动态"],
        hours_ago=3,
    )
    gal_raw = await _seed_news_item(
        session,
        community="galgame",
        platform="vndb",
        external_id="shared-headline-gal",
        title="同名重大发布公告",
        text="详细发布公告内容",
        headline="同名重大发布公告",
        summary="同名重大发布公告的详细摘要说明。",
        topics=["日厂新作"],
        hours_ago=1,
    )

    # 先让 AI 条目完成归组
    ai_event = Event(
        title="同名重大发布公告",
        community="ai",
        category="ai_news",
        identity="media",
        summary="摘要",
        summary_status="ai",
        status_label="待核实",
        confidence="low",
        first_seen_at=ai_raw.published_at,
        last_updated_at=ai_raw.published_at,
    )
    session.add(ai_event)
    await session.flush()
    ai_review = await session.get(ContentReview, ai_raw.id)
    session.add(
        NewsGrouping(
            raw_content_id=ai_raw.id,
            event_id=ai_event.id,
            story_id=ai_event.id,
            content_version=1,
            content_hash=ai_raw.content_hash,
            review_key=fingerprint(news_review_identity(ai_review.news)),
            relation="UNRELATED",
            related_event_ids=[],
            reason="初始归组",
            prompt_version=GROUP_VERSION,
        )
    )
    await session.commit()

    records = await load_news_records(session, community=None)
    gal_record = next(r for r in records if r.raw.id == gal_raw.id)
    # 即使标题与摘要完全一致，recall 绝不能召回异区事件
    assert recall(gal_record, records) == []

    stats = await group_pending_news(session, limit=10)
    assert stats["grouped"] == 1
    gal_grouping = await session.get(NewsGrouping, gal_raw.id)
    assert gal_grouping is not None and gal_grouping.event_id is not None
    gal_event = await session.get(Event, gal_grouping.event_id)
    assert gal_event is not None
    assert gal_event.community == "galgame"
    assert gal_event.id != ai_event.id


@pytest.mark.asyncio
async def test_pending_news_ids_includes_galgame(session) -> None:
    gal_unreviewed = await _seed_news_item(
        session,
        community="galgame",
        platform="vndb",
        external_id="vndb:r90001",
        title="[官方中文发售] 未审核新作",
        text="发售日期：2026-12-20",
        headline="",
        summary="",
        topics=[],
        reviewed=False,
    )
    ids = await pending_news_ids(session)
    assert gal_unreviewed.id in ids


@pytest.mark.asyncio
async def test_news_api_galgame_isolation_and_r18_image_stripping(session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.aihot.enabled", lambda: False)

    await _seed_news_item(
        session,
        community="ai",
        platform="rss",
        external_id="ai-only-1",
        title="OpenAI 发布新模型",
        text="OpenAI 发布新模型详情",
        headline="OpenAI 发布新模型",
        summary="OpenAI 公布新模型详情。",
        topics=["OpenAI"],
        media=["https://cdn.example.com/ai.jpg"],
    )
    gal_r18 = await _seed_news_item(
        session,
        community="galgame",
        platform="rss",
        external_id="gal-r18-1",
        title="BugBug 报道 R18 新作发表",
        text='<p>某社团公布 18禁新作定档。</p><img src="https://cdn.example.com/nsfw.jpg">',
        headline="某社团 R18 新作定档",
        summary="BugBug 报道该成人向视觉小说定档。",
        topics=["日厂新作"],
        media=["https://cdn.example.com/nsfw.jpg"],
        nsfw_media=True,
    )
    gal_safe = await _seed_news_item(
        session,
        community="galgame",
        platform="vndb",
        external_id="vndb:r90002",
        title="[国产视觉小说] 全年龄新作（2026-12-18）",
        text="发售日期：2026-12-18\n分级：0+",
        headline="国产全年龄视觉小说新作定档",
        summary="VNDB 收录该国产全年龄视觉小说发售信息。",
        topics=["国产Gal"],
        media=["https://t.vndb.org/cv/01/safe.jpg"],
        extra={"r18": False, "media_stripped": False},
    )

    async def override_session():
        yield session

    app.dependency_overrides[get_session] = override_session
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            # 非资讯分区必须返回 404
            bad = await client.get("/api/news/wuwa/events")
            assert bad.status_code == 404

            # galgame 列表仅含 galgame 条目且带 galgame 话题表
            resp = await client.get("/api/news/galgame/events", params={"include_raw": "true"})
            assert resp.status_code == 200
            data = resp.json()
            assert data["topics"] == list(get_news_profile("galgame").topics)
            ids = {item["id"] for item in data["items"]}
            assert ids == {gal_r18.id, gal_safe.id}
            by_id = {item["id"]: item for item in data["items"]}
            assert by_id[gal_r18.id]["image"] is None
            assert by_id[gal_r18.id]["path"] == f"/galgame/items/raw-{gal_r18.id}"
            assert by_id[gal_safe.id]["image"] == "https://t.vndb.org/cv/01/safe.jpg"

            # 原文直出详情页同样剥离 R18 HTML 中的 <img>
            detail = await client.get(f"/api/news/galgame/engine/items/raw-{gal_r18.id}")
            assert detail.status_code == 200
            body_html = detail.json()["body"]["original"]
            assert "18禁新作定档" in body_html
            assert "<img" not in body_html

            # 已过审资讯详情页（content-{id}）在延迟列 normalized_json 未预加载时也能正常返回
            from app.services import news_details

            gal_safe_id, gal_r18_id = gal_safe.id, gal_r18.id
            session.expire_all()
            reviewed_safe = await news_details.article(session, f"content-{gal_safe_id}", community="galgame")
            assert reviewed_safe["title"] == "国产全年龄视觉小说新作定档"
            assert "2026-12-18" in (reviewed_safe["body"]["original"] or "")

            session.expire_all()
            reviewed_r18 = await news_details.article(session, f"content-{gal_r18_id}", community="galgame")
            assert reviewed_r18["title"] == "某社团 R18 新作定档"
            assert "<img" not in ((reviewed_r18.get("body") or {}).get("original") or "")

            # 通用 /api/contents/{id} 也不泄露 R18 媒体
            content_detail = await client.get(f"/api/contents/{gal_r18_id}")
            assert content_detail.status_code == 200
            assert content_detail.json()["media"] == []
    finally:
        app.dependency_overrides.pop(get_session, None)


@pytest.mark.asyncio
async def test_bot_galgame_compact_brief_and_mixed_news(session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.aihot.enabled", lambda: False)
    now = utcnow()
    await _seed_news_item(
        session,
        community="galgame",
        platform="vndb",
        external_id="vndb:r91001",
        title="[官方中文发售] 作品甲",
        text="发售日期：2026-12-17",
        headline="作品甲官中版今日登陆 Steam",
        summary="VNDB 收录作品甲官方中文版发售信息。",
        topics=["官中发售"],
        hours_ago=2,
    )
    await _seed_news_item(
        session,
        community="galgame",
        platform="vndb",
        external_id="vndb:r91002",
        title="[民间汉化补丁] 作品乙",
        text="发售日期：2026-12-17",
        headline="作品乙民间汉化补丁发布",
        summary="汉化组发布作品乙完整中文补丁。",
        topics=["汉化补丁"],
        hours_ago=1,
    )

    items = await load_bot_news(
        session, None, now - timedelta(hours=24), now + timedelta(minutes=1), communities=("galgame",)
    )
    assert len(items) == 2
    assert all(item["community"] == "galgame" and item["image"] is None for item in items)

    brief = await build_shared_brief(session, items, now=now, mode="updates")
    assert brief["title"] == "Galgame 快讯"
    assert brief["compact_news"] is True
    rendered = format_brief(brief, now=now)
    assert rendered.startswith("Galgame 快讯 · 2 条")
    assert "VNDB" in rendered

    # 跨资讯分区（AI + Galgame）混排时自动切换总标题并逐条保留分区标签
    ai_raw = await _seed_news_item(
        session,
        community="ai",
        platform="rss",
        external_id="rss:ai-mixed",
        title="AI 更新",
        text="AI 模型更新",
        headline="新模型发布",
        summary="官方公布新模型。",
        topics=["行业动态"],
        hours_ago=1,
    )
    assert ai_raw.id
    mixed = await load_bot_news(
        session, None, now - timedelta(hours=24), now + timedelta(minutes=1), communities=("ai", "galgame")
    )
    mixed_brief = await build_shared_brief(session, mixed, now=now, mode="updates")
    assert mixed_brief["title"] == "情报快讯"
    mixed_text = format_brief(mixed_brief, now=now)
    assert mixed_text.startswith("情报快讯 · 3 条")
    assert "[Galgame 快讯]" in mixed_text
    assert "[AI 快讯]" in mixed_text
