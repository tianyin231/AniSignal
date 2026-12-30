"""壁纸故障回退、预取和下载边界，测试不连接外部图床。"""

import asyncio
import time
from xml.etree import ElementTree

import httpx
import pytest

from app.api import public_wallpaper as wallpaper
from app.services.wallpaper_art import landscape


@pytest.fixture()
def source(monkeypatch):
    pool = wallpaper._Wallpapers()
    monkeypatch.setattr(wallpaper, "_source", pool)
    return pool


@pytest.fixture()
def origin(monkeypatch):
    checked = []
    visited = []
    original = httpx.AsyncClient

    async def validate(url, **kwargs):
        checked.append(url)
        if "blocked.example" in url:
            raise ValueError("地址不可用")
        return url

    def install(handler):
        def dispatch(request):
            visited.append(str(request.url))
            return handler(request)

        monkeypatch.setattr(wallpaper, "resolve_public_http_url", validate)
        monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(
            transport=httpx.MockTransport(dispatch), **kwargs,
        ))
        return checked, visited

    return install


async def test_wallpaper_info_and_download_same_remote_image(client, source, origin):
    url = "https://cdn.example/a.webp?key=one"

    def respond(req):
        if req.url.path == "/pc":
            return httpx.Response(302, headers={"location": url})
        return httpx.Response(200, headers={"Content-Type": "image/webp"}, content=b"image-bytes")

    checked, visited = origin(respond)
    info = await client.get("/api/wallpaper")
    await source.pending
    assert info.json()["url"] == url
    assert info.json()["fallback_url"].startswith("/api/wallpaper/local/")
    assert info.headers["cache-control"] == "no-store"
    saved = await client.get("/api/wallpaper/download", params={"url": url})
    assert saved.status_code == 200
    assert saved.content == b"image-bytes"
    assert saved.headers["content-type"] == "image/webp"
    assert saved.headers["content-disposition"].endswith('.webp"')
    assert checked == visited == [wallpaper.WALLPAPER_API, url] * 2 + [url]


@pytest.mark.parametrize("url", ["https://cdn.example/not-issued.jpg", "/api/wallpaper/local/101.svg",
                                 "/api/wallpaper/local/1.svg?next=other", "//cdn.example/file.jpg"])
async def test_wallpaper_download_rejects_unsigned_and_expired_urls(client, source, url):
    assert (await client.get("/api/wallpaper/download", params={"url": url})).status_code == 404
    source.issued[url] = time.monotonic() - wallpaper._ISSUED_TTL - 1
    assert (await client.get("/api/wallpaper/download", params={"url": url})).status_code == 404


async def test_wallpaper_unavailable_returns_same_local_image_for_display_and_download(client, source, origin):
    _, visited = origin(lambda req: httpx.Response(522))
    resp = await client.get("/api/wallpaper")
    assert resp.status_code == 200
    url = resp.json()["url"]
    assert url.startswith("/api/wallpaper/local/")
    shown = await client.get(url)
    saved = await client.get("/api/wallpaper/download", params={"url": url})
    assert saved.status_code == shown.status_code == 200
    assert shown.content == saved.content and shown.content.startswith(b"<svg")
    assert saved.headers["content-disposition"].endswith('.svg"')
    assert shown.headers["content-type"] == "image/svg+xml"
    assert "sandbox" in shown.headers["content-security-policy"]
    assert visited == [wallpaper.WALLPAPER_API]
    assert not source.issued


def test_builtins_are_distinct_self_contained_images():
    allowed = {"svg", "defs", "linearGradient", "radialGradient", "stop", "path", "circle", "g"}
    for i in range(100):
        root = ElementTree.fromstring(landscape(i))
        assert root.attrib["viewBox"] == "0 0 1920 1080"
        for node in root.iter():
            assert node.tag.split("}")[-1] in allowed
            assert not any(k.startswith("on") or k.endswith("href") for k in node.attrib)
    assert landscape(1) != landscape(2)


async def test_wallpaper_failure_cools_down_and_recovers(monkeypatch, source, origin):
    results = iter(["text/html", "image/png", "image/png"])
    url = "https://cdn.example/ok.png"

    def respond(req):
        if str(req.url) == wallpaper.WALLPAPER_API:
            return httpx.Response(302, headers={"location": url})
        return httpx.Response(200, headers={"content-type": next(results)})

    _, visited = origin(respond)
    assert await asyncio.gather(*(source.resolve() for _ in range(20))) == [None] * 20
    assert await source.resolve() is None and not source.issued
    assert visited == [wallpaper.WALLPAPER_API, url]
    monkeypatch.setattr(wallpaper, "_RETRY_AFTER", 0)
    assert await source.resolve() == url
    await source.pending
    assert len(visited) == 6


async def test_wallpaper_timeout_keeps_single_prefetch_and_shares_next_result(monkeypatch, source):
    ready = asyncio.Event()
    calls = []

    async def delayed():
        calls.append(len(calls) + 1)
        await ready.wait()
        return f"https://cdn.example/{len(calls)}.webp", time.monotonic()

    monkeypatch.setattr(wallpaper, "_prefetch", delayed)
    monkeypatch.setattr(wallpaper, "_FIRST_WAIT", 0.01)
    assert await asyncio.gather(*(source.resolve() for _ in range(20))) == [None] * 20
    assert calls == [1]
    ready.set()
    assert set(await asyncio.gather(*(source.resolve() for _ in range(10)))) == {"https://cdn.example/1.webp"}
    assert (await source.pending)[0] == "https://cdn.example/2.webp"
    assert calls == [1, 2]
    monkeypatch.setattr(wallpaper, "_MIN_INTERVAL", 0)
    assert await source.resolve() == "https://cdn.example/2.webp"
    assert (await source.pending)[0] == "https://cdn.example/3.webp"
    assert calls == [1, 2, 3]


async def test_cancelled_prefetch_does_not_break_later_requests(monkeypatch, source):
    async def fetch():
        return "https://cdn.example/ok.jpg", time.monotonic()

    monkeypatch.setattr(wallpaper, "_prefetch", fetch)
    source.pending = asyncio.create_task(fetch())
    source.pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await source.pending
    assert await source.resolve() == "https://cdn.example/ok.jpg"
    await source.pending


async def test_busy_downloads_do_not_block_local_images(client, source, monkeypatch):
    url = "https://cdn.example/one.webp"
    source.issued[url] = time.monotonic()
    monkeypatch.setattr(wallpaper, "_downloads", asyncio.Semaphore(0))
    assert (await client.get("/api/wallpaper/download", params={"url": url})).status_code == 503
    assert (await client.get("/api/wallpaper/download", params={"url": "/api/wallpaper/local/1.svg"})).status_code == 200


async def test_random_endpoint_without_stable_redirect_uses_local_fallback(source, origin):
    origin(lambda req: httpx.Response(200, headers={"content-type": "image/jpeg"}))
    assert await source.resolve() is None and not source.issued


async def test_wallpaper_validates_redirects_for_resolve_and_download(client, source, origin):
    first = wallpaper.WALLPAPER_API
    second = "https://cdn.example/img"
    blocked = "https://blocked.example/other"
    checked, visited = origin(lambda req: httpx.Response(302, headers={
        "location": second if str(req.url) == first else blocked,
    }))
    assert await source.resolve() is None
    source.issued[first] = time.monotonic()
    assert (await client.get("/api/wallpaper/download", params={"url": first})).status_code == 502
    assert checked == [first, second, blocked] * 2
    assert visited == [first, second] * 2


@pytest.mark.parametrize("mode", ["too-big", "chunked", "html", "svg", "loop", "empty", "timeout"])
async def test_wallpaper_download_rejects_unsupported_responses(client, monkeypatch, source, origin, mode):
    url = "https://cdn.example/a.webp"
    source.issued[url] = time.monotonic()
    monkeypatch.setattr(wallpaper, "_MAX_BYTES", 3)

    class Chunks(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b"ab"
            yield b"cd"

    def respond(req):
        if mode == "timeout":
            raise httpx.ReadTimeout("timeout")
        if mode == "loop":
            return httpx.Response(302, headers={"location": "/a.webp"})
        headers = {"content-type": {"html": "text/html", "svg": "image/svg+xml"}.get(mode, "image/jpeg")}
        if mode == "chunked":
            return httpx.Response(200, headers=headers, stream=Chunks())
        return httpx.Response(200, headers=headers, content={"empty": b"", "too-big": b"large"}.get(mode, b"ok"))

    _, visited = origin(respond)
    reply = await client.get("/api/wallpaper/download", params={"url": url})
    assert reply.status_code == 502 and 1 <= len(visited) <= 5
