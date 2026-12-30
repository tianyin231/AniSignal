"""可选的随机壁纸。远程原图由浏览器直连，源站异常时使用站内壁纸。"""

import asyncio
import logging
import re
import secrets
import time

import httpx
from fastapi import APIRouter, HTTPException, Path, Query, Response

from app.clock import utcnow
from app.services.urls import is_public_http_url, resolve_public_http_url
from app.services.wallpaper_art import landscape

router = APIRouter(prefix="/api/wallpaper")
logger = logging.getLogger(__name__)

WALLPAPER_API = "https://api.yppp.net/pc"
_MIN_INTERVAL = 2.0
_ISSUED_TTL = 900.0
_RETRY_AFTER = 120.0
_FIRST_WAIT = 1.25
_MAX_BYTES = 16 * 1024 * 1024
_EXTENSIONS = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/avif": ".avif", "image/gif": ".gif"}
_LOCAL = re.compile(r"/api/wallpaper/local/([0-9]{1,2})\.svg")
_IMAGE_HEADERS = {"Content-Security-Policy": "default-src 'none'; sandbox", "X-Content-Type-Options": "nosniff"}


async def _request(url: str, *, download: bool) -> tuple[str, str, bytes]:
    headers = {"User-Agent": "AniSignal/1.0 (wallpaper)", "Accept-Encoding": "identity"}
    timeout = 30 if download else 5
    async with asyncio.timeout(timeout), httpx.AsyncClient(
        headers=headers, follow_redirects=False, timeout=timeout,
    ) as client:
        for _ in range(5):
            if not is_public_http_url(url) or not url.startswith("https://"):
                raise ValueError("壁纸来源必须是公开 HTTPS 地址")
            await resolve_public_http_url(url, label="壁纸地址")
            async with client.stream("GET", url) as response:
                if response.has_redirect_location:
                    url = str(response.url.join(response.headers["location"]))
                    continue
                mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
                if response.status_code != 200 or mime not in _EXTENSIONS:
                    raise ValueError("壁纸源未返回支持的图片")
                if int(response.headers.get("content-length", 0)) > _MAX_BYTES:
                    raise ValueError("壁纸过大")
                if not download:
                    if str(response.url) == WALLPAPER_API:
                        raise ValueError("随机入口未返回可重复访问的原图地址")
                    return str(response.url), mime, b""
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ValueError("不支持压缩编码的壁纸")
                data = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(data) + len(chunk) > _MAX_BYTES:
                        raise ValueError("壁纸过大")
                    data.extend(chunk)
                if not data:
                    raise ValueError("壁纸内容为空")
                return str(response.url), mime, bytes(data)
    raise ValueError("壁纸跳转次数过多")


async def _prefetch() -> tuple[str | None, float]:
    try:
        url, _, _ = await _request(WALLPAPER_API, download=False)
    except Exception as exc:  # 后台预取失败只切换到站内来源，不记录可能含签名的地址
        logger.warning("Wallpaper origin unavailable (%s)", type(exc).__name__)
        url = None
    return url, time.monotonic()


class _Wallpapers:
    def __init__(self):
        self.pending: asyncio.Task[tuple[str | None, float]] | None = None
        self.last: str | None = None
        self.issued: dict[str, float] = {}

    async def resolve(self) -> str | None:
        now = time.monotonic()
        if self.last and now - self.issued[self.last] < _MIN_INTERVAL:
            return self.last
        # 单槽预取。故障结果也保留一段时间，避免请求依次阻塞或集中重试。
        if self.pending is not None and self.pending.cancelled():
            self.pending = None
        if self.pending is not None and self.pending.done():
            url, at = self.pending.result()
            if now - at >= (_ISSUED_TTL if url else _RETRY_AFTER):
                self.pending = None
        if self.pending is None:
            self.pending = asyncio.create_task(_prefetch())
        task = self.pending
        if not task.done():
            done, _ = await asyncio.wait({task}, timeout=_FIRST_WAIT)
            if not done or task.cancelled():
                return None  # 不取消预取，慢响应留给下次访问
            if self.pending is not task:
                return self.last  # 同批并发请求已消费过这张图
        url, _ = task.result()
        if url:
            now = time.monotonic()
            self.issued = {link: at for link, at in self.issued.items() if now - at < _ISSUED_TTL}
            self.issued[url] = now
            self.last = url
            self.pending = asyncio.create_task(_prefetch())
        return url

    def can_download(self, url: str) -> bool:
        return url in self.issued and time.monotonic() - self.issued[url] < _ISSUED_TTL


_source = _Wallpapers()
_downloads = asyncio.Semaphore(2)


@router.get("")
async def wallpaper_info(response: Response):
    response.headers["Cache-Control"] = "no-store"
    fallback = f"/api/wallpaper/local/{secrets.randbelow(100)}.svg"
    url = await _source.resolve()
    return {"url": url, "fallback_url": fallback} if url else {"url": fallback}


@router.get("/local/{key}.svg")
async def local_wallpaper(key: int = Path(ge=0, le=99)):
    return Response(landscape(key), media_type="image/svg+xml",
                    headers={**_IMAGE_HEADERS, "Cache-Control": "public, max-age=86400"})


@router.get("/download")
async def wallpaper_download(url: str = Query(..., max_length=4096)):
    """只允许下载内置图和近期由本站签发的远端图片。"""
    local = _LOCAL.fullmatch(url)
    if local:
        content, mime, ext = landscape(int(local[1])), "image/svg+xml", ".svg"
    else:
        if not _source.can_download(url):
            raise HTTPException(404, "壁纸地址已过期，请刷新页面后重试")
        if _downloads.locked():
            raise HTTPException(503, "壁纸下载繁忙，请稍后重试")
        try:
            async with _downloads:
                _, mime, content = await _request(url, download=True)
        except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, TimeoutError) as exc:
            logger.warning("Wallpaper download failed (%s)", type(exc).__name__)
            raise HTTPException(502, "壁纸源暂时不可用") from None
        ext = _EXTENSIONS[mime]
    filename = f"anisignal-wallpaper-{utcnow():%Y%m%d}{ext}"
    return Response(content, media_type=mime, headers={
        **_IMAGE_HEADERS, "Content-Disposition": f'attachment; filename="{filename}"',
    })
