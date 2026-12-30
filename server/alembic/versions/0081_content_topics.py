"""为当前版本的来源话题与 AI 标签建立精确匹配索引。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import VARCHAR

revision = "0081"
down_revision = "0080"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    if not inspector or not inspector.has_table("content_topics"):
        op.create_table(
            "content_topics",
            sa.Column("topic_key", sa.String(192).with_variant(
                VARCHAR(192, charset="utf8mb4", collation="utf8mb4_bin"), "mysql"), primary_key=True),
            sa.Column("raw_content_id", sa.Integer(), sa.ForeignKey(
                "raw_contents.id", name="fk_content_topics_raw", ondelete="CASCADE"), primary_key=True),
        )
    if not inspector or "ix_content_topics_raw" not in {
        idx["name"] for idx in inspector.get_indexes("content_topics")
    }:
        op.create_index("ix_content_topics_raw", "content_topics", ["raw_content_id"])
    if inspector:
        from app.services.topic_index import backfill_topics

        backfill_topics(op.get_bind())


def downgrade() -> None:
    op.drop_table("content_topics")
