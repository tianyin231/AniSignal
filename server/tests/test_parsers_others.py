"""kuro / miyoushe / youtube 解析器单测（样例结构按 data-sources.md 与接口文档整理）。"""

import pytest

from app.parsers.kuro import parse_notice
from app.parsers.miyoushe import parse_post
from app.parsers.youtube import parse_rss_item
from tests.factories import KURO_ITEM, MIYOUSHE_ITEM, YOUTUBE_ITEM  # noqa: F401 - 公共样例单一真相源


def test_parse_kuro_notice():
    c = parse_notice(KURO_ITEM)
    assert c.platform == "kuro_global"
    assert c.content_type == "notice"
    assert c.external_id == "50553"
    assert c.author.identity == "official"
    # 国际服取 en 语言标题
    assert c.title == "Version Update Notice"
    assert c.text == "<p>html body</p>"
    assert c.published_at is not None
    assert c.media == ["https://example.com/banner.png"]
    assert c.metrics == {}


def test_parse_kuro_notice_cn_language_fallback():
    item = dict(KURO_ITEM, platform="kuro_cn")
    c = parse_notice(item)
    # 国服首选 zh-Hans
    assert c.title == "版本更新维护公告"


def test_parse_kuro_notice_without_detail():
    item = dict(KURO_ITEM, detail=None)
    c = parse_notice(item)
    assert c.external_id == "50553"
    assert c.text is None
    assert c.extra["has_detail"] is False


def test_parse_miyoushe_post():
    c = parse_post(MIYOUSHE_ITEM)
    assert c.platform == "miyoushe"
    assert c.external_id == "58957682"
    assert c.author.external_id == "123456"
    assert c.author.name == "旅行者"
    assert c.title == "胡桃同人图"
    assert c.url.endswith("/article/58957682")
    assert c.metrics == {"view": 1000, "like": 50, "reply": 10, "favorite": 5, "share": 2}
    assert c.media == ["https://upload-bbs.miyoushe.com/a.jpg"]


def test_parse_youtube_rss_item():
    c = parse_rss_item(YOUTUBE_ITEM)
    assert c.platform == "youtube"
    assert c.content_type == "rss_item"
    assert c.external_id == "dQw4w9WgXcQ"
    assert c.published_at is not None
    assert c.author.name == "Wuthering Waves"
    assert c.author.external_id == "UC0Bi5KMcECRVYis5Gb_ZYZQ"
    assert c.author.identity == "official"
    assert c.media[0].endswith("hqdefault.jpg")
    assert c.metrics == {}


def test_parse_youtube_community_channel_as_user():
    item = dict(
        YOUTUBE_ITEM,
        channel_id="UCX42emUG96mELubKENIvv-Q",
        author="Rexlent",
    )
    c = parse_rss_item(item)
    assert c.author.identity == "user"
    assert c.author.official_title is None


async def test_miyoushe_details_bounded_and_ordered(monkeypatch):
    import asyncio

    from app.collectors import miyoushe

    active = peak = 0

    async def get_json(client, url, params, **kwargs):
        nonlocal active, peak
        if url == miyoushe.SEARCH_URL:
            return {"data": {"list": [{"post_id": i} for i in range(1, 5)]}}
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0)
        active -= 1
        if params["post_id"] == "2":
            raise miyoushe.CollectorError("detail unavailable")
        return {"data": params["post_id"]}

    monkeypatch.setattr(miyoushe, "get_json", get_json)
    rows = await miyoushe.MiyousheCollector().search_posts("test", 4)
    assert peak == 2
    assert [row["detail"] for row in rows] == ["1", None, "3", "4"]


@pytest.mark.parametrize(("status", "headers"), [(429, {}), (503, {"Retry-After": "120"})])
async def test_miyoushe_throttling_stops_optional_details_but_keeps_search(monkeypatch, status, headers, caplog):
    import httpx

    from app.collectors import miyoushe

    calls = []
    rows = [{"post_id": i, "content": f"正文{i}"} for i in range(1, 11)]

    def respond(request):
        if request.url.path.endswith("/searchPosts"):
            return httpx.Response(200, json={"retcode": 0, "data": {"posts": rows}})
        calls.append(request.url.params["post_id"])
        return httpx.Response(status, headers=headers)

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(miyoushe.httpx, "AsyncClient", lambda **kwargs: client)
    collector = miyoushe.MiyousheCollector()
    collector._retries = 0
    with caplog.at_level("INFO", logger=miyoushe.__name__):
        results = await collector.search_posts("test", 10)
    assert f"HTTP {status}" in caplog.text
    assert 1 <= len(calls) <= 2
    assert results == [{"entry": row, "detail": None} for row in rows]


async def test_miyoushe_detail_deadline_keeps_completed_and_cancels_pending(monkeypatch):
    import asyncio

    from app.collectors import miyoushe

    cancelled = []
    calls = []

    async def get_json(client, url, params, **kwargs):
        if url == miyoushe.SEARCH_URL:
            return {"data": {"posts": [{"post_id": i} for i in (1, 1, 2, 3, 4)]}}
        post_id = params["post_id"]
        calls.append(post_id)
        if post_id == "1":
            return {"data": {"post": {"content": "完整正文"}}}
        try:
            await asyncio.sleep(0.5)
        finally:
            cancelled.append(post_id)
        return {"data": {"post": {"content": "过期"}}}

    monkeypatch.setattr(miyoushe, "get_json", get_json)
    monkeypatch.setattr(miyoushe, "DETAIL_BUDGET_SECONDS", 0.05)
    results = await miyoushe.MiyousheCollector().search_posts("test", 5)
    assert calls == ["1", "2", "3"] and sorted(cancelled) == ["2", "3"]
    assert [row["entry"]["post_id"] for row in results] == [1, 1, 2, 3, 4]
    assert [bool(row["detail"]) for row in results] == [True, True, False, False, False]


async def test_miyoushe_search_error_is_not_an_empty_success(monkeypatch):
    from app.collectors import miyoushe

    async def rejected(*args, **kwargs):
        return {"retcode": -1, "data": None}

    monkeypatch.setattr(miyoushe, "get_json", rejected)
    with pytest.raises(miyoushe.CollectorError):
        await miyoushe.MiyousheCollector().search_posts("test", 2)


def test_miyoushe_nested_detail_respects_post_id_and_fallback():
    payload = {"post": {"post_id": "58957682", "content": "完整正文", "images": ["photo"]}, "stat": {"view": 8}}
    normalized = parse_post(dict(MIYOUSHE_ITEM, detail={"post": payload}))
    assert normalized.text == "完整正文" and normalized.media == ["photo"]
    assert normalized.metrics["view"] == 8
    payload["post"]["post_id"] = "other"
    assert parse_post(dict(MIYOUSHE_ITEM, detail={"post": payload})).text == "正文摘要"
    assert parse_post(dict(MIYOUSHE_ITEM, detail="incomplete")).text == "正文摘要"
