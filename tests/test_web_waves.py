"""Tests for Task 6: Today's waves panel, download routes, scheduler wiring."""
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from web.app import create_app
from web.wave_manifest import ManifestOrder, ManifestWave

MEL = ZoneInfo("Australia/Melbourne")


def _client(tmp_path):
    app = create_app(tmp_path, start_scheduler=False)
    return app, TestClient(app)


def test_panel_waiting_then_ready(tmp_path):
    app, client = _client(tmp_path)
    svc = app.state.poll_service
    # override run_poll to return one wave, fire a poll
    svc.run_poll_fn = lambda *a, **k: [ManifestWave(
        "Wave 01", "0910", "Zone 3", 1, 0.9, 40,
        [ManifestOrder("SO-1", "Zone 3", False, so_id="o1")])]
    svc.client_factory = lambda: object()

    r0 = client.get("/waves/today")
    assert "Download waves" in r0.text and 'data-ready="false"' in r0.text

    svc.run_once(datetime(2026, 7, 8, 9, 11, tzinfo=MEL))
    r1 = client.get("/waves/today")
    assert 'data-ready="true"' in r1.text

    dl = client.get("/waves/download")
    assert dl.status_code == 200 and dl.content[:4] == b"%PDF"


def test_download_404_when_nothing_ready(tmp_path):
    _, client = _client(tmp_path)
    assert client.get("/waves/download").status_code == 404
