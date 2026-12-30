"""米游社采集器：公开 searchPosts -> getPostFull 链路（匿名，retcode=0 实测可用）。

注意：公开接口不等于永久稳定 API，保留低频、缓存与重试（data-sources.md）。
"""

import asyncio
import logging
from collections import Counter

import httpx

from app.collectors.base import USER_AGENT, CollectorError, extract_items, get_json
from app.config import get_settings
from app.models.enums import Platform
from app.schemas.content import FetchResult
from app.services.collector_proxy import http_proxy_kwargs

logger = logging.getLogger(__name__)

# 一轮所有可选详情共用上限，避免帖子数乘以单请求的重试退避。
DETAIL_BUDGET_SECONDS = 8.0
SEARCH_URL = "https://bbs-api.miyoushe.com/post/wapi/searchPosts"
DETAIL_URL = "https://bbs-api.miyoushe.com/post/wapi/getPostFull"
COMMUNITY_GIDS: dict[str, int] = {
    "genshin": 2,
    "hsr": 6,
    "zzz": 8,
}


class MiyousheCollector:
    platform = Platform.MIYOUSHE

    def __init__(self) -> None:
        settings = get_settings()
        self._timeout = settings.http_timeout_seconds
        self._retries = settings.http_max_retries
        self._gids = settings.miyoushe_default_gids

    def set_community(self, community: str | None) -> None:
        if community and community in COMMUNITY_GIDS:
            self._gids = COMMUNITY_GIDS[community]

    async def fetch(self, target_type: str, target_value: str, limit: int) -> FetchResult:
        if target_type != "keyword_search":
            raise CollectorError(f"unsupported miyoushe target_type: {target_type}")
        items = await self.search_posts(target_value, limit)
        return FetchResult(platform=self.platform, fetch_kind="miyoushe_posts", items=items)

    async def search_posts(self, keyword: str, limit: int) -> list[dict]:
        async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, **http_proxy_kwargs(self)) as client:
            payload = await get_json(
                client,
                SEARCH_URL,
                params={
                    "keyword": keyword,
                    "gids": self._gids,
                    "page": 1,
                    "page_size": max(limit, 20),
                },
                retries=self._retries,
                timeout=self._timeout,
            )
            if isinstance(payload, dict) and payload.get("retcode") not in (None, 0, "0"):
                raise CollectorError("米游社搜索接口返回错误")
            posts = []
            for entry in extract_items(payload)[:limit]:
                post = entry.get("post") if isinstance(entry.get("post"), dict) else entry
                if post_id := str(post.get("post_id") or ""):
                    posts.append((post_id, entry))
            details = await self._details(client, list(dict.fromkeys(key for key, _ in posts)))
            return [{"entry": entry, "detail": details.get(key)} for key, entry in posts]

    async def _details(self, client: httpx.AsyncClient, post_ids: list[str]) -> dict:
        # 搜索是主请求，保留重试。详情只补全一次，限流后不再启动剩余请求。
        slots = asyncio.Semaphore(2)
        blocked = False
        details = {}
        failures = Counter()

        async def fetch(post_id):
            nonlocal blocked
            async with slots:
                if blocked:
                    return
                try:
                    payload = await get_json(
                        client, DETAIL_URL, params={"post_id": post_id},
                        retries=0, timeout=min(self._timeout, DETAIL_BUDGET_SECONDS),
                    )
                except CollectorError as exc:
                    cause = exc.__cause__
                    if isinstance(cause, httpx.HTTPStatusError):
                        status = cause.response.status_code
                        failures[f"HTTP {status}"] += 1
                        if status in (401, 403, 429) or "Retry-After" in cause.response.headers:
                            blocked = True
                    else:
                        failures[type(cause or exc).__name__] += 1
                    return
                if isinstance(payload, dict) and payload.get("retcode") in (None, 0, "0") and payload.get("data"):
                    details[post_id] = payload["data"]
                else:
                    failures["无有效详情"] += 1

        try:
            async with asyncio.timeout(DETAIL_BUDGET_SECONDS):
                await asyncio.gather(*(fetch(key) for key in post_ids))
        except TimeoutError:
            failures["超时"] += len(post_ids) - len(details) - failures.total()
        if failures:
            logger.info("米游社详情补全 %s/%s，剩余使用搜索结果，原因 %s", len(details), len(post_ids), dict(failures))
        return details
