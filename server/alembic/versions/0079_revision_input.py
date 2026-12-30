"""保存本次实质变更对应的原始输入，首版仍使用 raw_contents.raw_json。"""

from alembic import op
import sqlalchemy as sa

revision = "0079"
down_revision = "0078"
branch_labels = None
depends_on = None


def upgrade() -> None:
    if not op.get_context().as_sql:
        columns = sa.inspect(op.get_bind()).get_columns("content_versions")
        if any(c["name"] == "source_json" for c in columns):
            return
    op.add_column("content_versions", sa.Column("source_json", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("content_versions") as batch:
        batch.drop_column("source_json")
