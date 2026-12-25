# notableau-lite — Project Memory & Conventions

## Architecture
- **Stack:** Python 3.12, FastAPI, `uv`, DuckDB (analytics warehouse), SQLite (metadata + chat history), `sqlglot`, `openpyxl`, Plotly.js + Tailwind split-pane UI.
- **SQL Security (`src/notableau_lite/sql_guard.py` + `store.py`):** All LLM-generated queries pass `sqlglot` DuckDB AST validation (single SELECT/CTE only, blocks DDL/DML and `read_*`/file/network functions) and execute on a read-only DuckDB connection with `SET enable_external_access = false` and row cap (`MAX_QUERY_ROWS`).
- **Analytics Engine (`src/notableau_lite/engine.py`):** OpenAI-compatible `AsyncOpenAI` client (Hetzner Inference API, reasoning-model friendly), auto-profiles schemas & sample values, supports multi-turn follow-ups and up to `MAX_SQL_RETRIES` self-healing SQL retries, builds IBCS-compliant Plotly figures purely from real query rows (3-line IBCS HTML title block, horizontal bars for structural comparisons, vertical columns/lines for time series, zero-baseline value axes, neutral tonal palette with semantic green/red reserved for variances, dark/light high-contrast `hoverlabel`, `displayModeBar: false` with inline Tableau-style Select/Pan/+/−/Reset/PNG controls + scroll-wheel zoom).
- **Deployment:** Single Docker container bound to `127.0.0.1:8003:8000` (`docker-compose.yml`), non-root user, `mem_limit: 1g`, persistent Docker volume (`notableau_data:/app/data`). Secrets injected at runtime via `scripts/deploy.sh` (`sops exec-env secrets.enc.env`).

## Security & Secrets
- Never read, edit, or commit `.env`, `secrets.enc.env`, or `.sops.yaml`. Keep `.env.example` up to date whenever new environment variables are introduced.
