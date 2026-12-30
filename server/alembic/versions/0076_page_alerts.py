"""持久化个人网页变更摘要、提醒判定和解析进度。"""

from alembic import op
import sqlalchemy as sa

revision = "0076"
down_revision = "0075"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    for table, columns in (
        ("custom_feeds", (sa.Column("page_cursor", sa.String(64)), sa.Column("rule_error", sa.String(160)))),
        ("custom_feed_items", (
            sa.Column("notify_eligible", sa.Boolean(), nullable=False, server_default="1"),
            sa.Column("change_detail", sa.JSON()),
        )),
    ):
        existing = {c["name"] for c in inspector.get_columns(table)} if inspector else set()
        for column in columns:
            if column.name not in existing:
                op.add_column(table, column)
    # MySQL 的加列与回填可能分开提交，重跑时仍需排除已存在的初始快照。
    op.execute("UPDATE custom_feed_items SET notify_eligible = 0 "
               "WHERE platform = 'web_page' AND external_id LIKE 'pw:%:init:%' AND notify_eligible = 1")


def downgrade() -> None:
    with op.batch_alter_table("custom_feed_items") as batch:
        batch.drop_column("change_detail")
        batch.drop_column("notify_eligible")
    with op.batch_alter_table("custom_feeds") as batch:
        batch.drop_column("rule_error")
        batch.drop_column("page_cursor")
