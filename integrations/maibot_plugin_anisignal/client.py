"""AniSignal 伴侣接口异步 HTTP 客户端与远程图片拉取工具。"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import json
from typing import Any
from urllib.parse import urljoin, urlsplit

import aiohttp

from .configuration import VERSION, normalize_base_url


LATEST_MANIFEST_URL = (
    "https://raw.githubusercontent.com/tianyin231/MaiBot_Plugin_AniSignal/HEAD/_manifest.json"
)
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_REDIRECTS = 3


def _is_public_ip(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    ip = getattr(ip, "ipv4_mapped", None) or ip
    return ip.is_global and not ip.is_multicast


class _PublicImageResolver(aiohttp.ThreadedResolver):
    async def resolve(self, host, port=0, family=0):
        addresses = await super().resolve(host, port, family)
        if not addresses or any(not _is_public_ip(row["host"]) for row in addresses):
            raise OSError("附图需要公网地址")
        return addresses


def is_network_timeout_error(exc: BaseException) -> bool:
    return isinstance(exc, (aiohttp.ClientError, asyncio.TimeoutError, TimeoutError))


class AniSignalClient:
    """封装与 AniSignal `/api/bot/*` 及远程附图的异步通信。"""

    def __init__(self) -> None:
        self._session: aiohttp.ClientSession | None = None
        self._image_session: aiohttp.ClientSession | None = None

    async def start(self) -> None:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        if self._image_session is not None and not self._image_session.closed:
            await self._image_session.close()
        self._session = None
        self._image_session = None

    def _require_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20))
        return self._session

    async def api(
        self,
        base_url: str,
        tools_key: str,
        path: str,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        session = self._require_session()
        url = normalize_base_url(base_url) + "/api/bot" + path
        timeout_seconds = 3.0 if path == "/context" else 20.0
        async with session.request(
            "GET" if payload is None else "POST",
            url,
            headers={"X-Bot-Key": str(tools_key or "")},
            json=payload,
            timeout=aiohttp.ClientTimeout(total=timeout_seconds),
            allow_redirects=False,
        ) as response:
            if response.status == 429 or response.status >= 500:
                response.raise_for_status()
            text = await response.text()
            try:
                data = json.loads(text) if text else {}
            except ValueError:
                data = None
            if response.status != 200:
                detail = data.get("detail") if isinstance(data, dict) else None
                if isinstance(detail, list):
                    detail = "；".join(
                        f"{'.'.join(map(str, item.get('loc', [])[1:]))}: {item.get('msg', '')}"
                        for item in detail[:3]
                        if isinstance(item, dict)
                    )
                raise ValueError(detail if isinstance(detail, str) and detail else f"服务返回 HTTP {response.status}")
            if not text or not isinstance(data, dict):
                raise ValueError("主节点未返回有效的 JSON 数据")
            return data

    async def query(
        self,
        base_url: str,
        tools_key: str,
        umo: str,
        actor_id: str,
        tool: str,
        query_text: str = "",
        *,
        scope: str = "subscribed",
        limit: int | None = None,
    ) -> tuple[dict[str, Any], bool]:
        session = self._require_session()
        try:
            url = normalize_base_url(base_url) + "/api/bot/query"
            body: dict[str, Any] = {
                "umo": umo,
                "actor_id": actor_id,
                "tool": tool,
                "query": query_text.strip()[:100],
            }
            if scope != "subscribed":
                body["scope"] = scope
            if limit is not None:
                body["limit"] = max(1, min(8, int(limit)))
            async with session.post(
                url,
                headers={"X-Bot-Key": str(tools_key or "")},
                json=body,
                timeout=aiohttp.ClientTimeout(total=40),
                allow_redirects=False,
            ) as response:
                if response.status == 403:
                    return {"text": "此会话尚未启用该工具，请在 MaiBot 侧边栏的 AniSignal 情报设置中配置。"}, False
                response.raise_for_status()
                if response.status != 200:
                    return {"text": "情报查询暂不可用，请检查插件的服务地址。"}, False
                data = await response.json()
                if not isinstance(data, dict):
                    raise ValueError("主节点未返回有效的查询结果")
                return data, True
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
            return {"text": "情报查询暂时不可用，请稍后再试；当前无法确认最新消息。"}, False

    async def fetch_image_base64(self, image_url: str) -> str | None:
        """下载远端 HTTP(S) 图片并转为纯 base64 字符串；超限或失败时静默跳过。"""
        try:
            return await asyncio.wait_for(self._download_image(image_url), timeout=12)
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError, ValueError):
            return None

    async def _download_image(self, url: str) -> str | None:
        if self._image_session is None or self._image_session.closed:
            self._image_session = aiohttp.ClientSession(
                connector=aiohttp.TCPConnector(resolver=_PublicImageResolver()),
                headers={"User-Agent": f"AniSignal-MaiBot-Plugin/{VERSION}"},
            )
        for _ in range(MAX_IMAGE_REDIRECTS + 1):
            parsed = urlsplit(url)
            if (parsed.scheme not in {"http", "https"} or not parsed.hostname or "\\" in url
                    or parsed.username is not None or parsed.password is not None):
                return None
            try:
                permitted = _is_public_ip(parsed.hostname)
            except ValueError:  # 域名由连接器通过受限的 DNS 解析器校验。
                permitted = True
            if not permitted:
                return None
            async with self._image_session.get(url, allow_redirects=False) as response:
                if response.status in {301, 302, 303, 307, 308}:
                    location = response.headers.get("Location")
                    if not location:
                        return None
                    url = urljoin(url, location)
                    continue
                if response.status != 200:
                    return None
                content_type = str(response.headers.get("Content-Type") or "").lower()
                if content_type and not content_type.startswith("image/") and "octet-stream" not in content_type:
                    return None
                data = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    if len(data) + len(chunk) > MAX_IMAGE_BYTES:
                        return None
                    data.extend(chunk)
                return base64.b64encode(data).decode("ascii") if data else None
        return None

    async def fetch_latest_version(self) -> str | None:
        """读取仓库默认分支的插件版本号；失败仅跳过更新提示。"""
        session = self._require_session()
        try:
            async with session.get(LATEST_MANIFEST_URL, timeout=aiohttp.ClientTimeout(total=8)) as response:
                if response.status != 200:
                    return None
                data = json.loads(await response.text())
                version = str(data.get("version") or "").strip() if isinstance(data, dict) else ""
                return version or None
        except Exception:
            return None
