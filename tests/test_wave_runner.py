"""Tests for the shared wave-generation core (src/wave_runner.py)."""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from wave_runner import (
    ADDRESS_PROFILE_REL,
    ProgressEvent,
    RunResult,
    WaveRunSettings,
    run_wave_generation,
)

_ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _seed_address_profile():
    """``run_wave_generation`` (Task 10 — split_policy wiring) now requires a
    cached address profile via ``load_address_profile``, which clean-fails if
    absent. These tests all point ``repo_root`` at the real repo root
    (matching the existing convention for the dims/rules files it also
    reads), so seed a small parquet there for the test and restore whatever
    was there before — ``*.parquet`` is gitignored, so this never touches
    version control either way.
    """
    path = _ROOT / ADDRESS_PROFILE_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    original = path.read_bytes() if path.exists() else None
    pd.DataFrame({
        "address_key": ["placeholder none none"],
        "order_count": [0],
        "median_pallet_fraction": [0.0],
        "is_habitually_large": [False],
    }).to_parquet(path)
    try:
        yield
    finally:
        if original is not None:
            path.write_bytes(original)
        else:
            path.unlink(missing_ok=True)


def _write_dispatch_plan(dir_path, rows):
    """Write a minimal suggested_runs.csv so wave_runner can link runs.

    rows: list of (so_id, predicted_run, flag) tuples.
    """
    import pandas as pd
    dir_path.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(
        [(f"ref-{sid}", sid, run, 0.9, flag) for sid, run, flag in rows],
        columns=["so_ref", "so_id", "predicted_run", "confidence", "flag"],
    ).to_csv(dir_path / "suggested_runs.csv", index=False)


def test_settings_defaults_pull_from_analysis_constants():
    s = WaveRunSettings(repo_root=Path("/tmp/repo"))
    assert s.status == "AWAITING_PICK_AND_PACK"
    assert s.customer_name == "The Forage Company"
    assert s.pallet_fraction_threshold == 0.51
    assert s.early_release_cartons == 30
    # Task 10: default grouping key switched from the dispatch-predicted run
    # to split_policy's run_group (DC consolidation / run / state fallback).
    assert s.run_group_col == "run_group"
    assert s.lines_per_hour == 60
    assert s.pallet_ratio == 0.9
    assert s.include_pallet_sheets is True
    assert s.dispatch_plan_dir is None
    assert s.mlor_policy_path is None


def test_progress_event_levels_default_info():
    e = ProgressEvent(stage="pull", message="pulling orders")
    assert e.level == "info"
    assert e.data == {}


def test_run_result_holds_summary():
    r = RunResult(
        run_id="20260604_081200",
        out_dir=Path("/tmp/run"),
        summary={"n_waves": 3},
        status="success",
    )
    assert r.status == "success"
    assert r.summary["n_waves"] == 3
    assert r.error is None


def test_latest_file_picks_newest(tmp_path):
    from wave_runner import _latest_file
    old = tmp_path / "dims_2026-05-11.xlsx"
    new = tmp_path / "dims_2026-05-13.xlsx"
    old.write_text("a")
    new.write_text("b")
    import os, time
    os.utime(old, (time.time() - 100, time.time() - 100))
    assert _latest_file(tmp_path, "dims_*.xlsx") == new


def test_load_dotenv_sets_missing_keys(tmp_path, monkeypatch):
    from wave_runner import _load_dotenv
    env = tmp_path / ".env"
    env.write_text('FOO="bar"\n# comment\nBAZ=qux\n')
    monkeypatch.delenv("FOO", raising=False)
    monkeypatch.delenv("BAZ", raising=False)
    _load_dotenv(env)
    import os
    assert os.environ["FOO"] == "bar"
    assert os.environ["BAZ"] == "qux"


def test_settings_dict_records_min_full_cartons(tmp_path):
    from wave_runner import WaveRunSettings, _settings_dict
    s = WaveRunSettings(repo_root=tmp_path, min_full_cartons=2)
    d = _settings_dict(s, tmp_path / "audit.parquet")
    assert d["min_full_cartons"] == 2


# ---------------------------------------------------------------------------
# run_wave_generation — end-to-end against the real pipeline (no network).
# ---------------------------------------------------------------------------


def _fake_order(so_ref, code, qty=5):
    """A minimal CC outbound order shaped to feed the REAL flattener.

    Mirrors exactly the keys ``scripts/extract.py:_flatten_outbound_order_lines``
    reads, so it explodes into one usable per-line row (so_id, product_code,
    quantity, customer_id, delivery_* …). The SOH pull is stubbed by the
    ``fake_cc`` fixture to return a live location for ``SOME-SKU``, so location
    resolution now succeeds and the order can be waved — the pipeline runs
    end-to-end and writes a manifest.
    """
    return {
        "id": f"id-{so_ref}",
        "status": "AWAITING_PICK_AND_PACK",
        "references": {"customer": so_ref, "numericId": "999001"},
        "customer": {
            "id": "d4810e1e-91ab-43ed-b68e-b72bd858b122",
            "name": "The Forage Company",
        },
        "warehouse": {"name": "Default"},
        "details": {
            "urgent": False,
            "deliver": {
                "requiredDate": "2026-06-05",
                "address": {
                    "companyName": "Test Co",
                    "suburb": "Scoresby",
                    "state": {"code": "VIC"},
                    "postcode": "3179",
                },
            },
        },
        "timestamps": {
            "created": {"time": "2026-06-04T08:00:00+10:00"},
            "modified": {"time": "2026-06-04T08:05:00+10:00"},
            "packed": {"time": None},
            "dispatched": {"time": None},
        },
        "items": [
            {
                "details": {
                    "product": {
                        "id": f"prod-{code}",
                        "references": {"code": code},
                        "name": f"Product {code}",
                    },
                    "unitOfMeasure": {"type": "EA", "name": "Each"},
                },
                "measures": {"quantity": qty},
                "properties": {"batch": "20271002", "expiryDate": "2027-10-02"},
            }
        ],
    }


@pytest.fixture
def fake_cc(monkeypatch):
    """Patch the live CC pull + client construction to avoid network."""
    monkeypatch.setattr(
        "wave_runner.CartonCloudClient.from_env",
        classmethod(lambda cls, **kw: object()),
    )
    # SOH is now mandatory every gen — stub it to a single live location so
    # the pipeline runs end-to-end and produces a real wave.
    monkeypatch.setattr(
        "wave_runner.get_sku_locations",
        lambda client, **kw: [
            {"product_code": "SOME-SKU", "location_name": "AA-01-01",
             "location_id": "id-1", "qty": 5, "uom": "EA"},
        ],
    )
    # config/mlor_policy.toml is empty (no company/address entries) in this
    # repo, so no destination in these fixtures is ever MLOR-listed and
    # get_soh_by_expiry should never be reached — guard that with a hard
    # failure instead of silently trying to hit live CC if that assumption
    # ever breaks.
    def _unexpected_soh_by_expiry(client, **kw):
        raise AssertionError(
            "get_soh_by_expiry should not be called — no MLOR-listed "
            "destination in these fixtures (config/mlor_policy.toml is empty)")
    monkeypatch.setattr(
        "wave_runner.get_soh_by_expiry", _unexpected_soh_by_expiry)
    return monkeypatch


def test_run_emits_progress_and_writes_run(tmp_path, fake_cc):
    orders = [_fake_order("SO-1", "SOME-SKU")]
    fake_cc.setattr(
        "wave_runner.search_outbound_orders",
        lambda client, **kw: iter(orders),
    )
    events: list[ProgressEvent] = []
    plan_dir = tmp_path / "dispatch"
    _write_dispatch_plan(plan_dir, [("id-SO-1", "RUN-A", "stable")])
    settings = WaveRunSettings(
        repo_root=_ROOT, out_dir=tmp_path / "waves",
        dispatch_plan_dir=plan_dir)
    result = run_wave_generation(settings, events.append)

    assert result.status in {"success", "empty"}
    assert [e.stage for e in events][:1] == ["pull"]
    assert any(e.stage == "done" for e in events)
    assert (result.out_dir / "manifest.json").exists()


def test_run_with_no_orders_is_empty(tmp_path, fake_cc):
    fake_cc.setattr(
        "wave_runner.search_outbound_orders",
        lambda client, **kw: iter([]),
    )
    events: list[ProgressEvent] = []
    plan_dir = tmp_path / "dispatch"
    _write_dispatch_plan(plan_dir, [("id-SO-1", "RUN-A", "stable")])
    settings = WaveRunSettings(
        repo_root=_ROOT, out_dir=tmp_path / "waves",
        dispatch_plan_dir=plan_dir)
    result = run_wave_generation(settings, events.append)
    assert result.status == "empty"
    assert (result.out_dir / "index.md").exists()
    assert (result.out_dir / "manifest.json").exists()


def test_soh_failure_fails_the_run(tmp_path, fake_cc):
    from cc_client import CartonCloudError
    orders = [_fake_order("SO-1", "SOME-SKU")]
    fake_cc.setattr(
        "wave_runner.search_outbound_orders",
        lambda client, **kw: iter(orders),
    )

    def boom(client, **kw):
        raise CartonCloudError("SOH report-run timed out")

    fake_cc.setattr("wave_runner.get_sku_locations", boom)
    events: list[ProgressEvent] = []
    plan_dir = tmp_path / "dispatch"
    _write_dispatch_plan(plan_dir, [("id-SO-1", "RUN-A", "stable")])
    settings = WaveRunSettings(
        repo_root=_ROOT, out_dir=tmp_path / "waves",
        dispatch_plan_dir=plan_dir)
    result = run_wave_generation(settings, events.append)
    assert result.status == "failed"
    assert any(e.level == "error" for e in events)
    assert not (result.out_dir / "manifest.json").exists()


def test_run_grouping_requires_a_dispatch_plan(tmp_path, fake_cc):
    orders = [_fake_order("SO-1", "SOME-SKU")]
    fake_cc.setattr(
        "wave_runner.search_outbound_orders",
        lambda client, **kw: iter(orders),
    )
    events: list[ProgressEvent] = []
    # predicted_run grouping but NO dispatch plan anywhere -> clean fail.
    # run_group_col must be set explicitly here — Task 10 changed the
    # WaveRunSettings default to "run_group" (split_policy's own grouping
    # key, always populated), which no longer needs a dispatch plan to
    # avoid this guard.
    settings = WaveRunSettings(
        repo_root=_ROOT, out_dir=tmp_path / "waves",
        dispatch_plan_dir=tmp_path / "does-not-exist",
        run_group_col="predicted_run")
    result = run_wave_generation(settings, events.append)
    assert result.status == "failed"
    assert any("dispatch plan" in e.message.lower()
               for e in events if e.level == "error")


def test_index_lists_skus_to_measure(tmp_path, fake_cc):
    # SOME-SKU is not in the real dims file -> it should appear in the
    # "SKUs to measure" section of index.md.
    orders = [_fake_order("SO-1", "SOME-SKU")]
    fake_cc.setattr(
        "wave_runner.search_outbound_orders",
        lambda client, **kw: iter(orders),
    )
    plan_dir = tmp_path / "dispatch"
    _write_dispatch_plan(plan_dir, [("id-SO-1", "RUN-A", "stable")])
    settings = WaveRunSettings(
        repo_root=_ROOT, out_dir=tmp_path / "waves",
        dispatch_plan_dir=plan_dir)
    result = run_wave_generation(settings, [].append)
    index = (result.out_dir / "index.md").read_text()
    assert "SKUs to measure" in index
    assert "SOME-SKU" in index


def test_carton_split_is_a_noop_with_cube_only_cc_dims(tmp_path, fake_cc):
    """Task 10 regression guard for the each->carton split (step 7).

    Before Task 10, wave_runner's dims came from the capture-template
    ``dims_*.xlsx`` file, which carries ``inner_pack_qty`` for combo SKUs —
    a qty spanning full cartons would convert to a CTN pick line. Task 10
    swaps the dims source to the CC product-master export
    (``analysis.cc_dims.load_cc_dims``), which is STRICTLY CUBE-ONLY:
    ``inner_pack_qty`` is always NaN (see analysis/cc_dims.py docstring).

    This must not crash ``split_lines`` (Deliverable B) — it should just
    leave every line as EA. Uses a real, active SKU from
    data/dims/product-master.xlsx with a qty that *would* have converted
    under the old capture-template dims, to prove the no-conversion
    behaviour is really coming from the dims source and not from some
    other guard.
    """
    import pandas as pd
    from analysis import PICK_UOM_CARTON, PICK_UOM_EACH

    sku = "AE-BLA"  # real, active SKU in data/dims/product-master.xlsx
    orders = [_fake_order("SO-1", sku, qty=48)]
    fake_cc.setattr(
        "wave_runner.search_outbound_orders",
        lambda client, **kw: iter(orders),
    )
    fake_cc.setattr(
        "wave_runner.get_sku_locations",
        lambda client, **kw: [
            {"product_code": sku, "location_name": "AA-01-01",
             "qty": 100, "uom_name": "Each"},
        ],
    )
    events: list[ProgressEvent] = []
    plan_dir = tmp_path / "dispatch"
    _write_dispatch_plan(plan_dir, [("id-SO-1", "RUN-A", "stable")])
    settings = WaveRunSettings(
        repo_root=_ROOT, out_dir=tmp_path / "waves",
        dispatch_plan_dir=plan_dir, min_full_cartons=1,
        hold_underfilled=False)   # release the single small order so we can inspect its picks
    result = run_wave_generation(settings, events.append)

    assert result.status == "success", [
        e.message for e in events if e.level == "error"]
    conversions = [e for e in events if "carton-pick lines produced" in e.message]
    assert not conversions, (
        "no CTN conversion should occur — CC product-master dims carry no "
        "inner_pack_qty")

    picks_csvs = list(result.out_dir.glob("*/*_picks.csv"))
    assert picks_csvs, "no picks CSVs written for the generated wave(s)"
    picks = pd.concat(
        [pd.read_csv(p) for p in picks_csvs], ignore_index=True)
    rows = picks[picks["product_code"] == sku]
    assert not rows.empty, f"expected pick line(s) for {sku}, got:\n{picks}"
    assert (rows["pick_uom"] == PICK_UOM_EACH).all()
    assert PICK_UOM_CARTON not in rows["pick_uom"].unique()


def test_cube_only_dims_classify_to_bypass_with_run_group(
        tmp_path, fake_cc, monkeypatch):
    """Task 10 keystone: split_policy wiring end-to-end.

    Cube-only CC dims have ``pickbench=None`` for every SKU (no pickbench
    flag on the product-master export); wave_runner fills that to False
    (operator decision 2026-07-07: no pickbench dim -> treat as
    direct-to-pallet). Confirms the order lands in STREAM_BYPASS
    (``2_wave_bypass``) rather than being swallowed by
    ``0_unclassified``, and that ``classification.per_order`` (produced
    by ``analysis.split_policy.classify``) carries the new ``run_group``
    column.
    """
    import wave_runner as wr

    sku = "AE-BLA"  # real, active SKU in data/dims/product-master.xlsx
    orders = [_fake_order("SO-1", sku, qty=2)]
    fake_cc.setattr(
        "wave_runner.search_outbound_orders",
        lambda client, **kw: iter(orders),
    )
    fake_cc.setattr(
        "wave_runner.get_sku_locations",
        lambda client, **kw: [
            {"product_code": sku, "location_name": "AA-01-01",
             "qty": 5, "uom_name": "Each"},
        ],
    )

    captured = {}
    real_classify = wr.split_classify

    def spy(*args, **kwargs):
        out = real_classify(*args, **kwargs)
        captured["classification"] = out
        return out

    monkeypatch.setattr("wave_runner.split_classify", spy)

    events: list[ProgressEvent] = []
    # A "stable" dispatch flag so R2b (untrustworthy-run -> pallet) doesn't
    # mask the pickbench-driven rule (R7) this test is targeting — an
    # order absent from a real dispatch plan gets flagged "no_run" (which
    # IS in FLAGGED_DISPATCH) and would force STREAM_PALLET regardless.
    plan_dir = tmp_path / "dispatch"
    _write_dispatch_plan(plan_dir, [("id-SO-1", "RUN-A", "stable")])
    settings = WaveRunSettings(
        repo_root=_ROOT, out_dir=tmp_path / "waves",
        dispatch_plan_dir=plan_dir)
    result = run_wave_generation(settings, events.append)

    assert result.status == "success", [
        e.message for e in events if e.level == "error"]
    classification = captured["classification"]
    assert "run_group" in classification.per_order.columns
    counts = classification.counts_by_stream
    assert counts.get("2_wave_bypass", 0) >= 1
    assert counts.get("0_unclassified", 0) == 0


def test_cli_main_builds_settings_and_runs(tmp_path, monkeypatch):
    """The CLI wrapper delegates to run_wave_generation with parsed flags."""
    import importlib.util
    import sys

    spec = importlib.util.spec_from_file_location(
        "_gen_waves", _ROOT / "scripts" / "generate_waves.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    captured = {}

    def fake_run(settings, progress):
        captured["settings"] = settings
        progress(ProgressEvent("done", "ok", "ok"))
        return RunResult("stamp", tmp_path, {"n_waves": 0}, "empty")

    monkeypatch.setattr(mod, "run_wave_generation", fake_run)
    monkeypatch.setattr(
        sys, "argv",
        ["generate_waves.py", "--early-release-cartons", "25",
         "--pallet-fraction-threshold", "0.65"])
    rc = mod.main()
    assert rc == 0
    assert captured["settings"].early_release_cartons == 25
    assert captured["settings"].pallet_fraction_threshold == 0.65
