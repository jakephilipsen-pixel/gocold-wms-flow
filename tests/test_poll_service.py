from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd

from analysis.routing import STREAM_BENCH, STREAM_BYPASS, StreamClassification
from web import released_state as rs
from web import wave_manifest as wm
from web.poll_service import PollService
from web.wave_manifest import ManifestOrder, ManifestWave
from wave_runner import WaveRunSettings

MEL = ZoneInfo("Australia/Melbourne")


def _svc(tmp_path, run_poll_fn):
    settings = WaveRunSettings(repo_root=tmp_path)
    return PollService(settings, tmp_path / "manifests",
                       client_factory=lambda: object(), run_poll_fn=run_poll_fn)


# Mirrors tests/test_wave_manifest.py's synthetic-classification helpers so
# this test can wire run_poll_fn to the REAL waves_from_classification.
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


def test_run_once_writes_pdf_and_records_state(tmp_path):
    waves = [ManifestWave("Wave 01", "0910", "Zone 3", 1, 0.9, 40,
                          [ManifestOrder("SO-1", "Zone 3", False, "o1")])]
    svc = _svc(tmp_path, lambda *a, **k: waves)
    rec = svc.run_once(datetime(2026, 7, 8, 9, 11, tzinfo=MEL))
    assert rec is not None and rec.poll == "0910" and rec.n_waves == 1
    assert Path(rec.pdf_path).exists()
    st = svc.status(datetime(2026, 7, 8, 9, 12, tzinfo=MEL))
    assert st["ready"] is True and st["latest"]["n_waves"] == 1


def test_run_once_swallows_errors(tmp_path):
    def boom(*a, **k):
        raise RuntimeError("CC down")
    svc = _svc(tmp_path, boom)
    rec = svc.run_once(datetime(2026, 7, 8, 9, 11, tzinfo=MEL))
    assert rec is None
    assert svc.status(datetime(2026, 7, 8, 9, 12, tzinfo=MEL))["ready"] is False


def test_final_poll_flag_passed_through(tmp_path):
    seen = {}
    def spy(settings, client, *, poll, final, already_released):
        seen["final"] = final; return []
    svc = _svc(tmp_path, spy)
    svc.run_once(datetime(2026, 7, 8, 13, 11, tzinfo=MEL))
    assert seen["final"] is True


def test_delta_round_trip_through_real_waves_from_classification(tmp_path):
    """The existing tests above mock run_poll_fn entirely, so the core
    guarantee — a poll records released so_ids in state, and the NEXT poll
    on the same open set yields no new waves — is never exercised through
    run_once -> add_poll -> reload -> already_released. Wire run_poll_fn to
    the REAL web.wave_manifest.waves_from_classification over a fixed
    synthetic classification (same shape as tests/test_wave_manifest.py) so
    the delta flows through real state, not a mock.
    """
    classification = _classification([
        _order("o1", "SO-1", STREAM_BYPASS, 0.5, "Zone 3"),
        _order("o2", "SO-2", STREAM_BENCH, 0.5, "Zone 3"),
        _order("o3", "SO-3", STREAM_BYPASS, 0.2, "Zone 9"),
    ])

    def run_poll_fn(settings, client, *, poll, final, already_released):
        return wm.waves_from_classification(
            classification, poll=poll, final=final,
            already_released=already_released)

    svc = _svc(tmp_path, run_poll_fn)

    rec1 = svc.run_once(datetime(2026, 7, 8, 9, 11, tzinfo=MEL))
    assert rec1 is not None and rec1.n_waves == 1
    # Regression guard: state must be keyed on so_id ("o1"/"o2"), NOT so_ref
    # ("SO-1"/"SO-2") — released-set membership is checked against so_id on
    # the next poll (see waves_from_classification's already_released filter).
    assert set(rec1.order_ids) == {"o1", "o2"}

    state = rs.load(svc.base, "2026-07-08")
    assert state.released == {"o1", "o2"}

    # Same poll window again: o1/o2 are now excluded by the released set;
    # the leftover o3 (0.2 pallet, a different run) is held on this
    # non-final poll, so no new wave is produced.
    rec2 = svc.run_once(datetime(2026, 7, 8, 9, 11, tzinfo=MEL))
    assert rec2 is None

    state2 = rs.load(svc.base, "2026-07-08")
    assert state2.released == {"o1", "o2"}
