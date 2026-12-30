"""记录人工可见性并为实质修订建立可重算的索引。"""

from alembic import op
import sqlalchemy as sa

from app.services.revision_index import backfill_revision_index

revision = "0074"
down_revision = "0073"
branch_labels = None
depends_on = None

_INDEX = "ix_raw_contents_last_revision_at"


def upgrade() -> None:
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    existing = {c["name"] for c in inspector.get_columns("raw_contents")} if inspector else set()
    columns = (
        sa.Column("raw_only", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("manual_hidden", sa.Boolean(), nullable=True),
        sa.Column("revision_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("has_source_revision", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("last_revision_at", sa.DateTime(), nullable=True),
    )
    with op.batch_alter_table("raw_contents") as batch:
        for column in columns:
            if column.name not in existing:
                batch.add_column(column)
    if inspector:
        backfill_revision_index(op.get_bind())
    if not inspector or _INDEX not in {i["name"] for i in inspector.get_indexes("raw_contents")}:
        op.create_index(_INDEX, "raw_contents", ["last_revision_at"])


def downgrade() -> None:
    # 旧版只有 hidden 一个开关，回退时避免仅原文可见的待审稿流入常规列表。
    op.execute(sa.text("UPDATE raw_contents SET hidden = 1 WHERE raw_only = 1"))
    op.drop_index(_INDEX, table_name="raw_contents")
    with op.batch_alter_table("raw_contents") as batch:
        for name in ("last_revision_at", "has_source_revision", "revision_count", "manual_hidden", "raw_only"):
            batch.drop_column(name)
