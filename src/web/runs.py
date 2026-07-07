"""Read wave run outputs from disk for the console viewer.

The run folder is the source of truth — manifest.json carries the
summary + per-wave stats, and per-wave CSVs carry the detail. No state
is held between requests.
"""
from __future__ import annotations

import json
from pathlib import Path

import pandas as pd


def _waves_base(repo_root: Path) -> Path:
    return repo_root / "data" / "processed" / "waves"


def list_runs(base: Path) -> list[dict]:
    """Newest-first list of run summaries. ``base`` is the waves dir."""
    runs = []
    if not base.exists():
        return runs
    for run_dir in sorted(base.iterdir(), reverse=True):
        manifest = run_dir / "manifest.json"
        if not run_dir.is_dir() or not manifest.exists():
            continue
        try:
            m = json.loads(manifest.read_text())
        except (json.JSONDecodeError, OSError):
            continue
        s = m.get("summary", {})
        runs.append({
            "run_id": run_dir.name,
            "generated_at": m.get("generated_at", ""),
            "n_waves": s.get("n_waves", 0),
            "n_orders": s.get("n_orders_total", 0),
            "n_skipped": s.get("n_orders_skipped", 0),
            "n_lines_unallocated": s.get("n_lines_unallocated", 0),
            "n_skus_unallocated": s.get("n_skus_unallocated", 0),
            "n_lines_carton_pick": s.get("n_lines_carton_pick", 0),
            "n_carton_picks_no_reserve": s.get("n_carton_picks_no_reserve", 0),
            "settings": m.get("settings", {}),
        })
    return runs


def _wave_badge_counts(run_dir: Path, wave_id: str) -> tuple[int, int]:
    """Count MLOR-risk / habitually-large orders for one wave.

    Reads the wave's own ``<wave_id>_orders.csv`` (written by
    ``write_wave_csvs`` — Task 11's ``mlor_risk``/``habitually_large``
    columns). A run written before Task 11 (no such columns, or no file
    at all) counts as zero rather than raising — the run-detail page
    should still render for older runs.
    """
    if not wave_id:
        return 0, 0
    orders_csv = run_dir / wave_id / f"{wave_id}_orders.csv"
    if not orders_csv.exists():
        return 0, 0
    try:
        df = pd.read_csv(orders_csv)
    except (pd.errors.EmptyDataError, OSError):
        return 0, 0
    n_mlor = int((df["mlor_risk"] == "yes").sum()) if "mlor_risk" in df.columns else 0
    n_large = (
        int((df["habitually_large"] == "yes").sum())
        if "habitually_large" in df.columns else 0
    )
    return n_mlor, n_large


def get_run(base: Path, run_id: str) -> dict:
    """Full manifest for one run + parsed skipped_orders.

    Each wave entry is enriched with ``n_mlor_risk`` / ``n_habitually_large``
    rollup counts (Task 11), read from that wave's orders.csv — the
    manifest itself (written by ``wave_runner``) doesn't carry these.
    """
    run_dir = base / run_id
    m = json.loads((run_dir / "manifest.json").read_text())
    skipped = []
    skipped_csv = run_dir / "skipped_orders.csv"
    if skipped_csv.exists():
        skipped = pd.read_csv(skipped_csv).fillna("").to_dict("records")
    for w in m.get("waves", []):
        n_mlor, n_large = _wave_badge_counts(run_dir, w.get("wave_id", ""))
        w["n_mlor_risk"] = n_mlor
        w["n_habitually_large"] = n_large
    m["run_id"] = run_id
    m["skipped"] = skipped
    return m


def _wave_manifest_meta(base: Path, run_id: str, wave_id: str) -> dict:
    """Wave-level manifest fields (stream/run_group/etc.) for the wave
    detail header.

    Best-effort: a missing/unreadable manifest, or a wave_id absent from
    it, yields empty defaults rather than raising — the pick/order CSVs
    remain the primary source of truth for this page either way.
    """
    defaults = {
        "stream": "", "run_group": "", "receive_date": None,
        "total_cartons": 0, "total_lines": 0, "estimated_walk_m": 0,
    }
    manifest_path = base / run_id / "manifest.json"
    if not manifest_path.exists():
        return defaults
    try:
        m = json.loads(manifest_path.read_text())
    except (json.JSONDecodeError, OSError):
        return defaults
    for w in m.get("waves", []):
        if w.get("wave_id") == wave_id:
            return {**defaults, **w}
    return defaults


def get_wave(base: Path, run_id: str, wave_id: str) -> dict:
    """Pick lines + orders for one wave, read from its CSVs, plus the
    wave's manifest metadata (stream/run_group/etc.) for the page header."""
    wave_dir = base / run_id / wave_id
    picks_csv = wave_dir / f"{wave_id}_picks.csv"
    orders_csv = wave_dir / f"{wave_id}_orders.csv"
    picks = (pd.read_csv(picks_csv).fillna("").to_dict("records")
             if picks_csv.exists() else [])
    orders = (pd.read_csv(orders_csv).fillna("").to_dict("records")
              if orders_csv.exists() else [])
    meta = _wave_manifest_meta(base, run_id, wave_id)
    return {"run_id": run_id, "wave_id": wave_id,
            "pick_lines": picks, "orders": orders, **meta}


def file_path(base: Path, run_id: str, wave_id: str, name: str) -> Path:
    """Validated path to a downloadable wave file (guards traversal)."""
    wave_dir = (base / run_id / wave_id).resolve()
    target = (wave_dir / name).resolve()
    if not str(target).startswith(str(wave_dir) + "/"):
        raise ValueError("path traversal rejected")
    if not target.exists():
        raise FileNotFoundError(name)
    return target
