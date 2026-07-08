"""FastAPI app for the wave pick console.

Server-rendered (Jinja2) + HTMX + SSE. One process, no build step.
``create_app(repo_root)`` is a factory so tests can point it at a tmp dir.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from wave_runner import WaveRunSettings, _load_dotenv
from . import released_state as rs
from . import runs as runs_mod
from .jobs import HistoryJobManager, JobManager
from .poll_service import PollService
from .wave_schedule import MELBOURNE

_HERE = Path(__file__).resolve().parent


def create_app(repo_root: Path | None = None, *, start_scheduler: bool = True,
               now_fn=None) -> FastAPI:
    repo_root = repo_root or _HERE.parent.parent
    waves_base = repo_root / "data" / "processed" / "waves"
    _load_dotenv(repo_root / ".env")

    # Single clock seam. Everything time-dependent reads app.state.now_fn() so the
    # poll (PollService, which already takes an injected now) and the dashboard
    # routes share one clock — tests inject a fixed now instead of racing wall time.
    now_fn = now_fn or (lambda: datetime.now(MELBOURNE))

    app = FastAPI(title="Go Cold Wave Pick Console")
    app.mount("/static", StaticFiles(directory=_HERE / "static"), name="static")
    templates = Jinja2Templates(directory=str(_HERE / "templates"))
    manager = JobManager()
    history_manager = HistoryJobManager(repo_root)
    app.state.repo_root = repo_root
    app.state.waves_base = waves_base
    app.state.manager = manager
    app.state.history_manager = history_manager
    app.state.templates = templates

    manifests_base = repo_root / "data" / "processed" / "wave_manifests"
    logo_path = repo_root / "assets" / "gocold_logo.png"
    poll_service = PollService(
        WaveRunSettings(repo_root=repo_root), manifests_base,
        logo_path=(logo_path if logo_path.exists() else None))
    app.state.poll_service = poll_service
    app.state.now_fn = now_fn

    if start_scheduler:
        @app.on_event("startup")
        async def _start_polls():  # pragma: no cover - timing loop
            app.state.poll_task = asyncio.create_task(poll_service.run_scheduler())

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        return templates.TemplateResponse(request, "index.html", {
            "runs": runs_mod.list_runs(waves_base),
            "history_job": history_manager.latest(),
            "waves": poll_service.status(now_fn()),
        })

    @app.post("/history/rebuild", response_class=HTMLResponse)
    def rebuild_history(request: Request):
        try:
            history_manager.start()
            history_message = (
                "History rebuild started — pulling 6 months of "
                "consignments + orders from CartonCloud (read-only). "
                "This can take several minutes; refresh to see the result."
            )
        except HistoryJobManager.RunInProgressError:
            history_message = "A history rebuild is already in progress."
        return templates.TemplateResponse(request, "index.html", {
            "runs": runs_mod.list_runs(waves_base),
            "history_job": history_manager.latest(),
            "history_message": history_message,
            "waves": poll_service.status(now_fn()),
        })

    @app.post("/runs", response_class=HTMLResponse)
    def start_run(
        request: Request,
        status: str = Form("AWAITING_PICK_AND_PACK"),
        customer_name: str = Form(""),
        pallet_fraction_threshold: float = Form(0.31),
        early_release_cartons: int = Form(30),
        run_group_col: str = Form("run_group"),
        min_full_cartons: int = Form(1),
    ):
        settings = WaveRunSettings(
            repo_root=repo_root, status=status,
            customer_name=customer_name or None,
            pallet_fraction_threshold=pallet_fraction_threshold,
            early_release_cartons=early_release_cartons,
            run_group_col=run_group_col,
            min_full_cartons=min_full_cartons)
        try:
            job_id = manager.start(settings)
        except JobManager.RunInProgressError:
            return templates.TemplateResponse(request, "_run_busy.html", {})
        resp = templates.TemplateResponse(
            request, "_progress.html", {"job_id": job_id})
        resp.headers["x-job-id"] = job_id
        return resp

    @app.get("/runs/job/{job_id}/stream")
    def stream(job_id: str):
        def gen():
            sent = 0
            while True:
                job = manager.get(job_id)
                while sent < len(job.events):
                    e = job.events[sent]; sent += 1
                    cls = {"ok": "ok", "error": "error", "info": "run"}.get(e.level, "")
                    html = f'<div class="{cls}">{e.message}</div>'
                    if e.stage == "done":
                        link = (f'<a href="/runs/{job.run_id}">View run →</a>'
                                if job.run_id and job.status != "failed" else "")
                        yield (f"event: done\ndata: <div class='{cls}'>"
                               f"{e.message}</div> {link}\n\n")
                    else:
                        yield f"event: message\ndata: {html}\n\n"
                if job.done and sent >= len(job.events):
                    break
                time.sleep(0.1)
        return StreamingResponse(gen(), media_type="text/event-stream")

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    def run_detail(request: Request, run_id: str):
        try:
            run = runs_mod.get_run(waves_base, run_id)
        except (FileNotFoundError, OSError):
            raise HTTPException(status_code=404, detail="run not found")
        return templates.TemplateResponse(
            request, "run_detail.html", {"run": run})

    @app.get("/runs/{run_id}/waves/{wave_id}", response_class=HTMLResponse)
    def wave_detail(request: Request, run_id: str, wave_id: str):
        wave = runs_mod.get_wave(waves_base, run_id, wave_id)
        return templates.TemplateResponse(
            request, "wave_detail.html", {"wave": wave})

    @app.get("/runs/{run_id}/files/{wave_id}/{name}")
    def download(run_id: str, wave_id: str, name: str):
        try:
            path = runs_mod.file_path(waves_base, run_id, wave_id, name)
        except (ValueError, FileNotFoundError):
            raise HTTPException(status_code=404, detail="file not found")
        return FileResponse(path, filename=name)

    @app.get("/waves/today", response_class=HTMLResponse)
    def waves_today(request: Request):
        status = poll_service.status(now_fn())
        return templates.TemplateResponse(
            request, "_waves_today.html", {"waves": status})

    @app.get("/waves/download")
    def waves_download():
        now = now_fn()
        status = poll_service.status(now)
        if not status["ready"]:
            raise HTTPException(status_code=404, detail="no waves ready")
        rec = rs.load(manifests_base, now.strftime("%Y-%m-%d")).latest()
        return FileResponse(rec.pdf_path, filename=f"waves_{rec.poll}.pdf",
                            media_type="application/pdf")

    @app.get("/waves/download/{poll}")
    def waves_download_poll(poll: str):
        date = now_fn().strftime("%Y-%m-%d")
        for rec in rs.load(manifests_base, date).polls:
            if rec.poll == poll:
                return FileResponse(rec.pdf_path, filename=f"waves_{poll}.pdf",
                                    media_type="application/pdf")
        raise HTTPException(status_code=404, detail="poll not found")

    return app


app = create_app()
