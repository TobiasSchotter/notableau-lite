# notableau-lite

Open-source, self-hosted Chat-to-SQL-to-Chart analytics powered by **DuckDB**, **FastAPI**, **Plotly.js**, and any OpenAI-compatible LLM (such as Hetzner Inference API).

## Features
- **Easy Data Ingestion:** Drag-and-drop **CSV, TSV, Excel (`.xlsx`), Parquet, JSON/NDJSON**, paste CSV directly, or load 1-click sample datasets (`support_tickets` and `customers` + `orders`).
- **Effortless Table Referencing:** Schema explorer with row counts, column types, 20-row previews, editable AI table notes, and click-to-insert `@table` chips.
- **Safe, Real-Data Charting:** Strict `sqlglot` SELECT-only validation + read-only DuckDB sandbox (`SET enable_external_access = false`), self-healing SQL retries, interactive Plotly.js charts (line, bar, stacked bar, area, scatter, pie, KPI), SQL inspector, and CSV export.

## Secrets Setup (`sops` + PQ `age`)

```bash
# On your MacBook inside the cloned repo:
cp ../slop-news/.sops.yaml .sops.yaml
cp .env.example secrets.enc.env
sops --encrypt --in-place secrets.enc.env
sops secrets.enc.env   # Fill in LLM_BASE_URL, LLM_API_KEY, LLM_MODEL
git add .sops.yaml secrets.enc.env && git commit -m "Add SOPS config and encrypted secrets" && git push
```

## Running with Docker (on `nbg1`)

With SOPS secrets:
```bash
./scripts/deploy.sh
```

Or in demo preview mode without secrets:
```bash
docker compose up -d --build
```

Access privately from your MacBook via SSH port forwarding:
```bash
ssh -N -L 8003:127.0.0.1:8003 nbg1
# Open http://localhost:8003
```
