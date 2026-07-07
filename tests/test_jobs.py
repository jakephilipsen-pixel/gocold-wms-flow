"""Tests for the single-run job managers (src/web/jobs.py)."""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

from web.jobs import HistoryJobManager, JobManager
from wave_runner import ProgressEvent, RunResult, WaveRunSettings


def _fake_pipeline(events, status="success"):
    def run(settings, progress):
        for e in events:
            progress(e)
        return RunResult("stamp", Path("/tmp/run"), {"n_waves": len(events)}, status)
    return run


def _wait(mgr, run_id, timeout=2.0):
    end = time.time() + timeout
    while time.time() < end:
        if mgr.get(run_id).done:
            return
        time.sleep(0.01)
    raise AssertionError("job did not finish in time")


def test_start_runs_and_buffers_events(tmp_path):
    events = [ProgressEvent("pull", "pulling"), ProgressEvent("done", "ok", "ok")]
    mgr = JobManager(runner=_fake_pipeline(events))
    run_id = mgr.start(WaveRunSettings(repo_root=tmp_path))
    _wait(mgr, run_id)
    job = mgr.get(run_id)
    assert job.status == "success"
    assert [e.stage for e in job.events] == ["pull", "done"]


def test_second_start_while_active_is_rejected(tmp_path):
    def slow(settings, progress):
        time.sleep(0.3)
        progress(ProgressEvent("done", "ok", "ok"))
        return RunResult("s", Path("/tmp"), {}, "success")
    mgr = JobManager(runner=slow)
    first = mgr.start(WaveRunSettings(repo_root=tmp_path))
    try:
        mgr.start(WaveRunSettings(repo_root=tmp_path))
        assert False, "expected RunInProgressError"
    except mgr.RunInProgressError:
        pass
    _wait(mgr, first)


def test_failed_pipeline_is_captured_not_raised(tmp_path):
    def boom(settings, progress):
        raise RuntimeError("kaboom")
    mgr = JobManager(runner=boom)
    run_id = mgr.start(WaveRunSettings(repo_root=tmp_path))
    _wait(mgr, run_id)
    job = mgr.get(run_id)
    assert job.status == "failed"
    assert "kaboom" in (job.error or "")


def _wait_history(mgr, job_id, timeout=2.0):
    end = time.time() + timeout
    while time.time() < end:
        if mgr.get(job_id).done:
            return
        time.sleep(0.01)
    raise AssertionError("history job did not finish in time")


def test_history_job_runs_and_reports_success(tmp_path):
    calls = []

    def fake_runner(cmd, **kwargs):
        calls.append((cmd, kwargs.get("cwd")))
        return subprocess.CompletedProcess(cmd, 0, stdout="done", stderr="")

    mgr = HistoryJobManager(tmp_path, runner=fake_runner)
    job_id = mgr.start()
    _wait_history(mgr, job_id)

    job = mgr.get(job_id)
    assert job.status == "success"
    assert job.returncode == 0
    assert calls and calls[0][1] == str(tmp_path)
    assert "build_history.py" in calls[0][0][-1]


def test_history_job_second_start_while_active_is_rejected(tmp_path):
    def slow(cmd, **kwargs):
        time.sleep(0.3)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    mgr = HistoryJobManager(tmp_path, runner=slow)
    first = mgr.start()
    try:
        mgr.start()
        assert False, "expected RunInProgressError"
    except HistoryJobManager.RunInProgressError:
        pass
    _wait_history(mgr, first)


def test_history_job_failure_captured_not_raised(tmp_path):
    def boom(cmd, **kwargs):
        raise RuntimeError("no CC creds")

    mgr = HistoryJobManager(tmp_path, runner=boom)
    job_id = mgr.start()
    _wait_history(mgr, job_id)

    job = mgr.get(job_id)
    assert job.status == "failed"
    assert "no CC creds" in (job.error or "")


def test_history_job_nonzero_returncode_is_failed(tmp_path):
    def fake_runner(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd, 1, stdout="", stderr="missing CC_CLIENT_ID")

    mgr = HistoryJobManager(tmp_path, runner=fake_runner)
    job_id = mgr.start()
    _wait_history(mgr, job_id)

    job = mgr.get(job_id)
    assert job.status == "failed"
    assert job.returncode == 1
    assert "missing CC_CLIENT_ID" in (job.error or "")


def test_history_job_latest_returns_most_recent(tmp_path):
    def fake_runner(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    mgr = HistoryJobManager(tmp_path, runner=fake_runner)
    assert mgr.latest() is None
    first = mgr.start()
    _wait_history(mgr, first)
    second = mgr.start()
    _wait_history(mgr, second)
    assert mgr.latest().job_id == second
