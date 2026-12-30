"""事件聚合引擎 v1（规则版，不依赖 AI）。

两条聚合线：
1. 官方公告合并 —— 优先比对同类目标题，跨语言只使用已有的高置信配对。
   整组证据须在 72 小时内，不允许通过第三条公告绕过明确的不同发布判断。
2. 商品履约 —— 命中商品 watch_terms 且类目属履约类的内容挂到对应商品事件，
   再同步为待逐条审核的结构化信号。

官方和商品事件均对账有效证据；人工锁定保留编辑字段，分区或商品词失效的
证据退出公开计算，原始内容与逐条审核记录仍保留。
"""

import logging
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import and_, delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.clock import format_beijing, to_naive_utc, utcnow
from app.communities import COMMUNITIES, DEFAULT_COMMUNITY, game_name_boilerplate, get_community
from app.services.product_matching import product_search_text, product_terms
from app.models import (
    ANNOUNCE_CATEGORIES,
    Category,
    ContentMatch,
    ContentVersion,
    Event,
    EventRevision,
    Evidence,
    Product,
    MerchScan,
    RawContent,
    Source,
    SiteSetting,
)

logger = logging.getLogger(__name__)

_MERGE_WINDOW = timedelta(hours=72)
_MIN_SHARED_SUBSTR = 4

_REGION_OF_PLATFORM = {
    "bilibili": "cn",
    "miyoushe": "cn",
    "kuro_cn": "cn",
    "kuro_global": "global",
    "steam": "global",
    "youtube": "global",
    "game_official": "cn",
}


@dataclass
class ContentRow:
    """聚合引擎视角的一条内容（最新版本 + 身份）。"""

    raw_id: int
    platform: str
    external_id: str
    url: str | None
    published_at: datetime | None
    collected_at: datetime
    title: str
    text: str
    category: str | None
    identity: str
    source_name: str | None
    source_external_id: str | None
    community: str = DEFAULT_COMMUNITY
    content_version: int = 1
    search_text: str | None = None  # 商品匹配用的预处理文本，首次用到时才计算

    @property
    def product_text(self) -> str:
        if self.search_text is None:
            self.search_text = product_search_text(self.title, self.text)
        return self.search_text


@dataclass
class AggStats:
    events_created: int = 0
    evidences_added: int = 0
    evidences_removed: int = 0
    events_deactivated: int = 0
    revisions_written: int = 0
    stage_advances: int = 0
    skipped_locked: int = 0
    touched_event_ids: list = None  # type: ignore[assignment]

    def __post_init__(self):
        if self.touched_event_ids is None:
            self.touched_event_ids = []


CATEGORY_LABELS = {
    "official_announce": "官方公告",
    "version_update": "版本/活动",
    "presale": "预售",
    "balance": "尾款",
    "delay": "延期",
    "shipping": "发货",
    "arrived": "到货",
    "unboxing": "开箱",
    "review": "评测",
    "quality": "质量/售后",
}


def _build_facts(category: str, cluster: list, product=None) -> list:
    """事件关键事实（结构化模板；AI 摘要可覆盖）。"""
    first = sorted(cluster, key=_sort_key)[0]
    facts = []
    if product is not None:
        facts.append({"label": "商品", "value": product.name})
    facts.append({"label": "类目", "value": CATEGORY_LABELS.get(category, category)})
    facts.append({"label": "首见时间", "value": format_beijing(first.published_at or first.collected_at)})
    facts.append({"label": "证据数", "value": f"{len(cluster)} 条"})
    facts.append({"label": "来源平台", "value": "、".join(sorted({r.platform for r in cluster}))})
    return facts


# 常规采集触发增量聚合时的官方事件对账窗口（天）：远大于 72h 规则聚类窗与 45d 语义匹配窗
INCREMENTAL_OFFICIAL_WINDOW_DAYS = 60
INCREMENTAL_CONTENT_BUFFER_DAYS = 10


async def load_classified_contents(
    session: AsyncSession,
    *,
    communities: set[str] | None = None,
    since: datetime | None = None,
    include_raw_ids: set[int] | None = None,
    only_raw_ids: set[int] | None = None,
) -> list[ContentRow]:
    """全部内容或指定分区 + 最新版本（含分类）+ 来源身份。

    增量模式传入 `since` 时仅加载时间窗内内容及 `include_raw_ids`（在监商品已有历史证据），
    避免随历史数据增长每次采集都全表扫库。
    """
    excluded_ids = set(
        await session.scalars(
            select(Evidence.raw_content_id).where(Evidence.role == "excluded")
        )
    )
    where_clauses: list = [RawContent.visible]
    if only_raw_ids is not None:
        where_clauses.append(RawContent.id.in_(only_raw_ids))
    if communities is not None:
        where_clauses.append(RawContent.community.in_(communities))
    if since is not None:
        time_cond = or_(
            RawContent.published_at >= since,
            and_(RawContent.published_at.is_(None), RawContent.collected_at >= since),
        )
        if include_raw_ids:
            where_clauses.append(or_(time_cond, RawContent.id.in_(include_raw_ids)))
        else:
            where_clauses.append(time_cond)
    rows = await session.execute(
        select(RawContent, ContentVersion, Source)
        .options(defer(ContentVersion.normalized_json), defer(Source.raw_json))
        .join(ContentVersion, ContentVersion.id == RawContent.latest_version_id)
        .join(Source, RawContent.source_id == Source.id, isouter=True)
        .where(*where_clauses)
        .execution_options(populate_existing=True)
        .order_by(RawContent.id)
    )
    seen: set[int] = set()
    result: list[ContentRow] = []
    for raw, version, source in rows:
        if raw.id in seen or raw.id in excluded_ids or version is None:
            continue
        seen.add(raw.id)
        published = raw.published_at
        if published is not None and published.tzinfo is not None:
            published = to_naive_utc(published)
        result.append(
            ContentRow(
                raw_id=raw.id,
                platform=raw.platform,
                external_id=raw.external_id,
                url=raw.url,
                published_at=published,
                collected_at=raw.collected_at,
                title=(version.title or raw.external_id),
                text=(version.text or ""),
                category=version.category,
                identity=(source.identity if source else "unknown"),
                source_name=(source.name if source else None),
                source_external_id=(source.external_id if source else None),
                community=(raw.community or DEFAULT_COMMUNITY),
                content_version=version.version,
            )
        )
    return result


_TITLE_BOILERPLATE = (
    *game_name_boilerplate(),  # 各分区游戏名的《X》/X 写法，由注册表派生
    "先约电台",
    "官方",
    "公告",
    "说明",
    "声明",
    "活动",
)


def _normalize_title(title: str) -> str:
    """移除游戏名、版本号和公告套话，只保留可区分主题的字符。"""
    value = unicodedata.normalize("NFKC", title).lower()
    value = re.sub(r"#[^#]+#", "", value)
    value = re.sub(r"\d+(?:\.\d+)?\s*版本", "", value)
    for phrase in _TITLE_BOILERPLATE:
        value = value.replace(phrase.lower(), "")
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", value)


def _same_account(left: ContentRow, right: ContentRow) -> bool:
    return (left.platform == right.platform and bool(left.source_external_id)
            and left.source_external_id == right.source_external_id)


def _shared_title(left: ContentRow, right: ContentRow) -> bool:
    """同一账号常以同一版本名连续发布 PV、商店和回顾，不能凭局部重合归并。"""
    a = _normalize_title(left.title)
    b = _normalize_title(right.title)
    if min(len(a), len(b)) < _MIN_SHARED_SUBSTR:
        return False
    if a == b:
        return True
    if a.isascii() or b.isascii():
        return False
    updates = ("更新", "修订", "补充")
    if _same_account(left, right) and not (a.endswith(updates) or b.endswith(updates)):
        return False
    if any((word in a) != (word in b) for word in ("预告", "回顾")):
        return False
    # 跨渠道的中文标题允许前后缀差异，但连续主题须覆盖较长标题的三分之二。
    size = max(_MIN_SHARED_SUBSTR, (2 * max(len(a), len(b)) + 2) // 3)
    return any(
        not a[i:i + size].isascii() and a[i:i + size] in b
        for i in range(len(a) - size + 1)
    )


def _sort_key(row: ContentRow) -> datetime:
    return row.published_at or row.collected_at


def _rule_clusters(items: list[ContentRow], blocked: dict[int, set[int]]) -> list[list[ContentRow]]:
    """规则聚类保持严格：同类目、时间相近，并与组内每条都共享主题。"""
    clusters: list[list[ContentRow]] = []
    for row in sorted(items, key=lambda r: (_sort_key(r), r.raw_id)):
        for cluster in clusters:
            first = cluster[0]
            if (
                row.community == first.community
                and row.category == first.category
                and row.platform != "youtube"
                and all(item.platform != "youtube" for item in cluster)
                and _sort_key(row) - _sort_key(first) <= _MERGE_WINDOW
                and all(item.raw_id not in blocked.get(row.raw_id, ())
                        and _shared_title(row, item) for item in cluster)
            ):
                cluster.append(row)
                break
        else:
            clusters.append([row])
    return clusters


def cluster_announcements(
    items: list[ContentRow],
    linked_pairs: Iterable[tuple[int, int]] = (),
    *,
    distinct_pairs: Iterable[tuple[int, int]] = (),
) -> list[list[ContentRow]]:
    """不同发布优先。先保留可信的跨平台配对，再尝试同标题组，避免套话挤掉翻译配对。"""
    blocked: dict[int, set[int]] = {}
    for a, b in distinct_pairs:
        blocked.setdefault(a, set()).add(b)
        blocked.setdefault(b, set()).add(a)
    rules = _rule_clusters(items, blocked)
    if not linked_pairs:
        return rules
    clusters = [[row] for row in items]
    groups = {row.raw_id: cluster for cluster in clusters for row in cluster}

    def merge(a: int, b: int) -> None:
        left, right = groups.get(a), groups.get(b)
        if not left or not right or left is right:
            return
        if not _compatible_groups(left, right, blocked):
            return
        left.extend(right)
        for row in right:
            groups[row.raw_id] = left
        right.clear()

    for a, b in linked_pairs:
        merge(a, b)
    for rule in rules:
        for i, row in enumerate(rule):
            for other in rule[:i]:
                merge(other.raw_id, row.raw_id)
    return sorted((group for group in clusters if group),
                  key=lambda group: min((_sort_key(r), r.raw_id) for r in group))


def _compatible_groups(left: list[ContentRow], right: list[ContentRow], blocked: dict[int, set[int]]) -> bool:
    if left[0].community != right[0].community:
        return False
    right_ids = {row.raw_id for row in right}
    if any(not right_ids.isdisjoint(blocked.get(row.raw_id, ())) for row in left):
        return False
    # 跨语言的一条概览可能同时提到整场节目及回顾，不能把同一账号的独立发布串起来。
    if len(left) + len(right) > 2 and any(
        _same_account(a, b) and not _shared_title(a, b) for a in left for b in right
    ):
        return False
    rows = left + right
    specific = {r.category for r in rows if r.category in ANNOUNCE_CATEGORIES} - {Category.OFFICIAL_ANNOUNCE}
    dates = [_sort_key(r) for r in rows]
    return len(specific) <= 1 and max(dates) - min(dates) <= _MERGE_WINDOW


def _cluster_category(cluster: list[ContentRow]) -> str:
    categories = [row.category for row in cluster if row.category in ANNOUNCE_CATEGORIES]
    specific = [category for category in categories if category != Category.OFFICIAL_ANNOUNCE]
    return str(specific[0] if specific else Category.OFFICIAL_ANNOUNCE)


def _canonical_row(cluster: list[ContentRow]) -> ContentRow:
    """跨语言事件优先使用中文官方标题，时间仍由最早证据计算。"""
    platform_rank = {"bilibili": 0, "kuro_cn": 1, "kuro_global": 2, "steam": 2, "youtube": 3}
    return min(cluster, key=lambda row: (platform_rank.get(row.platform, 9), _sort_key(row)))


_CATEGORY_CONCLUSION = {
    Category.DELAY: "出现发货时间推迟的相关信息",
    Category.PRESALE: "预售相关动态",
    Category.BALANCE: "尾款支付相关动态",
    Category.SHIPPING: "发货流程相关信息",
    Category.ARRIVED: "用户到货反馈",
    Category.UNBOXING: "开箱内容出现",
    Category.REVIEW: "评测内容出现",
    Category.QUALITY: "质量或售后反馈出现",
    Category.OFFICIAL_ANNOUNCE: "官方发布新公告",
    Category.VERSION_UPDATE: "官方版本/活动信息",
}


AGGREGATION_LOCK_KEY = "event_aggregation_lock"


async def acquire_aggregation_lock(
    session: AsyncSession,
    *,
    communities: set[str] | list[str] | tuple[str, ...] | None = None,
) -> None:
    """取得按游戏分区拆分的事务行锁，随调用方 commit/rollback 释放；同一事务内重复取得无副作用。

    不同游戏分区（如 wuwa / hsr / genshin）持不同锁键可彻底并行；
    传入 None 或多分区时严格按字典序依次加锁，保证与单分区事务及商品行锁顺序一致，杜绝死锁。
    """
    if communities is None:
        keys = [
            f"{AGGREGATION_LOCK_KEY}:{comm}"
            for comm in sorted(key for key, meta in COMMUNITIES.items() if meta.domain == "game")
        ]
        if not keys:
            keys = [AGGREGATION_LOCK_KEY]
    else:
        keys = [f"{AGGREGATION_LOCK_KEY}:{comm}" for comm in sorted({str(c) for c in communities if c})]
        if not keys:
            return

    dialect = session.get_bind().dialect.name
    for key in keys:
        if dialect == "mysql":
            from sqlalchemy.dialects.mysql import insert
            statement = insert(SiteSetting).values(key=key, value={})
            await session.execute(statement.on_duplicate_key_update(key=key))
        else:
            from sqlalchemy.dialects.sqlite import insert
            await session.execute(insert(SiteSetting).values(key=key, value={}).on_conflict_do_nothing())
    await session.execute(
        select(SiteSetting.key)
        .where(SiteSetting.key.in_(keys))
        .order_by(SiteSetting.key)
        .with_for_update()
    )


async def run_aggregation(
    session: AsyncSession,
    *,
    product_snapshots: dict | None = None,
    communities: set[str] | None = None,
    incremental: bool = False,
) -> AggStats:
    """全量或按指定游戏分区扫描并维护事件（ensure 语义），调用方负责 commit。

    incremental=True（常规采集后）：
    - 仅锁该分区的活跃在监商品（watching），跳过已归档商品；
    - 仅加载近 60 天（含 10 天缓冲）内容 + 在监商品已绑定的历史证据，避免每次采集全库扫描；
    - 60 天之前的官方老事件冻结保留，不被误停用。
    incremental=False（默认，管理员重算/改规则/单商品重算）：执行全量历史对账。
    """
    from app.services.classify import seed_defaults

    game_communities = {key for key, meta in COMMUNITIES.items() if meta.domain == "game"}
    target_communities = (
        game_communities & set(communities) if communities is not None else game_communities
    )
    if not target_communities:
        return AggStats()

    # 按分区加锁（固定字典序），不同游戏分区采集聚合彻底并行。
    await acquire_aggregation_lock(session, communities=target_communities)
    stats = AggStats()
    await seed_defaults(session, commit=False)

    product_query = select(Product).order_by(Product.id).with_for_update().execution_options(populate_existing=True)
    if communities is not None:
        product_query = product_query.where(Product.community.in_(target_communities))
    if incremental:
        product_query = product_query.where(Product.monitor_status == "watching")
    products = list((await session.execute(product_query)).scalars())

    window_since: datetime | None = None
    content_since: datetime | None = None
    pinned_raw_ids: set[int] = set()
    if incremental:
        window_since = utcnow() - timedelta(days=INCREMENTAL_OFFICIAL_WINDOW_DAYS)
        content_since = window_since - timedelta(days=INCREMENTAL_CONTENT_BUFFER_DAYS)
        if products:
            pinned_raw_ids = set(
                await session.scalars(
                    select(Evidence.raw_content_id)
                    .join(Event, Event.id == Evidence.event_id)
                    .where(
                        Event.product_id.in_([p.id for p in products]),
                        or_(Event.is_active.is_(True), Event.manual_locked.is_(True)),
                        Evidence.role != "excluded",
                    )
                )
            )

    # 资讯分区走独立编辑链路，不参与事件和商品归并。
    contents = await load_classified_contents(
        session,
        communities=target_communities,
        since=content_since,
        include_raw_ids=pinned_raw_ids or None,
    )

    await _aggregate_official(
        session,
        contents,
        stats,
        communities=target_communities if communities is not None else None,
        window_since=window_since,
    )

    by_community: dict[str, list[ContentRow]] = {}
    for row in contents:
        by_community.setdefault(row.community, []).append(row)
    links = await load_merch_links(session, contents)
    for product in products:
        await _aggregate_product(session, product, by_community.get(product.community or DEFAULT_COMMUNITY, []), stats,
                                 before=(product_snapshots or {}).get(product.id), ai_links=links.get(product.id, {}))
    await _backfill_facts(
        session,
        stats,
        communities=target_communities if communities is not None else None,
        since=window_since,
    )
    return stats


async def _backfill_facts(
    session: AsyncSession,
    stats: AggStats,
    *,
    communities: set[str] | None = None,
    since: datetime | None = None,
) -> None:
    """为缺少 facts 的存量事件补模板关键事实（不覆盖已有的/AI 生成的）。"""
    query = select(Event).where(Event.is_active.is_(True), Event.manual_locked.is_(False))
    if communities is not None:
        query = query.where(Event.community.in_(communities))
    if since is not None:
        query = query.where(Event.first_seen_at >= since)
    events = list((await session.execute(query)).scalars())
    missing = [e for e in events if not e.facts]
    if not missing:
        return
    products = {p.id: p for p in (await session.execute(select(Product))).scalars()}

    rows = await session.execute(
        select(RawContent, Evidence)
        # facts 只用日期、平台和数量；不读取原始 JSON，也不依赖证据顺序。
        .join(Evidence, Evidence.raw_content_id == RawContent.id)
        .where(Evidence.event_id.in_([e.id for e in missing]))
    )
    evidences_by_event: dict[int, list[RawContent]] = {}
    for raw, evidence in rows:
        evidences_by_event.setdefault(evidence.event_id, []).append(raw)

    for event in missing:
        raws = evidences_by_event.get(event.id) or []
        if not raws:
            continue
        facts = []
        product = products.get(event.product_id) if event.product_id else None
        if product is not None:
            facts.append({"label": "商品", "value": product.name})
        facts.append({"label": "类目", "value": CATEGORY_LABELS.get(event.category, event.category)})
        first_time = min((r.published_at or r.collected_at for r in raws), default=None)
        if first_time:
            facts.append({"label": "首见时间", "value": format_beijing(first_time)})
        facts.append({"label": "证据数", "value": f"{len(raws)} 条"})
        facts.append({"label": "来源平台", "value": "、".join(sorted({r.platform for r in raws}))})
        event.facts = facts
    stats.revisions_written += 0  # 模板回填不写修订（非结论变化）


async def _aggregate_official(
    session: AsyncSession,
    contents: list[ContentRow],
    stats: AggStats,
    *,
    communities: set[str] | None = None,
    window_since: datetime | None = None,
    event_ids: set[int] | None = None,
) -> None:
    """按当前聚类结果精确对账官方事件，允许移除历史误挂证据。

    分区先行：鸣潮/碧蓝航线的官方内容分别聚类、分别对账各自分区的事件，
    跨分区的证据与 AI 匹配关系不会互相影响。
    """
    official_all = [row for row in contents if row.identity == "official" and get_community(row.community).domain == "game"]
    owners = {row.raw_id: row.community for row in official_all}
    linked: dict[str, list[tuple[int, int]]] = {}
    distinct: dict[str, list[tuple[int, int]]] = {}
    if owners:
        from app.services.similarity import MATCH_CONFIDENCE

        pair_rows = await session.execute(
            select(ContentMatch.left_raw_id, ContentMatch.right_raw_id, ContentMatch.is_same_event).where(
                ContentMatch.confidence >= MATCH_CONFIDENCE,
                ContentMatch.left_raw_id.in_(owners),
                ContentMatch.right_raw_id.in_(owners),
            ).order_by(ContentMatch.confidence.desc(), ContentMatch.left_raw_id, ContentMatch.right_raw_id)
        )
        for a, b, same in pair_rows:
            if owners[a] == owners[b]:
                (linked if same else distinct).setdefault(owners[a], []).append((a, b))

    target_communities = (
        sorted(communities)
        if communities is not None
        else sorted({row.community for row in official_all} | {DEFAULT_COMMUNITY})
    )
    for community in target_communities:
        official = [row for row in official_all if row.community == community]
        await _aggregate_official_community(
            session, community, official, linked.get(community, []), stats,
            distinct_pairs=distinct.get(community, []), window_since=window_since, event_ids=event_ids,
        )


async def _aggregate_official_community(
    session: AsyncSession,
    community: str,
    official: list[ContentRow],
    semantic_pairs: list[tuple[int, int]],
    stats: AggStats,
    *,
    distinct_pairs: list[tuple[int, int]],
    window_since: datetime | None = None,
    event_ids: set[int] | None = None,
) -> None:
    """单个分区内的官方公告聚类与事件对账（证据可跨平台、不跨分区）。"""
    semantically_linked_ids = {content_id for pair in semantic_pairs for content_id in pair}
    rows = [
        row
        for row in official
        if event_ids is not None or row.category in ANNOUNCE_CATEGORIES or row.raw_id in semantically_linked_ids
    ]

    existing_query = select(Event).where(
        Event.is_active.is_(True),
        Event.product_id.is_(None),
        Event.category.in_(ANNOUNCE_CATEGORIES),
        Event.community == community,
    )
    if event_ids is not None:
        existing_query = existing_query.where(Event.id.in_(event_ids))
    if window_since is not None:
        loaded_ids = {row.raw_id for row in rows}
        if loaded_ids:
            touched_event_subq = (
                select(Evidence.event_id)
                .where(Evidence.raw_content_id.in_(loaded_ids))
                .scalar_subquery()
            )
            existing_query = existing_query.where(
                or_(Event.first_seen_at >= window_since, Event.id.in_(touched_event_subq))
            )
        else:
            existing_query = existing_query.where(Event.first_seen_at >= window_since)
    existing = list(await session.scalars(existing_query))
    evidence_by_event: dict[int, set[int]] = {event.id: set() for event in existing}
    if existing:
        evidence_rows = await session.execute(
            select(Evidence.event_id, Evidence.raw_content_id).where(
                Evidence.event_id.in_([event.id for event in existing])
            )
        )
        for event_id, raw_id in evidence_rows:
            evidence_by_event[event_id].add(raw_id)

    # 增量模式下，首见时间早于窗口边界的历史事件保持只增不减、不误停用。
    protected_old_ids = (
        {event.id for event in existing if event.first_seen_at and event.first_seen_at < window_since}
        if window_since is not None
        else set()
    )

    locked_raw_ids = set().union(
        *(evidence_by_event[event.id] for event in existing if event.manual_locked)
    ) if any(event.manual_locked for event in existing) else set()
    if locked_raw_ids:
        rows = [row for row in rows if row.raw_id not in locked_raw_ids]

    unlocked = [event for event in existing if not event.manual_locked]
    historical = event_ids is not None
    # 拆分错并的历史事件时，为原标题对应的证据保留原链接，不能让最早一条抢占。
    anchors = {}
    if historical:
        titles = {row.raw_id: row.title[:255] for row in rows}
        for event in unlocked:
            ids = evidence_by_event[event.id]
            matches = [rid for rid in ids if len(ids) == 1 or titles.get(rid) == event.title]
            if matches:
                anchors[event.id] = min(matches)
    used_event_ids: set[int] = set()
    for cluster in cluster_announcements(rows, semantic_pairs, distinct_pairs=distinct_pairs):
        category = _cluster_category(cluster)
        raw_ids = {row.raw_id for row in cluster}
        has_semantic_match = any(
            left_id in raw_ids and right_id in raw_ids
            for left_id, right_id in semantic_pairs
        )
        confidence_reason = (
            "官方来源；跨平台内容由 AI 高置信匹配"
            if has_semantic_match
            else "官方来源公告"
        )
        candidates = [
            event
            for event in unlocked
            if event.id not in used_event_ids and (
                anchors[event.id] in raw_ids if event.id in anchors else event.category == category
            )
        ]
        event = max(
            candidates,
            key=lambda item: (item.id in anchors, len(evidence_by_event[item.id] & raw_ids)),
            default=None,
        )
        if event is not None and not (evidence_by_event[event.id] & raw_ids):
            event = None
        if event is None:
            first = sorted(cluster, key=_sort_key)[0]
            canonical = _canonical_row(cluster)
            event = Event(
                title=canonical.title[:255],
                category=category,
                product_id=None,
                identity="official",
                community=community,
                confidence="high",
                confidence_reason=confidence_reason,
                conclusion=_CATEGORY_CONCLUSION.get(category, "官方公告"),
                regions=sorted(_regions_of(cluster)),
                facts=_build_facts(category, cluster),
                first_seen_at=first.published_at or first.collected_at,
                last_updated_at=utcnow(),
            )
            session.add(event)
            await session.flush()
            evidence_by_event[event.id] = set()
            stats.events_created += 1
            _add_revision(session, event, stats, "事件由聚合引擎创建", historical=historical)

        used_event_ids.add(event.id)
        if historical and evidence_by_event[event.id] == raw_ids:
            # 定向历史修复只处理证据变化，不重写无关摘要和旧版展示字段。
            continue
        event.category = category
        await _reconcile_official_event(
            session,
            event,
            cluster,
            evidence_by_event[event.id],
            stats,
            confidence_reason,
            preserve_unloaded=event.id in protected_old_ids,
            historical=historical,
        )

    for event in unlocked:
        if event.id in used_event_ids or event.id in protected_old_ids:
            continue
        event.is_active = False
        event.last_updated_at = utcnow()
        stats.events_deactivated += 1
        _add_revision(session, event, stats, "当前规则下已无匹配证据，事件停用", historical=historical)


async def _reconcile_official_event(
    session: AsyncSession,
    event: Event,
    cluster: list[ContentRow],
    existing_ids: set[int],
    stats: AggStats,
    confidence_reason: str,
    *,
    preserve_unloaded: bool = False,
    historical: bool = False,
) -> None:
    expected_ids = {row.raw_id for row in cluster}
    removed_ids = set() if preserve_unloaded else (existing_ids - expected_ids)
    added_rows = [row for row in cluster if row.raw_id not in existing_ids]
    if preserve_unloaded:
        if not added_rows:
            return
        for row in added_rows:
            session.add(Evidence(event_id=event.id, raw_content_id=row.raw_id))
        stats.evidences_added += len(added_rows)
        event.regions = sorted(set(event.regions or []) | _regions_of(cluster))
        event.last_updated_at = utcnow()
        stats.touched_event_ids.append(event.id)
        _add_revision(session, event, stats, f"增量补充 {len(added_rows)} 条关联证据")
        return
    first = sorted(cluster, key=_sort_key)[0]
    expected_title = _canonical_row(cluster).title[:255]
    expected_facts = _build_facts(event.category, cluster)
    expected_regions = sorted(_regions_of(cluster))
    metadata_changed = any(
        (
            event.title != expected_title,
            event.identity != "official",
            event.confidence != "high",
            event.confidence_reason != confidence_reason,
            event.conclusion != _CATEGORY_CONCLUSION.get(event.category, "官方公告"),
            (event.regions or []) != expected_regions,
            (event.facts or []) != expected_facts,
            event.first_seen_at != (first.published_at or first.collected_at),
        )
    )

    if removed_ids:
        await session.execute(
            delete(Evidence).where(
                Evidence.event_id == event.id,
                Evidence.raw_content_id.in_(removed_ids),
            )
        )
        stats.evidences_removed += len(removed_ids)
    for row in added_rows:
        session.add(Evidence(event_id=event.id, raw_content_id=row.raw_id))
    stats.evidences_added += len(added_rows)

    if not removed_ids and not added_rows and not metadata_changed:
        return

    event.title = expected_title
    event.identity = "official"
    event.confidence = "high"
    event.confidence_reason = confidence_reason
    event.conclusion = _CATEGORY_CONCLUSION.get(event.category, "官方公告")
    event.regions = expected_regions
    event.facts = expected_facts
    event.first_seen_at = first.published_at or first.collected_at
    event.last_updated_at = utcnow()
    event.summary = None
    event.summary_status = None
    event.summary_updated_at = None
    if event.id not in stats.touched_event_ids:
        stats.touched_event_ids.append(event.id)
    changes = []
    if added_rows:
        changes.append(f"新增 {len(added_rows)} 条")
    if removed_ids:
        changes.append(f"移除 {len(removed_ids)} 条")
    if metadata_changed and not changes:
        changes.append("同步标题与事实")
    _add_revision(session, event, stats, "证据对账：" + "，".join(changes), historical=historical)


async def load_merch_links(session: AsyncSession, contents: list[ContentRow]) -> dict[int, dict[int, int]]:
    """AI 判定过的商品 → {内容 → 判定时的版本}。整轮聚合只查一次，不随商品数重复。"""
    raw_ids = {row.raw_id for row in contents}
    if not raw_ids:
        return {}
    links: dict[int, dict[int, int]] = {}
    for scan in await session.scalars(select(MerchScan).where(MerchScan.raw_content_id.in_(raw_ids))):
        fulfillment = (scan.result or {}).get("fulfillment") or {}
        for signal in fulfillment.get("signals", []):
            if signal.get("product_id"):
                links.setdefault(signal["product_id"], {})[scan.raw_content_id] = fulfillment.get("content_version")
    return links


async def _aggregate_product(
    session: AsyncSession, product: Product, contents: list[ContentRow], stats: AggStats,
    *, before: dict | None = None, ai_links: dict[int, int] | None = None,
) -> None:
    from app.services.fulfillment import build_fulfillment_snapshot, load_fulfillment_reviews, product_signal_types, sync_product_signals

    if before is None:
        before = await build_fulfillment_snapshot(session, product.id)
    if ai_links is None:
        ai_links = (await load_merch_links(session, contents)).get(product.id, {})
    terms = product_terms(product.watch_terms or [])
    matched = [
        row
        for row in contents
        if row.community == (product.community or DEFAULT_COMMUNITY)
        and (any(term in row.product_text for term in terms) or ai_links.get(row.raw_id) == row.content_version)
    ]
    signal_categories = {
        "presale_open": "presale", "balance_open": "balance", "delayed": "delay",
        "shipping_started": "shipping", "consumer_received": "arrived",
        "quality_issue": "quality", "aftersales_notice": "quality",
    }
    by_category: dict[str, list[ContentRow]] = {}
    reviews = await load_fulfillment_reviews(session, {row.raw_id for row in matched})
    for row in matched:
        review = reviews.get(row.raw_id)
        kinds = product_signal_types(
            title=row.title, text=row.text, category=row.category, product_id=product.id,
            actor_type=row.identity, content_version=row.content_version,
            review_fulfillment=review,
        )
        categories = {signal_categories[kind] for kind in kinds}
        if row.category == "unboxing" and "arrived" in categories:
            categories.remove("arrived")
            categories.add("unboxing")
        for category in categories:
            by_category.setdefault(category, []).append(row)

    # 商品词、分区或原文变化后，对账现有证据；保留排除记录和人工审核历史。
    existing_events = list(await session.scalars(select(Event).where(
        Event.product_id == product.id, or_(Event.is_active.is_(True), Event.manual_locked.is_(True)),
    ).execution_options(populate_existing=True)))
    def signal_group(category: str) -> str:
        return "consumer" if category in {"arrived", "unboxing"} else category

    locked_ids: dict[str, set[int]] = {}
    for event in existing_events:
        manually_disabled = event.manual_locked and not event.is_active
        expected = {row.raw_id for row in by_category.get(event.category, [])} if event.community == product.community else set()
        links = list(await session.scalars(select(Evidence).where(
            Evidence.event_id == event.id, Evidence.role != "excluded",
        )))
        if manually_disabled:
            # 停用也是持久的纠错记录。原文暂时隐藏或分类漂移不能抹掉它再复活同轴事件。
            locked_ids.setdefault(signal_group(event.category), set()).update(link.raw_content_id for link in links)
            continue
        if event.manual_locked and signal_group(event.category) == "consumer" and event.community == product.community:
            expected = {row.raw_id for category in ("arrived", "unboxing") for row in by_category.get(category, [])}
        removed = [link for link in links if link.raw_content_id not in expected]
        remaining = [link for link in links if link.raw_content_id in expected]
        for link in removed:
            await session.delete(link)
        if removed or (not remaining and event.is_active):
            was_active = event.is_active
            stats.evidences_removed += len(removed)
            event.last_updated_at = utcnow()
            event.summary = None
            event.summary_status = None
            event.summary_updated_at = None
            event.is_active = bool(remaining) and not manually_disabled
            if not remaining:
                event.facts = []
                stats.events_deactivated += int(was_active)
            elif not event.manual_locked:
                valid_rows = [row for row in by_category[event.category] if row.raw_id in {link.raw_content_id for link in remaining}]
                event.facts = _build_facts(event.category, valid_rows, product)
                event.conclusion = _product_conclusion(event.category, valid_rows, product)
            _add_revision(session, event, stats, f"商品证据对账：移除 {len(removed)} 条失效证据")
            stats.touched_event_ids.append(event.id)
        if event.manual_locked:
            locked_ids.setdefault(signal_group(event.category), set()).update(link.raw_content_id for link in remaining)

    for category, items in by_category.items():
        items = [row for row in items if row.raw_id not in locked_ids.get(signal_group(category), set())]
        if not items:
            continue
        identity = "official" if all(r.identity == "official" for r in items) else "user"
        confidence, reason = _product_confidence(category, items)
        await _ensure_event(
            session,
            category=category,
            product_id=product.id,
            community=product.community or DEFAULT_COMMUNITY,
            cluster=items,
            stats=stats,
            product=product,
            title=f"{product.name} · {_CATEGORY_CONCLUSION.get(category, category)}",
            identity=identity,
            confidence=confidence,
            confidence_reason=reason,
            conclusion=_product_conclusion(category, items, product),
        )

    # 履约 V2：事件继续负责聚合，公开商品状态只读取经审核的结构化信号。
    await sync_product_signals(session, product.id, before=before)


def _product_confidence(category: str, items: list[ContentRow]) -> tuple[str, str]:
    if category in ("unboxing", "arrived"):
        return "low", "来源自动分析中；商品页按原文依据区分自购到货、实物展示与送测"
    if len(items) >= 2:
        return "medium", f"{len(items)} 条相关内容"
    return "low", "单一来源，待更多证据"


def _product_conclusion(category: str, items: list[ContentRow], product: Product) -> str:
    if category in ("unboxing", "arrived"):
        return f"{product.name}：收录 {len(items)} 条到货/开箱来源，最新自动判断见商品履约状态"
    return _CATEGORY_CONCLUSION.get(category, "")


async def _ensure_event(
    session: AsyncSession,
    *,
    category: str,
    product_id: int | None,
    community: str,
    cluster: list[ContentRow],
    stats: AggStats,
    title: str,
    product=None,
    identity: str,
    confidence: str,
    confidence_reason: str,
    conclusion: str,
) -> None:
    raw_ids = {row.raw_id for row in cluster}
    event = await _find_active_event(session, category, product_id, community, raw_ids)

    created = False
    if event is None:
        first = sorted(cluster, key=_sort_key)[0]
        event = Event(
            title=title[:255],
            category=category,
            product_id=product_id,
            community=community,
            identity=identity,
            confidence=confidence,
            confidence_reason=confidence_reason,
            conclusion=conclusion,
            regions=sorted(_regions_of(cluster)),
            facts=_build_facts(category, cluster, product),
            first_seen_at=first.published_at or first.collected_at,
            last_updated_at=utcnow(),
        )
        session.add(event)
        await session.flush()  # 拿 id
        _add_revision(session, event, stats, "事件由聚合引擎创建")
        stats.events_created += 1
        created = True
        if event.id not in stats.touched_event_ids:
            stats.touched_event_ids.append(event.id)
    elif event.manual_locked:
        stats.skipped_locked += 1
        return

    existing_ids: set[int] = set()
    if not created:
        existing_ids = set(
            await session.scalars(
                select(Evidence.raw_content_id).where(Evidence.event_id == event.id)
            )
        )
    new_rows = [row for row in cluster if row.raw_id not in existing_ids]
    for row in new_rows:
        session.add(Evidence(event_id=event.id, raw_content_id=row.raw_id))
    if new_rows:
        stats.evidences_added += len(new_rows)
        if event.id not in stats.touched_event_ids:
            stats.touched_event_ids.append(event.id)
        event.last_updated_at = utcnow()
        event.regions = sorted(set(event.regions or []) | _regions_of(new_rows))
        _add_revision(
            session,
            event,
            stats,
            f"新增证据 {len(new_rows)} 条（{', '.join(sorted({r.platform for r in new_rows}))}）",
        )


async def _find_active_event(
    session: AsyncSession,
    category: str,
    product_id: int | None,
    community: str,
    raw_ids: set[int],
) -> Event | None:
    """同分区同类目同范围的活跃事件中，找证据有交集的那个。

    只按证据重叠合并：不同主题的公告即使同类目也各自成事件（宁缺勿滥）；
    商品事件同类目本就单一，靠重叠即可延续。
    """
    product_filter = (
        Event.product_id.is_(None) if product_id is None else Event.product_id == product_id
    )
    events = list(
        (
            await session.execute(
                select(Event).where(
                    Event.category == category,
                    Event.is_active.is_(True),
                    Event.community == community,
                    product_filter,
                )
            )
        ).scalars()
    )
    for event in events:
        overlap = await session.scalar(
            select(func.count(Evidence.id)).where(
                Evidence.event_id == event.id, Evidence.raw_content_id.in_(raw_ids)
            )
        )
        if overlap:
            return event
    return None


def _add_revision(session: AsyncSession, event: Event, stats: AggStats, note: str, *, historical: bool = False) -> None:
    session.add(EventRevision(event_id=event.id, actor="repair" if historical else "engine", note=note))
    stats.revisions_written += 1


def _regions_of(rows: list[ContentRow]) -> set[str]:
    return {get_community(row.community).official_notice_region if row.platform == "game_official"
            else _REGION_OF_PLATFORM.get(row.platform, "cn") for row in rows}


def _refresh_manual_event(event: Event, rows: list[ContentRow], product=None) -> None:
    """证据人工变化后，用剩余证据重建可确定的事件字段。"""
    first = sorted(rows, key=_sort_key)[0]
    event.identity = "official" if all(row.identity == "official" for row in rows) else "user"
    if product is not None:
        event.confidence, event.confidence_reason = _product_confidence(event.category, rows)
        event.conclusion = _product_conclusion(event.category, rows, product)
    elif event.identity == "official":
        event.confidence = "high"
        event.confidence_reason = "官方来源公告"
        event.conclusion = _CATEGORY_CONCLUSION.get(event.category, "官方公告")
    event.title = first.title[:255]
    event.regions = sorted(_regions_of(rows))
    event.facts = _build_facts(event.category, rows, product)
    event.first_seen_at = first.published_at or first.collected_at
    event.last_updated_at = utcnow()
    event.summary = None
    event.summary_status = None
    event.summary_updated_at = None
    event.manual_locked = True


async def split_event(
    session: AsyncSession, event_id: int, content_ids: list[int]
) -> Event:
    """把所选证据移动到新的人工锁定事件。"""
    event = await session.get(Event, event_id)
    if event is None:
        raise ValueError("event_not_found")

    requested_ids = set(content_ids)
    evidences = list(
        await session.scalars(
            select(Evidence).where(
                Evidence.event_id == event_id,
                Evidence.role != "excluded",
            )
        )
    )
    selected = [evidence for evidence in evidences if evidence.raw_content_id in requested_ids]
    if len(selected) != len(requested_ids):
        raise ValueError("evidence_not_found")
    if len(selected) == len(evidences):
        raise ValueError("cannot_split_all_evidences")

    content_by_id = {
        row.raw_id: row
        for row in await load_classified_contents(
            session, only_raw_ids={e.raw_content_id for e in evidences}
        )
    }
    if any(evidence.raw_content_id not in content_by_id for evidence in selected):
        raise ValueError("evidence_not_found")
    selected_rows = [content_by_id[evidence.raw_content_id] for evidence in selected]
    remaining_rows = [
        content_by_id[evidence.raw_content_id]
        for evidence in evidences
        if evidence.raw_content_id not in requested_ids and evidence.raw_content_id in content_by_id
    ]
    if not remaining_rows:
        raise ValueError("cannot_split_all_evidences")
    product = await session.get(Product, event.product_id) if event.product_id else None
    first = sorted(selected_rows, key=_sort_key)[0]
    split = Event(
        title=first.title[:255],
        category=event.category,
        product_id=event.product_id,
        community=event.community or DEFAULT_COMMUNITY,
        identity=event.identity,
        importance=event.importance,
        confidence=event.confidence,
        confidence_reason=event.confidence_reason,
        conclusion=event.conclusion,
        status_label=event.status_label,
        facts=_build_facts(event.category, selected_rows, product),
        regions=sorted(_regions_of(selected_rows)),
        manual_locked=True,
        first_seen_at=first.published_at or first.collected_at,
        last_updated_at=utcnow(),
    )
    session.add(split)
    _refresh_manual_event(split, selected_rows, product)
    await session.flush()
    for evidence in selected:
        evidence.event_id = split.id
        evidence.role = "support"

    _refresh_manual_event(event, remaining_rows, product)
    session.add_all(
        [
            EventRevision(
                event_id=event.id,
                actor="admin",
                note=f"人工拆出 {len(selected)} 条证据至事件 #{split.id}",
            ),
            EventRevision(
                event_id=split.id,
                actor="admin",
                note=f"从事件 #{event.id} 人工拆分，迁入 {len(selected)} 条证据",
            ),
        ]
    )
    return split


async def exclude_evidence(
    session: AsyncSession, event_id: int, content_id: int
) -> tuple[int, bool]:
    """从事件移除证据，并持久排除其自动聚合。"""
    event = await session.get(Event, event_id)
    if event is None:
        raise ValueError("event_not_found")
    evidence = await session.scalar(
        select(Evidence).where(
            Evidence.event_id == event_id,
            Evidence.raw_content_id == content_id,
            Evidence.role != "excluded",
        )
    )
    if evidence is None:
        raise ValueError("evidence_not_found")
    from app.services.fulfillment import capture_content_fulfillment

    snapshots = await capture_content_fulfillment(session, content_id)

    other_evidences = list(
        await session.scalars(
            select(Evidence).where(
                Evidence.event_id == event_id,
                Evidence.raw_content_id != content_id,
                Evidence.role != "excluded",
            )
        )
    )
    evidence.role = "excluded"
    evidence.note = "管理员从事件中排除"
    event.manual_locked = True
    event.summary = None
    event.summary_status = None
    event.summary_updated_at = None
    event.last_updated_at = utcnow()

    remaining_rows = []
    if other_evidences:
        content_by_id = {
            row.raw_id: row
            for row in await load_classified_contents(
                session, only_raw_ids={item.raw_content_id for item in other_evidences}
            )
        }
        remaining_rows = [content_by_id[item.raw_content_id] for item in other_evidences if item.raw_content_id in content_by_id]
        product = await session.get(Product, event.product_id) if event.product_id else None
        if remaining_rows:
            _refresh_manual_event(event, remaining_rows, product)
        else:
            event.is_active = False
            event.facts = []
    else:
        event.is_active = False
        event.facts = []

    session.add(
        EventRevision(
            event_id=event.id,
            actor="admin",
            note=f"人工移除并排除证据内容 #{content_id}",
        )
    )
    await refresh_content_fulfillment(session, snapshots)
    return len(remaining_rows), not event.is_active


async def refresh_content_fulfillment(
    session: AsyncSession,
    snapshots: dict[int, dict],
    *,
    reaggregate: bool = False,
) -> None:
    """原文下架/恢复/删除后同步受影响商品的履约信号与聚合事件。"""
    if reaggregate and snapshots:
        # 此处持有商品行锁，只加载这些商品所在的分区。
        products = [product for product_id in snapshots if (product := await session.get(Product, product_id))]
        contents = await load_classified_contents(
            session,
            communities={product.community or DEFAULT_COMMUNITY for product in products},
        )
        for product in products:
            await _aggregate_product(session, product, contents, AggStats(), before=snapshots[product.id])
        return
    from app.services.fulfillment import sync_product_signals

    for product_id, before in snapshots.items():
        await sync_product_signals(session, product_id, before=before)
