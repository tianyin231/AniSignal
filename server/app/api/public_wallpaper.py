"""可选的随机壁纸。支持多图源故障切换、环境变量覆盖与流式代理下载，远端不可用时自动切到站内风景图。"""

import asyncio
from contextlib import AsyncExitStack
import hashlib
import hmac
import logging
import re
import secrets
import time
from typing import Literal
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, HTTPException, Path, Query, Request, Response
from fastapi.responses import StreamingResponse

from app.clock import utcnow
from app.config import get_settings
from app.services.urls import is_public_http_url, pin_http_client, resolve_public_http_url
from app.services.wallpaper_art import landscape

router = APIRouter(prefix="/api/wallpaper")
logger = logging.getLogger(__name__)

WALLPAPER_API = "https://t.alcy.cc/pc"
DEFAULT_WALLPAPER_ORIGINS = (
    WALLPAPER_API,
    "https://api.mtyqx.cn/api/random.php",
    "https://api.yppp.net/pc",
)
_MIN_INTERVAL = 2.0
_PREFETCH_TTL = 180.0
_ISSUED_TTL = 7200.0
_MAX_ISSUED = 256
_SIGN_TTL = 21600
_RETRY_AFTER = 120.0
_FIRST_WAIT = 2.5
_MAX_BYTES = 16 * 1024 * 1024
_PREFLIGHT_BYTES = 64 * 1024
_DOWNLOAD_RATE_LIMIT = 10
_DOWNLOAD_RATE_WINDOW = 60.0
_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/avif": ".avif",
    "image/gif": ".gif",
}
_LOCAL = re.compile(r"/api/wallpaper/local/([0-9]{1,2})\.svg")
_IMAGE_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; sandbox",
    "X-Content-Type-Options": "nosniff",
}
_FALLBACK_SIGN_KEY = secrets.token_bytes(32)


def _signing_key() -> bytes:
    token = get_settings().admin_token.strip()
    return hashlib.sha256(f"anisignal-wallpaper:{token}".encode()).digest() if token else _FALLBACK_SIGN_KEY


def _sign_download(url: str, exp: int) -> str:
    return hmac.new(_signing_key(), f"wallpaper\n{exp}\n{url}".encode(), hashlib.sha256).hexdigest()[:32]


def _verify_download(url: str, exp: int | None, sig: str | None) -> bool:
    if exp is None or not sig or exp < int(time.time()):
        return False
    return hmac.compare_digest(_sign_download(url, exp), sig)


def _download_href(url: str) -> str:
    if _LOCAL.fullmatch(url):
        return f"/api/wallpaper/download?{urlencode({'url': url})}"
    exp = int(time.time()) + _SIGN_TTL
    return f"/api/wallpaper/download?{urlencode({'url': url, 'exp': exp, 'sig': _sign_download(url, exp)})}"


async def _resolve_image_url(entry_url: str) -> tuple[str, str]:
    """跟随公开 HTTPS 跳转并核对图片响应头，不下载图片正文。"""
    headers = {"User-Agent": "AniSignal/1.0 (wallpaper)", "Accept-Encoding": "identity"}
    url = entry_url
    async with asyncio.timeout(5), pin_http_client(
        httpx.AsyncClient(headers=headers, follow_redirects=False, timeout=5)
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
                if str(response.url) == entry_url:
                    raise ValueError("随机入口未返回可重复访问的原图地址")
                return str(response.url), mime
    raise ValueError("壁纸跳转次数过多")


async def _open_download(url: str) -> tuple[str, bytes, AsyncExitStack | None, httpx.Response | None, object | None]:
    """逐跳核验远端图片并预读最多 64KB；小图直接关闭连接，大图流式转发。"""
    headers = {"User-Agent": "AniSignal/1.0 (wallpaper)", "Accept-Encoding": "identity"}
    stack = AsyncExitStack()
    try:
        async with asyncio.timeout(30):
            client = await stack.enter_async_context(
                pin_http_client(httpx.AsyncClient(headers=headers, follow_redirects=False, timeout=30))
            )
            current = url
            for _ in range(5):
                if not is_public_http_url(current) or not current.startswith("https://"):
                    raise ValueError("壁纸来源必须是公开 HTTPS 地址")
                await resolve_public_http_url(current, label="壁纸地址")
                response = await stack.enter_async_context(client.stream("GET", current))
                if response.has_redirect_location:
                    current = str(response.url.join(response.headers["location"]))
                    await stack.aclose()
                    stack = AsyncExitStack()
                    client = await stack.enter_async_context(
                        pin_http_client(httpx.AsyncClient(headers=headers, follow_redirects=False, timeout=30))
                    )
                    continue
                mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
                if response.status_code != 200 or mime not in _EXTENSIONS:
                    raise ValueError("壁纸源未返回支持的图片")
                if int(response.headers.get("content-length", 0)) > _MAX_BYTES:
                    raise ValueError("壁纸过大")
                if response.headers.get("content-encoding", "identity").lower() != "identity":
                    raise ValueError("不支持压缩编码的壁纸")
                preflight = bytearray()
                preflight_limit = min(_PREFLIGHT_BYTES, _MAX_BYTES + 1)
                iterator = response.aiter_bytes()
                eof = False
                while len(preflight) < preflight_limit:
                    try:
                        chunk = await anext(iterator)
                    except StopAsyncIteration:
                        eof = True
                        break
                    if len(preflight) + len(chunk) > _MAX_BYTES:
                        raise ValueError("壁纸过大")
                    preflight.extend(chunk)
                if eof:
                    if not preflight:
                        raise ValueError("壁纸内容为空")
                    await stack.aclose()
                    return mime, bytes(preflight), None, None, None
                return mime, bytes(preflight), stack, response, iterator
            raise ValueError("壁纸跳转次数过多")
    except Exception:
        await stack.aclose()
        raise


def _default_origins() -> tuple[str, ...]:
    configured = get_settings().resolved_wallpaper_urls
    if configured is not None:
        return configured
    # 保持 WALLPAPER_API 作为首源，兼容单测覆盖与默认多源故障切换
    rest = tuple(u for u in DEFAULT_WALLPAPER_ORIGINS if u != WALLPAPER_API)
    return (WALLPAPER_API, *rest) if WALLPAPER_API else rest


_failed_origins: dict[str, float] = {}


async def _prefetch(origins: tuple[str, ...] | None = None, failed_at: dict[str, float] | None = None) -> tuple[str | None, float]:
    candidates = _default_origins() if origins is None else origins
    if not candidates:
        return None, time.monotonic()
    cooldowns = _failed_origins if failed_at is None else failed_at
    now = time.monotonic()
    for entry in candidates:
        if entry in cooldowns and now - cooldowns[entry] < _RETRY_AFTER:
            continue
        try:
            url, _ = await _resolve_image_url(entry)
            cooldowns.pop(entry, None)
            return url, time.monotonic()
        except Exception as exc:  # 后台预取失败自动尝试下一源，不记录可能含签名的地址
            logger.warning("Wallpaper origin unavailable (%s)", type(exc).__name__)
            cooldowns[entry] = time.monotonic()
    return None, time.monotonic()


class _Wallpapers:
    def __init__(self, origins: tuple[str, ...] | None = None):
        self.origins = origins
        self.pending: asyncio.Task[tuple[str | None, float]] | None = None
        self.last: str | None = None
        self.issued: dict[str, float] = {}
        self.failed_at: dict[str, float] = {}

    def _start_prefetch(self) -> asyncio.Task[tuple[str | None, float]]:
        if self.origins is None:
            return asyncio.create_task(_prefetch())
        return asyncio.create_task(_prefetch(self.origins, self.failed_at))

    def _active_origins(self) -> tuple[str, ...]:
        return _default_origins() if self.origins is None else self.origins

    async def resolve(self, *, fresh: bool = False, exclude: str | None = None) -> str | None:
        if not self._active_origins():
            return None
        now = time.monotonic()
        if (
            not fresh
            and self.last
            and self.last != exclude
            and self.last in self.issued
            and now - self.issued[self.last] < _MIN_INTERVAL
        ):
            return self.last
        # 单槽预取：远端链接最多在槽内保鲜 _PREFETCH_TTL，故障结果保留 _RETRY_AFTER 防止雪崩重试。
        if self.pending is not None and self.pending.cancelled():
            self.pending = None
        if self.pending is not None and self.pending.done():
            url, at = self.pending.result()
            if now - at >= (_PREFETCH_TTL if url else _RETRY_AFTER):
                self.pending = None
        if self.pending is None:
            self.pending = self._start_prefetch()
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
            if len(self.issued) >= _MAX_ISSUED:
                oldest = sorted(self.issued.items(), key=lambda kv: kv[1])[: len(self.issued) - _MAX_ISSUED + 1]
                for link, _ in oldest:
                    self.issued.pop(link, None)
            self.issued[url] = now
            self.last = url
            self.pending = self._start_prefetch()
        return url

    def can_download(self, url: str) -> bool:
        return url in self.issued and time.monotonic() - self.issued[url] < _ISSUED_TTL


_source = _Wallpapers()
_mobile_source: _Wallpapers | None = None
_downloads = asyncio.Semaphore(2)
_download_hits: dict[str, list[float]] = {}


def _check_download_rate(ip: str) -> bool:
    now = time.monotonic()
    cutoff = now - _DOWNLOAD_RATE_WINDOW
    if len(_download_hits) > 512:
        for key in [k for k, stamps in _download_hits.items() if not stamps or stamps[-1] <= cutoff]:
            _download_hits.pop(key, None)
    recent = [ts for ts in _download_hits.get(ip, ()) if ts > cutoff]
    if len(recent) >= _DOWNLOAD_RATE_LIMIT:
        _download_hits[ip] = recent
        return False
    recent.append(now)
    _download_hits[ip] = recent
    return True


def _pick_local_key(theme: Literal["light", "dark"] | None, exclude: str | None) -> int:
    start, span = (50, 50) if theme == "light" else (0, 50) if theme == "dark" else (0, 100)
    excluded_key = int(match[1]) if exclude and (match := _LOCAL.fullmatch(exclude)) else None
    key = start + secrets.randbelow(span)
    if key == excluded_key:
        key = start + (key - start + 1) % span
    return key


def _resolve_pool(orientation: Literal["landscape", "portrait"]) -> _Wallpapers:
    global _mobile_source
    if orientation == "portrait":
        mobile_origins = get_settings().resolved_wallpaper_mobile_urls
        if mobile_origins:
            if _mobile_source is None or _mobile_source.origins != mobile_origins:
                _mobile_source = _Wallpapers(origins=mobile_origins)
            return _mobile_source
    return _source


@router.get("")
async def wallpaper_info(
    response: Response,
    theme: Literal["light", "dark"] | None = Query(default=None),
    orientation: Literal["landscape", "portrait"] = Query(default="landscape"),
    fresh: bool = Query(default=False),
    local_only: bool = Query(default=False),
    exclude: str | None = Query(default=None, max_length=2048),
):
    response.headers["Cache-Control"] = "no-store"
    fallback = f"/api/wallpaper/local/{_pick_local_key(theme, exclude)}.svg"
    if local_only:
        return {"url": fallback, "download_url": _download_href(fallback)}
    pool = _resolve_pool(orientation)
    url = await pool.resolve(fresh=fresh, exclude=exclude)
    if url is None and pool is not _source:
        url = await _source.resolve(fresh=fresh, exclude=exclude)
    if url:
        return {"url": url, "fallback_url": fallback, "download_url": _download_href(url)}
    return {"url": fallback, "download_url": _download_href(fallback)}


@router.get("/local/{key}.svg")
async def local_wallpaper(key: int = Path(ge=0, le=99)):
    return Response(
        landscape(key),
        media_type="image/svg+xml",
        headers={**_IMAGE_HEADERS, "Cache-Control": "public, max-age=86400"},
    )


@router.get("/download")
async def wallpaper_download(
    request: Request,
    url: str = Query(..., max_length=4096),
    exp: int | None = Query(default=None),
    sig: str | None = Query(default=None, max_length=64),
):
    """只允许下载内置图、带有效签名的远端壁纸或近期由本站签发的远端图片。"""
    local = _LOCAL.fullmatch(url)
    if local:
        content, mime, ext = landscape(int(local[1])), "image/svg+xml", ".svg"
        filename = f"anisignal-wallpaper-{utcnow():%Y%m%d}{ext}"
        return Response(content, media_type=mime, headers={
            **_IMAGE_HEADERS, "Content-Disposition": f'attachment; filename="{filename}"',
        })

    allowed = (
        _verify_download(url, exp, sig)
        or _source.can_download(url)
        or (_mobile_source is not None and _mobile_source.can_download(url))
    )
    if not allowed:
        raise HTTPException(404, "壁纸地址已过期，请刷新页面后重试")

    client_ip = request.client.host if request.client else "unknown"
    if not _check_download_rate(client_ip):
        raise HTTPException(429, "壁纸下载过于频繁，请稍后再试")
    if _downloads.locked():
        raise HTTPException(503, "壁纸下载繁忙，请稍后重试")

    await _downloads.acquire()
    try:
        mime, preflight, stack, _upstream, iterator = await _open_download(url)
    except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError, TimeoutError) as exc:
        _downloads.release()
        logger.warning("Wallpaper download failed (%s)", type(exc).__name__)
        raise HTTPException(502, "壁纸源暂时不可用") from None

    ext = _EXTENSIONS[mime]
    filename = f"anisignal-wallpaper-{utcnow():%Y%m%d}{ext}"
    headers = {**_IMAGE_HEADERS, "Content-Disposition": f'attachment; filename="{filename}"'}
    if stack is None or iterator is None:
        _downloads.release()
        return Response(preflight, media_type=mime, headers=headers)

    async def stream():
        total = len(preflight)
        try:
            yield preflight
            async for chunk in iterator:
                total += len(chunk)
                if total > _MAX_BYTES:
                    logger.warning("Wallpaper download aborted: exceeded max bytes")
                    return
                yield chunk
        finally:
            await stack.aclose()
            _downloads.release()

    return StreamingResponse(stream(), media_type=mime, headers=headers)
