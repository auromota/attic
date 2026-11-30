"""Local web dashboard (FastAPI + server-rendered templates)."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .. import db, duplicates, reports, volumes
from ..config import MEDIA_KINDS

TEMPLATES_DIR = Path(__file__).parent / "templates"
PAGE_SIZE = 25


def create_app(db_path: Path | str) -> FastAPI:
    app = FastAPI(title="Attic", docs_url=None, redoc_url=None)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["bytes"] = reports.human_bytes

    def open_db():
        return db.connect(db_path)

    @app.get("/", response_class=HTMLResponse)
    def dashboard(request: Request):
        conn = open_db()
        try:
            volume_rows = [
                {**dict(row), "connected": volumes.locate(row) is not None}
                for row in reports.volume_totals(conn)
            ]
            context = {
                "overview": reports.overview(conn),
                "volumes": volume_rows,
                "kinds": reports.kind_totals(conn),
                "years": reports.year_totals(conn),
            }
        finally:
            conn.close()
        return templates.TemplateResponse(request, "dashboard.html", context)

    @app.get("/duplicates", response_class=HTMLResponse)
    def duplicate_list(request: Request, kind: str | None = None, page: int = 1):
        if kind and kind not in MEDIA_KINDS and kind != "other":
            raise HTTPException(400, "Unknown kind")
        page = max(page, 1)
        conn = open_db()
        try:
            duplicates.auto_resolve(conn)
            groups = duplicates.list_groups(conn, limit=PAGE_SIZE + 1, offset=(page - 1) * PAGE_SIZE, media_kind=kind)
            summary = duplicates.summary(conn)
        finally:
            conn.close()
        context = {
            "groups": groups[:PAGE_SIZE],
            "has_next": len(groups) > PAGE_SIZE,
            "page": page,
            "kind": kind,
            "kinds": [*MEDIA_KINDS.keys(), "other"],
            "summary": summary,
        }
        return templates.TemplateResponse(request, "duplicates.html", context)

    @app.post("/duplicates/{full_hash}/keeper")
    def choose_keeper(full_hash: str, file_id: int = Form(...), back: str = Form("/duplicates")):
        conn = open_db()
        try:
            duplicates.set_keeper(conn, full_hash, file_id)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        finally:
            conn.close()
        target = back if back.startswith("/duplicates") else "/duplicates"
        return RedirectResponse(f"{target}#g-{full_hash}", status_code=303)

    return app
