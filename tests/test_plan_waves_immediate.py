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
