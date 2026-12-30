"""将当前分类与版本指针一起维护，避免内容库总数查询逐行读取正文表。"""

from alembic import op
import sqlalchemy as sa

revision = "0075"
down_revision = "0074"
branch_labels = None
depends_on = None

_INDEX = "ix_raw_contents_feed_filter"


def upgrade() -> None:
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    if not inspector or "latest_category" not in {c["name"] for c in inspector.get_columns("raw_contents")}:
        op.add_column("raw_contents", sa.Column("latest_category", sa.String(32), nullable=True))
    if not inspector or _INDEX not in {i["name"] for i in inspector.get_indexes("raw_contents")}:
        op.execute(
            "UPDATE raw_contents SET latest_category = "
            "(SELECT category FROM content_versions WHERE id = raw_contents.latest_version_id)"
        )
        op.create_index(_INDEX, "raw_contents", [
            "community", "hidden", "raw_only", "collected_at", "latest_category", "latest_version_id",
        ])


def downgrade() -> None:
    op.drop_index(_INDEX, table_name="raw_contents")
    with op.batch_alter_table("raw_contents") as batch:
        batch.drop_column("latest_category")
