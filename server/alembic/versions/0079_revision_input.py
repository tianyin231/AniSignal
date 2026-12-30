"""保存本次实质变更对应的原始输入，首版仍使用 raw_contents.raw_json。"""

from alembic import op
import sqlalchemy as sa

revision = "0079"
down_revision = "0078"
branch_labels = None
depends_on = None


_FT = "ft_content_versions_title_text"
_PENDING = "_source_json_0079_ngram"


def _has_managed_ngram(inspector) -> bool:
    dialect = inspector.bind.dialect
    if dialect.name != "mysql" or dialect.is_mariadb or dialect.server_version_info < (8, 4):
        return False
    fulltext = [i for i in inspector.get_indexes("content_versions") if i.get("type") == "FULLTEXT"]
    return (
        len(fulltext) == 1
        and fulltext[0]["name"] == _FT
        and fulltext[0]["column_names"] == ["title", "text"]
        and fulltext[0].get("dialect_options", {}).get("mysql_with_parser") == "ngram"
    )


def upgrade() -> None:
    if not op.get_context().as_sql:
        inspector = sa.inspect(op.get_bind())
        names = {c["name"] for c in inspector.get_columns("content_versions")}
        if "source_json" in names:
            return
        # 带全文索引的表直接加列会逐行复制、分词。两条原子 DDL 分开重建表和批量建索引。
        # 中间列名记录中断点，索引恢复和列改名同时成功后才视为完成。
        if _PENDING in names or _has_managed_ngram(inspector):
            if _PENDING not in names:
                op.execute(
                    f"ALTER TABLE content_versions DROP INDEX {_FT}, "
                    f"ADD COLUMN {_PENDING} JSON NULL, ALGORITHM=INPLACE"
                )
            op.execute(
                f"ALTER TABLE content_versions RENAME COLUMN {_PENDING} TO source_json, "
                f"ADD FULLTEXT INDEX {_FT} (title, text) WITH PARSER ngram, ALGORITHM=INPLACE"
            )
            return
    op.add_column("content_versions", sa.Column("source_json", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("content_versions") as batch:
        batch.drop_column("source_json")
