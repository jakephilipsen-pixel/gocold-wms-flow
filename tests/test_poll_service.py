from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from web.poll_service import PollService
from web.wave_manifest import ManifestOrder, ManifestWave
from wave_runner import WaveRunSettings

MEL = ZoneInfo("Australia/Melbourne")


def _svc(tmp_path, run_poll_fn):
    settings = WaveRunSettings(repo_root=tmp_path)
    return PollService(settings, tmp_path / "manifests",
                       client_factory=lambda: object(), run_poll_fn=run_poll_fn)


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
