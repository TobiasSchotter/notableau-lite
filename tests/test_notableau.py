from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from notableau_lite.config import Settings
from notableau_lite.engine import AnalyticsEngine, ChartPlan, build_plotly_figure
from notableau_lite.main import create_app
from notableau_lite.samples import (
    load_ecommerce_sample,
    load_saas_finance_sample,
    load_support_tickets_sample,
)
from notableau_lite.sql_guard import UnsafeSQLError, sanitize_table_name, validate_readonly_sql
from notableau_lite.store import AnalyticsStore


def test_sanitize_table_name() -> None:
    assert sanitize_table_name("2026 Sales Report.csv") == "t_2026_sales_report"
    assert sanitize_table_name("Support-Tickets.xlsx") == "support_tickets"


def test_sql_guard_allows_select_and_cte_blocks_unsafe() -> None:
    ok = validate_readonly_sql("WITH d AS (SELECT 1 AS x) SELECT x FROM d;")
    assert ok.startswith("WITH d")

    for bad in [
        "DROP TABLE support_tickets",
        "DELETE FROM support_tickets",
        "INSERT INTO support_tickets VALUES (1)",
        "SELECT * FROM read_csv_auto('/etc/passwd')",
        "COPY support_tickets TO '/tmp/out.csv'",
        "SELECT 1; DROP TABLE x",
        "SELECT getenv('LLM_API_KEY')",
    ]:
        with pytest.raises(UnsafeSQLError):
            validate_readonly_sql(bad)


def test_ingest_csv_xlsx_and_samples(tmp_path: Path) -> None:
    store = AnalyticsStore(tmp_path / "nt.duckdb", tmp_path / "meta.db")
    store.init()

    p = store.ingest_pasted_csv(
        table_name="expenses",
        csv_text="day,category,eur\n2026-12-01,food,42.5\n2026-12-02,bike,120.0\n",
        description="Personal expenses",
    )
    assert p["name"] == "expenses"
    assert p["row_count"] == 2
    assert p["description"] == "Personal expenses"

    # Excel ingestion
    wb = Workbook()
    ws = wb.active
    assert ws is not None
    ws.append(["month", "revenue"])
    ws.append(["2026-11", 1000])
    ws.append(["2026-12", 1500])
    buf = io.BytesIO()
    wb.save(buf)

    xp = store.ingest_file(filename="Revenue_2026.xlsx", raw_bytes=buf.getvalue())
    assert xp["name"] == "revenue_2026"
    assert xp["row_count"] == 2

    # Samples
    t_prof = load_support_tickets_sample(store)
    assert t_prof["name"] == "support_tickets"
    assert t_prof["row_count"] > 500

    e_profs = load_ecommerce_sample(store)
    assert {x["name"] for x in e_profs} == {"customers", "products", "orders"}

    f_prof = load_saas_finance_sample(store)
    assert f_prof["name"] == "monthly_financials"
    assert f_prof["row_count"] == 96

    # Join query works in read-only sandbox
    res = store.execute_readonly_query(
        "SELECT c.country, ROUND(SUM(o.revenue_eur), 2) AS total "
        "FROM orders o JOIN customers c ON o.customer_id = c.customer_id "
        "GROUP BY 1 ORDER BY 2 DESC"
    )
    assert res["row_count"] >= 3


def test_build_plotly_figure_grouped_stacked() -> None:
    plan = ChartPlan(
        sql="SELECT d, src, cnt FROM t",
        chart_type="bar",
        title="Tickets by Source",
        x="d",
        y=["cnt"],
        color="src",
        stacked=True,
    )
    fig = build_plotly_figure(
        plan,
        ["d", "src", "cnt"],
        [
            ["2026-12-01", "email", 10],
            ["2026-12-01", "slack", 5],
            ["2026-12-02", "email", 12],
            ["2026-12-02", "slack", 7],
        ],
    )
    assert fig is not None
    assert len(fig["data"]) == 2
    assert fig["layout"]["barmode"] == "stack"
    assert fig["layout"]["yaxis"]["rangemode"] == "tozero"


def test_build_plotly_figure_ibcs_horizontal_and_variance() -> None:
    # IBCS structural horizontal bar + variance semantic colors
    plan = ChartPlan(
        sql="SELECT channel, delta_pct FROM t ORDER BY delta_pct DESC",
        chart_type="bar",
        orientation="h",
        semantic_mode="variance",
        title="Channel Variance",
        reporting_unit="Bike Shop",
        measure="Revenue Variance",
        unit="in %",
        time_period="Q4 2026 vs Q3 2026",
        x="channel",
        y=["delta_pct"],
    )
    fig = build_plotly_figure(
        plan,
        ["channel", "delta_pct"],
        [["direct_web", 14.2], ["paid_ads", -6.5]],
    )
    assert fig is not None
    assert fig["ibcs"]["reporting_unit"] == "Bike Shop"
    assert fig["ibcs"]["unit"] == "in %"
    trace = fig["data"][0]
    assert trace["orientation"] == "h"
    assert trace["marker"]["color"] == ["#2e9e5b", "#d9383a"]
    assert fig["layout"]["yaxis"]["autorange"] == "reversed"


@pytest.mark.asyncio
async def test_engine_self_heals_bad_sql(tmp_path: Path) -> None:
    store = AnalyticsStore(tmp_path / "nt.duckdb", tmp_path / "meta.db")
    store.init()
    load_support_tickets_sample(store)
    sid = store.create_session("Test")

    responses = [
        # First attempt references nonexistent column -> triggers retry
        json.dumps(
            {
                "sql": "SELECT created_date, COUNT(*) AS cnt FROM support_tickets WHERE wrong_col = 1 GROUP BY 1",
                "chart_type": "line",
                "title": "Daily Tickets",
                "x": "created_date",
                "y": ["cnt"],
                "insight": "Daily volume.",
            }
        ),
        # Second attempt succeeds
        json.dumps(
            {
                "sql": "SELECT created_date, ticket_source, COUNT(*) AS cnt FROM support_tickets GROUP BY 1, 2 ORDER BY 1",
                "chart_type": "bar",
                "title": "Daily Tickets by Source",
                "x": "created_date",
                "y": ["cnt"],
                "color": "ticket_source",
                "stacked": True,
                "insight": "Email and web chat account for the largest ticket volume.",
            }
        ),
    ]

    async def fake_create(**kwargs):
        text = responses.pop(0)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=text), finish_reason="stop")],
            usage=SimpleNamespace(prompt_tokens=200, completion_tokens=80, total_tokens=280),
        )

    fake_client = SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=AsyncMock(side_effect=fake_create)))
    )
    settings = Settings(
        LLM_BASE_URL="https://mock.local/v1",
        LLM_API_KEY="test-key",
        LLM_MODEL="mock-model",
        DATA_DIR=tmp_path,
    )
    engine = AnalyticsEngine(settings=settings, store=store, client=fake_client)  # type: ignore[arg-type]

    result = await engine.ask(sid, "ticket counts per source daily")
    assert result.get("error") is None
    assert result["row_count"] > 50
    assert result["chart"] is not None
    assert result["usage"]["total_tokens"] == 560


def test_fastapi_routes_upload_sample_and_demo_query(tmp_path: Path) -> None:
    app = create_app(Settings(DATA_DIR=tmp_path))
    with TestClient(app) as client:
        assert client.get("/api/health").status_code == 200
        assert "notableau-lite" in client.get("/").text

        s_resp = client.post("/api/tables/sample/support_tickets")
        assert s_resp.status_code == 200
        assert s_resp.json()["loaded"][0]["name"] == "support_tickets"

        sid = client.post("/api/sessions", json={"title": "Demo"}).json()["id"]
        ask = client.post(
            f"/api/sessions/{sid}/ask",
            json={"question": "ticket counts per ticket source daily of the last 4 weeks"},
        )
        assert ask.status_code == 200
        payload = ask.json()
        assert payload["chart"] is not None
        assert payload["row_count"] > 20


def test_passcode_gate_protects_app_and_api(tmp_path: Path) -> None:
    app = create_app(Settings(DATA_DIR=tmp_path, SITE_PASSCODE="1243"))
    with TestClient(app) as client:
        assert client.get("/api/health").json()["passcode_enabled"] is True

        r = client.get("/", follow_redirects=False)
        assert r.status_code == 303
        assert r.headers["location"].startswith("/unlock")

        assert client.get("/api/tables").status_code == 401

        bad = client.post("/unlock", data={"passcode": "0000", "next": "/"}, follow_redirects=False)
        assert bad.status_code == 303
        assert "error=1" in bad.headers["location"]

        good = client.post("/unlock", data={"passcode": "1243", "next": "/"}, follow_redirects=False)
        assert good.status_code == 303
        assert "notableau_gate" in client.cookies

        assert client.get("/").status_code == 200
        assert client.get("/api/tables").status_code == 200
