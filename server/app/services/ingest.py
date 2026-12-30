"""幂等入库：原始 JSON 先落库、解析产物版本化、指标进快照表。

流程契约（见项目 skill"数据解析层"）：
- 每条原始 item 经 parser 得到 NormalizedContent；
- (platform, external_id) 已存在 → 不覆盖 raw_json，只更新 last_seen；
- 内容指纹变化 → 比对正文，确有更新才追加新 ContentVersion（可全量重算）；
- 指标变化时记 MetricSnapshot，未变时隔几小时留一条心跳（用于热度榜增量）。
"""

import asyncio
import logging
import random
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from itertools import batched
from types import SimpleNamespace

from sqlalchemy import select, tuple_
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession
from sqlalchemy.orm import defer, undefer

from app.clock import to_naive_utc, utcnow
from app.communities import COMMUNITIES, DEFAULT_COMMUNITY, get_community, official_merch_bilibili_sources
from app.models import CollectTarget, ContentReview, ContentVersion, MetricSnapshot, NewsGrouping, RawContent, Source
from app.models.enums import Identity
from app.parsers.bilibili import PARSER_VERSION as BILIBILI_PARSER_VERSION
from app.parsers.bilibili import official_account_communities, parse_dynamic, parse_video
from app.parsers.kuro import PARSER_VERSION as KURO_PARSER_VERSION
from app.parsers.kuro import parse_notice
from app.parsers.miyoushe import PARSER_VERSION as MIYOUSHE_PARSER_VERSION
from app.parsers.miyoushe import parse_post
from app.parsers.youtube import PARSER_VERSION as YOUTUBE_PARSER_VERSION
from app.parsers.youtube import parse_rss_item
from app.parsers.x import PARSER_VERSION as X_PARSER_VERSION, parse_post as parse_x_post
from app.parsers.xiaoheihe import PARSER_VERSION as XIAOHEIHE_PARSER_VERSION
from app.parsers.xiaoheihe import parse_post as parse_xiaoheihe_post
from app.parsers.xiaoheihe import parse_share as parse_xiaoheihe_share
from app.parsers.steam import PARSER_VERSION as STEAM_PARSER_VERSION
from app.parsers.steam import parse_notice as parse_steam_notice
from app.parsers.rss import PARSER_VERSION as RSS_PARSER_VERSION, parse_item as parse_feed_item
from app.parsers.web_page import PARSER_VERSION as WEB_PAGE_PARSER_VERSION, parse_page as parse_web_page
from app.parsers.github import PARSER_VERSION as GITHUB_PARSER_VERSION, parse_github_item
from app.parsers.game_official import PARSER_VERSION as GAME_OFFICIAL_PARSER_VERSION, parse_notice as parse_game_notice
from app.parsers.vndb import PARSER_VERSION as VNDB_PARSER_VERSION, parse_release as parse_vndb_release
from app.collectors.nikke import parse_notice as parse_nikke_notice
from app.schemas.content import NormalizedContent
from app.services.classify import classify_content, load_rules
from app.services.fingerprint import content_body, content_fingerprint

logger = logging.getLogger(__name__)

# 抖动判定回看的版本数，需覆盖一篇文章轮播的全部正文变体。
FLAP_WINDOW = 30
# 比热度榜最短的 6 小时窗口更密，窗口内总能找到起点。
SNAPSHOT_HEARTBEAT = timedelta(hours=3)
# last_seen_at 只是观测时间，没有页面或逻辑用到分钟级精度。每次采集都写会整行重写（raw_json 平均十几 KB），
# 线上二进制日志近九成是这类写入；内容或指纹真有变化时 onupdate 仍会顺带刷新。
LAST_SEEN_RESOLUTION = timedelta(hours=6)


def _touch_last_seen(row, now) -> None:
    if row.last_seen_at is None or row.last_seen_at <= now - LAST_SEEN_RESOLUTION:
        row.last_seen_at = now


# fetch_kind → (解析函数, parser 版本)；新平台接入时在这里注册
def parse_custom_archive(raw: dict) -> NormalizedContent:
    # 旧定制库只保存标准化快照；保留其来源标记，不将快照冒充平台原始响应。
    return NormalizedContent.model_validate(raw["normalized"])


PARSERS: dict[str, tuple] = {
    "bilibili_search": (parse_video, BILIBILI_PARSER_VERSION),
    "bilibili_user_videos": (parse_video, BILIBILI_PARSER_VERSION),
    "bilibili_dynamics": (parse_dynamic, BILIBILI_PARSER_VERSION),
    "kuro_notices": (parse_notice, KURO_PARSER_VERSION),
    "miyoushe_posts": (parse_post, MIYOUSHE_PARSER_VERSION),
    "youtube_rss": (parse_rss_item, YOUTUBE_PARSER_VERSION),
    "x_posts": (parse_x_post, X_PARSER_VERSION),
    "xiaoheihe_share": (parse_xiaoheihe_share, XIAOHEIHE_PARSER_VERSION),
    "xiaoheihe_posts": (parse_xiaoheihe_post, XIAOHEIHE_PARSER_VERSION),
    "steam_notices": (parse_steam_notice, STEAM_PARSER_VERSION),
    "rss_feed": (parse_feed_item, RSS_PARSER_VERSION),
    "web_page_watch": (parse_web_page, WEB_PAGE_PARSER_VERSION),
    "web_page_list": (parse_web_page, WEB_PAGE_PARSER_VERSION),
    "github_releases": (parse_github_item, GITHUB_PARSER_VERSION),
    "github_trending": (parse_github_item, GITHUB_PARSER_VERSION),
    "game_official_notices": (parse_game_notice, GAME_OFFICIAL_PARSER_VERSION),
    "vndb_releases": (parse_vndb_release, VNDB_PARSER_VERSION),
    "nikke_notices": (parse_nikke_notice, "1"),
    "custom_source_archive": (parse_custom_archive, "1"),
}


@dataclass
class IngestStats:
    items_found: int = 0
    items_new: int = 0
    items_updated: int = 0  # 已存在且指纹变化（产生新版本）的条数
    parse_failed: int = 0
    official_items: int = 0
    community_items: int = 0
    errors: list[str] = field(default_factory=list)
    touched_content_ids: list[int] = field(default_factory=list)

    def record_committed(self, results: list[tuple[bool, bool, int, str] | str]) -> None:
        for result in results:
            if isinstance(result, str):
                self.errors.append(result)
                continue
            is_new, changed, content_id, identity = result
            self.items_new += int(is_new)
            self.items_updated += int(changed)
            self.official_items += int(identity == Identity.OFFICIAL)
            self.community_items += int(identity != Identity.OFFICIAL)
            if is_new or changed:
                self.touched_content_ids.append(content_id)


def target_source_external_id(platform: str, target_value: str) -> str:
    if platform == "rss":
        from app.schemas.ids import rss_id

        return rss_id(target_value)
    if platform == "web_page":
        from app.schemas.ids import web_id

        return web_id(f"site:{target_value}")
    if platform == "x":
        return target_value.strip().removeprefix("@").lower()
    if platform == "github":
        return target_value.strip().lower()
    if platform == "vndb":
        return f"vndb:{target_value.strip().lower()}"
    return target_value


def _is_builtin_official(platform: str, external_id: str) -> bool:
    if platform == "bilibili":
        from app.parsers.bilibili import _official_mids

        return external_id in _official_mids()
    if platform == "youtube":
        from app.parsers.youtube import _official_channels

        return external_id in _official_channels()
    if platform == "x":
        from app.config import get_settings

        accounts = {
            part.split(":", 1)[0].strip().lower()
            for part in get_settings().official_x_accounts.split(",")
            if ":" in part
        }
        return external_id.lower() in accounts
    return platform in ("game_official", "kuro_cn", "kuro_global", "miyoushe", "steam")


async def sync_source_official_identity(
    session: AsyncSession, platform: str, external_id: str
) -> None:
    """按当前启用中的采集目标与内置白名单，即时同步已有 Source 的官方身份。"""
    if not external_id:
        return
    source = await session.scalar(
        select(Source).where(Source.platform == platform, Source.external_id == external_id)
    )
    if source is None:
        return
    rows = (
        await session.execute(
            select(CollectTarget).where(
                CollectTarget.platform == platform,
                CollectTarget.enabled.is_(True),
                CollectTarget.target_type.notin_(("keyword_search", "topic_search")),
            )
        )
    ).scalars()
    flagged = _is_builtin_official(platform, external_id) or any(
        t.is_official and target_source_external_id(platform, t.target_value) == external_id
        for t in rows
    )
    if flagged:
        source.identity = Identity.OFFICIAL
    elif not source.official_title and source.identity == Identity.OFFICIAL:
        source.identity = Identity.UNKNOWN


async def unique_bilibili_owners(session: AsyncSession) -> dict[str, str]:
    """仅给游戏搜索结果使用。共享账号和周边号仍由目标自身的筛选规则处理。"""
    owners = official_account_communities()
    targets = await session.scalars(select(CollectTarget).where(
        CollectTarget.platform == "bilibili",
        CollectTarget.target_type.in_(("account_dynamics", "account_videos")),
        CollectTarget.enabled.is_(True),
    ))
    for target in targets:
        if target.is_official or target.target_value in owners:
            owners.setdefault(target.target_value, set()).add(target.community)
    merch = official_merch_bilibili_sources()
    return {
        mid: key for mid, keys in owners.items() if len(keys) == 1 and mid not in merch
        for key in keys if key in COMMUNITIES and COMMUNITIES[key].active and COMMUNITIES[key].domain == "game"
    }


def _parse_items(items, parse, stats: IngestStats, fetch_kind: str):
    for raw in items:
        try:
            normalized = parse(raw)
            if not normalized.external_id:
                raise ValueError("parser produced empty external_id")
            fingerprint = content_fingerprint(normalized)
        except Exception as exc:  # noqa: BLE001 - 单条解析失败不中断批次
            stats.parse_failed += 1
            stats.errors.append(f"parse failed: {exc!r}")
            logger.warning("parse failed for %s item: %r", fetch_kind, exc)
            continue
        yield raw, normalized, fingerprint


def _needs_snapshot(latest, metrics) -> bool:
    return bool(metrics) and (
        latest is None or latest.metrics != metrics or latest.captured_at <= utcnow() - SNAPSHOT_HEARTBEAT
    )


def _changed_ids(known, items) -> set[int]:
    ids = set()
    for raw, item, fingerprint in items:
        found = known.get((item.platform, item.external_id))
        if not found:
            continue
        content, _, snapshot = found
        if (
            content.content_hash != fingerprint or content.community not in COMMUNITIES
            or not set(_matched_keywords(raw)).issubset(content.matched_keywords or [])
            or _needs_snapshot(snapshot, item.metrics)
        ):
            ids.add(content.id)
    return ids


async def _preload_items(session: AsyncSession, items, *, skip_existing: bool):
    """仅对可能有写入的旧内容按主键加锁。并发搜索命中时，关键词和指标必须按前一笔提交后的值合并。"""
    mysql = session.get_bind().dialect.name == "mysql"
    if len(items) < 2 and not mysql:
        return {}
    pairs = [(item.platform, item.external_id) for _, item, _ in items]
    query = _content_lookup(metrics=not skip_existing and any(item.metrics for _, item, _ in items))
    known = await _read_items(session, query.where(tuple_(RawContent.platform, RawContent.external_id).in_(pairs)))
    if mysql and not skip_existing and (ids := _changed_ids(known, items)):
        await session.execute(select(RawContent.id).where(RawContent.id.in_(ids)).order_by(RawContent.id).with_for_update())
        # 等待行锁期间另一任务可能刚写入快照，或保留期清理刚删除了整条内容。
        known = {key: row for key, row in known.items() if row[0].id not in ids}
        known.update(await _read_items(session, query.where(RawContent.id.in_(ids))))
    await _remember_new_items(session, known, items)
    return known


async def _remember_new_items(session, known, items):
    # 同一批已经确认不存在的内容无需逐行再查。已有作者一次读回，新作者仍走逐条创建和唯一键重试。
    missing = {
        (item.platform, item.external_id): (item.platform, item.author.external_id) if item.author else None
        for _, item, _ in items if (item.platform, item.external_id) not in known
    }
    authors = {key for key in missing.values() if key and key[1]}
    sources = {}
    if authors:
        rows = await session.scalars(
            select(Source).where(tuple_(Source.platform, Source.external_id).in_(authors))
            .options(defer(Source.raw_json)).execution_options(populate_existing=True)
        )
        sources = {(row.platform, row.external_id): row for row in rows}
    for key, author in missing.items():
        known[key] = (None, sources.get(author), None)


def _content_lookup(*, metrics: bool):
    query = (
        select(RawContent, Source).outerjoin(Source, Source.id == RawContent.source_id)
        .options(defer(Source.raw_json))
        # 长任务在提交后仍可能持有旧 ORM 实例，必须使用本次读到的指纹和人工决定。
        .execution_options(populate_existing=True)
    )
    if metrics:
        latest = (
            select(MetricSnapshot.id).where(MetricSnapshot.raw_content_id == RawContent.id)
            .order_by(MetricSnapshot.id.desc()).limit(1).correlate(RawContent).scalar_subquery()
        )
        query = query.add_columns(MetricSnapshot).outerjoin(
            MetricSnapshot, (MetricSnapshot.raw_content_id == RawContent.id) & (MetricSnapshot.id == latest)
        )
    return query


async def _read_items(session: AsyncSession, query):
    return {
        (row[0].platform, row[0].external_id): (row[0], row[1], row[2] if len(row) == 3 else None)
        for row in await session.execute(query)
    }


@asynccontextmanager
async def _ingest_session(session: AsyncSession):
    if session.get_bind().dialect.name != "mysql":
        yield session
        return
    # 先释放抓取阶段的连接。死锁时只回滚写会话，避免调用方的目标和任务对象一并过期。
    # 写会话单独使用读已提交，等待行锁后可重读最新关键词和快照，不改变其他业务事务。
    if session.in_transaction():
        await session.commit()
    engine = session.bind.engine if isinstance(session.bind, AsyncConnection) else session.bind
    bind = engine.execution_options(isolation_level="READ COMMITTED")
    async with AsyncSession(bind, expire_on_commit=False) as writer:
        yield writer


async def ingest_items(
    session: AsyncSession,
    fetch_kind: str,
    items: list[dict],
    community: str = DEFAULT_COMMUNITY,
    *,
    force_official: bool | str = False,
    skip_existing: bool = False,
) -> IngestStats:
    if fetch_kind not in PARSERS:
        raise ValueError(f"no parser registered for fetch_kind={fetch_kind}")
    parse, parser_version = PARSERS[fetch_kind]
    stats = IngestStats(items_found=len(items))
    async with _ingest_session(session) as writer:
        owners = {}
        if items and fetch_kind == "bilibili_search" and get_community(community).domain == "game":
            owners = await unique_bilibili_owners(writer)
        rules = await load_rules(writer)
        for group in batched(_parse_items(items, parse, stats, fetch_kind), 64):
            retry_first = False
            attempt = 0
            while group:
                try:
                    results = await _commit_group(
                        writer, group, parser_version, rules, owners, community, force_official,
                        skip_existing=skip_existing, retry_first=retry_first,
                    )
                except OperationalError as exc:
                    await writer.rollback()
                    if attempt >= 3 or not _can_replay(exc):
                        raise
                    attempt += 1
                    await asyncio.sleep(random.uniform(0.02, 0.10) * attempt)
                    rules = await load_rules(writer)
                    continue
                # 到这里事务已经提交。若被唯一键冲突截断，从冲突行换新快照重试一次。
                stats.record_committed(results)
                group = group[len(results):]
                retry_first = True
                attempt = 0
        if writer.in_transaction():
            await writer.commit()
    return stats


def _can_replay(exc: OperationalError) -> bool:
    # InnoDB 回滚后，驱动清理保存点的 1305 可能盖住原始死锁 1213。
    args = getattr(exc.orig, "args", ())
    return bool(args) and (args[0] in (1213, 1205) or (args[0] == 1305 and "SAVEPOINT" in str(exc.orig).upper()))


async def _commit_group(
    session, group, parser_version, rules, owners, community, force_official, *, skip_existing, retry_first,
):
    known = await _preload_items(session, group, skip_existing=skip_existing)
    results = []
    for raw, normalized, fingerprint in group:
        mid = normalized.author.external_id if normalized.author else None
        owner = owners.get(mid)
        # 同一批重复 ID 和撞唯一键的首条必须重读，不能复用刚才的未命中。
        cached = known.pop((normalized.platform, normalized.external_id), None)
        if retry_first and not results:
            cached = None
        try:
            async with session.begin_nested():
                result = await _ingest_one(
                    session, normalized, raw, fingerprint, parser_version, rules,
                    owner or community, mid if owner else force_official, cached, skip_existing,
                )
        except OperationalError:
            raise
        except Exception as exc:  # noqa: BLE001 - 保存点隔离单条错误
            if isinstance(exc, IntegrityError) and (not retry_first or results):
                break
            known.clear()
            logger.warning("ingest failed for %s/%s: %r", normalized.platform, normalized.external_id, exc)
            result = f"ingest failed: {exc!r}"
        results.append(result)
    await session.commit()
    return results


def _matched_keywords(raw: dict) -> list[str]:
    return [str(k) for k in (raw.get("_matched_keywords") or []) if k][:8]


async def _ingest_one(
    session: AsyncSession,
    normalized: NormalizedContent,
    raw: dict,
    fingerprint: str,
    parser_version: str,
    rules: list,
    community: str = DEFAULT_COMMUNITY,
    force_official: bool | str = False,
    cached: tuple[RawContent | None, Source | None, MetricSnapshot | None] | None = None,
    skip_existing: bool = False,
) -> tuple[bool, bool, int, str]:
    """返回 (is_new, fingerprint_changed, content_id, source_identity)。"""
    from app.services.statistics import record_content_stat

    if cached:
        existing, source, snapshot = cached
    else:
        existing = await session.scalar(select(RawContent).where(
            RawContent.platform == normalized.platform, RawContent.external_id == normalized.external_id,
        ).execution_options(populate_existing=True).with_for_update())
        source = snapshot = None
    if existing is not None and skip_existing:
        identity = source.identity if source else await session.scalar(select(Source.identity).where(Source.id == existing.source_id))
        return False, False, existing.id, identity or str(Identity.UNKNOWN)
    source_id, identity = await _upsert_source(session, normalized, force_official=force_official, existing=source)
    if existing is None:
        content = RawContent(
            platform=normalized.platform,
            content_type=normalized.content_type,
            external_id=normalized.external_id,
            community=community,
            source_id=source_id,
            url=normalized.url,
            published_at=to_naive_utc(normalized.published_at) if normalized.published_at else None,
            collected_at=utcnow(),
            last_seen_at=utcnow(),
            raw_json=raw,
            content_hash=fingerprint,
            matched_keywords=_matched_keywords(raw),
        )
        session.add(content)
        await session.flush()  # 拿到 id 供 version/snapshot 外键使用
        _add_version(session, content, 1, normalized, parser_version, rules, community)
        _add_snapshot(session, content, normalized)
        await record_content_stat(
            session,
            collected_at=content.collected_at,
            platform=str(content.platform),
            identity=str(identity),
            keywords=list(content.matched_keywords or []),
            include_base=True,
        )
        return True, False, content.id, str(identity)

    # 已存在：原始数据不可覆盖，只更新观测字段
    _touch_last_seen(existing, utcnow())
    # 所属分区已被删除时，内容归给当前目标的分区，否则同一来源改挂到别的分区后会一直“新增 0 条”。
    adopted = existing.community not in COMMUNITIES and community in COMMUNITIES
    if adopted:
        existing.community = community
    if source_id is not None and existing.source_id != source_id:
        existing.source_id = source_id
    if normalized.url and not existing.url:
        existing.url = normalized.url
    previous_keywords = set(existing.matched_keywords or [])
    merged = sorted({*previous_keywords, *_matched_keywords(raw)})
    if merged != list(existing.matched_keywords or []):
        existing.matched_keywords = merged
    added_keywords = sorted(set(merged) - previous_keywords)
    if added_keywords:
        await record_content_stat(
            session,
            collected_at=existing.collected_at,
            platform=str(existing.platform),
            identity=str(identity),
            keywords=added_keywords,
            include_base=False,
        )

    changed = existing.content_hash != fingerprint
    if changed:
        latest = await session.scalar(
            select(ContentVersion)
            .where(ContentVersion.raw_content_id == existing.id)
            .order_by(ContentVersion.version.desc())
            .limit(1)
        )
        incoming = content_body(normalized.title, normalized.text, normalized.media, normalized.extra)
        recent = await _recent_bodies(session, existing.id)
        # 单页监控的价格回调、名额恢复等往返都应记录；社交平台维持原防抖策略。
        watch = normalized.platform == "web_page" and normalized.extra.get("watch_mode") == "page_watch"
        if (
            _would_drop_dynamic_content(normalized, latest)
            or (not watch and _is_flapping(incoming, recent))
            or await _same_search_excerpt(session, normalized, latest, fingerprint)
        ):
            changed = False
        elif recent and incoming == recent[0]:
            # 昵称、链接、CDN 分片这类字段变了，内容本身没变：记下新指纹，不算内容更新；
            # 同步推进对齐旧指纹的资讯审核与归组快照，避免误触发整套 LLM 重审与重算。
            previous_hash = existing.content_hash
            existing.content_hash = fingerprint
            if previous_hash and latest is not None:
                await _sync_non_content_hash(session, existing.id, previous_hash, fingerprint, latest.version)
            changed = False
        else:
            _add_version(
                session, existing, (latest.version if latest else 0) + 1,
                normalized, parser_version, rules, source_json=raw,
            )
            existing.content_hash = fingerprint
    await _add_changed_snapshot(session, existing, normalized, latest=snapshot)
    return adopted, changed, existing.id, str(identity)


async def _sync_non_content_hash(
    session: AsyncSession,
    raw_content_id: int,
    previous_hash: str,
    new_hash: str,
    version: int,
) -> None:
    review = await session.get(ContentReview, raw_content_id)
    if (
        review is not None
        and isinstance(review.news, dict)
        and review.news.get("content_hash") == previous_hash
        and review.news.get("content_version") == version
    ):
        review.news = {**review.news, "content_hash": new_hash}
    grouping = await session.get(NewsGrouping, raw_content_id)
    if (
        grouping is not None
        and grouping.content_hash == previous_hash
        and grouping.content_version == version
    ):
        grouping.content_hash = new_hash


async def _recent_bodies(session: AsyncSession, content_id: int) -> list[tuple]:
    rows = await session.execute(
        select(ContentVersion.title, ContentVersion.text, ContentVersion.normalized_json)
        .where(ContentVersion.raw_content_id == content_id)
        .order_by(ContentVersion.version.desc()).limit(FLAP_WINDOW)
    )
    return [content_body(title, text, (data or {}).get("media"), (data or {}).get("extra")) for title, text, data in rows]


def _is_flapping(incoming: tuple, recent: list[tuple]) -> bool:
    """来源在几份正文之间来回切换时不算内容变化（动态详情时有时无、转发包装）。

    抖动的代价不只是版本行：快讯每出一个新版本就被隐藏并重新送审，半天能烧掉上百次模型调用。
    只有近期版本里已经出现过重复，才判定为抖动，这样来源单次改回旧文仍能如实更新。
    """
    return incoming in recent[1:] and len(set(recent)) < len(recent)


async def _same_search_excerpt(session, normalized, latest, fingerprint: str) -> bool:
    """详情暂不可用时，比对两次搜索内容，保留已补全正文。搜索稿确有变化仍要入库。"""
    if normalized.platform != "miyoushe" or latest is None or normalized.extra.get("detail_enriched"):
        return False
    if latest.version == 1:
        query = select(RawContent.raw_json).where(RawContent.id == latest.raw_content_id)
    else:
        query = select(ContentVersion.source_json).where(ContentVersion.id == latest.id)
    previous = await session.scalar(query)
    if not previous or not previous.get("detail") or not previous.get("entry"):
        return False
    excerpt = parse_post({"entry": previous["entry"]})
    return content_fingerprint(excerpt) == fingerprint


def _would_drop_dynamic_content(
    normalized: NormalizedContent, latest: ContentVersion | None
) -> bool:
    if normalized.platform == "x" and latest is not None:
        if not normalized.text and not normalized.media:
            return bool(latest.text or (latest.normalized_json or {}).get("media"))
        # 主页摘要不能把已经补全的相同原帖缩回半截。
        previous = latest.normalized_json or {}
        if normalized.extra.get("truncated") and not previous.get("extra", {}).get("truncated"):
            return bool(latest.text and latest.text.startswith(normalized.text or ""))
    # B 站列表仍能返回动态 ID，但详情受限时正文和图片会同时缺失；
    # 转发动态在详情受限时只剩外层转发语且丢图，同样不能覆盖此前已补全原动态的版本。
    if (
        normalized.platform == "bilibili"
        and normalized.content_type == "dynamic"
        and latest is not None
    ):
        prev_text = (latest.text or "").strip()
        prev_media = (latest.normalized_json or {}).get("media") or []
        incoming_text = (normalized.text or "").strip()
        if not incoming_text and not normalized.media:
            return bool(prev_text or prev_media)
        if (
            normalized.extra.get("dynamic_type") == "DYNAMIC_TYPE_FORWARD"
            and not normalized.media
            and not normalized.extra.get("detail_enriched")
        ):
            if incoming_text and prev_text.startswith(f"{incoming_text}\n\n"):
                return True
            if incoming_text == prev_text and prev_media:
                return True
    return False


async def _upsert_source(
    session: AsyncSession, normalized: NormalizedContent, *, force_official: bool | str = False,
    existing: Source | None = None,
) -> tuple[int | None, str]:
    author = normalized.author
    matched_official = force_official is True or (
        isinstance(force_official, str)
        and bool(author and author.external_id and author.external_id == force_official)
    )
    if not author or not author.external_id:
        # 账号体系外的官方来源（如库洛官网公告或手动标记官方的订阅源）：建一条 Source，
        # 保证身份过滤与统计可依赖统一的 sources.identity
        if author and author.name and (author.identity == Identity.OFFICIAL or matched_official):
            pseudo_id = (
                f"official-{normalized.platform}-{author.name}"
                if matched_official and author.identity != Identity.OFFICIAL
                else f"official-{normalized.platform}"
            )
            author = author.model_copy(update={"external_id": pseudo_id})
        else:
            return None, str(Identity.OFFICIAL if matched_official else Identity.UNKNOWN)
    identity = Identity.OFFICIAL if (matched_official or author.official_title) else author.identity
    if not existing or existing.platform != normalized.platform or existing.external_id != author.external_id:
        existing = await session.scalar(select(Source).where(
            Source.platform == normalized.platform, Source.external_id == author.external_id,
        ).execution_options(populate_existing=True))
    if existing is None:
        source = Source(
            platform=normalized.platform,
            external_id=author.external_id,
            name=author.name,
            official_title=author.official_title,
            follower_count=author.follower_count,
            identity=identity,
            raw_json=author.model_dump(mode="json", exclude={"identity"}),
        )
        if normalized.platform == "rss":
            source.owner_key = normalized.extra.get("owner_key")
            source.editorial_tier = {"T1": "first_party", "T1_5": "near_source"}.get(normalized.extra.get("tier"))
            source.raw_json = {**source.raw_json, "participation_mode": normalized.extra.get("participation_mode", "editorial")}
        session.add(source)
        await session.flush()
        return source.id, str(source.identity)
    _touch_last_seen(existing, utcnow())
    # 相同字段也会触发 ORM 脏标记，导致只读批次为每一条都创建数据库保存点。
    if author.name and author.name != existing.name:
        existing.name = author.name
    if author.official_title and author.official_title != existing.official_title:
        existing.official_title = author.official_title
    if author.follower_count is not None and author.follower_count != existing.follower_count:
        existing.follower_count = author.follower_count
    if existing.identity != Identity.OFFICIAL:
        if matched_official or author.official_title or _is_builtin_official(str(normalized.platform), author.external_id):
            existing.identity = Identity.OFFICIAL
        elif identity != Identity.UNKNOWN and identity != existing.identity:
            existing.identity = identity
    return existing.id, str(existing.identity)


def _add_version(
    session: AsyncSession,
    content: RawContent,
    version: int,
    normalized: NormalizedContent,
    parser_version: str,
    rules: list,
    community: str | None = None,
    *,
    source_json: dict | None = None,
    reset_news_visibility: bool = True,
) -> None:
    scope = community or content.community
    if reset_news_visibility and get_community(scope).domain == "news":
        from app.services.news_profiles import get_news_profile

        # 只允许结构化来源以原文模式展示待审内容。改稿不能让先前撤下的内容自动再公开。
        structured = str(content.platform) in get_news_profile(scope).structured_platforms
        content.raw_only = structured and not content.hidden and content.manual_hidden is not True
        content.hidden = not content.raw_only
        if content.manual_hidden is False:
            # 快讯改稿后需要重新确认，旧稿的人工放行不自动延伸到新正文。
            content.manual_hidden = None
    session.add(
        ContentVersion(
            raw_content_id=content.id,
            version=version,
            parsed_at=utcnow(),
            title=normalized.title,
            text=normalized.text,
            normalized_json=normalized.model_dump(mode="json"),
            source_json=source_json,
            parser_version=parser_version,
            # 分区缺省时按内容自身归属（重算路径）
            category=classify_content(
                normalized, rules, community or getattr(content, "community", None) or DEFAULT_COMMUNITY
            ),
        )
    )


async def _add_changed_snapshot(
    session: AsyncSession, content: RawContent, normalized: NormalizedContent, *, latest: MetricSnapshot | None = None
) -> None:
    """指标没变就不重复记录，线上约三分之一的快照与上一条相同。

    隔一段时间仍留一条心跳：热度榜按窗口内首尾快照算增量，长期不变的内容需要窗口内的起点。
    """
    if not normalized.metrics:
        return
    latest = latest or await session.scalar(
        select(MetricSnapshot)
        .where(MetricSnapshot.raw_content_id == content.id)
        .order_by(MetricSnapshot.id.desc())
        .limit(1)
    )
    if _needs_snapshot(latest, normalized.metrics):
        _add_snapshot(session, content, normalized)


def _add_snapshot(
    session: AsyncSession, content: RawContent, normalized: NormalizedContent
) -> None:
    if not normalized.metrics:
        return
    session.add(
        MetricSnapshot(
            raw_content_id=content.id,
            metrics=normalized.metrics,
            captured_at=utcnow(),
        )
    )


# content_type → 用于重算的解析入口（同一解析函数可能有多个 fetch_kind 别名）
_REPARSE_KIND = {
    "video": "bilibili_search",
    "dynamic": "bilibili_dynamics",
    "notice": "kuro_notices",
    "post": "miyoushe_posts",
    "rss_item": "youtube_rss",
    "web_page": "web_page_watch",
    "release": "github_releases",
    "repo": "github_trending",
}


def _reparse_kind(content: RawContent, payload: dict) -> str | None:
    if payload.get("archive_source") == "custom_source_items":
        return "custom_source_archive"
    if content.platform == "game_official":
        return "nikke_notices" if content.external_id.startswith("nikke_global:") else "game_official_notices"
    return {
        "x": "x_posts",
        "rss": "rss_feed",
        "web_page": "web_page_watch",
        "github": "github_trending" if content.content_type == "repo" else "github_releases",
        "xiaoheihe": "xiaoheihe_posts",
        "steam": "steam_notices",
        "vndb": "vndb_releases",
    }.get(content.platform) or _REPARSE_KIND.get(content.content_type)


def _replay_input(content: RawContent, latest: ContentVersion | None):
    # 旧库只保留了首版的原始输入。后续版本没有自己的输入时，只能基于最新快照重分类。
    # 人工修订的标题与正文也必须保留，且不能替换上一次来源指纹。
    if latest and (latest.version > 1 or "+admin" in latest.parser_version) and not latest.source_json:
        normalized = NormalizedContent.model_validate({
            "platform": content.platform, "content_type": content.content_type, "external_id": content.external_id,
            **(latest.normalized_json or {}), "title": latest.title, "text": latest.text,
        })
        return normalized, latest.parser_version, None
    payload = (latest.source_json if latest else None) or content.raw_json
    if not payload:
        return None
    kind = _reparse_kind(content, payload)
    if not kind:
        return None
    parse, parser_version = PARSERS[kind]
    return parse(payload), parser_version, payload


async def reparse_contents(
    session: AsyncSession, platform: str, content_type: str | None = None,
    *, content_ids: list[int] | None = None,
) -> dict:
    """按主键分批读取当前版本及重放输入，重算时保留原始记录和指标快照。"""
    query = (
        select(RawContent, ContentVersion)
        .outerjoin(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
        .options(undefer(RawContent.raw_json), undefer(ContentVersion.source_json))
        .where(RawContent.platform == platform)
        .order_by(RawContent.id)
    )
    if content_type:
        query = query.where(RawContent.content_type == content_type)
    if content_ids is not None:
        query = query.where(RawContent.id.in_(content_ids))
    rules = [
        SimpleNamespace(
            platform=rule.platform,
            community=rule.community,
            pattern=rule.pattern,
            category=rule.category,
        )
        for rule in await load_rules(session)
    ]
    checked = updated = failed = cursor = 0
    while True:
        rows = (await session.execute(query.where(RawContent.id > cursor).limit(128))).all()
        if not rows:
            break
        batch_updated = False
        for content, latest in rows:
            try:
                replay = _replay_input(content, latest)
            except Exception as exc:  # noqa: BLE001
                failed += 1
                logger.warning("reparse failed for %s/%s: %s", platform, content.id, type(exc).__name__)
                continue
            if replay is None:
                continue
            normalized, parser_version, payload = replay
            checked += 1
            if _would_drop_dynamic_content(normalized, latest):
                continue
            category = classify_content(normalized, rules, content.community)
            fingerprint = content_fingerprint(normalized) if payload is not None else content.content_hash
            if latest and fingerprint == content.content_hash and latest.category == category:
                continue
            content_changed = payload is not None and (latest is None or fingerprint != content.content_hash)
            _add_version(
                session, content, (latest.version if latest else 0) + 1, normalized, parser_version, rules,
                source_json=payload, reset_news_visibility=content_changed,
            )
            content.content_hash = fingerprint
            updated += 1
            batch_updated = True
        cursor = rows[-1][0].id
        if batch_updated:
            await session.commit()
        session.expunge_all()
        if len(rows) < 128:
            break
    return {"checked": checked, "updated": updated, "failed": failed}
