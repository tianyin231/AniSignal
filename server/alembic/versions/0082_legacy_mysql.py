"""将历史 MySQL 实例的可空列与索引对齐到 0057 基线。"""

from alembic import op
import sqlalchemy as sa

revision = "0082"
down_revision = "0081"
branch_labels = None
depends_on = None


# 仅修复已知差异，不从随应用演进的模型推断生产库变更。
_COLUMNS = {
    "ai_usage": "created_at",
    "classification_rules": "created_at updated_at",
    "collect_runs": "started_at",
    "collect_targets": "created_at updated_at co_terms",
    "content_translations": "updated_at",
    "content_versions": "parsed_at",
    "custom_feed_items": "collected_at",
    "custom_feeds": "created_at updated_at",
    "email_codes": "created_at",
    "event_revisions": "created_at",
    "events": "regions first_seen_at last_updated_at created_at facts",
    "evidences": "created_at",
    "merch_scans": "result",
    "metric_snapshots": "captured_at",
    "product_candidates": "details",
    "products": "skus watch_terms created_at updated_at stage_hint_evidence_ids discovery",
    "raw_contents": "collected_at last_seen_at matched_keywords",
    "site_settings": "updated_at",
    "sources": "first_seen_at last_seen_at",
    "user_keywords": "created_at",
    "user_sessions": "created_at last_seen_at",
    "users": "created_at",
}
_ARRAYS = {"co_terms", "regions", "facts", "skus", "watch_terms", "stage_hint_evidence_ids", "matched_keywords"}
_OBJECTS = {"result", "details", "discovery"}
_INDEXES = (
    ("custom_feed_items", "feed_id", None),
    ("product_signal_evidences", "raw_content_id", "ix_signal_evidences_raw_content_id"),
    ("product_signal_revisions", "signal_id", "ix_signal_revisions_signal_id"),
)
_NGRAM = {
    "content_translations": ("ft_content_translations_text", ["text"], "raw_content_id"),
    "content_versions": ("ft_content_versions_title_text", ["title", "text"], "id"),
    "events": ("ft_events_title_summary", ["title", "summary"], "id"),
}
_PENDING = "_restore_0082_ngram"


def _preflight(bind):
    rows = bind.exec_driver_sql(
        "SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, COLUMN_DEFAULT, EXTRA, COLUMN_COMMENT "
        "FROM information_schema.COLUMNS WHERE TABLE_SCHEMA = DATABASE() AND IS_NULLABLE = 'YES'"
    )
    nullable = {(table, col): (kind, default, extra, comment) for table, col, kind, default, extra, comment in rows}
    changes = {}
    for table, names in _COLUMNS.items():
        for col in names.split():
            if (table, col) not in nullable:
                continue
            kind = "json" if col in _ARRAYS or col in _OBJECTS else "datetime"
            if nullable[table, col] != (kind, None, "", ""):
                raise RuntimeError(f"{table}.{col} 定义与历史基线不符，停止迁移以保留自定义属性")
            if kind == "datetime" and bind.exec_driver_sql(
                f"SELECT 1 FROM {table} WHERE {col} IS NULL LIMIT 1"
            ).first():
                raise RuntimeError(f"请先根据原始记录补齐 {table}.{col} 中的空时间")
            changes.setdefault(table, {})[col] = kind
    if changes and not {"STRICT_TRANS_TABLES", "STRICT_ALL_TABLES"}.intersection(
        bind.exec_driver_sql("SELECT @@SESSION.sql_mode").scalar_one().split(",")
    ):
        raise RuntimeError("修复历史可空列需要启用 MySQL 严格模式")
    return changes


def _index_changes(inspector):
    for table, col, old in _INDEXES:
        indexes = {i["name"]: i for i in inspector.get_indexes(table)}
        name = f"ix_{table}_{col}"
        for key in (old, name):
            if key in indexes and (indexes[key]["column_names"] != [col] or indexes[key]["unique"]):
                raise RuntimeError(f"{table}.{key} 与预期索引不同，请先核对")
        if name not in indexes:
            if old in indexes:
                yield f"ALTER TABLE {table} RENAME INDEX {old} TO {name}"
            else:
                yield f"CREATE INDEX {name} ON {table} ({col})"


def _alter(inspector, table, columns):
    actions = [f"MODIFY COLUMN {col} {kind} NOT NULL" for col, kind in columns.items()]
    restore = None
    if table in _NGRAM:
        name, fields, pk = _NGRAM[table]
        indexes = inspector.get_indexes(table)
        fulltext = [i for i in indexes if i.get("type") == "FULLTEXT"]
        pending = next((i for i in indexes if i["name"] == _PENDING), None)
        # MySQL 不支持带全文索引原地收紧空值。第一条原子 DDL 暂用主键上的普通索引标记中断点，
        # 第二条原子 DDL 批量恢复 ngram 并移除标记。原先未启用分词的实例保持原状。
        if pending:
            if fulltext or actions or pending["unique"] or pending["column_names"] != [pk]:
                raise RuntimeError(f"{table} 的全文索引恢复标记异常")
        elif actions and fulltext:
            if not (len(fulltext) == 1 and fulltext[0]["name"] == name and fulltext[0]["column_names"] == fields
                    and fulltext[0].get("dialect_options", {}).get("mysql_with_parser") == "ngram"):
                raise RuntimeError(f"{table} 存在自定义全文索引，停止迁移以保留原设置")
            actions.extend([f"DROP INDEX {name}", f"ADD INDEX {_PENDING} ({pk})"])
        if pending or (actions and fulltext):
            restore = (f"ALTER TABLE {table} DROP INDEX {_PENDING}, "
                       f"ADD FULLTEXT INDEX {name} ({', '.join(fields)}) WITH PARSER ngram, ALGORITHM=INPLACE")
    if actions:
        yield f"ALTER TABLE {table} {', '.join(actions)}, ALGORITHM=INPLACE"
    if restore:
        yield restore


def upgrade() -> None:
    bind = op.get_bind()
    if op.get_context().as_sql or bind.dialect.name != "mysql" or bind.dialect.is_mariadb:
        return
    changes = _preflight(bind)
    inspector = sa.inspect(bind)
    # 先校验全部变更，再执行隐式提交的 MySQL DDL。
    indexes = list(_index_changes(inspector))
    for table in _NGRAM:
        changes.setdefault(table, {})
    alters = {table: list(_alter(inspector, table, cols)) for table, cols in changes.items()}
    for table, columns in changes.items():
        for col, kind in columns.items():
            if kind == "json":
                default = "JSON_ARRAY()" if col in _ARRAYS else "JSON_OBJECT()"
                op.execute(f"UPDATE {table} SET {col} = {default} WHERE {col} IS NULL")
        for statement in alters[table]:
            op.execute(statement)
    for statement in indexes:
        op.execute(statement)


def downgrade() -> None:
    # 0081 的标准结构同样要求非空和上述索引，不重新引入旧库偏差。
    pass
