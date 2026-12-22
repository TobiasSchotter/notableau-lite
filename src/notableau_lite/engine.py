from __future__ import annotations

import json
import logging
import re
from typing import Any, Literal

import duckdb
from openai import APIError, AsyncOpenAI
from pydantic import BaseModel, Field, ValidationError

from notableau_lite.config import Settings
from notableau_lite.sql_guard import UnsafeSQLError
from notableau_lite.store import AnalyticsStore

logger = logging.getLogger(__name__)

JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
THINK_TAG_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)

PALETTE = [
    "#3b82f6",  # blue
    "#10b981",  # emerald
    "#f59e0b",  # amber
    "#ef4444",  # red
    "#8b5cf6",  # violet
    "#06b6d4",  # cyan
    "#ec4899",  # pink
    "#84cc16",  # lime
    "#f97316",  # orange
    "#14b8a6",  # teal
]


class ChartPlan(BaseModel):
    sql: str
    chart_type: Literal["line", "bar", "area", "scatter", "pie", "kpi", "table"] = "bar"
    title: str = "Query Result"
    x: str | None = None
    y: list[str] = Field(default_factory=list)
    color: str | None = None
    stacked: bool = False
    x_label: str = ""
    y_label: str = ""
    insight: str = ""


def strip_think_tags(text: str) -> str:
    return THINK_TAG_RE.sub("", text or "").strip()


def extract_json_payload(raw_text: str) -> dict[str, Any]:
    text = strip_think_tags(raw_text)
    if not text:
        return {}
    match = JSON_FENCE_RE.search(text)
    if match:
        text = match.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        text = text[start : end + 1]
    return json.loads(text)


def format_schema_context(tables: list[dict[str, Any]]) -> str:
    if not tables:
        return "No tables are currently loaded."
    blocks: list[str] = []
    for t in tables:
        header = f'Table "{t["name"]}" ({t["row_count"]} rows)'
        if t.get("description"):
            header += f" — {t['description']}"
        cols = []
        for c in t["columns"]:
            samples = ", ".join(repr(s) for s in c.get("samples", [])[:4])
            cols.append(f"  - {c['name']} ({c['type']}){f'  e.g. [{samples}]' if samples else ''}")
        blocks.append(header + "\n" + "\n".join(cols))
    return "\n\n".join(blocks)


def _is_numeric_col(rows: list[list[Any]], col_idx: int) -> bool:
    seen = False
    for r in rows[:25]:
        v = r[col_idx]
        if v is None:
            continue
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return False
        seen = True
    return seen


def build_plotly_figure(plan: ChartPlan, columns: list[str], rows: list[list[Any]]) -> dict[str, Any] | None:
    if not columns or not rows or plan.chart_type in {"table", "kpi"}:
        return None

    col_idx = {c: i for i, c in enumerate(columns)}
    # Case-insensitive fallback lookup
    col_lower = {c.lower(): c for c in columns}

    def resolve(name: str | None) -> str | None:
        if not name:
            return None
        if name in col_idx:
            return name
        return col_lower.get(name.lower())

    x_col = resolve(plan.x) or columns[0]
    color_col = resolve(plan.color)
    if color_col == x_col:
        color_col = None

    y_cols = [c for c in (resolve(y) for y in plan.y) if c and c != x_col and c != color_col]
    if not y_cols:
        y_cols = [
            c for c in columns
            if c != x_col and c != color_col and _is_numeric_col(rows, col_idx[c])
        ]
    if not y_cols:
        return None

    xi = col_idx[x_col]
    traces: list[dict[str, Any]] = []

    if plan.chart_type == "pie":
        yi = col_idx[y_cols[0]]
        traces.append(
            {
                "type": "pie",
                "labels": [r[xi] for r in rows],
                "values": [r[yi] for r in rows],
                "hole": 0.35,
                "marker": {"colors": PALETTE},
            }
        )
    elif color_col is not None:
        ci = col_idx[color_col]
        yi = col_idx[y_cols[0]]
        groups: dict[str, tuple[list[Any], list[Any]]] = {}
        for r in rows:
            key = str(r[ci]) if r[ci] is not None else "Other"
            xs, ys = groups.setdefault(key, ([], []))
            xs.append(r[xi])
            ys.append(r[yi])

        for idx, (group_name, (xs, ys)) in enumerate(groups.items()):
            color = PALETTE[idx % len(PALETTE)]
            traces.append(_make_trace(plan, group_name, xs, ys, color))
    else:
        xs = [r[xi] for r in rows]
        for idx, y_name in enumerate(y_cols):
            yi = col_idx[y_name]
            ys = [r[yi] for r in rows]
            color = PALETTE[idx % len(PALETTE)]
            traces.append(_make_trace(plan, y_name, xs, ys, color))

    layout: dict[str, Any] = {
        "title": {"text": plan.title, "x": 0.01, "xanchor": "left", "font": {"size": 16}},
        "margin": {"l": 56, "r": 24, "t": 54, "b": 48},
        "paper_bgcolor": "rgba(0,0,0,0)",
        "plot_bgcolor": "rgba(0,0,0,0)",
        "hovermode": "x unified" if plan.chart_type in {"line", "area"} else "closest",
        "legend": {"orientation": "h", "yanchor": "bottom", "y": 1.02, "xanchor": "right", "x": 1},
    }
    if plan.chart_type != "pie":
        layout["xaxis"] = {
            "title": plan.x_label or x_col,
            "gridcolor": "rgba(148,163,184,0.16)",
            "automargin": True,
        }
        layout["yaxis"] = {
            "title": plan.y_label or (y_cols[0] if len(y_cols) == 1 else ""),
            "gridcolor": "rgba(148,163,184,0.16)",
            "automargin": True,
        }
        if plan.chart_type == "bar" and plan.stacked:
            layout["barmode"] = "stack"
        elif plan.chart_type == "bar":
            layout["barmode"] = "group"

    return {
        "chart_type": plan.chart_type,
        "title": plan.title,
        "data": traces,
        "layout": layout,
    }


def _make_trace(plan: ChartPlan, name: str, xs: list[Any], ys: list[Any], color: str) -> dict[str, Any]:
    if plan.chart_type == "bar":
        return {"type": "bar", "name": name, "x": xs, "y": ys, "marker": {"color": color}}
    if plan.chart_type == "scatter":
        return {
            "type": "scatter",
            "mode": "markers",
            "name": name,
            "x": xs,
            "y": ys,
            "marker": {"color": color, "size": 9, "opacity": 0.85},
        }
    if plan.chart_type == "area":
        trace: dict[str, Any] = {
            "type": "scatter",
            "mode": "lines",
            "name": name,
            "x": xs,
            "y": ys,
            "line": {"color": color, "width": 2},
            "fill": "tozeroy",
        }
        if plan.stacked:
            trace["stackgroup"] = "one"
        return trace
    # default line
    return {
        "type": "scatter",
        "mode": "lines+markers",
        "name": name,
        "x": xs,
        "y": ys,
        "line": {"color": color, "width": 2.5},
        "marker": {"size": 5},
    }


class AnalyticsEngine:
    def __init__(
        self,
        *,
        settings: Settings,
        store: AnalyticsStore,
        client: AsyncOpenAI | None = None,
    ) -> None:
        self.settings = settings
        self.store = store
        self._client = client

    def _get_client(self) -> AsyncOpenAI:
        if self._client is None:
            self._client = AsyncOpenAI(
                base_url=self.settings.llm_base_url,
                api_key=self.settings.llm_api_key,
                timeout=90.0,
            )
        return self._client

    @property
    def _has_llm(self) -> bool:
        return self.settings.llm_configured or self._client is not None

    async def _chat_json(self, messages: list[dict[str, str]], usage: dict[str, int]) -> dict[str, Any]:
        client = self._get_client()
        kwargs: dict[str, Any] = {
            "model": self.settings.llm_model,
            "temperature": 0.1,
            "messages": messages,
        }
        try:
            resp = await client.chat.completions.create(
                **kwargs,
                response_format={"type": "json_object"},
            )
        except APIError:
            resp = await client.chat.completions.create(**kwargs)

        u = getattr(resp, "usage", None)
        if u is not None:
            usage["prompt_tokens"] += int(getattr(u, "prompt_tokens", 0) or 0)
            usage["completion_tokens"] += int(getattr(u, "completion_tokens", 0) or 0)
            usage["total_tokens"] += int(getattr(u, "total_tokens", 0) or 0)

        content = (resp.choices[0].message.content or "").strip()
        if not content:
            raise ValueError(f"Empty LLM response (finish_reason={resp.choices[0].finish_reason})")
        return extract_json_payload(content)

    async def ask(self, session_id: int, question: str) -> dict[str, Any]:
        tables = self.store.list_tables()
        if not tables:
            msg = "No datasets loaded yet. Upload a CSV/XLSX/Parquet file or load a Sample Dataset in the sidebar first."
            self.store.add_message(session_id=session_id, role="user", content=question)
            msg_id = self.store.add_message(session_id=session_id, role="assistant", content=msg, error="no_tables")
            return {"id": msg_id, "role": "assistant", "content": msg, "error": "no_tables"}

        history = self.store.get_session_messages(session_id)
        self.store.add_message(session_id=session_id, role="user", content=question)
        if not history:
            self.store.update_session_title(session_id, question[:70])

        usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        if not self._has_llm:
            return self._demo_answer(session_id, question, tables)

        schema_text = format_schema_context(tables)
        system_prompt = (
            "You are notableau-lite, an expert DuckDB SQL data analyst and data visualization designer.\n"
            "Given the user's question and the DuckDB tables below, produce ONE safe, read-only DuckDB SELECT query "
            "and a clean chart specification.\n\n"
            "STRICT RULES:\n"
            "- Write valid DuckDB SQL (SELECT or WITH ... SELECT only). Never modify data or call file/network functions.\n"
            "- Always double-quote identifiers if needed, order time series chronologically (`ORDER BY date ASC`), "
            "and use meaningful column aliases.\n"
            "- If the user asks for 'last N weeks/days', compute relative to `MAX(date_col)` in the dataset (using a CTE or subquery) "
            "when appropriate, OR `CURRENT_DATE - INTERVAL ...` if the data is current.\n"
            "- For multi-series charts (e.g., counts per source per day), return tidy long format `(day, source, count)` "
            "and set `x: 'day'`, `y: ['count']`, `color: 'source'`.\n"
            "- Choose the best `chart_type`: `line` (time trends), `bar` (comparisons/grouped/stacked), `area` (cumulative/stacked time), "
            "`scatter` (correlations), `pie` (shares <= 7 slices), `kpi` (single metric), or `table`.\n"
            "- Return ONLY valid JSON matching:\n"
            '{"sql": "SELECT ...", "chart_type": "line", "title": "Chart Title", "x": "col", "y": ["metric"], '
            '"color": null, "stacked": false, "x_label": "", "y_label": "", '
            '"insight": "1-2 concise sentences describing what this chart answers."}\n\n'
            f"AVAILABLE DUCKDB TABLES:\n{schema_text}"
        )

        messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
        for prev in history[-6:]:
            if prev["role"] == "user":
                messages.append({"role": "user", "content": prev["content"]})
            elif prev["role"] == "assistant" and prev.get("sql_query"):
                messages.append(
                    {
                        "role": "assistant",
                        "content": json.dumps(
                            {
                                "sql": prev["sql_query"],
                                "insight": prev["content"],
                            },
                            ensure_ascii=False,
                        ),
                    }
                )
        messages.append({"role": "user", "content": question})

        last_error: str | None = None
        plan: ChartPlan | None = None
        query_res: dict[str, Any] | None = None

        for attempt in range(self.settings.max_sql_retries + 1):
            try:
                raw_json = await self._chat_json(messages, usage)
                plan = ChartPlan.model_validate(raw_json)
                query_res = self.store.execute_readonly_query(plan.sql)
                last_error = None
                break
            except (APIError, ValidationError, UnsafeSQLError, duckdb.Error, ValueError, KeyError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                logger.info("SQL attempt %d failed (%s); retrying...", attempt + 1, last_error)
                if attempt < self.settings.max_sql_retries:
                    messages.append(
                        {
                            "role": "assistant",
                            "content": json.dumps({"sql": plan.sql if plan else ""}),
                        }
                    )
                    messages.append(
                        {
                            "role": "user",
                            "content": (
                                f"That SQL failed with error:\n{last_error}\n"
                                "Fix the DuckDB SQL query and return ONLY the corrected JSON object."
                            ),
                        }
                    )

        if last_error or plan is None or query_res is None:
            err_msg = f"Could not execute a valid query after retries: {last_error}"
            msg_id = self.store.add_message(
                session_id=session_id,
                role="assistant",
                content=err_msg,
                sql_query=plan.sql if plan else "",
                error=last_error,
                usage=usage,
            )
            return {
                "id": msg_id,
                "role": "assistant",
                "content": err_msg,
                "sql_query": plan.sql if plan else "",
                "error": last_error,
                "usage": usage,
            }

        chart = build_plotly_figure(plan, query_res["columns"], query_res["rows"])
        summary = plan.insight.strip() or f"{plan.title} ({query_res['row_count']} rows)."

        msg_id = self.store.add_message(
            session_id=session_id,
            role="assistant",
            content=summary,
            sql_query=query_res["sql"],
            chart=chart,
            columns=query_res["columns"],
            rows=query_res["rows"],
            row_count=query_res["row_count"],
            usage=usage,
        )

        return {
            "id": msg_id,
            "role": "assistant",
            "content": summary,
            "sql_query": query_res["sql"],
            "chart": chart,
            "columns": query_res["columns"],
            "rows": query_res["rows"][:200],
            "row_count": query_res["row_count"],
            "truncated": query_res["truncated"],
            "usage": usage,
        }

    def _demo_answer(self, session_id: int, question: str, tables: list[dict[str, Any]]) -> dict[str, Any]:
        """Run a real DuckDB preview query when LLM credentials are not yet configured."""
        t = tables[0]
        tbl = t["name"]
        cols = [c["name"] for c in t["columns"]]
        # Pick a smart automatic demo query if support_tickets is loaded
        if tbl == "support_tickets" and {"created_date", "ticket_source"}.issubset(set(cols)):
            sql = (
                "SELECT created_date, ticket_source, COUNT(*) AS tickets "
                "FROM support_tickets "
                "WHERE created_date >= (SELECT MAX(created_date) - INTERVAL 28 DAY FROM support_tickets) "
                "GROUP BY 1, 2 ORDER BY 1 ASC"
            )
            plan = ChartPlan(
                sql=sql,
                chart_type="bar",
                title="Demo Preview: Daily Tickets by Source (Last 4 Weeks)",
                x="created_date",
                y=["tickets"],
                color="ticket_source",
                stacked=True,
                x_label="Date",
                y_label="Tickets",
                insight="Demo mode (no LLM API key configured yet): showing live DuckDB query on support_tickets. Add SOPS secrets for arbitrary natural-language queries!",
            )
        else:
            sql = f'SELECT * FROM "{tbl}" LIMIT 20'
            plan = ChartPlan(
                sql=sql,
                chart_type="table",
                title=f"Demo Preview: {tbl}",
                insight=f"Demo mode (no LLM API key configured yet): previewing `{tbl}`. Add SOPS secrets to query with natural language!",
            )

        res = self.store.execute_readonly_query(plan.sql)
        chart = build_plotly_figure(plan, res["columns"], res["rows"])
        msg_id = self.store.add_message(
            session_id=session_id,
            role="assistant",
            content=plan.insight,
            sql_query=res["sql"],
            chart=chart,
            columns=res["columns"],
            rows=res["rows"],
            row_count=res["row_count"],
        )
        return {
            "id": msg_id,
            "role": "assistant",
            "content": plan.insight,
            "sql_query": res["sql"],
            "chart": chart,
            "columns": res["columns"],
            "rows": res["rows"][:200],
            "row_count": res["row_count"],
            "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }
