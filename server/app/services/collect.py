"""采集编排：一条 collect_target 任务的完整生命周期。

worker 与 Admin API 的"手动触发"都走这里；职责边界：
collector 只拿数据，ingest 只管入库，本模块负责任务记录、
平台礼貌间隔、健康状态与失败退避（"没抓到"必须可见）。
"""

import asyncio
import logging
import random
import re
import secrets
import time
import unicodedata
from datetime import datetime, timedelta

from arq import create_pool
from arq.connections import RedisSettings
from sqlalchemy import DateTime, bindparam, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.clock import utcnow
from app.communities import COMMUNITIES, DEFAULT_COMMUNITY, get_community, official_merch_bilibili_sources
from app.services.collect_errors import YOUTUBE_RSS_RETRY_MAX_MINUTES, is_youtube_rss_transient
from app.collectors.base import CollectorDeferred, CollectorError, platform_slot  # noqa: F401 - 兼容导出
from app.collectors.bilibili import BilibiliCollector, merge_detail_text
from app.collectors.kuro import KuroCollector
from app.collectors.miyoushe import MiyousheCollector
from app.collectors.youtube_api import YoutubeApiCollector
from app.collectors.youtube_rss import YoutubeRssCollector
from app.collectors.rss import RssCollector
from app.collectors.web_page import WebPageCollector, enrich_list_items
from app.collectors.github import GithubCollector
from app.collectors.x import XCollector
from app.collectors.xiaoheihe import XIAOHEIHE_MIN_INTERVAL_SECONDS, XiaoheiheCollector
from app.collectors.steam import SteamCollector
from app.collectors.game_official import GameOfficialCollector
from app.collectors.vndb import VndbCollector
from app.config import get_settings
from app.db import SessionLocal
from app.models import CollectRun, CollectTarget, Platform, Product, RawContent, RunStatus, Source
from app.services.ingest import IngestStats, ingest_items
from app.services.collector_proxy import fetch_with_fallback, configure_collector, redact_proxy
from app.services.ai_jobs import AI_QUEUE_NAME, enqueue_review_jobs
from app.services.product_matching import matches_product_text

logger = logging.getLogger(__name__)

AGGREGATION_ATTEMPTS = 2
_DRAW_BACKFILL_INTERVAL_SECONDS = 900
_last_draw_backfill_monotonic = 0.0


async def _should_run_draw_backfill(redis) -> bool:
    """空图文/转发自愈回填只扫近 7 天窗口，全局每 15 分钟执行一次即可，避免每轮采集重复扫表。"""
    global _last_draw_backfill_monotonic
    if redis is not None:
        try:
            acquired = await redis.set(
                "anisignal:draw-backfill-throttle",
                "1",
                nx=True,
                ex=_DRAW_BACKFILL_INTERVAL_SECONDS,
            )
            return bool(acquired)
        except Exception:  # noqa: BLE001
            pass
    now_mono = time.monotonic()
    if _last_draw_backfill_monotonic and now_mono - _last_draw_backfill_monotonic < _DRAW_BACKFILL_INTERVAL_SECONDS:
        return False
    _last_draw_backfill_monotonic = now_mono
    return True


def _is_deadlock(exc: BaseException) -> bool:
    orig = getattr(exc, "orig", None)
    args = getattr(orig, "args", None) or ()
    return bool(args) and args[0] == 1213


async def _aggregate_with_retry(
    session: AsyncSession, *, communities: set[str] | None = None
):
    """InnoDB 选中聚合作为死锁牺牲方时已回滚整个事务；入库在聚合前已单独提交，重跑聚合即可。

    不重跑的话，这一轮新内容的事件摘要、翻译和审核任务都不会入队，后续轮次也不会补。
    """
    import inspect
    from sqlalchemy.exc import OperationalError

    from app.services.events import run_aggregation

    params = inspect.signature(run_aggregation).parameters
    accepts_communities = "communities" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    accepts_incremental = "incremental" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )

    for attempt in range(1, AGGREGATION_ATTEMPTS + 1):
        try:
            kwargs: dict = {}
            if communities is not None and accepts_communities:
                kwargs["communities"] = communities
            if accepts_incremental:
                kwargs["incremental"] = True
            agg = await run_aggregation(session, **kwargs)
            await session.commit()
            return agg
        except OperationalError as exc:
            if attempt >= AGGREGATION_ATTEMPTS or not _is_deadlock(exc):
                raise
            logger.warning("aggregation deadlocked, retrying (attempt %s)", attempt)
            await session.rollback()
            await asyncio.sleep(random.uniform(0.5, 2.0))

_MERCH_UPDATE = re.compile(
    r"预售|预订|开售|发售|贩售|售卖|售价|定价|上新|新品|上架|售罄|补货|定金|尾款|补款|"
    r"发货|出货|售后|延期|延后|即将上线|pre.?order|shipping", re.I,
)

# platform → 零参工厂；kuro 两个区域共享类但实例需指定 region
_COLLECTORS = {
    "rss": lambda: RssCollector(),
    "web_page": lambda: WebPageCollector(),
    "github": lambda: GithubCollector(),
    "bilibili": lambda: BilibiliCollector(),
    "miyoushe": lambda: MiyousheCollector(),
    "youtube": lambda: (YoutubeApiCollector() if get_settings().youtube_api_key else YoutubeRssCollector()),
    "x": XCollector,
    "xiaoheihe": XiaoheiheCollector,
    "steam": SteamCollector,
    "game_official": GameOfficialCollector,
    "vndb": VndbCollector,
    "kuro_cn": lambda: KuroCollector(Platform.KURO_CN),
    "kuro_global": lambda: KuroCollector(Platform.KURO_GLOBAL),
}


class CollectError(RuntimeError):
    pass


def _source_alias_hit(title: str, alias: str) -> bool:
    title = unicodedata.normalize("NFKC", title).casefold()
    alias = unicodedata.normalize("NFKC", alias).casefold()
    # 不让 HSR 命中 longerhsrword；中文别名可直接连接角色名。
    prefix = r"(?<![a-z0-9])" if alias[:1].isascii() and alias[:1].isalnum() else ""
    suffix = r"(?![a-z0-9])" if alias[-1:].isascii() and alias[-1:].isalnum() else ""
    return bool(re.search(prefix + re.escape(alias) + suffix, title))


def text_communities(value: str) -> set[str]:
    """匹配明确的游戏名；终末地不因完整名称含明日方舟而归入本体。"""
    return {
        meta.key for meta in COMMUNITIES.values() if meta.domain == "game"
        and any(_source_alias_hit(value, alias) for alias in (*meta.game_names, *meta.source_aliases))
        and not any(_source_alias_hit(value, term) for term in meta.source_exclusions)
    }


def youtube_title_communities(title: str) -> set[str]:
    return text_communities(title)


def _is_merch_source(target: CollectTarget) -> bool:
    return (target.platform == "bilibili" and target.target_type in {"account_dynamics", "account_videos"}
            and target.target_value in official_merch_bilibili_sources())


def _extract_item_views(item: dict) -> int:
    return int(
        item.get("view_count")
        or item.get("view")
        or item.get("click")
        or (item.get("statistics") or {}).get("view")
        or 0
    )


def _target_base_keywords(target: CollectTarget) -> list[str]:
    if target.target_type == "keyword_search":
        return [target.target_value]
    return [target.display_name or target.target_value]


def _match_co_terms(item: dict, target: CollectTarget, co_terms: list[str]) -> list[str]:
    haystack = str(item.get("title") or "").casefold()
    if target.platform == "youtube":
        return [t for t in co_terms if _source_alias_hit(haystack, t)]
    return [t for t in co_terms if t.casefold() in haystack]


def _filter_merch_items(items: list[dict], target: CollectTarget) -> list[dict]:
    community, _name = official_merch_bilibili_sources()[target.target_value]
    # 周边号可能同时发其他游戏，不能沿用 core 来源豁免共现词的规则。
    # B站动态没有 title 字段，须使用补全后的正文识别所属游戏。
    kept = []
    for item in items:
        body = "\n".join(str(item.get(field) or "") for field in ("title", "text", "description"))
        if target.community == community and text_communities(body) == {community} and _MERCH_UPDATE.search(body):
            kept.append(item)
    return kept


def _filter_youtube_game_items(
    items: list[dict], target: CollectTarget, co_terms: list[str],
) -> tuple[list[dict], list[str]]:
    # raw_content 只能属于一个分区；多游戏标题不可由最先运行的目标抢归属。
    meta = get_community(target.community)
    aliases = (*meta.game_names, *meta.source_aliases)
    uses_game_terms = any(
        unicodedata.normalize("NFKC", term).casefold() == unicodedata.normalize("NFKC", alias).casefold()
        for term in co_terms
        for alias in aliases
    )
    if not uses_game_terms:
        return items, co_terms
    filtered_items = [
        item
        for item in items
        if youtube_title_communities(str(item.get("title") or "")) == {meta.key}
        # 同一系列的独立游戏不能借母系列名称混进来。
        and not any(_source_alias_hit(str(item.get("title") or ""), term) for term in meta.source_exclusions)
    ]
    return filtered_items, list(dict.fromkeys([*co_terms, *aliases]))


def _filter_news_items(items: list[dict], target: CollectTarget, co_terms: list[str]) -> list[dict]:
    from app.services.ai_news import is_news_candidate
    from app.services.news_profiles import get_news_profile

    profile = get_news_profile(target.community)
    kept = []
    for item in items:
        if target.platform == "x":
            # 英文原帖没有视频标题；全文交给资讯审核，不套中文标题词表。
            body = str(item.get("text") or "").casefold()
            if co_terms and not any(term.casefold() in body for term in co_terms):
                continue
        elif target.platform not in profile.structured_platforms and not is_news_candidate(
            str(item.get("title") or ""), target.community
        ):
            continue
        item["_matched_keywords"] = [target.target_value]
        kept.append(item)
    return kept


def _filter_standard_items(
    items: list[dict],
    target: CollectTarget,
    co_terms: list[str],
    *,
    require_co_terms: bool,
) -> list[dict]:
    # 社区视频简介常带整段频道标签或往期游戏名，仅按标题信号匹配共现词。
    min_views = target.min_views or 0
    base_keywords = _target_base_keywords(target)
    kept: list[dict] = []
    for item in items:
        hit_terms = _match_co_terms(item, target, co_terms)
        if require_co_terms and co_terms and not hit_terms:
            continue
        if min_views > 0 and _extract_item_views(item) < min_views:
            continue
        item["_matched_keywords"] = sorted({*base_keywords, *hit_terms})
        kept.append(item)
    return kept


def filter_relevant(
    items: list[dict], target: CollectTarget, *, product_watch_terms: list[str] | None = None,
) -> tuple[list[dict], int]:
    """采集相关性过滤：共现词（标题需至少命中一个）+ 热度门槛。

    返回 (保留列表, 过滤数量)。周边共享账号先按游戏筛选，
    游戏官号及其余目标保留原有的过滤规则。
    """
    original_count = len(items)
    if _is_merch_source(target):
        items = _filter_merch_items(items, target)
    if product_watch_terms is not None:
        # 只过滤显式关联的商品目标。搜索引擎的宽泛相关结果不等于商品证据。
        items = [
            item
            for item in items
            if matches_product_text(
                str(item.get("title") or ""),
                str(item.get("text") or item.get("description") or item.get("desc") or item.get("summary") or ""),
                product_watch_terms,
            )
        ]
    co_terms = [t for t in (target.co_terms or []) if t]
    if target.platform == "youtube" and co_terms:
        items, co_terms = _filter_youtube_game_items(items, target, co_terms)
    if target.target_type in ("notices", "page_watch", "trending"):
        return items, original_count - len(items)
    if get_community(target.community).domain == "news":
        kept = _filter_news_items(items, target, co_terms)
        return kept, original_count - len(kept)
    # 核心关键词目标（商品/联名等特定内容）豁免共现词，但保留 min_views 兜底门槛。
    require_co_terms = getattr(target, "tier", "general") != "core"
    kept = _filter_standard_items(items, target, co_terms, require_co_terms=require_co_terms)
    return kept, original_count - len(kept)


_BACKFILL_NOOP_VERSIONS: dict[tuple[int, str, int, str], None] = {}
_BACKFILL_NOOP_LIMIT = 512


def _backfill_noop_key(rid: int, external_id: str, version: int, current_text: str | None) -> tuple[int, str, int, str]:
    return (rid, external_id, version, (current_text or "").strip()[:120])


def _remember_backfill_noop(key: tuple[int, str, int, str]) -> None:
    _BACKFILL_NOOP_VERSIONS.pop(key, None)
    _BACKFILL_NOOP_VERSIONS[key] = None
    while len(_BACKFILL_NOOP_VERSIONS) > _BACKFILL_NOOP_LIMIT:
        _BACKFILL_NOOP_VERSIONS.pop(next(iter(_BACKFILL_NOOP_VERSIONS)))


async def _backfill_empty_draw_dynamics(
    session: AsyncSession,
    collector,
    limit: int = 5,
    *,
    touched_communities: set[str] | None = None,
) -> int:
    """回填空图文、转发缺失的原图；保留原始作者和统计，以新版本补齐。

    成功的动态以新版本入库（保留原 author/统计），空卡片的琥珀提示随之消失。
    """
    import json as _json

    cutoff = utcnow() - timedelta(days=7)
    stmt = text(
        "SELECT rc.id, rc.external_id, rc.raw_json, rc.community, cv.version, cv.text "
        "FROM raw_contents rc JOIN content_versions cv ON cv.raw_content_id=rc.id "
        "AND cv.version=(SELECT MAX(version) FROM content_versions WHERE raw_content_id=rc.id) "
        "WHERE rc.content_type='dynamic' AND rc.platform='bilibili' "
        "AND JSON_EXTRACT(rc.raw_json, '$.type') IN ('DYNAMIC_TYPE_DRAW','DYNAMIC_TYPE_ARTICLE','DYNAMIC_TYPE_FORWARD') "
        "AND (COALESCE(LENGTH(cv.text),0)=0 OR JSON_EXTRACT(rc.raw_json, '$.type')='DYNAMIC_TYPE_FORWARD') "
        "AND COALESCE(JSON_EXTRACT(cv.normalized_json, '$.media'),'[]') IN ('[]','null') "
        "AND JSON_EXTRACT(cv.normalized_json, '$.extra.detail_enriched') IS NULL "
        "AND rc.collected_at > :cutoff "
        "ORDER BY rc.id DESC LIMIT :lim"
    ).bindparams(bindparam("cutoff", type_=DateTime))
    rows = (await session.execute(stmt, {"cutoff": cutoff, "lim": max(limit * 4, limit)})).fetchall()
    if not rows:
        return 0

    enriched_by_community: dict[str, list[dict]] = {}
    touched: list[int] = []
    attempted = 0
    for rid, external_id, raw_json, community, version, current_text in rows:
        if attempted >= limit:
            break
        if not external_id:
            continue
        noop_key = _backfill_noop_key(rid, external_id, int(version or 0), current_text)
        if noop_key in _BACKFILL_NOOP_VERSIONS:
            continue
        attempted += 1
        raw = raw_json or {}
        if isinstance(raw, str):
            try:
                raw = _json.loads(raw)
            except ValueError:
                raw = {}
        if not isinstance(raw, dict):
            raw = {}
        forwarded = raw.get("type") == "DYNAMIC_TYPE_FORWARD" and raw.get("orig_id")
        try:
            rich = await collector._fetch_draw_detail(str(raw["orig_id"]) if forwarded else external_id)
        except Exception:  # noqa: BLE001 - 单条失败跳过
            continue
        if not ((rich.get("text") or "").strip() or rich.get("pics")):
            continue
        pics = rich.get("pics") or []
        body = merge_detail_text(raw.get("text"), rich.get("text"), forwarded=bool(forwarded))
        if not pics and body.strip() == (current_text or "").strip():
            # 无图转发动态若正文已完整，跳过无意义重写并缓存该版本，防止反复扫描与挤占名额。
            _remember_backfill_noop(noop_key)
            continue
        item = dict(raw)
        item.update({"id": external_id, "text": body, "pics": pics, "detail_enriched": True})
        enriched_by_community.setdefault(community or DEFAULT_COMMUNITY, []).append(item)
        touched.append(rid)
    total = 0
    for community, items in enriched_by_community.items():
        await ingest_items(session, "bilibili_dynamics", items, community=community)
        if touched_communities is not None:
            touched_communities.add(community)
        total += len(items)
    if total:
        logger.info(
            "backfilled %s empty DRAW dynamics with anonymous detail: %s",
            total, touched,
        )
    return total


_UNLOCK_LUA = "if redis.call('get',KEYS[1]) == ARGV[1] then return redis.call('del',KEYS[1]) end return 0"
_COLLECT_LOCK_TTL_MS = 1_900_000


async def _release_lock(redis, key: str, token: str) -> None:
    if hasattr(redis, "eval"):
        await redis.eval(_UNLOCK_LUA, 1, key, token)
    elif hasattr(redis, "release_if_match"):
        await redis.release_if_match(key, token)
    elif hasattr(redis, "store") and isinstance(redis.store, dict):
        if redis.store.get(key) == token:
            redis.store.pop(key, None)


async def run_collection(redis, target_id: int) -> dict:
    """执行一次采集（带单目标互斥锁，防止连点立即采集或多副本并发重入同一目标）。"""
    lock_key = f"anisignal:collect-lock:{target_id}"
    lock_token = secrets.token_hex(16)
    if redis is not None:
        got = await redis.set(lock_key, lock_token, nx=True, px=_COLLECT_LOCK_TTL_MS)
        if not got:
            logger.info("collect target %s skipped: already running", target_id)
            return {
                "run_id": None,
                "status": "busy",
                "items_found": 0,
                "items_new": 0,
                "error": None,
                "retry_at": None,
            }
    try:
        return await _run_collection_unlocked(redis, target_id)
    finally:
        if redis is not None:
            await _release_lock(redis, lock_key, lock_token)


def _sync_http_cache(target: CollectTarget, last_http_cache: dict | None) -> None:
    if not last_http_cache:
        return
    next_cfg = dict(target.config or {})
    if next_cfg.get("_http_cache") != last_http_cache:
        next_cfg["_http_cache"] = last_http_cache
        target.config = next_cfg


async def _configure_collector_for_target(
    collector,
    session,
    target: CollectTarget,
    *,
    redis,
    product: Product | None,
    is_news: bool,
) -> None:
    if isinstance(collector, RssCollector):
        collector.source_config = {**(target.config or {}), "name": target.display_name, "feed_url": target.target_value}
    elif isinstance(collector, (WebPageCollector, GithubCollector, VndbCollector)):
        collector.source_config = {
            **(target.config or {}),
            "name": target.display_name,
            "is_official": target.is_official,
        }
    elif isinstance(collector, MiyousheCollector):
        collector.set_community(target.community)
    elif isinstance(collector, BilibiliCollector):
        if hasattr(collector, "set_cookies"):
            from app.services.bilibili_session import get_db_cookies

            collector.set_cookies(await get_db_cookies(session))
        if is_news:
            collector.newest_first = True
        elif target.target_type == "keyword_search":
            # 周边要找的是新出现的开箱，默认排序每次都拿回同一批老视频。
            collector.search_by_date = product is not None
            watch_terms = product.watch_terms if product is not None else None
            collector.detail_filter = lambda item: bool(
                filter_relevant([dict(item)], target, product_watch_terms=watch_terms)[0]
            )
    elif isinstance(collector, XCollector):
        collector.redis = redis
    elif isinstance(collector, XiaoheiheCollector):
        from app.services.settings import get_effective_xiaoheihe

        collector.redis = redis
        collector.configure(await get_effective_xiaoheihe(session))


async def _enrich_fetched_items(
    session,
    collector,
    target: CollectTarget,
    fetch_result,
    proxy_url: str | None,
) -> None:
    if isinstance(collector, RssCollector):
        from app.services.rss_body import enrich_items

        await enrich_items(session, collector, fetch_result.items)
        return

    if isinstance(collector, WebPageCollector):
        _sync_http_cache(target, collector.last_http_cache)
        if target.target_type == "list_watch" and fetch_result.items and target.web_config.get("fetch_body", True):
            item_ids = [str(item.get("id") or "") for item in fetch_result.items if item.get("id")]
            existing_ids = set(
                (
                    await session.scalars(
                        select(RawContent.external_id).where(
                            RawContent.platform == "web_page",
                            RawContent.external_id.in_(item_ids),
                        )
                    )
                ).all()
            ) if item_ids else set()
            await enrich_list_items(fetch_result.items, existing_ids=existing_ids, proxy_url=proxy_url)
        return

    if not isinstance(collector, GithubCollector):
        return
    _sync_http_cache(target, collector.last_http_cache)
    if fetch_result.fetch_kind != "github_trending" or not fetch_result.items:
        return

    from app.collectors.github_trending import enrich_trending_items_with_readme
    from app.models import ContentVersion

    ext_ids = [str(item.get("id") or "") for item in fetch_result.items if item.get("id")]
    existing_rows = (
        await session.execute(
            select(RawContent.external_id, ContentVersion.normalized_json)
            .join(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
            .where(RawContent.platform == "github", RawContent.external_id.in_(ext_ids))
        )
    ).all() if ext_ids else []
    existing_readme_by_repo = {
        str(((norm or {}).get("extra") or {}).get("repo") or "").lower(): str(
            ((norm or {}).get("extra") or {}).get("readme") or ""
        )
        for _ext, norm in existing_rows
        if ((norm or {}).get("extra") or {}).get("readme")
    }
    # 复用已入库仓库的 README，既免重复抓网，也防止后续版本更新时把已存 README 冲空
    for item in fetch_result.items:
        rkey = str(item.get("repo") or "").lower()
        if rkey in existing_readme_by_repo and not item.get("readme"):
            item["readme"] = existing_readme_by_repo[rkey]
    await enrich_trending_items_with_readme(
        fetch_result.items,
        skip_repos=set(existing_readme_by_repo),
        proxy_url=proxy_url,
    )


async def _filter_fetched_items(
    session, target: CollectTarget, items: list[dict], product: Product | None
) -> tuple[list[dict], int, int]:
    items_fetched = len(items)
    kept, filtered_out = filter_relevant(
        items, target, product_watch_terms=product.watch_terms if product is not None else None
    )
    if (target.platform == "youtube" or _is_merch_source(target)) and kept:
        # 标题后续改成另一游戏时，也不能经新分区目标更新已有异区证据。
        other_owned = set((await session.scalars(select(RawContent.external_id).where(
            RawContent.platform == "youtube",
            RawContent.external_id.in_([str(item.get("id") or "") for item in kept]),
            RawContent.community != target.community,
            # 已删除分区遗留的内容不算“异区证据”，交给入库时改归当前分区。
            RawContent.community.in_(list(COMMUNITIES)),
        ))).all())
        still_kept = [item for item in kept if str(item.get("id") or "") not in other_owned]
        filtered_out += len(kept) - len(still_kept)
        kept = still_kept

    if not filtered_out and target.target_type in ("keyword_search", "account_videos", "account_dynamics"):
        # 未配置过滤时也打关键词溯源标
        label = (
            [target.target_value] if target.target_type == "keyword_search"
            else [target.display_name or target.target_value]
        )
        for item in kept:
            item.setdefault("_matched_keywords", label)
    if filtered_out:
        logger.info("target %s: %s items filtered by relevance rules", target.id, filtered_out)
    return kept, items_fetched, filtered_out


async def _save_collector_side_artifacts(
    session,
    collector,
    target: CollectTarget,
    run: CollectRun,
    *,
    target_id: int,
    run_id: int,
    postprocess_errors: list[str],
) -> tuple[CollectTarget, CollectRun]:
    if isinstance(collector, GithubCollector) and collector.last_trending_edition:
        from app.schemas.ids import git_item_id
        from app.services.git_trending import save_trending_edition

        try:
            ed = collector.last_trending_edition
            ext_to_repo = {
                git_item_id(str(e["repo"]), "trending", "repo"): str(e["repo"]).lower()
                for e in ed["entries"] if e.get("repo")
            }
            id_rows = (
                await session.execute(
                    select(RawContent.external_id, RawContent.id).where(
                        RawContent.platform == "github",
                        RawContent.external_id.in_(list(ext_to_repo)),
                    )
                )
            ).all() if ext_to_repo else []
            repo_to_id = {ext_to_repo[ext]: rid for ext, rid in id_rows if ext in ext_to_repo}
            await save_trending_edition(
                session,
                community=target.community,
                period=ed["period"],
                language=ed.get("language") or "",
                entries=ed["entries"],
                repo_to_content_id=repo_to_id,
            )
            await session.commit()
        except Exception as exc:  # noqa: BLE001 - 刊物归档失败不阻断采集主链路
            postprocess_errors.append(f"git trending edition failed: {type(exc).__name__}: {exc}")
            logger.warning("git trending edition save failed for target %s", target.id, exc_info=True)
            await session.rollback()
            target = await session.get(CollectTarget, target_id)
            run = await session.get(CollectRun, run_id)

    if isinstance(collector, SteamCollector) and collector.last_snapshot:
        from app.services.steam import save_steam_snapshot

        try:
            await save_steam_snapshot(session, target.community, collector.last_snapshot)
            await session.commit()
        except Exception as exc:  # noqa: BLE001 - 遥测快照落库失败不得阻断官方公告采集
            postprocess_errors.append(f"steam snapshot failed: {type(exc).__name__}: {exc}")
            logger.warning("steam snapshot save failed for target %s", target.id, exc_info=True)
            await session.rollback()
            target = await session.get(CollectTarget, target_id)
            run = await session.get(CollectRun, run_id)

    return target, run


async def _enqueue_feed_and_news_jobs(
    session,
    redis,
    target: CollectTarget,
    *,
    domain: str,
    is_news: bool,
    fetch_items: list[dict],
    stats: IngestStats,
) -> None:
    if not hasattr(redis, "enqueue_job"):
        return
    if is_news:
        from app.services.ai_news import pending_news_ids

        # 审核服务临时失败后，下轮仍能补审未完成的候选。
        external_ids = [
            str(item.get("external_id") or item.get("bvid") or item.get("id") or "")
            for item in fetch_items
        ]
        pending_ids = await pending_news_ids(session, external_ids=external_ids, community=target.community)
        if pending_ids:
            await enqueue_review_jobs(redis, pending_ids)
    if domain == "feed" and stats.touched_content_ids:
        from app.services.ai_jobs import enqueue_brief_jobs
        from app.services.content_brief import is_brief_eligible

        touched_rows = (
            await session.execute(
                select(RawContent.id, RawContent.platform, RawContent.content_type).where(
                    RawContent.id.in_(stats.touched_content_ids),
                    RawContent.hidden.is_(False),
                )
            )
        ).all()
        brief_ids = [
            cid for cid, plat, ctype in touched_rows
            if is_brief_eligible(target.community, plat, ctype)
        ]
        if brief_ids:
            await enqueue_brief_jobs(redis, brief_ids)


async def _run_game_postprocess(
    session,
    redis,
    collector_factory,
    target: CollectTarget,
    run: CollectRun,
    *,
    target_id: int,
    run_id: int,
    domain: str,
    fetch_kind: str,
    proxy_url: str | None,
    stats: IngestStats,
    postprocess_errors: list[str],
) -> tuple[CollectTarget, CollectRun]:
    backfilled_communities: set[str] = set()
    if fetch_kind == "bilibili_dynamics" and await _should_run_draw_backfill(redis):
        try:
            repair_collector = collector_factory()
            configure_collector(repair_collector, proxy_url)
            await _backfill_empty_draw_dynamics(
                session, repair_collector, touched_communities=backfilled_communities
            )
        except Exception as exc:  # noqa: BLE001 - 回填失败不影响本轮采集
            postprocess_errors.append(f"dynamic backfill failed: {type(exc).__name__}: {exc}")
            logger.warning("empty DRAW backfill failed", exc_info=True)

    if domain != "game":
        return target, run

    match_stats = None
    if stats.touched_content_ids:
        from app.services.similarity import match_official_contents

        try:
            match_stats = await match_official_contents(session, stats.touched_content_ids)
            logger.info(
                "official matching: candidates=%s decisions=%s positives=%s failed=%s",
                match_stats.candidates,
                match_stats.decisions,
                match_stats.positive,
                match_stats.failed_batches,
            )
            if match_stats.failed_batches:
                postprocess_errors.append(f"official content matching failed: {match_stats.failed_batches} batches")
        except Exception as exc:  # noqa: BLE001 - AI 匹配不得阻断采集主链路
            postprocess_errors.append(f"official content matching failed: {type(exc).__name__}: {exc}")
            logger.exception("official content matching failed")

    if not (stats.items_new or stats.items_updated or (match_stats and match_stats.decisions)):
        return target, run

    # 按涉及分区聚合，避免单目标采集加载全库 14 个游戏分区内容并锁全表商品。
    # 先结束旧事务：可重复读下，取到聚合锁后仍读旧快照，看不到上一轮刚写入的证据。
    agg_communities = {target.community, *backfilled_communities}
    # 搜索结果中的官方视频可能按账号归入其他游戏，增量归并须覆盖实际入库分区。
    if fetch_kind == "bilibili_search" and stats.touched_content_ids:
        agg_communities.update(await session.scalars(
            select(RawContent.community).where(RawContent.id.in_(stats.touched_content_ids)).distinct()
        ))
    await session.commit()
    agg = await _aggregate_with_retry(session, communities=agg_communities)
    # 重试前的回滚会让已加载的对象过期，异步会话里不能再懒加载。
    target = await session.get(CollectTarget, target_id)
    run = await session.get(CollectRun, run_id)
    logger.info(
        "aggregation: events_created=%s evidences=%s revisions=%s stages=%s",
        agg.events_created, agg.evidences_added, agg.revisions_written, agg.stage_advances,
    )
    if hasattr(redis, "enqueue_job"):
        for event_id in agg.touched_event_ids:
            await redis.enqueue_job("summarize_event", event_id, _queue_name=AI_QUEUE_NAME)
        foreign = target.platform in ("youtube", "kuro_global", "x", "steam") or (
            target.platform == "game_official" and get_community(target.community).official_notice_region == "global"
        )
        if foreign:
            for content_id in stats.touched_content_ids:
                await redis.enqueue_job("translate_content", content_id, _queue_name=AI_QUEUE_NAME)
        if stats.touched_content_ids:
            await enqueue_review_jobs(redis, stats.touched_content_ids)
    return target, run


async def _finalize_collection_run(
    session,
    redis,
    target: CollectTarget,
    run: CollectRun,
    *,
    target_id: int,
    run_id: int,
    collector,
    stats: IngestStats | None,
    items_fetched: int,
    items_filtered: int,
    error_text: str | None,
    postprocess_errors: list[str],
    retry_at: datetime | None,
) -> dict:
    if not session.is_active:
        # 可选回填/匹配可能吞掉了数据库异常，但失败事务不能继续写健康记录。
        await session.rollback()
        target = await session.get(CollectTarget, target_id)
        run = await session.get(CollectRun, run_id)
    if collector is not None:
        from app.services.custom_policy import record_collection_requests

        try:
            await record_collection_requests(session, target.platform, getattr(collector, "request_count", 0))
        except Exception:  # noqa: BLE001 - 计数失败不能挡住本轮的健康记录
            logger.warning("collection request accounting failed", exc_info=True)
            await session.rollback()
            target = await session.get(CollectTarget, target_id)
            run = await session.get(CollectRun, run_id)

    now = utcnow()
    target.last_run_at = now
    run.finished_at = now
    run.items_found = stats.items_found if stats else 0
    run.items_new = stats.items_new if stats else 0
    run.items_fetched = items_fetched
    run.items_filtered = items_filtered
    run.items_updated = stats.items_updated if stats else 0
    run.parse_failed = stats.parse_failed if stats else 0
    run.official_items = stats.official_items if stats else 0
    run.community_items = stats.community_items if stats else 0
    run.duration_ms = max(0, int((now - run.started_at).total_seconds() * 1000))

    errors = ([error_text] if error_text else []) + postprocess_errors + (stats.errors[:3] if stats else [])
    run.error = "; ".join(errors) or None
    all_parse_failed = bool(stats and stats.items_found and stats.parse_failed == stats.items_found)
    if retry_at is not None:
        run.status = RunStatus.SKIPPED
        # 冷却不累加失败；X 在冷却结束后随机恢复，避免所有账号同时到期。
        if target.platform == "x":
            target.next_run_at = max(
                retry_at + timedelta(seconds=random.uniform(60, 600)),
                next_run_with_jitter(target, now),
            )
        else:
            target.next_run_at = max(retry_at, now + timedelta(minutes=target.interval_minutes))
    elif stats is not None and not all_parse_failed:
        run.status = RunStatus.PARTIAL if errors or stats.parse_failed else RunStatus.SUCCESS
        target.last_success_at = now
        target.consecutive_failures = 0
        target.last_error = run.error
    else:
        run.status = RunStatus.FAILED
        target.consecutive_failures += 1
        target.last_error = run.error
    if retry_at is None:
        # 调度前的预约只防重复投递；完成后按本轮结果恢复周期或退避。
        target.next_run_at = next_run_with_jitter(target, now)

    from app.services.statistics import record_collection_stat

    await record_collection_stat(session, run)
    await session.commit()
    if hasattr(redis, "delete"):
        try:
            await redis.delete(*(f"statistics:v1:{days}" for days in (7, 30, 90, 365)))
        except Exception:  # noqa: BLE001 - 缓存失效失败不阻断采集结果
            logger.warning("statistics cache invalidation failed", exc_info=True)
    return {
        "run_id": run.id,
        "status": run.status,
        "items_found": run.items_found,
        "items_new": run.items_new,
        "error": run.error,
        "retry_at": target.next_run_at if retry_at is not None else None,
    }


async def _run_collection_unlocked(redis, target_id: int) -> dict:
    """执行一次采集。redis 为 arq Redis 池（复用连接，也用于平台间隔）。"""
    settings = get_settings()
    async with SessionLocal() as session:
        target = await session.get(CollectTarget, target_id)
        if target is None:
            raise CollectError(f"collect target {target_id} not found")

        if _is_merch_source(target):
            # 这些账号过去可能已通过社区搜索入库；即便本轮都是抽奖而被过滤，
            # 已核验的账号身份也要同步更新，避免被商品发现的官方身份筛选漏掉。
            await session.execute(update(Source).where(
                Source.platform == "bilibili",
                Source.external_id == target.target_value,
                Source.identity != "official",
            ).values(identity="official"))

        run = CollectRun(target_id=target.id, started_at=utcnow(), status=RunStatus.RUNNING)
        session.add(run)
        await session.commit()
        run_id = run.id

        stats: IngestStats | None = None
        error_text: str | None = None
        postprocess_errors: list[str] = []
        retry_at: datetime | None = None
        items_fetched = 0
        items_filtered = 0
        proxy_url = None
        collector = None
        try:
            collector_factory = _COLLECTORS.get(target.platform)
            if collector_factory is None:
                raise CollectError(f"no collector for platform {target.platform}")
            collector = collector_factory()
            from app.services.custom_policy import claim_collection_budget
            from app.communities import sync_communities

            product = await session.scalar(select(Product).where(Product.monitor_target_id == target.id))
            await claim_collection_budget(session, target.platform, low_priority=product is not None)
            await sync_communities(session)
            domain = get_community(target.community).domain
            is_news = domain == "news"
            await _configure_collector_for_target(
                collector, session, target, redis=redis, product=product, is_news=is_news
            )

            async def fetch():
                if isinstance(collector, XCollector):
                    return await collector.fetch(target.target_type, target.target_value, settings.collect_limit)
                if isinstance(collector, XiaoheiheCollector) and target.target_type in {"account_dynamics", "xhh_account"}:
                    await collector.check_account_cooldown()
                min_interval = (
                    XIAOHEIHE_MIN_INTERVAL_SECONDS
                    if target.platform == "xiaoheihe"
                    else settings.platform_min_interval_seconds
                )
                async with platform_slot(redis, target.platform, min_interval):
                    return await collector.fetch(target.target_type, target.target_value, settings.collect_limit)

            fetch_result = await fetch_with_fallback(collector, session, target.platform, fetch)
            proxy_url = collector.proxy_url
            await _enrich_fetched_items(session, collector, target, fetch_result, proxy_url)
            fetch_result.items, items_fetched, items_filtered = await _filter_fetched_items(
                session, target, fetch_result.items, product
            )

            from app.services.ingest import target_source_external_id

            stats = await ingest_items(
                session,
                fetch_result.fetch_kind,
                fetch_result.items,
                community=target.community,
                force_official=(
                    target_source_external_id(target.platform, target.target_value)
                    if (target.is_official and target.target_type not in ("keyword_search", "topic_search"))
                    else False
                ),
            )
            target, run = await _save_collector_side_artifacts(
                session, collector, target, run,
                target_id=target_id, run_id=run_id, postprocess_errors=postprocess_errors,
            )
            await _enqueue_feed_and_news_jobs(
                session, redis, target,
                domain=domain, is_news=is_news, fetch_items=fetch_result.items, stats=stats,
            )
            target, run = await _run_game_postprocess(
                session, redis, collector_factory, target, run,
                target_id=target_id, run_id=run_id, domain=domain,
                fetch_kind=fetch_result.fetch_kind, proxy_url=proxy_url,
                stats=stats, postprocess_errors=postprocess_errors,
            )
        except CollectorDeferred as exc:
            retry_at = exc.retry_at
            error_text = str(exc)
            logger.info("collect target %s deferred until %s: %s", target_id, retry_at, exc)
        except Exception as exc:  # noqa: BLE001 - 任何失败都落到健康状态里
            error_text = f"{type(exc).__name__}: {redact_proxy(str(exc), proxy_url)}"
            logger.error("collect target %s failed: %s", target_id, error_text)
            # 入库已单独提交；后处理事务失败时先回滚，确保健康记录仍能落库。
            await session.rollback()
            target = await session.get(CollectTarget, target_id)
            run = await session.get(CollectRun, run_id)

        return await _finalize_collection_run(
            session, redis, target, run,
            target_id=target_id, run_id=run_id, collector=collector,
            stats=stats, items_fetched=items_fetched, items_filtered=items_filtered,
            error_text=error_text, postprocess_errors=postprocess_errors, retry_at=retry_at,
        )


def next_run_with_jitter(target: CollectTarget, now: datetime | None = None) -> datetime:
    """每轮重新抽取间隔；动态风控定期探测恢复，其他失败按 2^n 退避。"""
    settings = get_settings()
    now = now or utcnow()
    backoff = 1.0
    if target.consecutive_failures > 0:
        backoff = float(
            2 ** min(target.consecutive_failures, settings.scheduler_failure_backoff_max)
        )
        if (target.platform == "bilibili" and target.target_type == "account_dynamics"
                and (target.last_error or "").startswith("BiliRiskControlError:")):
            # 匿名动态可能自行恢复；端点已有 30 分钟熔断，不再叠加 8–16 小时等待。
            # 保留管理员设置的长采集间隔。
            backoff = min(backoff, max(1.0, 60 / target.interval_minutes))
        elif is_youtube_rss_transient(target.platform, target.last_error):
            # YouTube RSS 间歇性 404/5xx 是上游故障，退避封顶约 2 小时，不再拖到 32 小时；
            # 管理员本就设置了更长间隔时保留原间隔。
            cap = max(1.0, YOUTUBE_RSS_RETRY_MAX_MINUTES / target.interval_minutes)
            backoff = min(backoff, cap)
    base = target.interval_minutes * 60 * backoff
    if target.platform == "x":
        return now + timedelta(seconds=random.uniform(max(1800, base * 0.75), base * 1.25))
    jitter = random.uniform(
        1 - settings.scheduler_jitter_ratio, 1 + settings.scheduler_jitter_ratio
    )
    return now + timedelta(seconds=base * jitter)


async def recover_stale_runs(session: AsyncSession) -> int:
    """恢复超过一小时的遗留 running，避开仍在 30 分钟任务时限内的副本。"""
    from app.services.statistics import record_collection_stat

    runs = list(await session.scalars(
        select(CollectRun)
        .where(CollectRun.status == RunStatus.RUNNING, CollectRun.started_at < utcnow() - timedelta(hours=1))
        .with_for_update(skip_locked=True)
    ))
    for run in runs:
        run.status = RunStatus.FAILED
        run.error = "采集进程中断或任务超时（启动时恢复遗留记录）"
        # 用原任务的超时截止时间归档，不能把几周前的中断算进今天的失败率。
        run.finished_at = run.started_at + timedelta(minutes=30)
        await record_collection_stat(session, run)
    await session.commit()
    return len(runs)


async def get_redis_pool():
    """arq 任务投递用的 Redis 池（Admin API 手动触发、调度器共用）。"""
    return await create_pool(RedisSettings.from_dsn(get_settings().redis_url))


async def load_due_targets(session: AsyncSession, now, limit: int = 50) -> list[CollectTarget]:
    from app.communities import ensure_communities_synced

    await ensure_communities_synced(session)
    active_keys = [k for k, m in COMMUNITIES.items() if m.active]
    if not active_keys:
        return []
    result = await session.execute(
        select(CollectTarget)
        .where(
            CollectTarget.enabled.is_(True),
            CollectTarget.community.in_(active_keys),
            (CollectTarget.next_run_at.is_(None)) | (CollectTarget.next_run_at <= now),
        )
        .order_by(CollectTarget.next_run_at.asc())
        .limit(limit)
    )
    return list(result.scalars())
