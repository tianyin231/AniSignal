"""Promote hot news-review JSON predicates to columns and tune composite indexes."""

import json

from alembic import op
import sqlalchemy as sa

from app.models.content import extract_review_news_fields

revision = "0070"
down_revision = "0069"
branch_labels = None
depends_on = None

# (index_name, table_name, columns) — pure-prefix duplicates dropped after covering indexes exist.
_REDUNDANT_INDEXES = (
    ("ix_raw_contents_hidden", "raw_contents", ["hidden"]),
    ("ix_raw_contents_community", "raw_contents", ["community"]),
    ("ix_content_versions_raw_content_id", "content_versions", ["raw_content_id"]),
    ("ix_metric_snapshots_content_id", "metric_snapshots", ["raw_content_id", "id"]),
    ("ix_content_matches_same_confidence", "content_matches", ["is_same_event", "confidence"]),
    ("ix_product_signals_product_id", "product_signals", ["product_id"]),
    ("ix_product_signal_evidences_signal_id", "product_signal_evidences", ["signal_id"]),
    ("ix_evidences_event_id", "evidences", ["event_id"]),
    ("ix_bot_deliveries_target_id", "bot_deliveries", ["target_id"]),
)

# 兼容早期迁移库中的历史索引别名（仅在真实存在时删除，离线 SQL 输出使用 baseline 规范名）。
_LEGACY_REDUNDANT_ALIASES = (
    ("ix_signal_evidences_signal_id", "product_signal_evidences"),
)

_NEW_INDEXES = (
    ("ix_content_reviews_news_state", "content_reviews", ["news_newsworthy", "relevant", "promotional", "violation"]),
    ("ix_raw_contents_plat_type_collected", "raw_contents", ["platform", "content_type", "collected_at"]),
    ("ix_bot_deliveries_status_updated", "bot_deliveries", ["status", "updated_at", "id"]),
    (
        "ix_bot_deliveries_target_status_kind_created",
        "bot_deliveries",
        ["target_id", "status", "kind", "created_at"],
    ),
    (
        "ix_bot_deliveries_target_status_updated",
        "bot_deliveries",
        ["target_id", "status", "updated_at", "id"],
    ),
)


def _backfill_content_reviews(conn) -> None:
    reviews = sa.table(
        "content_reviews",
        sa.column("raw_content_id", sa.Integer()),
        sa.column("news", sa.JSON()),
        sa.column("news_newsworthy", sa.Boolean()),
        sa.column("news_content_hash", sa.String(64)),
        sa.column("news_content_version", sa.Integer()),
    )
    rows = conn.execute(
        sa.select(reviews.c.raw_content_id, reviews.c.news).where(reviews.c.news.is_not(None))
    ).fetchall()
    updates = []
    for raw_content_id, raw_news in rows:
        if isinstance(raw_news, str):
            try:
                raw_news = json.loads(raw_news)
            except ValueError:
                raw_news = None
        newsworthy, content_hash, content_version = extract_review_news_fields(raw_news)
        if newsworthy is None and content_hash is None and content_version is None:
            continue
        updates.append(
            {
                "rid": raw_content_id,
                "news_newsworthy": newsworthy,
                "news_content_hash": content_hash,
                "news_content_version": content_version,
            }
        )
    if updates:
        stmt = (
            reviews.update()
            .where(reviews.c.raw_content_id == sa.bindparam("rid"))
            .values(
                news_newsworthy=sa.bindparam("news_newsworthy"),
                news_content_hash=sa.bindparam("news_content_hash"),
                news_content_version=sa.bindparam("news_content_version"),
            )
        )
        for i in range(0, len(updates), 500):
            conn.execute(stmt, updates[i : i + 500])


def _inspector():
    return None if op.get_context().as_sql else sa.inspect(op.get_bind())


def _has_column(inspector, table_name: str, column_name: str, *, default: bool = False) -> bool:
    if inspector is None:
        return default
    return any(col["name"] == column_name for col in inspector.get_columns(table_name))


def _has_index(inspector, table_name: str, index_name: str, *, default: bool = False) -> bool:
    if inspector is None:
        return default
    return any(idx["name"] == index_name for idx in inspector.get_indexes(table_name))


def upgrade() -> None:
    inspector = _inspector()
    missing_cols = [
        sa.Column(name, col_type, nullable=True)
        for name, col_type in (
            ("news_newsworthy", sa.Boolean()),
            ("news_content_hash", sa.String(64)),
            ("news_content_version", sa.Integer()),
        )
        if not _has_column(inspector, "content_reviews", name, default=False)
    ]
    if missing_cols:
        with op.batch_alter_table("content_reviews") as batch:
            for col in missing_cols:
                batch.add_column(col)

    if inspector is not None:
        _backfill_content_reviews(op.get_bind())
        inspector = _inspector()

    for name, table_name, columns in _NEW_INDEXES:
        if not _has_index(inspector, table_name, name, default=False):
            op.create_index(name, table_name, columns)

    for name, table_name, _columns in _REDUNDANT_INDEXES:
        if _has_index(inspector, table_name, name, default=True):
            op.drop_index(name, table_name=table_name)
    for name, table_name in _LEGACY_REDUNDANT_ALIASES:
        if _has_index(inspector, table_name, name, default=False):
            op.drop_index(name, table_name=table_name)


def downgrade() -> None:
    inspector = _inspector()
    for name, table_name, columns in _REDUNDANT_INDEXES:
        if not _has_index(inspector, table_name, name, default=False):
            op.create_index(name, table_name, columns)

    for name, table_name, _columns in _NEW_INDEXES:
        if _has_index(inspector, table_name, name, default=True):
            op.drop_index(name, table_name=table_name)

    existing_cols = [
        name
        for name in ("news_content_version", "news_content_hash", "news_newsworthy")
        if _has_column(inspector, "content_reviews", name, default=True)
    ]
    if existing_cols:
        with op.batch_alter_table("content_reviews") as batch:
            for name in existing_cols:
                batch.drop_column(name)
