"""幂等入库：原始 JSON 先落库、解析产物版本化、指标进快照表。

流程契约（见项目 skill"数据解析层"）：
- 每条原始 item 经 parser 得到 NormalizedContent；
- (platform, external_id) 已存在 → 不覆盖 raw_json，只更新 last_seen；
- 内容指纹变化 → 比对正文，确有更新才追加新 ContentVersion（可全量重算）；
- 指标变化时记 MetricSnapshot，未变时隔几小时留一条心跳（用于热度榜增量）。
"""

import logging
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer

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
    rules = await load_rules(session)
    stats = IngestStats(items_found=len(items))
    write_options = {"skip_existing": True} if skip_existing else {}
    owners = {}
    if items and fetch_kind == "bilibili_search" and get_community(community).domain == "game":
        owners = await unique_bilibili_owners(session)
    for raw in items:
        try:
            normalized = parse(raw)
            if not normalized.external_id:
                raise ValueError("parser produced empty external_id")
        except Exception as exc:  # noqa: BLE001 - 单条解析失败不中断批次
            stats.parse_failed += 1
            stats.errors.append(f"parse failed: {exc!r}")
            logger.warning("parse failed for %s item: %r", fetch_kind, exc)
            continue
        mid = normalized.author.external_id if normalized.author else None
        owner = owners.get(mid)
        item_community = owner or community
        official = mid if owner else force_official
        try:
            try:
                # 两个目标会同时抓到同一条内容。保存点让撞车的这一条单独回滚，
                # 否则事务作废，同批其余内容和这轮的健康记录都写不进去。
                async with session.begin_nested():
                    is_new, changed, content_id, identity = await _ingest_one(
                        session, normalized, raw, parser_version, rules, item_community, official,
                        **write_options,
                    )
            except IntegrityError:
                # 撞唯一键说明对方已提交。可重复读的旧快照看不到那一行，重试前先提交换新快照，
                # 这一条就按“已存在”更新，不用等下一轮。
                await session.commit()
                async with session.begin_nested():
                    is_new, changed, content_id, identity = await _ingest_one(
                        session, normalized, raw, parser_version, rules, item_community, official,
                        **write_options,
                    )
            stats.items_new += int(is_new)
            stats.items_updated += int(changed)
            stats.official_items += int(identity == Identity.OFFICIAL)
            stats.community_items += int(identity != Identity.OFFICIAL)
            if is_new or changed:
                stats.touched_content_ids.append(content_id)
        except Exception as exc:  # noqa: BLE001
            stats.errors.append(f"ingest failed: {exc!r}")
            logger.warning(
                "ingest failed for %s/%s: %r",
                normalized.platform,
                normalized.external_id,
                exc,
            )
    await session.commit()
    return stats


def _matched_keywords(raw: dict) -> list[str]:
    return [str(k) for k in (raw.get("_matched_keywords") or []) if k][:8]


async def _ingest_one(
    session: AsyncSession,
    normalized: NormalizedContent,
    raw: dict,
    parser_version: str,
    rules: list,
    community: str = DEFAULT_COMMUNITY,
    force_official: bool | str = False,
    *,
    skip_existing: bool = False,
) -> tuple[bool, bool, int, str]:
    """返回 (is_new, fingerprint_changed, content_id, source_identity)。"""
    from app.services.statistics import record_content_stat

    existing = await session.scalar(
        select(RawContent)
        .where(
            RawContent.platform == normalized.platform,
            RawContent.external_id == normalized.external_id,
        )
    )
    if existing is not None and skip_existing:
        identity = await session.scalar(select(Source.identity).where(Source.id == existing.source_id))
        return False, False, existing.id, identity or str(Identity.UNKNOWN)
    source_id, identity = await _upsert_source(session, normalized, force_official=force_official)
    fingerprint = content_fingerprint(normalized)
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
        if _would_drop_dynamic_content(normalized, latest) or _is_flapping(incoming, recent):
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
                normalized, parser_version, rules,
            )
            existing.content_hash = fingerprint
    await _add_changed_snapshot(session, existing, normalized)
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
    session: AsyncSession, normalized: NormalizedContent, *, force_official: bool | str = False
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
    existing = await session.scalar(
        select(Source).where(
            Source.platform == normalized.platform,
            Source.external_id == author.external_id,
        )
    )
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
    if author.name:
        existing.name = author.name
    if author.official_title:
        existing.official_title = author.official_title
    if author.follower_count is not None:
        existing.follower_count = author.follower_count
    if matched_official or author.official_title or _is_builtin_official(str(normalized.platform), author.external_id):
        existing.identity = Identity.OFFICIAL
    elif existing.identity != Identity.OFFICIAL and identity != Identity.UNKNOWN:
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
) -> None:
    scope = community or content.community
    if get_community(scope).domain == "news":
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
            parser_version=parser_version,
            # 分区缺省时按内容自身归属（重算路径）
            category=classify_content(
                normalized, rules, community or getattr(content, "community", None) or DEFAULT_COMMUNITY
            ),
        )
    )


async def _add_changed_snapshot(
    session: AsyncSession, content: RawContent, normalized: NormalizedContent
) -> None:
    """指标没变就不重复记录，线上约三分之一的快照与上一条相同。

    隔一段时间仍留一条心跳：热度榜按窗口内首尾快照算增量，长期不变的内容需要窗口内的起点。
    """
    if not normalized.metrics:
        return
    latest = await session.scalar(
        select(MetricSnapshot)
        .where(MetricSnapshot.raw_content_id == content.id)
        .order_by(MetricSnapshot.id.desc())
        .limit(1)
    )
    if (latest is not None and latest.metrics == normalized.metrics
            and latest.captured_at > utcnow() - SNAPSHOT_HEARTBEAT):
        return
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


async def reparse_contents(
    session: AsyncSession, platform: str, content_type: str | None = None,
    *, content_ids: list[int] | None = None,
) -> dict:
    """用当前 parser + 分类词典重算已入库内容（原始数据不可覆盖、解析可重算）。

    parser 升级或词典调整后调用：指纹或分类变化的内容追加新 ContentVersion，
    指标快照不动。
    """
    query = select(RawContent).options(undefer(RawContent.raw_json)).where(RawContent.platform == platform)
    if content_type:
        query = query.where(RawContent.content_type == content_type)
    if content_ids is not None:
        query = query.where(RawContent.id.in_(content_ids))
    rows = list((await session.execute(query)).scalars())
    rules = await load_rules(session)
    checked = updated = failed = 0
    for content in rows:
        kind = {
            "x": "x_posts",
            "rss": "rss_feed",
            "web_page": "web_page_watch",
            "github": "github_releases",
            "xiaoheihe": "xiaoheihe_posts",
            "steam": "steam_notices",
        }.get(
            content.platform
        ) or _REPARSE_KIND.get(content.content_type)
        if (content.raw_json or {}).get("archive_source") == "custom_source_items":
            kind = "custom_source_archive"
        elif content.platform == "game_official":
            kind = "nikke_notices" if content.external_id.startswith("nikke_global:") else "game_official_notices"
        if kind is None or not content.raw_json:
            continue
        parse, parser_version = PARSERS[kind]
        try:
            normalized = parse(content.raw_json)
        except Exception as exc:  # noqa: BLE001
            failed += 1
            logger.warning("reparse failed for %s/%s: %r", platform, content.external_id, exc)
            continue
        checked += 1
        latest = await session.scalar(
            select(ContentVersion)
            .where(ContentVersion.raw_content_id == content.id)
            .order_by(ContentVersion.version.desc())
            .limit(1)
        )
        if _would_drop_dynamic_content(normalized, latest):
            continue
        category = classify_content(normalized, rules, content.community)
        fingerprint = content_fingerprint(normalized)
        if (
            fingerprint == content.content_hash
            and latest is not None
            and latest.category == category
        ):
            continue
        _add_version(session, content, ((latest.version if latest else 0) + 1), normalized, parser_version, rules)
        content.content_hash = fingerprint
        updated += 1
    await session.commit()
    return {"checked": checked, "updated": updated, "failed": failed}
