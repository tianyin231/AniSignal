"""机器人会话订阅与投递记录，独立于个人邮件开关。"""

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.clock import utcnow
from app.models.base import Base


class BotClient(Base):
    """用户授予单个 AstrBot 接入的凭据；轮换保留 client_id 和投递历史。"""

    __tablename__ = "bot_clients"
    __table_args__ = {"mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"}

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(100))
    token_hash: Mapped[str] = mapped_column(String(64))
    token_tail: Mapped[str] = mapped_column(String(4))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime)


class BotTarget(Base):
    __tablename__ = "bot_targets"
    __table_args__ = (UniqueConstraint("client_id", "umo", name="uq_bot_targets_client_umo"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    client_id: Mapped[str] = mapped_column(String(40), default="legacy", server_default="legacy", index=True)
    managed_by_plugin: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    umo: Mapped[str] = mapped_column(String(255))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_scan_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class BotDelivery(Base):
    __tablename__ = "bot_deliveries"
    __table_args__ = (
        Index("ix_bot_deliveries_created_at", "created_at"),
        Index("ix_bot_deliveries_status_updated", "status", "updated_at", "id"),
        Index("ix_bot_deliveries_target_status_kind_created", "target_id", "status", "kind", "created_at"),
        Index("ix_bot_deliveries_target_status_updated", "target_id", "status", "updated_at", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    target_id: Mapped[int] = mapped_column(ForeignKey("bot_targets.id", ondelete="CASCADE"))
    dedupe_key: Mapped[str] = mapped_column(String(190), unique=True)
    kind: Mapped[str] = mapped_column(String(20))
    body: Mapped[str] = mapped_column(Text)
    media: Mapped[list | None] = mapped_column(JSON, nullable=True)
    brief: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    rendered_body: Mapped[str | None] = mapped_column(Text)
    receipt: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(20), default="pending")
    error: Mapped[str | None] = mapped_column(String(255))
    attempts: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # 记录最近一次真实领取。人工确认独立于插件回执，不能改写原始结果或推迟发送间隔。
    claimed_at: Mapped[datetime | None] = mapped_column(DateTime)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)


class BotReminder(Base):
    __tablename__ = "bot_reminders"

    id: Mapped[int] = mapped_column(primary_key=True)
    target_id: Mapped[int] = mapped_column(ForeignKey("bot_targets.id", ondelete="CASCADE"), index=True)
    owner_id: Mapped[str] = mapped_column(String(255))
    request_key: Mapped[str] = mapped_column(String(64), unique=True)
    body: Mapped[str] = mapped_column(String(500))
    due_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
