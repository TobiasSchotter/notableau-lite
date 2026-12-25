from __future__ import annotations

import hashlib
import hmac
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import duckdb
import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from notableau_lite.config import Settings
from notableau_lite.engine import AnalyticsEngine
from notableau_lite.samples import (
    load_ecommerce_sample,
    load_saas_finance_sample,
    load_support_tickets_sample,
)
from notableau_lite.sql_guard import UnsafeSQLError
from notableau_lite.store import AnalyticsStore

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)

TEMPLATES_DIR = Path(__file__).parent / "templates"


class PasteCSVRequest(BaseModel):
    table_name: str
    csv_text: str
    description: str = ""


class NoteUpdateRequest(BaseModel):
    description: str = ""


class CreateSessionRequest(BaseModel):
    title: str = "New analysis"


class AskRequest(BaseModel):
    question: str


class RawSQLRequest(BaseModel):
    sql: str


def create_app(settings: Settings | None = None) -> FastAPI:
    cfg = settings or Settings()
    store = AnalyticsStore(
        duckdb_path=cfg.duckdb_path,
        meta_db_path=cfg.meta_db_path,
        max_query_rows=cfg.max_query_rows,
    )
    engine = AnalyticsEngine(settings=cfg, store=store)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store.init()
        logger.info("DuckDB ready at %s", cfg.duckdb_path)
        yield

    app = FastAPI(title="notableau-lite", version="0.1.0", lifespan=lifespan)
    app.state.settings = cfg
    app.state.store = store
    app.state.engine = engine

    gate_cookie_name = "notableau_gate"
    gate_bypass_prefixes = ("/api/health", "/unlock")

    def _expected_gate_token() -> str:
        return hmac.new(
            cfg.site_passcode.encode("utf-8"),
            b"notableau-lite-access-gate-v1",
            hashlib.sha256,
        ).hexdigest()

    @app.middleware("http")
    async def passcode_gate_middleware(request: Request, call_next):
        if not cfg.passcode_enabled:
            return await call_next(request)
        path = request.url.path
        if any(path == p or path.startswith(p + "/") for p in gate_bypass_prefixes):
            return await call_next(request)
        cookie_val = request.cookies.get(gate_cookie_name, "")
        if hmac.compare_digest(cookie_val, _expected_gate_token()):
            return await call_next(request)
        if path.startswith("/api/"):
            return JSONResponse({"detail": "Passcode required"}, status_code=401)
        next_target = path + (f"?{request.url.query}" if request.url.query else "")
        return RedirectResponse(url=f"/unlock?next={next_target}", status_code=303)

    @app.get("/unlock", response_class=HTMLResponse)
    async def unlock_page(
        request: Request,
        next: str = Query(default="/"),
        error: int = Query(default=0),
    ) -> HTMLResponse:
        safe_next = next if next.startswith("/") and not next.startswith("//") else "/"
        return templates.TemplateResponse(
            request=request,
            name="unlock.html",
            context={"next_url": safe_next, "error": bool(error)},
        )

    @app.post("/unlock")
    async def unlock_submit(
        request: Request,
        passcode: str = Form(...),
        next: str = Form("/"),
    ) -> RedirectResponse:
        safe_next = next if next.startswith("/") and not next.startswith("//") else "/"
        if not cfg.passcode_enabled or hmac.compare_digest(passcode.strip(), cfg.site_passcode.strip()):
            resp = RedirectResponse(url=safe_next, status_code=303)
            is_https = (
                request.url.scheme == "https"
                or request.headers.get("x-forwarded-proto", "").lower() == "https"
            )
            resp.set_cookie(
                key=gate_cookie_name,
                value=_expected_gate_token(),
                max_age=60 * 60 * 24 * 30,
                httponly=True,
                samesite="lax",
                secure=is_https,
            )
            return resp
        return RedirectResponse(url=f"/unlock?error=1&next={safe_next}", status_code=303)

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "llm_configured": cfg.llm_configured,
                "llm_model": cfg.llm_model,
                "max_upload_mb": cfg.max_upload_mb,
            },
        )

    @app.get("/api/health")
    async def api_health() -> dict[str, Any]:
        tables = store.list_tables()
        return {
            "status": "ok",
            "llm_configured": cfg.llm_configured,
            "passcode_enabled": cfg.passcode_enabled,
            "model": cfg.llm_model,
            "tables_count": len(tables),
        }

    # ---------------- Datasets ----------------

    @app.get("/api/tables")
    async def api_list_tables() -> list[dict[str, Any]]:
        return store.list_tables()

    @app.post("/api/tables/upload")
    async def api_upload_table(
        file: Annotated[UploadFile, File()],
        table_name: Annotated[str, Form()] = "",
        description: Annotated[str, Form()] = "",
    ) -> dict[str, Any]:
        raw = await file.read()
        max_bytes = cfg.max_upload_mb * 1024 * 1024
        if len(raw) > max_bytes:
            raise HTTPException(status_code=413, detail=f"File exceeds {cfg.max_upload_mb} MB limit.")
        if not raw:
            raise HTTPException(status_code=400, detail="Uploaded file is empty.")
        try:
            return store.ingest_file(
                filename=file.filename or "dataset.csv",
                raw_bytes=raw,
                table_name=table_name.strip() or None,
                description=description,
            )
        except (ValueError, duckdb.Error) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/tables/paste")
    async def api_paste_table(body: PasteCSVRequest) -> dict[str, Any]:
        try:
            return store.ingest_pasted_csv(
                table_name=body.table_name,
                csv_text=body.csv_text,
                description=body.description,
            )
        except (ValueError, duckdb.Error) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/tables/sample/{kind}")
    async def api_load_sample(kind: str) -> dict[str, Any]:
        if kind == "support_tickets":
            profile = load_support_tickets_sample(store)
            return {"loaded": [profile]}
        if kind == "ecommerce":
            profiles = load_ecommerce_sample(store)
            return {"loaded": profiles}
        if kind == "saas_finance":
            profile = load_saas_finance_sample(store)
            return {"loaded": [profile]}
        raise HTTPException(status_code=404, detail=f"Unknown sample dataset: {kind}")

    @app.get("/api/tables/{name}/preview")
    async def api_preview_table(name: str, limit: int = 20) -> dict[str, Any]:
        try:
            return store.preview_table(name, limit=limit)
        except (duckdb.Error, UnsafeSQLError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.patch("/api/tables/{name}/note")
    async def api_update_note(name: str, body: NoteUpdateRequest) -> dict[str, Any]:
        store.set_table_note(name, description=body.description)
        try:
            return store.get_table_profile(name)
        except duckdb.Error as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.delete("/api/tables/{name}")
    async def api_delete_table(name: str) -> dict[str, bool]:
        if not store.delete_table(name):
            raise HTTPException(status_code=404, detail="Table not found")
        return {"deleted": True}

    # ---------------- Sessions & Chat ----------------

    @app.get("/api/sessions")
    async def api_list_sessions() -> list[dict[str, Any]]:
        return store.list_sessions(limit=30)

    @app.post("/api/sessions")
    async def api_create_session(body: CreateSessionRequest) -> dict[str, Any]:
        sid = store.create_session(body.title)
        return {"id": sid, "title": body.title}

    @app.delete("/api/sessions/{session_id}")
    async def api_delete_session(session_id: int) -> dict[str, bool]:
        if not store.delete_session(session_id):
            raise HTTPException(status_code=404, detail="Session not found")
        return {"deleted": True}

    @app.get("/api/sessions/{session_id}/messages")
    async def api_get_messages(session_id: int) -> list[dict[str, Any]]:
        return store.get_session_messages(session_id)

    @app.post("/api/sessions/{session_id}/ask")
    async def api_ask(session_id: int, body: AskRequest) -> dict[str, Any]:
        q = body.question.strip()
        if not q:
            raise HTTPException(status_code=400, detail="Question cannot be empty.")
        return await engine.ask(session_id, q)

    @app.post("/api/query")
    async def api_raw_query(body: RawSQLRequest) -> dict[str, Any]:
        try:
            return store.execute_readonly_query(body.sql)
        except (UnsafeSQLError, duckdb.Error) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return app


app = create_app()


def run() -> None:
    cfg = Settings()
    uvicorn.run(
        "notableau_lite.main:app",
        host=cfg.app_host,
        port=cfg.app_port,
        reload=False,
    )


if __name__ == "__main__":
    run()
