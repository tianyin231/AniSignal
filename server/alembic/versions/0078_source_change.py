"""区分最近一次成功检查与实际收录变化。"""

from alembic import op
import sqlalchemy as sa

revision = "0078"
down_revision = "0077"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    if not inspector or "last_change_at" not in {c["name"] for c in inspector.get_columns("collect_targets")}:
        op.add_column("collect_targets", sa.Column("last_change_at", sa.DateTime(), nullable=True))
    # 已清理的明细不猜测具体时刻，尤其不能把一次空检查当成新内容。
    op.execute("""
UPDATE collect_targets SET last_change_at = (
    SELECT MAX(COALESCE(finished_at, started_at)) FROM collect_runs
    WHERE target_id = collect_targets.id AND status IN ('success', 'partial')
      AND (items_new > 0 OR items_updated > 0)
) WHERE last_success_at IS NOT NULL AND last_change_at IS NULL
""")


def downgrade() -> None:
    with op.batch_alter_table("collect_targets") as batch:
        batch.drop_column("last_change_at")
