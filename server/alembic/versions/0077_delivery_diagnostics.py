"""记录投递领取和人工确认时间，支持按日期检索。"""

from alembic import op
import sqlalchemy as sa

revision = "0077"
down_revision = "0076"
branch_labels = None
depends_on = None

_TABLE = "bot_deliveries"
_INDEX = "ix_bot_deliveries_created_at"


def upgrade() -> None:
    inspector = None if op.get_context().as_sql else sa.inspect(op.get_bind())
    columns = {c["name"] for c in inspector.get_columns(_TABLE)} if inspector else set()
    for name in ("claimed_at", "confirmed_at"):
        if name not in columns:
            op.add_column(_TABLE, sa.Column(name, sa.DateTime(), nullable=True))
    if not inspector or _INDEX not in {idx["name"] for idx in inspector.get_indexes(_TABLE)}:
        op.create_index(_INDEX, _TABLE, ["created_at"])


def downgrade() -> None:
    op.drop_index(_INDEX, table_name=_TABLE)
    with op.batch_alter_table(_TABLE) as batch:
        batch.drop_column("confirmed_at")
        batch.drop_column("claimed_at")
