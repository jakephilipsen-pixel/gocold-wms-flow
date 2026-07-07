"""plan_waves: pallet accumulates by run (operator 2026-07-07); only
unclassified (missing dims) remains an immediate side-sheet."""
from __future__ import annotations

import pandas as pd

from analysis.routing import (
    STREAM_BENCH,
    STREAM_PALLET,
    STREAM_UNCLASSIFIED,
    StreamClassification,
    plan_waves,
)


def _classification(rows: list[dict]) -> StreamClassification:
    df = pd.DataFrame(rows)
    return StreamClassification(
        per_order=df,
        counts_by_stream=df["stream"].value_counts(),
        rule_hit_counts=pd.Series(dtype=int),
        threshold_used=0.7,
    )


_TS = "2026-06-07T08:00:00+10:00"


def test_pallet_is_no_longer_excluded_and_accumulates():
    # Pallet jobs used to be excluded unless include_immediate_streams=True.
    # Now they always group by run and accumulate on the poll schedule.
    c = _classification([
        {"so_id": "p1", "stream": STREAM_PALLET, "total_cartons": 80,
         "ts_packed": _TS, "predicted_run": "RUN-A"},
    ])
    plan = plan_waves(c, run_group_col="predicted_run")  # default: no immediate
    assert not plan.per_wave.empty
    w = plan.per_wave.iloc[0]
    assert w["stream"] == STREAM_PALLET
    assert w["release_reason"] != "immediate"   # accumulates, not a standalone sheet


def test_pallet_groups_by_run():
    # Two pallet orders on RUN-A ride RUN-A's wave; RUN-B forms its own. A high
    # early-release keeps same-run orders together instead of splitting them.
    c = _classification([
        {"so_id": "p1", "stream": STREAM_PALLET, "total_cartons": 80,
         "ts_packed": _TS, "predicted_run": "RUN-A"},
        {"so_id": "p2", "stream": STREAM_PALLET, "total_cartons": 70,
         "ts_packed": _TS, "predicted_run": "RUN-A"},
        {"so_id": "p3", "stream": STREAM_PALLET, "total_cartons": 60,
         "ts_packed": _TS, "predicted_run": "RUN-B"},
    ])
    plan = plan_waves(c, run_group_col="predicted_run", early_release_cartons=1000)
    pallet = plan.per_wave[plan.per_wave["stream"] == STREAM_PALLET]
    by_run = pallet.set_index("run_group")["order_count"].to_dict()
    assert by_run == {"RUN-A": 2, "RUN-B": 1}


def test_only_unclassified_is_the_immediate_side_sheet():
    c = _classification([
        {"so_id": "u1", "stream": STREAM_UNCLASSIFIED, "total_cartons": 10,
         "ts_packed": _TS, "predicted_run": "RUN-A"},
        {"so_id": "p1", "stream": STREAM_PALLET, "total_cartons": 80,
         "ts_packed": _TS, "predicted_run": "RUN-A"},
        {"so_id": "b1", "stream": STREAM_BENCH, "total_cartons": 5,
         "ts_packed": _TS, "predicted_run": "RUN-A"},
    ])
    plan = plan_waves(
        c, run_group_col="predicted_run", include_immediate_streams=True)
    unc = plan.per_wave[plan.per_wave["stream"] == STREAM_UNCLASSIFIED]
    assert len(unc) == 1 and unc.iloc[0]["release_reason"] == "immediate"
    # pallet is present but NOT immediate anymore
    pallet = plan.per_wave[plan.per_wave["stream"] == STREAM_PALLET]
    assert not pallet.empty and (pallet["release_reason"] != "immediate").all()
