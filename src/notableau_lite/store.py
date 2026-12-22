from __future__ import annotations

import csv
import io
import json
import sqlite3
import tempfile
import threading
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import duckdb
from openpyxl import load_workbook

from notableau_lite.sql_guard import sanitize_table_name, validate_readonly_sql

META_SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS table_notes (
    table_name TEXT PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    source_filename TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id INTEGER NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    sql_query TEXT NOT NULL DEFAULT '',
    chart_json TEXT,
    columns_json TEXT,
    rows_json TEXT,
    row_count INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id, id ASC);
"""


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _json_safe(val: Any) -> Any:
    if val is None or isinstance(val, (bool, int, float, str)):
        return val
    if isinstance(val, (datetime, date)):
        return val.isoformat()
    if isinstance(val, Decimal):
        return float(val)
    if isinstance(val, bytes):
        return val.decode("utf-8", errors="replace")
    return str(val)


class AnalyticsStore:
    """Persistent DuckDB analytics warehouse + SQLite metadata/chat store."""

    def __init__(self, duckdb_path: Path, meta_db_path: Path, *, max_query_rows: int = 5000) -> None:
        self.duckdb_path = duckdb_path
        self.meta_db_path = meta_db_path
        self.max_query_rows = max_query_rows
        self._duck_lock = threading.Lock()

    def init(self) -> None:
        self.duckdb_path.parent.mkdir(parents=True, exist_ok=True)
        self.meta_db_path.parent.mkdir(parents=True, exist_ok=True)

        with sqlite3.connect(self.meta_db_path) as conn:
            conn.executescript(META_SCHEMA_SQL)
            conn.commit()

        with self._duck_lock:
            con = duckdb.connect(str(self.duckdb_path))
            con.close()

    # ---------------- DuckDB Ingestion ----------------

    def ingest_file(
        self,
        *,
        filename: str,
        raw_bytes: bytes,
        table_name: str | None = None,
        description: str = "",
    ) -> dict[str, Any]:
        ext = Path(filename).suffix.lower()
        if ext not in {".csv", ".tsv", ".txt", ".parquet", ".json", ".ndjson", ".jsonl", ".xlsx"}:
            raise ValueError(f"Unsupported file format '{ext}'. Supported: CSV, TSV, XLSX, Parquet, JSON/NDJSON.")

        target_table = sanitize_table_name(table_name or filename)

        if ext == ".xlsx":
            csv_bytes = self._xlsx_to_csv_bytes(raw_bytes)
            self._load_duckdb_from_temp(target_table, ".csv", csv_bytes)
        else:
            self._load_duckdb_from_temp(target_table, ext, raw_bytes)

        self.set_table_note(target_table, description=description, source_filename=filename)
        return self.get_table_profile(target_table)

    def ingest_pasted_csv(
        self,
        *,
        table_name: str,
        csv_text: str,
        description: str = "",
    ) -> dict[str, Any]:
        text = (csv_text or "").strip()
        if not text:
            raise ValueError("Pasted data is empty.")
        target_table = sanitize_table_name(table_name)
        self._load_duckdb_from_temp(target_table, ".csv", text.encode("utf-8"))
        self.set_table_note(target_table, description=description, source_filename="pasted.csv")
        return self.get_table_profile(target_table)

    def _xlsx_to_csv_bytes(self, raw_bytes: bytes) -> bytes:
        wb = load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
        ws = wb.active
        if ws is None:
            raise ValueError("Excel workbook has no active sheet.")
        buf = io.StringIO()
        writer = csv.writer(buf)
        rows_written = 0
        for row in ws.iter_rows(values_only=True):
            if all(cell is None or str(cell).strip() == "" for cell in row):
                continue
            writer.writerow(["" if cell is None else _json_safe(cell) for cell in row])
            rows_written += 1
        wb.close()
        if rows_written < 2:
            raise ValueError("Excel sheet must contain a header row and at least one data row.")
        return buf.getvalue().encode("utf-8")

    def _load_duckdb_from_temp(self, table_name: str, ext: str, raw_bytes: bytes) -> None:
        safe_tbl = sanitize_table_name(table_name)
        with tempfile.NamedTemporaryFile(suffix=ext, delete=True) as tmp:
            tmp.write(raw_bytes)
            tmp.flush()
            path_lit = tmp.name.replace("'", "''")

            if ext == ".parquet":
                reader = f"read_parquet('{path_lit}')"
            elif ext in {".json", ".ndjson", ".jsonl"}:
                reader = f"read_json_auto('{path_lit}')"
            else:
                reader = f"read_csv_auto('{path_lit}', header=true, normalize_names=true)"

            with self._duck_lock:
                con = duckdb.connect(str(self.duckdb_path))
                try:
                    con.execute(f'CREATE OR REPLACE TABLE "{safe_tbl}" AS SELECT * FROM {reader}')
                finally:
                    con.close()

    def delete_table(self, table_name: str) -> bool:
        safe_tbl = sanitize_table_name(table_name)
        with self._duck_lock:
            con = duckdb.connect(str(self.duckdb_path))
            try:
                existing = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
                if safe_tbl not in existing:
                    return False
                con.execute(f'DROP TABLE "{safe_tbl}"')
            finally:
                con.close()
        with sqlite3.connect(self.meta_db_path) as conn:
            conn.execute("DELETE FROM table_notes WHERE table_name = ?", (safe_tbl,))
            conn.commit()
        return True

    # ---------------- Schema & Profiling ----------------

    def set_table_note(self, table_name: str, *, description: str, source_filename: str | None = None) -> None:
        safe_tbl = sanitize_table_name(table_name)
        now = _utc_now()
        with sqlite3.connect(self.meta_db_path) as conn:
            if source_filename is None:
                row = conn.execute(
                    "SELECT source_filename FROM table_notes WHERE table_name = ?", (safe_tbl,)
                ).fetchone()
                source_filename = row[0] if row else ""
            conn.execute(
                """
                INSERT INTO table_notes (table_name, description, source_filename, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(table_name) DO UPDATE SET
                    description = excluded.description,
                    source_filename = excluded.source_filename,
                    updated_at = excluded.updated_at
                """,
                (safe_tbl, description.strip(), source_filename, now),
            )
            conn.commit()

    def _get_notes_map(self) -> dict[str, dict[str, str]]:
        with sqlite3.connect(self.meta_db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT table_name, description, source_filename FROM table_notes").fetchall()
        return {
            r["table_name"]: {
                "description": r["description"],
                "source_filename": r["source_filename"],
            }
            for r in rows
        }

    def list_tables(self) -> list[dict[str, Any]]:
        notes = self._get_notes_map()
        with self._duck_lock:
            con = duckdb.connect(str(self.duckdb_path), read_only=True)
            try:
                con.execute("SET enable_external_access = false")
                names = [r[0] for r in con.execute("SHOW TABLES").fetchall()]
                profiles = [self._profile_in_conn(con, name, notes.get(name, {})) for name in sorted(names)]
            finally:
                con.close()
        return profiles

    def get_table_profile(self, table_name: str) -> dict[str, Any]:
        safe_tbl = sanitize_table_name(table_name)
        notes = self._get_notes_map()
        with self._duck_lock:
            con = duckdb.connect(str(self.duckdb_path), read_only=True)
            try:
                con.execute("SET enable_external_access = false")
                return self._profile_in_conn(con, safe_tbl, notes.get(safe_tbl, {}))
            finally:
                con.close()

    def _profile_in_conn(
        self,
        con: duckdb.DuckDBPyConnection,
        table_name: str,
        note_meta: dict[str, str],
    ) -> dict[str, Any]:
        row_count = int(con.execute(f'SELECT COUNT(*) FROM "{table_name}"').fetchone()[0])
        desc_rows = con.execute(f'DESCRIBE "{table_name}"').fetchall()
        columns: list[dict[str, Any]] = []
        for col_name, col_type, *_ in desc_rows:
            sample_rows = con.execute(
                f'SELECT DISTINCT "{col_name}" FROM "{table_name}" WHERE "{col_name}" IS NOT NULL LIMIT 5'
            ).fetchall()
            samples = [_json_safe(r[0]) for r in sample_rows]
            columns.append(
                {
                    "name": col_name,
                    "type": col_type,
                    "samples": samples,
                }
            )
        return {
            "name": table_name,
            "row_count": row_count,
            "columns": columns,
            "description": note_meta.get("description", ""),
            "source_filename": note_meta.get("source_filename", ""),
        }

    def preview_table(self, table_name: str, limit: int = 20) -> dict[str, Any]:
        safe_tbl = sanitize_table_name(table_name)
        safe_limit = max(1, min(int(limit), 100))
        return self.execute_readonly_query(f'SELECT * FROM "{safe_tbl}" LIMIT {safe_limit}')

    # ---------------- Sandboxed Read-Only SQL Execution ----------------

    def execute_readonly_query(self, sql: str) -> dict[str, Any]:
        validated_sql = validate_readonly_sql(sql)
        with self._duck_lock:
            con = duckdb.connect(str(self.duckdb_path), read_only=True)
            try:
                con.execute("SET enable_external_access = false")
                cur = con.execute(validated_sql)
                columns = [desc[0] for desc in (cur.description or [])]
                fetched = cur.fetchmany(self.max_query_rows + 1)
                truncated = len(fetched) > self.max_query_rows
                if truncated:
                    fetched = fetched[: self.max_query_rows]
                rows = [[_json_safe(v) for v in row] for row in fetched]
            finally:
                con.close()

        return {
            "sql": validated_sql,
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "truncated": truncated,
        }

    # ---------------- Chat Sessions & Messages ----------------

    def create_session(self, title: str = "New analysis") -> int:
        now = _utc_now()
        with sqlite3.connect(self.meta_db_path) as conn:
            cur = conn.execute(
                "INSERT INTO sessions (title, created_at, updated_at) VALUES (?, ?, ?)",
                (title.strip() or "New analysis", now, now),
            )
            conn.commit()
            assert cur.lastrowid is not None
            return cur.lastrowid

    def list_sessions(self, limit: int = 25) -> list[dict[str, Any]]:
        with sqlite3.connect(self.meta_db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT id, title, created_at, updated_at FROM sessions ORDER BY updated_at DESC, id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]

    def update_session_title(self, session_id: int, title: str) -> None:
        with sqlite3.connect(self.meta_db_path) as conn:
            conn.execute(
                "UPDATE sessions SET title = ?, updated_at = ? WHERE id = ?",
                (title.strip()[:80], _utc_now(), session_id),
            )
            conn.commit()

    def delete_session(self, session_id: int) -> bool:
        with sqlite3.connect(self.meta_db_path) as conn:
            cur = conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))
            conn.commit()
            return cur.rowcount > 0

    def add_message(
        self,
        *,
        session_id: int,
        role: str,
        content: str,
        sql_query: str = "",
        chart: dict[str, Any] | None = None,
        columns: list[str] | None = None,
        rows: list[list[Any]] | None = None,
        row_count: int = 0,
        error: str | None = None,
        usage: dict[str, int] | None = None,
    ) -> int:
        now = _utc_now()
        u = usage or {}
        # Store at most 200 preview rows in chat history DB to keep SQLite compact
        stored_rows = (rows or [])[:200]
        with sqlite3.connect(self.meta_db_path) as conn:
            cur = conn.execute(
                """
                INSERT INTO messages
                    (session_id, role, content, sql_query, chart_json, columns_json, rows_json,
                     row_count, error, prompt_tokens, completion_tokens, total_tokens, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    session_id,
                    role,
                    content,
                    sql_query,
                    json.dumps(chart, ensure_ascii=False) if chart is not None else None,
                    json.dumps(columns, ensure_ascii=False) if columns is not None else None,
                    json.dumps(stored_rows, ensure_ascii=False) if rows is not None else None,
                    row_count,
                    error,
                    int(u.get("prompt_tokens", 0)),
                    int(u.get("completion_tokens", 0)),
                    int(u.get("total_tokens", 0)),
                    now,
                ),
            )
            conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, session_id))
            conn.commit()
            assert cur.lastrowid is not None
            return cur.lastrowid

    def get_session_messages(self, session_id: int) -> list[dict[str, Any]]:
        with sqlite3.connect(self.meta_db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM messages WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["chart"] = json.loads(d.pop("chart_json")) if d["chart_json"] else None
            d["columns"] = json.loads(d.pop("columns_json")) if d["columns_json"] else []
            d["rows"] = json.loads(d.pop("rows_json")) if d["rows_json"] else []
            out.append(d)
        return out
