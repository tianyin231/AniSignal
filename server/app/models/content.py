"""内容三件套：RawContent（原始，不可覆盖）→ ContentVersion（解析产物，可重算）→ MetricSnapshot（指标时间快照）。"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    event,
    select,
    update,
)
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship
from sqlalchemy.orm.attributes import set_committed_value
from sqlalchemy.dialects.mysql import MEDIUMTEXT, VARCHAR

from app.clock import utcnow
from app.models.base import Base, DEFAULT_COMMUNITY
from app.release_tags import release_tag
from app.schemas.ids import json_fingerprint


class RawContent(Base):
    __tablename__ = "raw_contents"
    __table_args__ = (
        UniqueConstraint("platform", "external_id", name="uq_raw_content"),
        Index("ix_raw_contents_collected_at", "collected_at"),
        Index("ix_raw_contents_feed_filter", "community", "hidden", "raw_only", "collected_at", "latest_category", "latest_version_id"),
        Index("ix_raw_contents_published_at", "published_at"),
        Index("ix_raw_contents_comm_hidden_pub", "community", "hidden", "published_at", "id"),
        Index("ix_raw_contents_hidden_pub", "hidden", "published_at", "id"),
        Index("ix_raw_contents_plat_type_collected", "platform", "content_type", "collected_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    platform: Mapped[str] = mapped_column(String(32))
    content_type: Mapped[str] = mapped_column(String(16))
    external_id: Mapped[str] = mapped_column(String(64))
    # 所属游戏分区：首次入库时由采集目标写入，此后不随其他目标的采集翻转
    community: Mapped[str] = mapped_column(String(16), default=DEFAULT_COMMUNITY)
    source_id: Mapped[int | None] = mapped_column(
        ForeignKey("sources.id", name="fk_raw_contents_source_id_sources")
    )
    url: Mapped[str | None] = mapped_column(String(512))
    published_at: Mapped[datetime | None] = mapped_column(DateTime)
    collected_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, onupdate=utcnow
    )
    # 原始响应，只增不改（设计铁律：原始数据不可覆盖）。
    # 模型级默认延迟加载并禁止隐式回表（raiseload）：全站仅重解析与空动态回填显式 undefer，
    # 从底层杜绝任何查询意外拉取百 KB 级原始 JSON 撑爆数据库流量与进程内存。
    raw_json: Mapped[dict | None] = mapped_column(JSON, deferred=True, deferred_raiseload=True)
    # 标准化内容的稳定指纹（不含指标），变化才产生新 ContentVersion
    content_hash: Mapped[str | None] = mapped_column(String(64))
    # 命中关键词溯源（采集目标关键词 + 命中的共现词，多个共同命中一起记录）
    matched_keywords: Mapped[list] = mapped_column(JSON, default=list)
    # 内容审核下架：AI 判定违规/不相关自动置位，管理端可随时切换
    hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    # 结构化资讯尚未审核时可在原文模式阅读，不能混入已审核内容。hidden 始终表示不可公开。
    raw_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # None 交给自动审核。管理员的决定独立于当前可见性，不能被在途审核冲掉。
    manual_hidden: Mapped[bool | None] = mapped_column(Boolean)
    # 按正文 Diff 规则在写入版本时同步。历史版本始终为事实源。
    revision_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    has_source_revision: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    last_revision_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)
    # 官方内容实体抽取（日程/兑换码）完成时间；NULL = 待抽取
    extracted_at: Mapped[datetime | None] = mapped_column(DateTime)
    # 指向最新 ContentVersion.id 的冗余指针（不建反向外键，避免级联删除循环依赖）；
    # 由 ORM after_flush 事件自动同步，消除全表 MAX(version) GROUP BY 衍生表。
    latest_version_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    latest_category: Mapped[str | None] = mapped_column(String(32))

    @hybrid_property
    def visible(self) -> bool:
        return not self.hidden and not self.raw_only

    @visible.inplace.expression
    @classmethod
    def _visible_sql(cls):
        return cls.hidden.is_(False) & cls.raw_only.is_(False)

    versions: Mapped[list["ContentVersion"]] = relationship(
        back_populates="raw_content",
        cascade="all, delete-orphan",
        order_by="ContentVersion.version",
    )
    snapshots: Mapped[list["MetricSnapshot"]] = relationship(
        back_populates="raw_content", cascade="all, delete-orphan"
    )


class ContentVersion(Base):
    __tablename__ = "content_versions"
    __table_args__ = (
        UniqueConstraint("raw_content_id", "version", name="uq_content_version"),
        Index("ix_content_versions_latest_category", "raw_content_id", "version", "category"),
        Index("ix_content_versions_parsed_at", "parsed_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    raw_content_id: Mapped[int] = mapped_column(
        ForeignKey("raw_contents.id", name="fk_content_versions_raw_content_id_raw_contents", ondelete="CASCADE"),
    )
    version: Mapped[int] = mapped_column(Integer, default=1)
    parsed_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    title: Mapped[str | None] = mapped_column(Text)
    text: Mapped[str | None] = mapped_column(Text().with_variant(MEDIUMTEXT(), "mysql"))
    normalized_json: Mapped[dict | None] = mapped_column(JSON)
    # 首版原始响应在 raw_contents；后续变更的重放输入只供显式重解析读取。
    source_json: Mapped[dict | None] = mapped_column(JSON(none_as_null=True), deferred=True, deferred_raiseload=True)
    parser_version: Mapped[str] = mapped_column(String(16), default="1")
    # 规则分类结果（None = 未分类），随版本重算
    category: Mapped[str | None] = mapped_column(String(32))
    release_tag: Mapped[str | None] = mapped_column(String(16), index=True)

    raw_content: Mapped[RawContent] = relationship(back_populates="versions")


@event.listens_for(ContentVersion, "before_insert")
def _set_release_tag(_mapper, _connection, target: ContentVersion) -> None:
    target.release_tag = release_tag(target.title, target.text)


class MetricSnapshot(Base):
    __tablename__ = "metric_snapshots"
    __table_args__ = (
        Index("ix_metric_snapshots_content_time", "raw_content_id", "captured_at"),
        Index("ix_metric_snapshots_time_content", "captured_at", "raw_content_id"),
        Index("ix_metric_snapshots_content_id_view", "raw_content_id", "id", "view_count"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    raw_content_id: Mapped[int] = mapped_column(
        ForeignKey("raw_contents.id", name="fk_metric_snapshots_raw_content_id_raw_contents", ondelete="CASCADE"),
    )
    metrics: Mapped[dict] = mapped_column(JSON)
    # 原生整数字段：由 before_insert/before_update 自动从 metrics["view"] 同步，消除 JSON_EXTRACT 全表扫描
    view_count: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    raw_content: Mapped[RawContent] = relationship(back_populates="snapshots")


class ContentSchedule(Base):
    """从官方公告抽取的活动/维护/卡池日程（AI 层产物，可重算）。"""

    __tablename__ = "content_schedules"
    __table_args__ = (
        UniqueConstraint("raw_content_id", "title", name="uq_content_schedule"),
        Index("ix_content_schedules_community_start", "community", "start_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    raw_content_id: Mapped[int] = mapped_column(
        ForeignKey("raw_contents.id", name="fk_content_schedules_raw_content_id_raw_contents", ondelete="CASCADE"),
    )
    community: Mapped[str] = mapped_column(String(32), default=DEFAULT_COMMUNITY)
    title: Mapped[str] = mapped_column(String(200))
    # activity / maintenance / pool / broadcast / delay
    kind: Mapped[str] = mapped_column(String(20))
    start_at: Mapped[datetime] = mapped_column(DateTime)
    end_at: Mapped[datetime | None] = mapped_column(DateTime)
    all_day: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    delayed: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class RedeemCode(Base):
    """兑换码（AI 层双轨抽取：官方内容 + 社区 UP 主前瞻/攻略汇总；community+code 唯一）。"""

    __tablename__ = "redeem_codes"
    __table_args__ = (
        UniqueConstraint("community", "code", name="uq_redeem_code"),
        Index("ix_redeem_codes_community_status", "community", "status"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    raw_content_id: Mapped[int] = mapped_column(
        ForeignKey("raw_contents.id", name="fk_redeem_codes_raw_content_id_raw_contents", ondelete="CASCADE"),
    )
    community: Mapped[str] = mapped_column(String(32), default=DEFAULT_COMMUNITY)
    code: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="active")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    source_kind: Mapped[str] = mapped_column(String(16), default="official", server_default="official")
    source_count: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    server: Mapped[str | None] = mapped_column(String(16), nullable=True)
    reward: Mapped[str | None] = mapped_column(String(120), nullable=True)
    expiry_estimated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    confirmed_sources: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ContentTranslation(Base):
    """内容的机翻结果（AI 层产物，可重算；一条内容一个目标语言）。"""

    __tablename__ = "content_translations"

    raw_content_id: Mapped[int] = mapped_column(
        ForeignKey("raw_contents.id", name="fk_content_translations_raw_content_id_raw_contents", ondelete="CASCADE"),
        primary_key=True,
    )
    lang: Mapped[str] = mapped_column(String(8), default="zh-CN")
    text: Mapped[str] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class AiUsage(Base):
    """AI 调用记账：token 与费用（管理端 LLM 页统计源）。"""

    __tablename__ = "ai_usage"
    __table_args__ = (
        Index("ix_ai_usage_created", "created_at"),
        Index("ix_ai_usage_retry", "task", "ref_id", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    task: Mapped[str] = mapped_column(String(32))
    ref_id: Mapped[int | None] = mapped_column(Integer)
    model: Mapped[str] = mapped_column(String(64))
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost: Mapped[float] = mapped_column(default=0)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(16), default="ok")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ContentMatch(Base):
    """LLM 对两条官方内容是否属于同一事件的可追溯判断。"""

    __tablename__ = "content_matches"
    __table_args__ = (
        UniqueConstraint("left_raw_id", "right_raw_id", name="uq_content_match_pair"),
        Index(
            "ix_content_matches_same_conf_pair",
            "is_same_event",
            "confidence",
            "left_raw_id",
            "right_raw_id",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    left_raw_id: Mapped[int] = mapped_column(
        ForeignKey("raw_contents.id", ondelete="CASCADE"), index=True
    )
    right_raw_id: Mapped[int] = mapped_column(
        ForeignKey("raw_contents.id", ondelete="CASCADE"), index=True
    )
    is_same_event: Mapped[bool] = mapped_column(Boolean)
    confidence: Mapped[float] = mapped_column(Float)
    reason: Mapped[str | None] = mapped_column(String(500))
    model: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class ContentReview(Base):
    """AI 对内容相关性、推广属性和编辑价值的结构化候选判断。"""

    __tablename__ = "content_reviews"
    __table_args__ = (
        Index("ix_content_reviews_eligible_score", "relevant", "promotional", "quality_score"),
        Index("ix_content_reviews_news_state", "news_newsworthy", "relevant", "promotional", "violation"),
    )

    raw_content_id: Mapped[int] = mapped_column(
        ForeignKey("raw_contents.id", ondelete="CASCADE"), primary_key=True
    )
    relevant: Mapped[bool] = mapped_column(Boolean, default=True)
    promotional: Mapped[bool] = mapped_column(Boolean, default=False)
    # 违规判定：色情/政治敏感/欺诈钓鱼/严重谣言等，判定成立时自动隐藏内容
    violation: Mapped[bool] = mapped_column(Boolean, default=False)
    quality_score: Mapped[int] = mapped_column(Integer, default=0)
    category_hint: Mapped[str | None] = mapped_column(String(32))
    duplicate_of_raw_id: Mapped[int | None] = mapped_column(
        ForeignKey("raw_contents.id", ondelete="SET NULL"), index=True
    )
    reason: Mapped[str | None] = mapped_column(String(500))
    # AI 提取的正文外链（活动/奖励/H5/新闻页）：[{url, label}]，规则提取作为未审核内容的回退
    links: Mapped[list | None] = mapped_column(JSON, default=None)
    # AI 商品履约预判：{kind, confidence, reason}（kind: self_purchase/pr_sample/forward/none）
    fulfillment: Mapped[dict | None] = mapped_column(JSON, default=None)
    # 资讯摘要及候选类型，绑定内容指纹；编辑筛选不代表事实核实。
    news: Mapped[dict | None] = mapped_column(JSON, default=None)
    # 提升高频查询谓词为原生列，避免 SQL WHERE 中对 JSON 列做 JSON_EXTRACT 全表扫描。
    news_newsworthy: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=None)
    news_content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    news_content_version: Mapped[int | None] = mapped_column(Integer, nullable=True, default=None)
    news_review_key: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    news_score_version: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    model: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


IMPORTED_SCORE_VERSION = "imported"


def extract_review_news_fields(news: dict | None) -> tuple[bool | None, str | None, int | None]:
    """从 ContentReview.news JSON 中提取原生索引列（供 ORM 事件与 Alembic 0070 回填共用）。"""
    if not isinstance(news, dict):
        return None, None, None
    nw = news.get("newsworthy")
    newsworthy = nw if isinstance(nw, bool) else None
    ch = news.get("content_hash")
    content_hash = ch if isinstance(ch, str) and len(ch) <= 64 else None
    cv = news.get("content_version")
    content_version = cv if isinstance(cv, int) and not isinstance(cv, bool) else None
    return newsworthy, content_hash, content_version


def extract_review_editorial_fields(news: dict | None) -> tuple[str | None, str | None]:
    """提取资讯编辑流所需的审阅语义指纹（不含 selection）与评分状态版本（供 ORM 与 Alembic 0071 共用）。"""
    if not isinstance(news, dict) or not news:
        return None, None
    identity = {k: v for k, v in news.items() if k != "selection"}
    review_key = json_fingerprint(identity)
    if isinstance(news.get("imported_publication"), dict):
        score_version: str | None = IMPORTED_SCORE_VERSION
    else:
        selection = news.get("selection")
        pv = selection.get("prompt_version") if isinstance(selection, dict) else None
        score_version = pv if isinstance(pv, str) and len(pv) <= 64 else None
    return review_key, score_version


@event.listens_for(ContentReview, "before_insert")
@event.listens_for(ContentReview, "before_update")
def _sync_review_news_fields(_mapper, _connection, target: ContentReview) -> None:
    target.news_newsworthy, target.news_content_hash, target.news_content_version = (
        extract_review_news_fields(target.news)
    )
    target.news_review_key, target.news_score_version = (
        extract_review_editorial_fields(target.news)
    )


class SubtitleCache(Base):
    """按内容和分 P 保留最近一次成功获取的字幕，不存平台签名地址。"""

    __tablename__ = "subtitle_cache"

    raw_content_id: Mapped[int] = mapped_column(ForeignKey("raw_contents.id", ondelete="CASCADE"), primary_key=True)
    page: Mapped[int] = mapped_column(primary_key=True)
    payload: Mapped[dict] = mapped_column(JSON)
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ContentTopic(Base):
    """当前版本的原生话题与解读标签去重索引，展示名仍取自原内容。"""

    __tablename__ = "content_topics"
    __table_args__ = (Index("ix_content_topics_raw", "raw_content_id"),)

    # 输入最长 64 字符，Unicode casefold 最多扩展到三倍。精确匹配保留重音差别。
    topic_key: Mapped[str] = mapped_column(
        String(192).with_variant(VARCHAR(192, charset="utf8mb4", collation="utf8mb4_bin"), "mysql"),
        primary_key=True,
    )
    raw_content_id: Mapped[int] = mapped_column(
        ForeignKey("raw_contents.id", name="fk_content_topics_raw", ondelete="CASCADE"), primary_key=True,
    )


class ContentBrief(Base):
    """主题流 / 开源项目的 AI 结构化中文解读（可重算，绑定内容指纹与版本号）。"""

    __tablename__ = "content_briefs"
    __table_args__ = (
        Index("ix_content_briefs_updated_at", "updated_at"),
    )

    raw_content_id: Mapped[int] = mapped_column(
        ForeignKey("raw_contents.id", name="fk_content_briefs_raw_content_id_raw_contents", ondelete="CASCADE"),
        primary_key=True,
    )
    # repo（开源项目） | release（版本发布） | feed（主题流内容）
    kind: Mapped[str] = mapped_column(String(16), default="feed")
    headline: Mapped[str] = mapped_column(String(120))
    tagline: Mapped[str] = mapped_column(String(240))
    summary: Mapped[str] = mapped_column(Text)
    highlights: Mapped[list] = mapped_column(JSON, default=list)
    use_cases: Mapped[list] = mapped_column(JSON, default=list)
    tags: Mapped[list] = mapped_column(JSON, default=list)
    content_hash: Mapped[str | None] = mapped_column(String(64))
    content_version: Mapped[int] = mapped_column(Integer, default=1)
    model: Mapped[str] = mapped_column(String(64), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


def extract_view_count(metrics: dict | None) -> int | None:
    """从指标 JSON 提取播放量整型值；缺失或非数字返回 None。"""
    if not isinstance(metrics, dict):
        return None
    val = metrics.get("view")
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val)
    if isinstance(val, str):
        stripped = val.strip()
        if not stripped:
            return None
        try:
            return int(stripped)
        except ValueError:
            try:
                return int(float(stripped))
            except ValueError:
                return None
    return None


@event.listens_for(MetricSnapshot, "before_insert")
@event.listens_for(MetricSnapshot, "before_update")
def _sync_snapshot_view_count(_mapper, _connection, target: MetricSnapshot) -> None:
    target.view_count = extract_view_count(target.metrics)


@event.listens_for(Session, "after_flush")
def _sync_raw_content_latest_version_id(session: Session, _flush_context) -> None:
    """指针和分类始终取同一版本，翻页计数无需为每条候选回表读取正文。"""
    changed = {
        item.raw_content_id for objects in (session.new, session.deleted, session.dirty)
        for item in objects if isinstance(item, ContentVersion) and item.raw_content_id is not None
    }
    if not changed:
        return
    changed.difference_update(item.id for item in session.deleted if isinstance(item, RawContent))
    new_raw = {r.id: r for r in session.new if isinstance(r, RawContent)}
    inserted = {
        v.raw_content_id: v for v in session.new if isinstance(v, ContentVersion)
    }
    conn = session.connection()
    for rid in sorted(changed):
        vid, category = _write_latest_version(conn, rid, inserted.get(rid))
        obj = new_raw.get(rid) or session.identity_map.get((RawContent, (rid,), None))
        if obj is not None:
            set_committed_value(obj, "latest_version_id", vid)
            set_committed_value(obj, "latest_category", category)


def _write_latest_version(conn, rid: int, inserted: ContentVersion | None):
    raw, versions = RawContent.__table__, ContentVersion.__table__
    write = update(raw).where(raw.c.id == rid).values(last_seen_at=raw.c.last_seen_at)
    by_content = versions.c.raw_content_id == rid
    if inserted is not None:
        # 正常追加时 ID 和分类已知。用同一条 UPDATE 确认没有更高版本，兼容乱序回填。
        newer = select(versions.c.id).where(by_content, versions.c.version > inserted.version).exists()
        result = conn.execute(write.where(~newer).values(
            latest_version_id=inserted.id, latest_category=inserted.category,
        ))
        if result.rowcount == 1:
            return inserted.id, inserted.category

    latest = conn.execute(
        select(versions.c.id, versions.c.category).where(by_content)
        .order_by(versions.c.version.desc(), versions.c.id.desc()).limit(1)
    ).first()
    vid, category = latest or (None, None)
    conn.execute(write.values(latest_version_id=vid, latest_category=category))
    return vid, category
