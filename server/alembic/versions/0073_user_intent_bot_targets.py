"""Add bot_target_ids column to user_intents for per-intent QQ Bot session push routing.

Revision ID: 0073
Revises: 0072
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0073"
down_revision: Union[str, None] = "0072"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _inspector():
    return None if op.get_context().as_sql else sa.inspect(op.get_bind())


def _has_column(inspector, table_name: str, column_name: str, *, default: bool = False) -> bool:
    if inspector is None:
        return default
    return any(col["name"] == column_name for col in inspector.get_columns(table_name))


def upgrade() -> None:
    inspector = _inspector()
    if not _has_column(inspector, "user_intents", "bot_target_ids", default=False):
        with op.batch_alter_table("user_intents") as batch:
            batch.add_column(sa.Column("bot_target_ids", sa.JSON(), nullable=True))


def downgrade() -> None:
    inspector = _inspector()
    if _has_column(inspector, "user_intents", "bot_target_ids", default=True):
        with op.batch_alter_table("user_intents") as batch:
            batch.drop_column("bot_target_ids")
