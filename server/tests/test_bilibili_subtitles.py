"""后台按需读取视频字幕，覆盖平台响应、凭据隔离与错误降级。"""

from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from app.clock import utcnow
from app.collectors import bilibili_subtitles as subs
from app.models.content import ContentVersion, MetricSnapshot, RawContent, SubtitleCache
from app.models.source import Source
from app.services import bilibili_session
from app.services.collect_errors import CollectorError

BV = "BV1234567890"
CDN = "https://subtitle.bilibili.com/test?signature=temporary"


@pytest.fixture
def platform(monkeypatch):
    requests = []
    tracks = [{"lan": "ai-zh", "subtitle_url": CDN}]
    responses = {
        "/x/web-interface/nav": {"isLogin": True, "wbi_img": {"img_url": "a" * 32, "sub_url": "b" * 32}},
        "/x/web-interface/view": {"aid": 9, "bvid": BV, "pages": [{"cid": 1}, {"cid": 2, "duration": 30}]},
        "/x/player/wbi/v2": {"aid": 9, "cid": 2, "subtitle": {"subtitles": tracks}},
    }

    async def resolve(url):
        assert url.startswith("https://subtitle.bilibili.com/")

    async def handle(request):
        requests.append(request)
        if request.url.host == "api.bilibili.com":
            assert request.headers["cookie"] == "SESSDATA=test-only"
            if request.url.path.endswith("/v2"):
                assert request.url.params["cid"] in ("1", "2")
                assert len(request.url.params["w_rid"]) == 32
            return httpx.Response(200, json={"code": 0, "data": responses[request.url.path]},
                                  headers={"Set-Cookie": "other=value; Domain=.bilibili.com"})
        assert "cookie" not in request.headers
        if request.url.path == "/redirect":
            return httpx.Response(302, headers={"Location": "https://localhost"})
        return httpx.Response(200, json={"body": [{"from": 0.3, "to": 3, "content": " 示例 "}]})

    async def credentials(session):
        return {}, {"SESSDATA": "test-only"}

    factory = httpx.AsyncClient
    monkeypatch.setattr(subs.httpx, "AsyncClient", lambda **kw: factory(transport=httpx.MockTransport(handle), **kw))
    monkeypatch.setattr(subs, "resolve_public_http_url", resolve)
    monkeypatch.setattr(bilibili_session, "load_credentials", credentials)
    return responses, tracks, requests


async def test_subtitles_admin_only(client, session, admin_headers, platform):
    _, tracks, requests = platform
    tracks.append({"lan": "zh-CN", "subtitle_url": "//subtitle.bilibili.com/author"})
    raw = RawContent(platform="bilibili", content_type="video", external_id=BV, raw_json={"original": True})
    session.add(raw)
    await session.commit()
    path = f"/api/admin/contents/{raw.id}/subtitles?page=2"
    assert (await client.post(path)).status_code in (401, 403)
    assert not requests
    response = await client.post(path, headers=admin_headers)
    assert response.status_code == 200
    data = response.json()
    assert data.pop("fetched_at")
    assert data.pop("cache_hit") is False
    assert data == {
        "status": "ready", "bvid": BV, "cid": 2, "page": 2, "pages": 2, "language": "zh-CN",
        "cues": [{"start": 0.3, "end": 3, "text": "示例"}],
    }
    assert requests[-1].url.path == "/author"
    await session.refresh(raw)
    stored_raw_json = await session.scalar(select(RawContent.raw_json).where(RawContent.id == raw.id))
    assert stored_raw_json == {"original": True} and raw.latest_version_id is None
    raw.platform = "youtube"
    await session.commit()
    assert (await client.post(path, headers=admin_headers)).status_code == 400


async def test_cache_per_page_refresh_and_delete(client, session, admin_headers, platform, monkeypatch):
    responses, tracks, requests = platform
    raw = RawContent(platform="bilibili", content_type="video", external_id=BV)
    session.add(raw)
    await session.commit()
    path = f"/api/admin/contents/{raw.id}"

    async def read(page=2, refresh=False):
        return await client.post(f"{path}/subtitles", params={"page": page, "refresh": refresh}, headers=admin_headers)

    original = tracks.pop()
    assert (await read()).json()["status"] == "absent"
    tracks.append(original)
    first = (await read()).json()
    assert first["language"] == "ai-zh"
    requests.clear()
    assert (await read()).json() == {**first, "cache_hit": True}
    assert not requests
    assert (await client.post(f"{path}/subtitles?page=2")).status_code in (401, 403)

    tracks[0]["lan"] = "zh-CN"
    refreshed = (await read(refresh=True)).json()
    assert refreshed["language"] == "zh-CN" and requests
    responses["/x/web-interface/view"]["pages"][0]["duration"] = 30
    responses["/x/player/wbi/v2"]["cid"] = 1
    assert (await read(1)).json()["cid"] == 1
    # 刷新时上游分 P 校验失败，已有两份缓存不受影响。
    assert (await read(refresh=True)).status_code == 502
    responses["/x/player/wbi/v2"]["cid"] = 2
    tracks.clear()
    assert (await read(refresh=True)).json()["status"] == "absent"

    async def logged_out(session):
        return {}, {}

    monkeypatch.setattr(bilibili_session, "load_credentials", logged_out)
    requests.clear()
    assert (await read(refresh=True)).json()["status"] == "login_required"
    assert (await read()).json() == {**refreshed, "cache_hit": True}
    assert (await read(1)).json()["cid"] == 1
    assert not requests
    assert (await client.delete(path, headers=admin_headers)).status_code == 204
    assert await session.get(SubtitleCache, (raw.id, 1)) is None
    assert await session.get(SubtitleCache, (raw.id, 2)) is None


async def test_public_subtitles_cache_only(client, session, admin_headers, platform):
    _, _, requests = platform
    raw = RawContent(platform="bilibili", content_type="video", external_id=BV)
    session.add(raw)
    await session.flush()
    session.add(ContentVersion(raw_content_id=raw.id, title="视频测试"))
    await session.commit()
    detail = f"/api/contents/{raw.id}"
    url = f"{detail}/subtitles"
    feed = "/api/contents?platform=bilibili&community=all"
    assert (await client.get(detail)).json()["subtitle_pages"] == []
    assert (await client.get(feed)).json()["items"][0]["has_subtitles"] is False
    assert (await client.get(url + "?page=2&refresh=true")).status_code == 404
    assert (await client.post(url)).status_code == 405
    assert not requests

    data = (await client.post(f"/api/admin/contents/{raw.id}/subtitles?page=2", headers=admin_headers)).json()
    assert requests and data["fetched_at"] and not data["cache_hit"]
    requests.clear()
    admin = (await client.get("/api/admin/contents", headers=admin_headers)).json()["items"][0]
    assert admin["subtitle_fetched_at"] == data["fetched_at"]
    assert (await client.get(feed)).json()["items"][0]["has_subtitles"] is True
    metadata = (await client.get(detail)).json()
    assert metadata["subtitle_pages"] == [2] and "cues" not in metadata
    assert (await client.get(url)).status_code == 404
    assert (await client.get(url + "?page=2")).json() == {"language": "ai-zh", "cues": data["cues"]}
    raw.hidden = True
    await session.commit()
    assert (await client.get(url + "?page=2")).status_code == 404
    assert (await client.get(detail)).status_code == 404
    assert not requests


async def test_public_subtitles_multipage_and_payload_guard(client, session, admin_headers, platform):
    responses, _, requests = platform
    raw = RawContent(platform="bilibili", content_type="video", external_id=BV)
    session.add(raw)
    await session.flush()
    session.add(ContentVersion(raw_content_id=raw.id, title="多分 P 视频"))
    await session.commit()

    p2 = (await client.post(f"/api/admin/contents/{raw.id}/subtitles?page=2", headers=admin_headers)).json()
    responses["/x/web-interface/view"]["pages"][0]["duration"] = 30
    responses["/x/player/wbi/v2"]["cid"] = 1
    p1 = (await client.post(f"/api/admin/contents/{raw.id}/subtitles?page=1", headers=admin_headers)).json()
    requests.clear()

    metadata = (await client.get(f"/api/contents/{raw.id}")).json()
    assert metadata["subtitle_pages"] == [1, 2]
    admin = (await client.get("/api/admin/contents", headers=admin_headers)).json()["items"][0]
    assert admin["subtitle_fetched_at"] == max(p1["fetched_at"], p2["fetched_at"])

    row = await session.get(SubtitleCache, (raw.id, 1))
    assert row is not None
    row.payload = {**row.payload, "bvid": "BV0000000000"}
    await session.commit()
    assert (await client.get(f"/api/contents/{raw.id}/subtitles?page=1")).status_code == 404
    assert (await client.get(f"/api/contents/{raw.id}/subtitles?page=2")).status_code == 200
    assert not requests


async def test_concurrent_first_fetch_returns_committed_winner(
    client, session, session_factory, admin_headers, platform, monkeypatch,
):
    raw = RawContent(platform="bilibili", content_type="video", external_id=BV)
    session.add(raw)
    await session.commit()
    winner_time = utcnow() - timedelta(seconds=5)
    winner_payload = {
        "status": "ready", "bvid": BV, "cid": 2, "page": 2, "pages": 2, "language": "zh-CN",
        "cues": [{"start": 0.5, "end": 2.0, "text": "先写入的字幕"}],
    }
    original_fetch = subs.BilibiliSubtitles.fetch

    async def racing_fetch(self, bvid: str, page: int):
        result = await original_fetch(self, bvid, page)
        async with session_factory() as other:
            other.add(SubtitleCache(raw_content_id=raw.id, page=page, payload=winner_payload, fetched_at=winner_time))
            await other.commit()
        return result

    monkeypatch.setattr(subs.BilibiliSubtitles, "fetch", racing_fetch)
    response = await client.post(f"/api/admin/contents/{raw.id}/subtitles?page=2", headers=admin_headers)
    assert response.status_code == 200
    data = response.json()
    assert data["language"] == "zh-CN"
    assert data["cues"] == winner_payload["cues"]
    assert data["fetched_at"] == winner_time.isoformat()


async def test_subtitles_marked_on_highlights_and_trending(client, session, admin_headers, platform):
    now = utcnow()
    source = Source(platform="bilibili", external_id="1001", name="官方号", identity="official")
    session.add(source)
    await session.flush()
    raw = RawContent(
        platform="bilibili", content_type="video", external_id=BV,
        source_id=source.id, published_at=now - timedelta(hours=2),
    )
    session.add(raw)
    await session.flush()
    session.add(ContentVersion(
        raw_content_id=raw.id,
        title="实机演示 PV",
        text="完整实机演示内容说明",
        normalized_json={"media": ["https://i0.hdslb.com/cover.jpg"]},
    ))
    session.add_all([
        MetricSnapshot(raw_content_id=raw.id, metrics={"view": 1000}, captured_at=now - timedelta(hours=2)),
        MetricSnapshot(raw_content_id=raw.id, metrics={"view": 50000}, captured_at=now - timedelta(minutes=5)),
    ])
    await session.commit()

    assert (await client.get("/api/highlights?community=all")).json()["items"][0]["has_subtitles"] is False
    assert (await client.get("/api/trending?community=all")).json()["items"][0]["has_subtitles"] is False

    assert (await client.post(f"/api/admin/contents/{raw.id}/subtitles?page=2", headers=admin_headers)).status_code == 200
    assert (await client.get("/api/highlights?community=all")).json()["items"][0]["has_subtitles"] is True
    assert (await client.get("/api/trending?community=all")).json()["items"][0]["has_subtitles"] is True


async def test_states(platform):
    responses, tracks, requests = platform
    collector = subs.BilibiliSubtitles({"SESSDATA": "test-only"})
    with pytest.raises(ValueError):
        await collector.fetch("../invalid", 1)
    assert not requests
    assert (await collector.fetch(BV, 3))["status"] == "invalid_page"
    tracks.clear()
    assert (await collector.fetch(BV, 2))["status"] == "absent"
    responses["/x/player/wbi/v2"]["cid"] = 42
    with pytest.raises(CollectorError):
        await collector.fetch(BV, 2)
    responses["/x/web-interface/nav"]["isLogin"] = False
    assert (await collector.fetch(BV, 2))["status"] == "login_required"


async def test_no_redirect_or_untrusted_cdn(platform):
    _, tracks, requests = platform
    collector = subs.BilibiliSubtitles({"SESSDATA": "test-only"})
    tracks[:] = [{"lan": "zh", "subtitle_url": "https://localhost/private"},
                 {"lan": "zh", "subtitle_url": "https://subtitle.bilibili.com/redirect"}]
    with pytest.raises(CollectorError) as failure:
        await collector.fetch(BV, 2)
    assert all(r.url.host != "localhost" for r in requests)
    assert "https" not in str(failure.value)
    tracks.append({"lan": "ai-zh", "subtitle_url": CDN})
    assert (await collector.fetch(BV, 2))["language"] == "ai-zh"


@pytest.mark.parametrize("start,end,text", [(-1, 2, "x"), (1, 1, "x"), (0, 99, "x"), (0, 2, " "), (0, float("nan"), "x")])
def test_bad_cue(start, end, text):
    with pytest.raises(ValueError):
        subs._cues([{"from": start, "to": end, "content": text}], 10)
