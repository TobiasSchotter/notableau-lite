from __future__ import annotations

import re

import sqlglot
from sqlglot import exp

TABLE_NAME_RE = re.compile(r"[^a-z0-9_]+")

ALLOWED_ROOT_TYPES = (exp.Select, exp.Union, exp.Intersect, exp.Except)

FORBIDDEN_NODE_TYPES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Drop,
    exp.Create,
    exp.Alter,
    exp.Copy,
    exp.Command,
    exp.Pragma,
    exp.Attach,
    exp.Detach,
    exp.Merge,
    exp.TruncateTable,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Set,
    exp.Use,
    exp.Grant,
    exp.Revoke,
)

FORBIDDEN_FUNCTIONS = {
    "read_csv",
    "read_csv_auto",
    "read_parquet",
    "read_json",
    "read_json_auto",
    "read_ndjson",
    "read_ndjson_auto",
    "read_text",
    "read_blob",
    "parquet_scan",
    "csv_scan",
    "glob",
    "ls",
    "duckdb_secrets",
    "which_secret",
    "pragma_database_list",
    "sqlite_attach",
    "sqlite_scan",
    "postgres_attach",
    "postgres_scan",
    "mysql_attach",
    "iceberg_scan",
    "delta_scan",
    "getenv",
    "current_setting",
}


class UnsafeSQLError(ValueError):
    """Raised when generated SQL violates read-only sandbox rules."""


def sanitize_table_name(raw_name: str) -> str:
    stem = raw_name.strip().lower()
    if "." in stem:
        stem = stem.rsplit(".", 1)[0]
    cleaned = TABLE_NAME_RE.sub("_", stem).strip("_")
    if not cleaned:
        cleaned = "dataset"
    if cleaned[0].isdigit():
        cleaned = f"t_{cleaned}"
    return cleaned[:60]


def validate_readonly_sql(sql: str) -> str:
    cleaned = (sql or "").strip().rstrip(";").strip()
    if not cleaned:
        raise UnsafeSQLError("SQL query is empty.")

    try:
        statements = sqlglot.parse(cleaned, read="duckdb")
    except sqlglot.errors.ParseError as exc:
        raise UnsafeSQLError(f"SQL parse error: {exc}") from exc

    statements = [s for s in statements if s is not None]
    if len(statements) != 1:
        raise UnsafeSQLError("Exactly one SQL statement is allowed.")

    root = statements[0]
    if not isinstance(root, ALLOWED_ROOT_TYPES):
        raise UnsafeSQLError(f"Only SELECT queries are allowed (got {type(root).__name__}).")

    for node in root.walk():
        if isinstance(node, FORBIDDEN_NODE_TYPES):
            raise UnsafeSQLError(f"Forbidden SQL operation: {type(node).__name__}")
        if isinstance(node, exp.Anonymous):
            fn_name = (node.name or "").lower()
            if fn_name in FORBIDDEN_FUNCTIONS or fn_name.startswith("read_"):
                raise UnsafeSQLError(f"Forbidden SQL function: {fn_name}")
        elif isinstance(node, exp.Func):
            fn_name = (node.sql_name() or "").lower()
            if fn_name in FORBIDDEN_FUNCTIONS or fn_name.startswith("read_"):
                raise UnsafeSQLError(f"Forbidden SQL function: {fn_name}")

    return cleaned
