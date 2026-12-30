"""公开热点 API 的限容 Redis 缓存（适配 48 MB Redis 内存预算 + volatile-lru）。

设计约束：
1. 仅缓存标准公共视角（无个性化屏蔽 cookie、白名单参数组合），彻底杜绝 Key 基数爆炸；
2. 对 >= COMPRESS_THRESHOLD_BYTES 的负载透明启用 gzip + base64 压缩（兼容 decode_responses=True），
   并将最终写入字节严格限制在 MAX_CACHE_BYTES 以内，防止大响应挤占队列/锁空间；
3. 所有缓存 Key 必须设置短 TTL，在 volatile-lru 下优先淘汰，不影响无 TTL 的 arq 队列与锁；
4. 进程内按 Key 做 singleflight（WeakValueDictionary 自动回收锁），避免过期瞬间惊群打库；
5. 任何 Redis 异常透明回源，不中断公开接口服务。
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable
import gzip
import json
import logging
import time
from typing import Any, TypeVar
from uuid import uuid4
import weakref

from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel
from sqlalchemy import inspect, select
from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from app.clock import utcnow
from app.models import ContentVersion, Event, EventRevision, Evidence, Product, ProductSignal, RawContent, SiteSetting

logger = logging.getLogger(__name__)

CACHE_PREFIX = "pubcache:v1:"
SITE_CONFIG_KEY = f"{CACHE_PREFIX}site-config"
_VISIBILITY_KEY = "public_visibility_version"
BOT_RUNTIME_PREFIX = "anisignal:bot-runtime:"
BOT_RUNTIME_PERSIST_PREFIX = "anisignal:bot-runtime-persisted:"
# 写入以下任一配置时，立即失效公开站点配置缓存，避免管理端修改出现延迟。
SITE_CONFIG_SETTINGS = frozenset({
    "ai",
    "smtp",
    "announcement",
    "texts",
    "media_visibility",
    "communities",
})

# 压缩前体积保护上限（避免对极端巨型响应耗费 CPU 压缩）与最终写入 Redis 硬上限（96 KB）。
MAX_RAW_CACHE_BYTES = 512 * 1024
MAX_CACHE_BYTES = 96 * 1024
COMPRESS_THRESHOLD_BYTES = 2048
_GZ_PREFIX = "gz:"

class LocalTTLCache:
    """进程内有界 TTL 缓存：统一收敛只读元数据与 XML/目录短时缓存，防止无界增长与重复实现。"""

    def __init__(self, *, ttl_seconds: float, max_entries: int = 32) -> None:
        self._ttl = ttl_seconds
        self._max = max_entries
        self._store: dict[Any, tuple[float, Any]] = {}

    def get(self, key: Any) -> Any | None:
        hit = self._store.get(key)
        if hit is None:
            return None
        expires, value = hit
        if expires <= time.monotonic():
            self._store.pop(key, None)
            return None
        return value

    def set(self, key: Any, value: Any, *, ttl_seconds: float | None = None) -> None:
        now = time.monotonic()
        if len(self._store) >= self._max and key not in self._store:
            stale = [k for k, (exp, _) in self._store.items() if exp <= now]
            for k in stale:
                self._store.pop(k, None)
            if len(self._store) >= self._max:
                self._store.pop(next(iter(self._store)), None)
        self._store[key] = (now + (self._ttl if ttl_seconds is None else ttl_seconds), value)

    def clear(self) -> None:
        self._store.clear()

    def __len__(self) -> int:
        return len(self._store)


_TModel = TypeVar("_TModel", bound=BaseModel)
_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
_default_redis: Any = None
# 进程内有界短时缓存：官方外链面板、站点地图、公共 RSS 与专栏目录统一复用 LocalTTLCache。
official_links_cache = LocalTTLCache(ttl_seconds=300.0, max_entries=32)
sitemap_cache = LocalTTLCache(ttl_seconds=3600.0, max_entries=16)
rss_cache = LocalTTLCache(ttl_seconds=300.0, max_entries=32)
columns_catalog_cache = LocalTTLCache(ttl_seconds=60.0, max_entries=32)


def invalidate_official_links_cache() -> None:
    """内容下架/删除/修订/AI 审核后调用，让官方动态外链聚合立即反映变化。"""
    official_links_cache.clear()


def register_cache_redis(redis: Any) -> None:
    """在 API/Worker lifespan 启动/关闭时绑定默认 Redis 客户端，供配置失效和插件心跳复用。"""
    global _default_redis
    _default_redis = redis


def get_cache_redis() -> Any:
    return _default_redis


async def visibility_key(session) -> str:
    """与业务数据共用事务快照，一次主键读取。缓存服务断线恢复也不会重新命中撤下的旧稿。"""
    value = await session.scalar(select(SiteSetting.value).where(SiteSetting.key == _VISIBILITY_KEY))
    return "v2-" + (value or {}).get("revision", "0")


def _changes_public_view(session) -> bool:
    if any(
        isinstance(row, (RawContent, ContentVersion, Event, Evidence, Product, ProductSignal))
        for row in session.deleted
    ):
        return True
    if any(
        isinstance(row, Product) or (isinstance(row, ProductSignal) and row.review_status == "verified")
        for row in session.new
    ):
        return True
    for row in session.dirty:
        if isinstance(row, RawContent):
            fields = ("hidden", "raw_only", "community")
        elif isinstance(row, Event):
            fields = ("is_active", "community", "category")
        elif isinstance(row, Evidence):
            fields = ("event_id", "raw_content_id", "role")
        elif isinstance(row, Product):
            fields = ("community", "name", "slug")
        elif isinstance(row, ProductSignal):
            fields = ("review_status", "community", "product_id")
        else:
            continue
        attrs = inspect(row).attrs
        if any(attrs[name].history.has_changes() for name in fields):
            return True
    return any(
        (isinstance(row, SiteSetting) and row.key in {"media_visibility", "communities"})
        or (isinstance(row, ContentVersion) and row.version > 1)
        or (isinstance(row, EventRevision) and row.actor == "admin")
        for group in (session.dirty, session.new, session.deleted) for row in group
    )


def track_visibility_changes(session) -> None:
    """在 flush 后收集变化。普通采集心跳和指标更新不影响命中率。"""
    # 同一个会话回滚后可继续复用，只认可当前外层事务的标记。
    transaction = session.get_transaction()
    if session.info.get(_VISIBILITY_KEY) is not transaction and _changes_public_view(session):
        session.info[_VISIBILITY_KEY] = transaction


def publish_visibility_changes(session) -> None:
    if session.in_nested_transaction():
        return
    # 等所有正文和审核行写完再取共享行的锁，避免在处理一整批采集的过程中占用它。
    session.flush()
    if session.info.pop(_VISIBILITY_KEY, None) is not session.get_transaction():
        return
    values = {"value": {"revision": uuid4().hex}, "updated_at": utcnow()}
    table = SiteSetting.__table__
    if session.get_bind().dialect.name == "mysql":
        stmt = mysql_insert(table).values(key=_VISIBILITY_KEY, **values).on_duplicate_key_update(**values)
    else:
        stmt = sqlite_insert(table).values(key=_VISIBILITY_KEY, **values).on_conflict_do_update(
            index_elements=["key"], set_=values,
        )
    session.connection().execute(stmt)


def _lock_for(key: str) -> asyncio.Lock:
    lock = _locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _locks[key] = lock
    return lock


def _encode_payload(payload: str, *, max_bytes: int, max_raw_bytes: int = MAX_RAW_CACHE_BYTES) -> str | None:
    raw = payload.encode("utf-8")
    if len(raw) > max_raw_bytes:
        return None
    if len(raw) >= COMPRESS_THRESHOLD_BYTES:
        compressed = _GZ_PREFIX + base64.b64encode(gzip.compress(raw, compresslevel=6)).decode("ascii")
        candidate = compressed if len(compressed) < len(raw) else payload
    else:
        candidate = payload
    if len(candidate.encode("utf-8")) > max_bytes:
        return None
    return candidate


def _decode_payload(stored: str | bytes) -> str | None:
    text = stored.decode("utf-8") if isinstance(stored, bytes) else stored
    if text.startswith(_GZ_PREFIX):
        try:
            return gzip.decompress(base64.b64decode(text[len(_GZ_PREFIX):])).decode("utf-8")
        except Exception:  # noqa: BLE001 - 损坏数据视为未命中
            return None
    return text


async def _safe_get(redis: Any, key: str) -> str | None:
    if redis is None:
        return None
    try:
        stored = await redis.get(key)
    except Exception:  # noqa: BLE001 - Redis 不可用时降级回源
        return None
    if not stored:
        return None
    return _decode_payload(stored)


async def _safe_set(redis: Any, key: str, payload: str, ttl: int, max_bytes: int) -> None:
    if redis is None or ttl <= 0:
        return
    encoded = _encode_payload(payload, max_bytes=max_bytes)
    if encoded is None:
        logger.debug("skip caching oversized payload key=%s max=%s", key, max_bytes)
        return
    try:
        await redis.set(key, encoded, ex=ttl)
    except Exception:  # noqa: BLE001
        pass


async def cached_model(
    redis: Any,
    key: str | None,
    ttl: int,
    model_cls: type[_TModel],
    loader: Callable[[], Awaitable[_TModel]],
    *,
    max_bytes: int = MAX_CACHE_BYTES,
) -> _TModel:
    """缓存 Pydantic 模型响应；key 为 None 时直接回源不走缓存。"""
    if redis is None or not key:
        return await loader()

    cached = await _safe_get(redis, key)
    if cached:
        try:
            return model_cls.model_validate_json(cached)
        except Exception:  # noqa: BLE001 - 反序列化异常时回源覆盖
            pass

    async with _lock_for(key):
        cached = await _safe_get(redis, key)
        if cached:
            try:
                return model_cls.model_validate_json(cached)
            except Exception:  # noqa: BLE001
                pass
        result = await loader()
        await _safe_set(redis, key, result.model_dump_json(), ttl, max_bytes)
        return result


async def cached_dict(
    redis: Any,
    key: str | None,
    ttl: int,
    loader: Callable[[], Awaitable[dict[str, Any]]],
    *,
    max_bytes: int = MAX_CACHE_BYTES,
) -> dict[str, Any]:
    """缓存 JSON 字典响应（使用紧凑 JSON 编码 + 自动 gzip 节省 Redis 内存）；key 为 None 时直接回源。"""
    if redis is None or not key:
        return await loader()

    cached = await _safe_get(redis, key)
    if cached:
        try:
            parsed = json.loads(cached)
            if isinstance(parsed, dict):
                return parsed
        except Exception:  # noqa: BLE001
            pass

    async with _lock_for(key):
        cached = await _safe_get(redis, key)
        if cached:
            try:
                parsed = json.loads(cached)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:  # noqa: BLE001
                pass
        result = await loader()
        encoded = json.dumps(jsonable_encoder(result), ensure_ascii=False, separators=(",", ":"))
        await _safe_set(redis, key, encoded, ttl, max_bytes)
        return result


async def invalidate_keys(redis: Any, *keys: str) -> None:
    target = redis if redis is not None else _default_redis
    if target is None or not keys:
        return
    try:
        await target.delete(*keys)
    except Exception:  # noqa: BLE001
        pass


async def invalidate_for_setting(setting_key: str, redis: Any = None) -> None:
    if setting_key in SITE_CONFIG_SETTINGS:
        await invalidate_keys(redis, SITE_CONFIG_KEY)
