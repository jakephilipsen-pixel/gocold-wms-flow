import pandas as pd

from analysis.routing import (
    STREAM_BENCH, STREAM_BYPASS, STREAM_PALLET, StreamClassification)
from web import wave_manifest as wm


def _order(so_id, ref, stream, pf, run, cons="Acme"):
    return {"so_id": so_id, "so_ref": ref, "stream": stream,
            "total_cartons": pf * 60, "pallet_fraction": pf,
            "ts_packed": "2026-07-08T08:00:00+10:00", "run_group": run,
            "delivery_company": cons}


def _classification(rows):
    df = pd.DataFrame(rows)
    return StreamClassification(
        per_order=df, counts_by_stream=df["stream"].value_counts(),
        rule_hit_counts=pd.Series(dtype=int), threshold_used=0.31)


def test_combined_wave_carries_ref_driver_and_bench():
    # plan_waves' combine-zones packer only "closes" (releases) an
    # accumulating batch when a SUBSEQUENT unit overflows it — a batch that
    # exactly reaches the cap with nothing left to process stays the
    # trailing/held remainder (see test_plan_waves_immediate.py's
    # test_combine_zones_big_run_fills_whole_waves_and_holds_remainder). So a
    # 3rd small order on a different run is added here to trigger the
    # overflow-close of the SO-1/SO-2 batch on this non-final poll; it lands
    # in held (not in any wave) and isn't asserted on below.
    c = _classification([
        _order("o1", "SO-1", STREAM_BYPASS, 0.5, "Zone 3"),
        _order("o2", "SO-2", STREAM_BENCH, 0.5, "Zone 3"),
        _order("o3", "SO-3", STREAM_BYPASS, 0.2, "Zone 9"),
    ])
    waves = wm.waves_from_classification(c, poll="0910", final=False, already_released=set())
    assert len(waves) == 1
    w = waves[0]
    assert w.name == "Wave 01" and w.poll == "0910"
    refs = {o.ref: o for o in w.orders}
    assert refs["SO-1"].driver == "Zone 3" and refs["SO-1"].bench is False
    assert refs["SO-2"].bench is True


def test_already_released_orders_are_excluded():
    c = _classification([
        _order("o1", "SO-1", STREAM_BYPASS, 0.5, "Zone 3"),
        _order("o2", "SO-2", STREAM_BYPASS, 0.5, "Zone 3"),
    ])
    waves = wm.waves_from_classification(
        c, poll="1010", final=False, already_released={"o1"})
    # only o2 remains -> 0.5 pallet, under cap, held (final=False) -> no wave
    assert waves == []


def test_final_poll_flushes_remainder():
    c = _classification([_order("o1", "SO-1", STREAM_BYPASS, 0.3, "Zone 3")])
    waves = wm.waves_from_classification(
        c, poll="1310", final=True, already_released=set())
    assert len(waves) == 1 and waves[0].orders[0].ref == "SO-1"
