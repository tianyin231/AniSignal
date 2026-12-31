"""URL 类字段的收敛与出站 SSRF 校验工具（静态判据定义于 `app.schemas.validators`）。"""

import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

import httpcore
import httpx

from app.config import get_settings
from app.schemas.validators import (  # noqa: F401 - 保持外部历史导入兼容
    is_internal_path,
    is_public_http_url,
    safe_endpoint,
    safe_link,
    safe_link_list,
    safe_media_url,
)


class EgressBlockedError(httpx.ConnectError):
    """建连阶段拦截到的私网/重绑定目标，禁止继续切代理出口重试。"""

    stop_fallback = True


def public_target_name(display_name: str | None, target_value: str) -> str:
    """公开来源仅展示名称或站点，地址中的路径和查询参数留在管理端。"""
    value = (display_name or "").strip() or target_value.strip()
    if "://" not in value and not value.startswith("//"):
        return value
    try:
        return urlsplit(value).hostname or "网页来源"
    except ValueError:
        return "网页来源"


def is_permitted_egress_ip(raw_ip: str, allow_networks: tuple[ipaddress._BaseNetwork, ...]) -> bool:
    """判定 DNS 解析出的目标 IP 是否允许出站访问（始终拒绝回环/链路本地/未指定/组播）。"""
    ip = ipaddress.ip_address(raw_ip)
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        ip = mapped
    if ip.is_loopback or ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        return False
    return ip.is_global or any(ip in net for net in allow_networks)


async def resolve_permitted_ips(
    host: str,
    port: int,
    *,
    label: str = "地址",
    allow_networks: tuple[ipaddress._BaseNetwork, ...] | None = None,
) -> list[str]:
    """解析目标主机并校验全部返回 IP 均允许出站，返回去重后的可直连 IP 列表。"""
    cleaned_host = host.strip()
    if cleaned_host.startswith("[") and cleaned_host.endswith("]"):
        cleaned_host = cleaned_host[1:-1]
    if not cleaned_host:
        raise ValueError(f"{label}无法解析")
    nets = get_settings().egress_allow_networks if allow_networks is None else allow_networks
    try:
        ipaddress.ip_address(cleaned_host)
    except ValueError:
        pass
    else:
        if not is_permitted_egress_ip(cleaned_host, nets):
            raise ValueError(
                f"{label}不能指向私有网络（解析到 {cleaned_host}；若使用 fake-ip 代理可设置 ANISIGNAL_EGRESS_ALLOW_CIDRS=198.18.0.0/15）"
            )
        return [cleaned_host]

    try:
        addresses = await asyncio.to_thread(
            socket.getaddrinfo,
            cleaned_host,
            port,
            type=socket.SOCK_STREAM,
        )
    except OSError as exc:
        raise ValueError(f"{label}无法解析") from exc
    if not addresses:
        raise ValueError(f"{label}无法解析")
    validated: list[str] = []
    for row in addresses:
        addr = row[4][0]
        if not is_permitted_egress_ip(addr, nets):
            raise ValueError(
                f"{label}不能指向私有网络（解析到 {addr}；若使用 fake-ip 代理可设置 ANISIGNAL_EGRESS_ALLOW_CIDRS=198.18.0.0/15）"
            )
        if addr not in validated:
            validated.append(addr)
    return validated


async def resolve_public_http_url(value: str, *, label: str = "地址") -> str:
    """出站前逐跳 DNS/IP SSRF 校验：拒绝非 http(s)、含内嵌凭据、无法解析或指向私网的地址。"""
    parsed = urlsplit(value)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or "\\" in value
    ):
        raise ValueError(f"{label}必须是公开 HTTP(S) 地址")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    await resolve_permitted_ips(parsed.hostname, port, label=label)
    return value


class _PinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    """建连时单次 DNS 解析并直连已校验 IP（保留 HTTP Host 与 TLS SNI），阻断 DNS 重绑定 TOCTOU。"""

    def __init__(self, inner: httpcore.AsyncNetworkBackend) -> None:
        self._inner = inner

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options=None,
    ) -> httpcore.AsyncNetworkStream:
        try:
            ips = await resolve_permitted_ips(host, port, label="目标地址")
        except ValueError as exc:
            raise EgressBlockedError(str(exc)) from exc
        last_exc: Exception | None = None
        for ip in ips:
            try:
                return await self._inner.connect_tcp(
                    ip,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception as exc:  # noqa: BLE001 - 双栈某族不可达时顺延尝试其余已校验公网 IP
                last_exc = exc
        assert last_exc is not None
        raise last_exc

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options=None,
    ) -> httpcore.AsyncNetworkStream:
        raise EgressBlockedError("禁止通过私有网络或本机套接字访问")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def pin_http_client(client: httpx.AsyncClient, *, proxy: str | None = None) -> httpx.AsyncClient:
    """为直连型 AsyncClient 安装 DNS 固定后端；走代理或测试 MockTransport 时保持原样。"""
    if proxy:
        return client
    transport = getattr(client, "_transport", None)
    if isinstance(transport, httpx.AsyncHTTPTransport):
        pool = getattr(transport, "_pool", None)
        backend = getattr(pool, "_network_backend", None)
        if backend is not None and not isinstance(backend, _PinnedNetworkBackend):
            pool._network_backend = _PinnedNetworkBackend(backend)
    return client
