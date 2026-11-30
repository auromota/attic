"""Local web dashboard (FastAPI + server-rendered templates)."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from .. import (config, consolidate, dates, db, duplicates, encode, events, folders, plan, reports, settings,
               similar, video, visual, volumes)
from ..config import MEDIA_KINDS

TEMPLATES_DIR = Path(__file__).parent / "templates"
PAGE_SIZE = 25


def create_app(db_path: Path | str) -> FastAPI:
    app = FastAPI(title="Attic", docs_url=None, redoc_url=None)
    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    templates.env.filters["bytes"] = reports.human_bytes

    thumbs_root = config.thumbs_dir(Path(db_path))

    def open_db():
        return db.connect(db_path)

    @app.get("/thumbs/{file_id}")
    def thumbnail(file_id: int):
        path = visual.thumb_path(thumbs_root, file_id)
        if not path.is_file():
            raise HTTPException(404, "No thumbnail")
        return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "max-age=86400"})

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

    @app.get("/similar", response_class=HTMLResponse)
    def similar_list(request: Request, page: int = 1, show: str = "open"):
        page = max(page, 1)
        conn = open_db()
        try:
            groups = similar.list_groups(
                conn, limit=PAGE_SIZE + 1, offset=(page - 1) * PAGE_SIZE, undecided_only=show != "all"
            )
            summary = similar.summary(conn)
        finally:
            conn.close()
        context = {
            "groups": groups[:PAGE_SIZE],
            "has_next": len(groups) > PAGE_SIZE,
            "page": page,
            "show": show,
            "summary": summary,
        }
        return templates.TemplateResponse(request, "similar.html", context)

    @app.post("/similar/{group_id}")
    def decide_similar(
        group_id: int,
        action: str = Form(...),
        keep: list[int] = Form(default=[]),
        back: str = Form("/similar"),
    ):
        conn = open_db()
        try:
            if action == "suggested":
                similar.accept_suggestion(conn, group_id)
            elif action == "all":
                group = similar.get_group(conn, group_id)
                if group is None:
                    raise ValueError("Unknown similar group.")
                similar.decide(conn, group_id, {v["file"]["id"] for v in group["versions"]})
            elif action == "selected":
                similar.decide(conn, group_id, set(keep))
            else:
                raise ValueError("Unknown action.")
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        finally:
            conn.close()
        target = back if back.startswith("/similar") else "/similar"
        return RedirectResponse(target, status_code=303)

    @app.get("/folders", response_class=HTMLResponse)
    def folder_list(request: Request, page: int = 1):
        page = max(page, 1)
        conn = open_db()
        try:
            rows = folders.list_folder_duplicates(conn, limit=PAGE_SIZE + 1, offset=(page - 1) * PAGE_SIZE)
            summary = folders.summary(conn)
        finally:
            conn.close()
        context = {"rows": rows[:PAGE_SIZE], "has_next": len(rows) > PAGE_SIZE, "page": page, "summary": summary}
        return templates.TemplateResponse(request, "folders.html", context)

    @app.post("/folders/{row_id}/prefer")
    def prefer_folder(row_id: int, keep: str = Form(...), back: str = Form("/folders")):
        conn = open_db()
        try:
            row = conn.execute("SELECT * FROM folder_duplicates WHERE id = ?", (row_id,)).fetchone()
            if row is None or keep not in ("this", "other"):
                raise HTTPException(400, "Unknown folder or choice")
            this = (row["volume_id"], row["rel_dir"])
            other = (row["other_volume_id"], row["other_rel_dir"])
            kept, dropped = (this, other) if keep == "this" else (other, this)
            folders.prefer_folder(conn, keep=kept, drop=dropped)
        finally:
            conn.close()
        target = back if back.startswith("/folders") else "/folders"
        return RedirectResponse(f"{target}#f-{row_id}", status_code=303)

    def _back(back: str, prefix: str) -> str:
        return back if back.startswith(prefix) else prefix

    @app.get("/plan", response_class=HTMLResponse)
    def plan_view(request: Request, area: str | None = None, status: str = "proposed", page: int = 1):
        if status not in ("proposed", "confirmed", "waiting"):
            raise HTTPException(400, "Unknown status")
        page = max(page, 1)
        conn = open_db()
        try:
            areas = plan.area_summary(conn)
            batches = plan.list_batches(conn, area=area, status=status, limit=PAGE_SIZE + 1, offset=(page - 1) * PAGE_SIZE)
            rules = plan.list_rules(conn)
        finally:
            conn.close()
        context = {
            "areas": areas, "area": area, "status": status, "page": page, "rules": rules,
            "batches": batches[:PAGE_SIZE], "has_next": len(batches) > PAGE_SIZE,
        }
        return templates.TemplateResponse(request, "plan.html", context)

    @app.post("/plan/batch")
    def plan_batch(
        volume_id: int = Form(...), source_dir: str = Form(""), target_dir: str = Form(...),
        action: str = Form(...), back: str = Form("/plan"),
    ):
        conn = open_db()
        try:
            if action == "confirm":
                plan.confirm_batch(conn, volume_id, source_dir, target_dir)
            elif action == "unconfirm":
                plan.unconfirm_batch(conn, volume_id, source_dir, target_dir)
            else:
                raise HTTPException(400, "Unknown action")
        finally:
            conn.close()
        return RedirectResponse(_back(back, "/plan"), status_code=303)

    @app.post("/plan/area")
    def plan_area(area: str = Form(...), confidence: str = Form("high"), back: str = Form("/plan")):
        if confidence not in ("high", "medium", "low"):
            raise HTTPException(400, "Unknown confidence")
        conn = open_db()
        try:
            plan.confirm_area(conn, area, confidence)
        finally:
            conn.close()
        return RedirectResponse(_back(back, "/plan"), status_code=303)

    @app.get("/events", response_class=HTMLResponse)
    def event_list(request: Request, status: str = "suggested", page: int = 1):
        if status not in ("suggested", "confirmed", "rejected"):
            raise HTTPException(400, "Unknown status")
        page = max(page, 1)
        conn = open_db()
        try:
            rows = events.list_events(conn, status, limit=PAGE_SIZE + 1, offset=(page - 1) * PAGE_SIZE)
            summary = events.summary(conn)
        finally:
            conn.close()
        context = {"events": rows[:PAGE_SIZE], "has_next": len(rows) > PAGE_SIZE, "page": page,
                   "status": status, "summary": summary}
        return templates.TemplateResponse(request, "events.html", context)

    @app.post("/events/{event_id}")
    def decide_event(event_id: int, action: str = Form(...), name: str = Form(""), back: str = Form("/events")):
        conn = open_db()
        try:
            if action == "confirm":
                events.confirm(conn, event_id, name)
            elif action == "reject":
                events.reject(conn, event_id)
            elif action == "reopen":
                events.reopen(conn, event_id)
            else:
                raise ValueError("Unknown action.")
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        finally:
            conn.close()
        return RedirectResponse(_back(back, "/events"), status_code=303)

    @app.get("/dates", response_class=HTMLResponse)
    def date_list(request: Request, page: int = 1):
        page = max(page, 1)
        conn = open_db()
        try:
            batches = dates.list_batches(conn, limit=PAGE_SIZE + 1, offset=(page - 1) * PAGE_SIZE)
            summary = dates.summary(conn)
        finally:
            conn.close()
        context = {"batches": batches[:PAGE_SIZE], "has_next": len(batches) > PAGE_SIZE, "page": page, "summary": summary}
        return templates.TemplateResponse(request, "dates.html", context)

    @app.post("/dates/batch")
    def decide_dates(
        volume_id: int = Form(...), folder: str = Form(""), day: str = Form(...), source: str = Form(...),
        action: str = Form(...), new_value: str = Form(""), back: str = Form("/dates"),
    ):
        conn = open_db()
        try:
            if action == "confirm_as_is":
                dates.decide_batch(conn, volume_id, folder, day, source, True)
            elif action == "confirm":
                dates.decide_batch(conn, volume_id, folder, day, source, True, new_value.strip() or None)
            elif action == "reject":
                dates.decide_batch(conn, volume_id, folder, day, source, False)
            else:
                raise ValueError("Unknown action.")
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        finally:
            conn.close()
        return RedirectResponse(_back(back, "/dates"), status_code=303)

    @app.get("/video", response_class=HTMLResponse)
    def video_view(request: Request):
        conn = open_db()
        try:
            context = {
                "folders": video.folder_summary(conn)[:60],
                "top": video.candidates(conn)[:40],
                "review": encode.list_jobs(conn, status="done", is_test=False, limit=PAGE_SIZE),
                "tests": encode.list_jobs(conn, is_test=True, limit=200),
                "failed": encode.list_jobs(conn, status="failed", limit=20),
                "summary": encode.summary(conn),
                "preset": encode.current_preset(conn),
            }
        finally:
            conn.close()
        return templates.TemplateResponse(request, "video.html", context)

    @app.post("/video/mark")
    def video_mark(path: str = Form(""), mark: str = Form(...)):
        conn = open_db()
        try:
            video.set_mark(conn, path, None if mark == "clear" else mark)
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        finally:
            conn.close()
        return RedirectResponse("/video", status_code=303)

    @app.post("/video/jobs/{job_id}")
    def video_decide(job_id: int, action: str = Form(...)):
        conn = open_db()
        try:
            if action == "use_preset":
                job = conn.execute("SELECT preset FROM encode_jobs WHERE id = ?", (job_id,)).fetchone()
                if job is None:
                    raise ValueError("Unknown job.")
                settings.set_value(conn, "encode_preset", job["preset"])
            elif action in ("approve", "reject"):
                encode.decide(conn, job_id, approve=action == "approve")
            else:
                raise ValueError("Unknown action.")
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        finally:
            conn.close()
        return RedirectResponse("/video", status_code=303)

    @app.get("/compare/{job_id}/{side}")
    def compare_frame(job_id: int, side: str):
        if side not in ("original", "av1"):
            raise HTTPException(404, "No such frame")
        conn = open_db()
        try:
            work = settings.work_dir(conn, Path(db_path))
        finally:
            conn.close()
        path = encode.compare_frames(work, job_id)[0 if side == "original" else 1]
        if not path.is_file():
            raise HTTPException(404, "No frame")
        return FileResponse(path, media_type="image/jpeg")

    @app.get("/sync", response_class=HTMLResponse)
    def sync_view(request: Request):
        conn = open_db()
        try:
            context = {
                "sync_dir": settings.get(conn, "sync_dir"),
                "work_dir": settings.work_dir(conn, Path(db_path)),
                "pending": consolidate.pending_summary(conn),
                "batches": consolidate.list_batches(conn)[:30],
                "drives": consolidate.drive_report(conn),
                "discards": len(consolidate.discard_rows(conn)),
            }
        finally:
            conn.close()
        return templates.TemplateResponse(request, "sync.html", context)

    @app.post("/sync/batches/{batch_id}")
    def sync_batch(batch_id: int, action: str = Form(...)):
        conn = open_db()
        try:
            if action == "uploaded":
                consolidate.mark_uploaded(conn, batch_id)
            else:
                raise ValueError("Copying and undoing run from the command line (they can take hours).")
        except ValueError as error:
            raise HTTPException(400, str(error)) from error
        finally:
            conn.close()
        return RedirectResponse("/sync", status_code=303)

    @app.get("/discards.csv")
    def discards_csv():
        import csv
        import io

        conn = open_db()
        try:
            rows = consolidate.discard_rows(conn)
        finally:
            conn.close()
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(["drive", "path", "size", "reason", "why"])
        for row in rows:
            writer.writerow([row["drive"], row["rel_path"], row["size"], row["reason"], row["why"]])
        return PlainTextResponse("\ufeff" + buffer.getvalue(), media_type="text/csv",
                                 headers={"Content-Disposition": "attachment; filename=discards.csv"})

    return app
