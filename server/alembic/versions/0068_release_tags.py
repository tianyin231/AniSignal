"""Index release numbers independently of content revision numbers."""

from alembic import op
import sqlalchemy as sa

from app.release_tags import backfill_release_tags

revision = "0068"
down_revision = "0067"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("content_versions", sa.Column("release_tag", sa.String(16), nullable=True))
    if not op.get_context().as_sql:
        backfill_release_tags(op.get_bind())
    op.create_index("ix_content_versions_release_tag", "content_versions", ["release_tag"])


def downgrade() -> None:
    op.drop_index("ix_content_versions_release_tag", table_name="content_versions")
    with op.batch_alter_table("content_versions") as batch:
        batch.drop_column("release_tag")
