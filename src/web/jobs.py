"""In-process, single-run job managers for wave generation + history rebuild.

One run at a time — the console serves a single operator, and a live CC
pull is heavy. A second start while a run is active is rejected so a
double-click can't fire two pulls. The pipeline is blocking (sync httpx +
pandas), so it runs in a worker thread; progress events are buffered for
the SSE endpoint to drain.
"""
from __future__ import annotations

import subprocess
import sys
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from wave_runner import (
    ProgressEvent,
    RunResult,
    WaveRunSettings,
    run_wave_generation,
)

Runner = Callable[[WaveRunSettings, Callable[[ProgressEvent], None]], RunResult]


@dataclass
class Job:
    job_id: str
    status: str = "running"          # running / success / empty / failed
    events: list = field(default_factory=list)
    result: RunResult | None = None
    error: str | None = None
    done: bool = False
    run_id: str | None = None        # the on-disk run folder name, once known


class JobManager:
    class RunInProgressError(RuntimeError):
        """Raised when a run is already active."""

    def __init__(self, runner: Runner = run_wave_generation):
        self._runner = runner
        self._lock = threading.Lock()
        self._jobs: dict[str, Job] = {}
        self._active: str | None = None

    def start(self, settings: WaveRunSettings) -> str:
        with self._lock:
            if self._active is not None:
                raise self.RunInProgressError("a wave run is already in progress")
            job_id = uuid.uuid4().hex[:12]
            self._jobs[job_id] = Job(job_id=job_id)
            self._active = job_id
        threading.Thread(
            target=self._run, args=(job_id, settings), daemon=True,
        ).start()
        return job_id

    def _run(self, job_id: str, settings: WaveRunSettings) -> None:
        job = self._jobs[job_id]

        def progress(event: ProgressEvent) -> None:
            job.events.append(event)

        try:
            result = self._runner(settings, progress)
            job.result = result
            job.status = result.status
            job.run_id = result.run_id
            job.error = result.error
        except Exception as exc:  # noqa: BLE001 — never crash the worker
            job.status = "failed"
            job.error = str(exc)
            job.events.append(
                ProgressEvent("done", f"Run failed: {exc}", "error"))
        finally:
            job.done = True
            with self._lock:
                self._active = None

    def get(self, job_id: str) -> Job:
        return self._jobs[job_id]

    @property
    def active(self) -> bool:
        return self._active is not None


HistoryRunner = Callable[..., subprocess.CompletedProcess]


@dataclass
class HistoryJob:
    """One background run of ``scripts/build_history.py``."""
    job_id: str
    status: str = "running"          # running / success / failed
    started_at: str = ""
    finished_at: str | None = None
    returncode: int | None = None
    tail: str = ""
    error: str | None = None
    done: bool = False


class HistoryJobManager:
    """Single-flight background runner for the manual history rebuild.

    ``scripts/build_history.py`` is the ONLY step that pulls 6 months of
    CartonCloud consignments + packed orders (read-only —
    ``search_consignments`` / ``search_outbound_orders``); it can take
    several minutes. This mirrors ``JobManager``'s pattern (one job at a
    time, worker thread, buffered state) but shells the script as a
    subprocess — the same way ``scripts/peak_wave_watch.py`` shells
    ``build_dispatch.py`` / ``generate_waves.py`` — rather than calling a
    Python callable in-process, since ``build_history.py`` is a standalone
    CLI entrypoint, not a library function.
    """

    class RunInProgressError(RuntimeError):
        """Raised when a history rebuild is already active."""

    def __init__(
        self, repo_root: Path, runner: HistoryRunner = subprocess.run,
    ) -> None:
        self._repo_root = Path(repo_root)
        self._runner = runner
        self._lock = threading.Lock()
        self._jobs: dict[str, HistoryJob] = {}
        self._order: list[str] = []
        self._active: str | None = None

    def start(self) -> str:
        with self._lock:
            if self._active is not None:
                raise self.RunInProgressError(
                    "a history rebuild is already in progress")
            job_id = uuid.uuid4().hex[:12]
            self._jobs[job_id] = HistoryJob(
                job_id=job_id,
                started_at=datetime.now(timezone.utc).isoformat(),
            )
            self._order.append(job_id)
            self._active = job_id
        threading.Thread(
            target=self._run, args=(job_id,), daemon=True,
        ).start()
        return job_id

    def _run(self, job_id: str) -> None:
        job = self._jobs[job_id]
        script = self._repo_root / "scripts" / "build_history.py"
        try:
            proc = self._runner(
                [sys.executable, "-u", str(script)],
                cwd=str(self._repo_root),
                capture_output=True,
                text=True,
            )
            job.returncode = proc.returncode
            job.tail = (proc.stdout or "")[-2000:]
            if proc.returncode == 0:
                job.status = "success"
            else:
                job.status = "failed"
                job.error = (proc.stderr or proc.stdout or "")[-2000:]
        except Exception as exc:  # noqa: BLE001 — never crash the worker
            job.status = "failed"
            job.error = str(exc)
        finally:
            job.done = True
            job.finished_at = datetime.now(timezone.utc).isoformat()
            with self._lock:
                self._active = None

    def get(self, job_id: str) -> HistoryJob:
        return self._jobs[job_id]

    @property
    def active(self) -> bool:
        return self._active is not None

    def latest(self) -> HistoryJob | None:
        """Most recently started job, if any (for the console status line)."""
        if not self._order:
            return None
        return self._jobs[self._order[-1]]
