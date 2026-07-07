from web.wave_manifest import ManifestOrder, ManifestWave
from output.manifest_pdf import build_manifest_pdf


def _wave(name, orders):
    return ManifestWave(name=name, poll="0910", run_summary="Zone 3",
                        n_orders=len(orders), pallets=0.9, cartons=40, orders=orders)


def test_builds_pdf_with_pages(tmp_path):
    waves = [
        _wave("Wave 01", [ManifestOrder("SO-1", "Zone 3", False, "o1"),
                          ManifestOrder("SO-2", "Zone 3", True, "o2")]),
        _wave("Wave 02", [ManifestOrder("SO-9", "SUB ZERO", False, "o9")]),
    ]
    out = build_manifest_pdf(waves, tmp_path / "m.pdf", date_label="Wed 8 Jul")
    data = out.read_bytes()
    assert out.exists() and data[:4] == b"%PDF"
    assert data.count(b"/Type /Page") >= 2 or data.count(b"/Type/Page") >= 2


def test_empty_waves_still_valid_pdf(tmp_path):
    out = build_manifest_pdf([], tmp_path / "e.pdf", date_label="Wed 8 Jul")
    assert out.read_bytes()[:4] == b"%PDF"
