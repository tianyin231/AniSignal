"""Promote news_review_key and news_score_version to native ContentReview columns."""

import json

from alembic import op
import sqlalchemy as sa

from app.models.content import extract_review_editorial_fields

revision = "0071"
down_revision = "0070"
branch_labels = None
depends_on = None

_BATCH_SIZE = 500


def _inspector():
    return None if op.get_context().as_sql else sa.inspect(op.get_bind())


def _has_column(inspector, table_name: str, column_name: str, *, default: bool = False) -> bool:
    if inspector is None:
        return default
    return any(col["name"] == column_name for col in inspector.get_columns(table_name))


def _backfill_editorial_columns(conn) -> None:
    reviews = sa.table(
        "content_reviews",
        sa.column("raw_content_id", sa.Integer()),
        sa.column("news", sa.JSON()),
        sa.column("news_review_key", sa.String(64)),
        sa.column("news_score_version", sa.String(64)),
    )
    stmt = (
        reviews.update()
        .where(reviews.c.raw_content_id == sa.bindparam("rid"))
        .values(
            news_review_key=sa.bindparam("news_review_key"),
            news_score_version=sa.bindparam("news_score_version"),
        )
    )
    cursor = 0
    while True:
        rows = conn.execute(
            sa.select(reviews.c.raw_content_id, reviews.c.news)
            .where(reviews.c.raw_content_id > cursor, reviews.c.news.is_not(None))
            .order_by(reviews.c.raw_content_id)
            .limit(_BATCH_SIZE)
        ).fetchall()
        if not rows:
            break
        cursor = rows[-1][0]
        updates = []
        for raw_content_id, raw_news in rows:
            if isinstance(raw_news, str):
                try:
                    raw_news = json.loads(raw_news)
                except ValueError:
                    raw_news = None
            review_key, score_version = extract_review_editorial_fields(raw_news)
            if review_key is None and score_version is None:
                continue
            updates.append(
                {
                    "rid": raw_content_id,
                    "news_review_key": review_key,
                    "news_score_version": score_version,
                }
            )
        if updates:
            conn.execute(stmt, updates)


def upgrade() -> None:
    inspector = _inspector()
    missing_cols = [
        sa.Column(name, sa.String(64), nullable=True)
        for name in ("news_review_key", "news_score_version")
        if not _has_column(inspector, "content_reviews", name, default=False)
    ]
    if missing_cols:
        with op.batch_alter_table("content_reviews") as batch:
            for col in missing_cols:
                batch.add_column(col)

    if inspector is not None:
        _backfill_editorial_columns(op.get_bind())


def downgrade() -> None:
    inspector = _inspector()
    existing_cols = [
        name
        for name in ("news_score_version", "news_review_key")
        if _has_column(inspector, "content_reviews", name, default=True)
    ]
    if existing_cols:
        with op.batch_alter_table("content_reviews") as batch:
            for name in existing_cols:
                batch.drop_column(name)
