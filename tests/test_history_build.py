from __future__ import annotations

from datetime import date

import pandas as pd

from analysis.history_build import build_history_artifacts


def _rec(key, run, run_sheet, run_date):
    return {"address_key": key, "run": run, "run_sheet": run_sheet,
            "run_date": run_date}


def _po(suburb, pf):
    return {"delivery_suburb": suburb, "delivery_state": "VIC",
            "delivery_postcode": "3930", "pallet_fraction": pf}


def test_builds_model_profile_and_preserves_both_run_fields():
    records = [
        _rec("eliza vic 3930", "PENINSULA", "DriverA (2026-06-03)", "2026-06-03"),
        _rec("eliza vic 3930", "PENINSULA", "DriverA (2026-06-01)", "2026-06-01"),
    ]
    per_order = pd.DataFrame([_po("eliza", pf) for pf in [0.6, 0.7, 0.8, 0.9, 0.65]])
    model, profile, report = build_history_artifacts(
        records, per_order, as_of=date(2026, 6, 5))
    assert model.by_address["eliza vic 3930"][0].run == "PENINSULA"
    assert profile[profile.address_key == "eliza vic 3930"].iloc[0].is_habitually_large
    # both delivery_runs and run_sheets preserved per address
    ar = report["address_runs"]
    row = ar[ar.address_key == "eliza vic 3930"].iloc[0]
    assert "PENINSULA" in row.delivery_runs
    assert "DriverA" in row.run_sheets
    assert report["n_consignments"] == 2
