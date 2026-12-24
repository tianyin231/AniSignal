"""用户自然语言语义意图订阅与命中记录模型。"""

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.clock import utcnow
from app.models.base import Base


class UserIntent(Base):
    """用户以自然语言描述的语义订阅意图（编译规则 + 负样本自校准）。"""

    __tablename__ = "user_intents"
    __table_args__ = (
        Index("ix_user_intents_user_enabled", "user_id", "enabled"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", name="fk_user_intents_user_id_users", ondelete="CASCADE"),
        index=True,
    )
    name: Mapped[str] = mapped_column(String(64))
    prompt: Mapped[str] = mapped_column(Text)
    communities: Mapped[list] = mapped_column(JSON, default=list)
    # all: 全部可见内容；official: 仅官方信源
    identity_scope: Mapped[str] = mapped_column(String(16), default="all", server_default="all")
    # strict(85) / balanced(75) / broad(65)
    sensitivity: Mapped[str] = mapped_column(String(16), default="balanced", server_default="balanced")
    # 编译后的结构化筛选规则：{summary, recall_mode, recall_terms, exclude_terms, positive_criteria, negative_criteria, compiled_with_ai}
    compiled_spec: Mapped[dict | None] = mapped_column(JSON, default=None)
    # 最近 5 条用户标记为「不相关」的负样本，用于后续判定提示词自校准
    negative_examples: Mapped[list] = mapped_column(JSON, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    push_enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # 显式指定接收该意图强命中的个人绑定 QQ 机器人会话 ID 列表（留空则不推送到机器人，防止误发群聊）
    bot_target_ids: Mapped[list | None] = mapped_column(JSON, default=list, nullable=True)
    daily_push_limit: Mapped[int] = mapped_column(Integer, default=5, server_default="5")
    cursor_content_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    last_evaluated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_matched_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class UserIntentMatch(Base):
    """语义意图命中记录（可重算、可一键标记不相关并反哺负样本）。"""

    __tablename__ = "user_intent_matches"
    __table_args__ = (
        UniqueConstraint("intent_id", "raw_content_id", name="uq_user_intent_match"),
        Index("ix_user_intent_matches_user_feed", "user_id", "dismissed", "verdict", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    intent_id: Mapped[int] = mapped_column(
        ForeignKey("user_intents.id", name="fk_user_intent_matches_intent_id_user_intents", ondelete="CASCADE"),
        index=True,
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", name="fk_user_intent_matches_user_id_users", ondelete="CASCADE"),
        index=True,
    )
    raw_content_id: Mapped[int] = mapped_column(
        ForeignKey("raw_contents.id", name="fk_user_intent_matches_raw_content_id_raw_contents", ondelete="CASCADE"),
        index=True,
    )
    # strong: 强命中（进主关注流并触发可选推送）；weak: 边界弱命中（仅按需展开）
    verdict: Mapped[str] = mapped_column(String(16))
    confidence: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str] = mapped_column(String(240), default="")
    evidence_quote: Mapped[str | None] = mapped_column(String(240), nullable=True)
    # ai: 轻量模型微批判定；rule_fallback: AI 不可用或预算触发时的规则兜底
    matched_by: Mapped[str] = mapped_column(String(16), default="ai", server_default="ai")
    dismissed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    notified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
