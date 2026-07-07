"""plan_waves: runs release a wave once they fill >= 1.0 pallet of cube;
underfilled runs are held for the next poll and flushed at the final cutoff.
Pallet jobs accumulate by run; only unclassified stays an immediate side-sheet.
(Operator rules 2026-07-07.)"""
from __future__ import annotations

import pandas as pd

from analysis.routing import (
    STREAM_BENCH,
    STREAM_BYPASS,
    STREAM_PALLET,
    STREAM_UNCLASSIFIED,
    StreamClassification,
    plan_waves,
)

_TS = "2026-06-07T08:00:00+10:00"


def _classification(rows: list[dict]) -> StreamClassification:
    df = pd.DataFrame(rows)
    return StreamClassification(
        per_order=df,
        counts_by_stream=df["stream"].value_counts(),
        rule_hit_counts=pd.Series(dtype=int),
        threshold_used=0.7,
    )


def _order(so_id, stream, pf, run="RUN-A"):
    return {"so_id": so_id, "stream": stream, "total_cartons": pf * 60,
            "pallet_fraction": pf, "ts_packed": _TS, "predicted_run": run}


def test_run_releases_when_it_fills_a_pallet():
    c = _classification([_order("p1", STREAM_BYPASS, 0.6), _order("p2", STREAM_BYPASS, 0.6)])
    plan = plan_waves(c, run_group_col="predicted_run")
    assert len(plan.per_wave) == 1
    assert plan.per_wave.iloc[0]["release_reason"] == "filled_pallet"
    assert plan.per_wave.iloc[0]["order_count"] == 2
    assert plan.held_order_ids == []


def test_underfilled_run_is_held_for_next_poll():
    c = _classification([_order("s1", STREAM_BYPASS, 0.3)])
    plan = plan_waves(c, run_group_col="predicted_run", hold_underfilled=True)
    assert plan.per_wave.empty              # nothing released
    assert plan.held_order_ids == ["s1"]    # left in awaiting pick and pack


def test_final_cutoff_poll_flushes_underfilled():
    c = _classification([_order("s1", STREAM_BYPASS, 0.3)])
    plan = plan_waves(c, run_group_col="predicted_run", hold_underfilled=False)
    assert len(plan.per_wave) == 1
    assert plan.per_wave.iloc[0]["release_reason"] == "cutoff_release"
    assert plan.held_order_ids == []


def test_pallet_job_releases_on_its_own_and_is_never_held():
    # A partial pallet job (0.6, below the 0.81 accumulate bar) still releases —
    # pallet jobs are not subject to the undersized hold rule.
    c = _classification([_order("pj", STREAM_PALLET, 0.6)])
    plan = plan_waves(c, run_group_col="predicted_run", hold_underfilled=True)
    assert len(plan.per_wave) == 1
    assert plan.per_wave.iloc[0]["stream"] == STREAM_PALLET
    assert plan.per_wave.iloc[0]["release_reason"] == "pallet"
    assert plan.held_order_ids == []


def test_distinct_runs_do_not_merge():
    c = _classification([
        _order("a1", STREAM_BYPASS, 0.7, run="RUN-A"),
        _order("a2", STREAM_BYPASS, 0.7, run="RUN-A"),
        _order("b1", STREAM_BYPASS, 0.4, run="RUN-B"),
    ])
    plan = plan_waves(c, run_group_col="predicted_run", hold_underfilled=True)
    # RUN-A fills a pallet and releases; RUN-B (0.4) is held
    assert list(plan.per_wave["run_group"]) == ["RUN-A"]
    assert plan.held_order_ids == ["b1"]


def test_subzero_undersized_orders_release_immediately_never_held():
    # SubZero runs are exempt from the accumulation hold: even a tiny undersized
    # order releases on the poll it arrives, never waiting to fill a pallet.
    c = _classification([_order("z1", STREAM_BYPASS, 0.2, run="SUB ZERO")])
    plan = plan_waves(c, run_group_col="predicted_run", hold_underfilled=True)
    assert len(plan.per_wave) == 1
    assert plan.per_wave.iloc[0]["run_group"] == "SUB ZERO"
    assert plan.per_wave.iloc[0]["release_reason"] == "no_accumulate"
    assert plan.per_wave.iloc[0]["order_count"] == 1
    assert plan.held_order_ids == []


def test_non_subzero_run_still_accumulates_and_holds():
    # A tiny non-exempt run is still held (guards against the exemption leaking).
    c = _classification([_order("s1", STREAM_BYPASS, 0.2, run="RUN-A")])
    plan = plan_waves(c, run_group_col="predicted_run", hold_underfilled=True)
    assert plan.per_wave.empty
    assert plan.held_order_ids == ["s1"]


def test_combine_zones_pools_small_runs_into_a_mixed_wave():
    # 3 small whole runs (bypass + bench, fully combined), 0.4 pallet each.
    # Two fit in a <= 1.0 wave (0.8); the third can't (1.2 > cap) so it holds —
    # and no run is split across the boundary.
    c = _classification([
        _order("a", STREAM_BYPASS, 0.4, run="RUN-A"),
        _order("b", STREAM_BENCH, 0.4, run="RUN-B"),
        _order("d", STREAM_BYPASS, 0.4, run="RUN-C"),
    ])
    plan = plan_waves(c, run_group_col="predicted_run", combine_zones=True,
                      hold_underfilled=True)
    assert len(plan.per_wave) == 1
    w = plan.per_wave.iloc[0]
    assert w["run_group"] == "MIXED"
    assert w["release_reason"] == "combined_pallet"
    assert w["order_count"] == 2                 # two whole runs, not a split
    assert len(plan.held_order_ids) == 1         # third run held for next poll
    # released orders each keep their own driver for the post-pick sort
    rel = plan.per_order_assignment
    drivers = dict(zip(rel["so_id"], rel["driver"]))
    assert set(drivers) == {"a", "b"}
    assert drivers == {"a": "RUN-A", "b": "RUN-B"}


def test_combine_zones_big_run_fills_whole_waves_and_holds_remainder():
    # One busy run, five 0.5-pallet orders = 2.5 -> two full waves + 0.5 held.
    c = _classification([_order(f"x{i}", STREAM_BYPASS, 0.5, run="RUN-A")
                         for i in range(5)])
    plan = plan_waves(c, run_group_col="predicted_run", combine_zones=True,
                      hold_underfilled=True)
    assert len(plan.per_wave) == 2
    assert (plan.per_wave["release_reason"] == "combined_pallet").all()
    assert list(plan.per_wave["order_count"]) == [2, 2]
    assert len(plan.held_order_ids) == 1


def test_combine_zones_final_poll_flushes_remainder():
    c = _classification([_order("s", STREAM_BYPASS, 0.3, run="RUN-A")])
    plan = plan_waves(c, run_group_col="predicted_run", combine_zones=True,
                      hold_underfilled=False)
    assert len(plan.per_wave) == 1
    assert plan.per_wave.iloc[0]["release_reason"] == "cutoff_release"
    assert plan.per_wave.iloc[0]["run_group"] == "MIXED"
    assert plan.held_order_ids == []


def test_combine_zones_subzero_exempt_and_kept_separate():
    c = _classification([
        _order("z", STREAM_BYPASS, 0.2, run="SUB ZERO"),
        _order("a", STREAM_BYPASS, 0.3, run="RUN-A"),
    ])
    plan = plan_waves(c, run_group_col="predicted_run", combine_zones=True,
                      hold_underfilled=True)
    # SubZero releases now (own wave, its own driver); RUN-A (0.3) is held
    reasons = dict(zip(plan.per_wave["run_group"], plan.per_wave["release_reason"]))
    assert reasons == {"SUB ZERO": "no_accumulate"}
    assert plan.held_order_ids == ["a"]


def test_combine_zones_pallet_jobs_still_release_on_own():
    c = _classification([
        _order("p", STREAM_PALLET, 0.6, run="RUN-A"),
        _order("a", STREAM_BYPASS, 0.3, run="RUN-A"),
    ])
    plan = plan_waves(c, run_group_col="predicted_run", combine_zones=True,
                      hold_underfilled=True)
    pallet = plan.per_wave[plan.per_wave["stream"] == STREAM_PALLET]
    assert len(pallet) == 1 and pallet.iloc[0]["release_reason"] == "pallet"


def test_only_unclassified_is_the_immediate_side_sheet():
    c = _classification([
        _order("u1", STREAM_UNCLASSIFIED, 0.2),
        _order("p1", STREAM_PALLET, 1.5),
        _order("b1", STREAM_BENCH, 0.1),
    ])
    plan = plan_waves(c, run_group_col="predicted_run", include_immediate_streams=True)
    unc = plan.per_wave[plan.per_wave["stream"] == STREAM_UNCLASSIFIED]
    assert len(unc) == 1 and unc.iloc[0]["release_reason"] == "immediate"
    pallet = plan.per_wave[plan.per_wave["stream"] == STREAM_PALLET]
    assert not pallet.empty and (pallet["release_reason"] != "immediate").all()
