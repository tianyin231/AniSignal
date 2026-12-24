"""Add user_intents and user_intent_matches tables for natural-language semantic intent filtering.

Revision ID: 0072
Revises: 0071
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0072"
down_revision: Union[str, None] = "0071"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _inspector(bind: sa.Connection) -> sa.Inspector | None:
    if op.get_context().as_sql:
        return None
    return sa.inspect(bind)


def _has_table(inspector: sa.Inspector | None, table: str, *, default: bool = False) -> bool:
    if inspector is None:
        return default
    return table in inspector.get_table_names()


def _has_index(inspector: sa.Inspector | None, table: str, name: str, *, default: bool = False) -> bool:
    if inspector is None:
        return default
    return any(idx["name"] == name for idx in inspector.get_indexes(table))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = _inspector(bind)

    if not _has_table(inspector, "user_intents"):
        op.create_table(
            "user_intents",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("name", sa.String(length=64), nullable=False),
            sa.Column("prompt", sa.Text(), nullable=False),
            sa.Column("communities", sa.JSON(), nullable=False),
            sa.Column("identity_scope", sa.String(length=16), server_default=sa.text("'all'"), nullable=False),
            sa.Column("sensitivity", sa.String(length=16), server_default=sa.text("'balanced'"), nullable=False),
            sa.Column("compiled_spec", sa.JSON(), nullable=True),
            sa.Column("negative_examples", sa.JSON(), nullable=False),
            sa.Column("enabled", sa.Boolean(), server_default=sa.text("1"), nullable=False),
            sa.Column("push_enabled", sa.Boolean(), server_default=sa.text("1"), nullable=False),
            sa.Column("daily_push_limit", sa.Integer(), server_default=sa.text("5"), nullable=False),
            sa.Column("cursor_content_id", sa.Integer(), nullable=True),
            sa.Column("last_evaluated_at", sa.DateTime(), nullable=True),
            sa.Column("last_matched_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["user_id"],
                ["users.id"],
                name="fk_user_intents_user_id_users",
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id"),
            mysql_charset="utf8mb4",
            mysql_collate="utf8mb4_unicode_ci",
        )
        op.create_index("ix_user_intents_user_id", "user_intents", ["user_id"], unique=False)
        op.create_index("ix_user_intents_user_enabled", "user_intents", ["user_id", "enabled"], unique=False)

    if not _has_table(inspector, "user_intent_matches"):
        op.create_table(
            "user_intent_matches",
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column("intent_id", sa.Integer(), nullable=False),
            sa.Column("user_id", sa.Integer(), nullable=False),
            sa.Column("raw_content_id", sa.Integer(), nullable=False),
            sa.Column("verdict", sa.String(length=16), nullable=False),
            sa.Column("confidence", sa.Integer(), nullable=False),
            sa.Column("reason", sa.String(length=240), nullable=False),
            sa.Column("evidence_quote", sa.String(length=240), nullable=True),
            sa.Column("matched_by", sa.String(length=16), server_default=sa.text("'ai'"), nullable=False),
            sa.Column("dismissed", sa.Boolean(), server_default=sa.text("0"), nullable=False),
            sa.Column("notified_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(
                ["intent_id"],
                ["user_intents.id"],
                name="fk_user_intent_matches_intent_id_user_intents",
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["user_id"],
                ["users.id"],
                name="fk_user_intent_matches_user_id_users",
                ondelete="CASCADE",
            ),
            sa.ForeignKeyConstraint(
                ["raw_content_id"],
                ["raw_contents.id"],
                name="fk_user_intent_matches_raw_content_id_raw_contents",
                ondelete="CASCADE",
            ),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("intent_id", "raw_content_id", name="uq_user_intent_match"),
            mysql_charset="utf8mb4",
            mysql_collate="utf8mb4_unicode_ci",
        )
        op.create_index("ix_user_intent_matches_intent_id", "user_intent_matches", ["intent_id"], unique=False)
        op.create_index("ix_user_intent_matches_user_id", "user_intent_matches", ["user_id"], unique=False)
        op.create_index(
            "ix_user_intent_matches_raw_content_id", "user_intent_matches", ["raw_content_id"], unique=False
        )
        op.create_index(
            "ix_user_intent_matches_user_feed",
            "user_intent_matches",
            ["user_id", "dismissed", "verdict", "created_at"],
            unique=False,
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = _inspector(bind)

    if _has_table(inspector, "user_intent_matches", default=True):
        for idx in (
            "ix_user_intent_matches_user_feed",
            "ix_user_intent_matches_raw_content_id",
            "ix_user_intent_matches_user_id",
            "ix_user_intent_matches_intent_id",
        ):
            if _has_index(inspector, "user_intent_matches", idx, default=True):
                op.drop_index(idx, table_name="user_intent_matches")
        op.drop_table("user_intent_matches")

    if _has_table(inspector, "user_intents", default=True):
        for idx in ("ix_user_intents_user_enabled", "ix_user_intents_user_id"):
            if _has_index(inspector, "user_intents", idx, default=True):
                op.drop_index(idx, table_name="user_intents")
        op.drop_table("user_intents")
