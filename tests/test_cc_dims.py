"""Tests for the CC product-master cube loader (Task 9a, cube-only).

`load_cc_dims` turns CartonCloud's product-master export into a dims
DataFrame compatible with `analysis.routing.compute_order_metrics`. Per
Jake's decision this is STRICTLY CUBE-ONLY: cartons_per_pallet,
inner_pack_qty, and pickbench are always NaN/None — only outer_cube_mm3
and measurement_complete are populated from the Each UoM L/W/H.
"""
from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from analysis.cc_dims import each_cube_mm3, load_cc_dims

_ROOT = Path(__file__).resolve().parent.parent
_REAL_SHEET = _ROOT / "data" / "dims" / "product-master.xlsx"


# ---------- each_cube_mm3 (pure) ----------

def test_each_cube_mm3_happy_path():
    result = each_cube_mm3(0.13, 0.085, 0.165)
    assert result == pytest.approx(0.13 * 0.085 * 0.165 * 1e9)


def test_each_cube_mm3_missing_dim_is_none():
    assert each_cube_mm3(None, 0.085, 0.165) is None
    assert each_cube_mm3(0.13, None, 0.165) is None
    assert each_cube_mm3(0.13, 0.085, None) is None
    assert each_cube_mm3(np.nan, 0.085, 0.165) is None


def test_each_cube_mm3_zero_or_negative_is_none():
    assert each_cube_mm3(0, 0.085, 0.165) is None
    assert each_cube_mm3(0.13, -0.085, 0.165) is None
    assert each_cube_mm3(0.13, 0.085, 0) is None


def test_each_cube_mm3_suspect_magnitude_is_none():
    # 1.5 * 1.5 * 1.5 = 3.375 m^3, over the 2.0 m^3 sanity ceiling.
    assert each_cube_mm3(1.5, 1.5, 1.5) is None


def test_each_cube_mm3_respects_custom_ceiling():
    # Just under a custom ceiling should pass through.
    assert each_cube_mm3(1.0, 1.0, 1.0, max_m3=2.0) == pytest.approx(1.0 * 1e9)
    # Just over a custom ceiling should be rejected.
    assert each_cube_mm3(1.0, 1.0, 1.5, max_m3=1.0) is None


# ---------- load_cc_dims (minimal fixture) ----------

@pytest.fixture()
def minimal_sheet(tmp_path: Path) -> Path:
    """Build a minimal product-master-shaped xlsx with just the columns the loader reads."""
    df = pd.DataFrame({
        "Code": ["AE-BLA", "TC-2CC", "ZZ-INACTIVE"],
        "Active": ["Yes", "Yes", "No"],
        "Conversion Measurement (1)": ["Each", "Each", "Each"],
        "Length": [0.13, np.nan, 0.20],
        "Width": [0.085, np.nan, 0.20],
        "Height": [0.165, np.nan, 0.20],
    })
    path = tmp_path / "product-master.xlsx"
    df.to_excel(path, sheet_name="Worksheet", index=False)
    return path


def test_load_cc_dims_returns_expected_columns(minimal_sheet: Path):
    out = load_cc_dims(minimal_sheet)
    assert list(out.columns) == [
        "product_code", "outer_cube_mm3", "cartons_per_pallet",
        "pickbench", "inner_pack_qty", "measurement_complete",
    ]


def test_load_cc_dims_drops_inactive_rows(minimal_sheet: Path):
    out = load_cc_dims(minimal_sheet)
    assert "ZZ-INACTIVE" not in set(out["product_code"])
    assert len(out) == 2


def test_load_cc_dims_good_row_measured(minimal_sheet: Path):
    out = load_cc_dims(minimal_sheet)
    row = out[out["product_code"] == "AE-BLA"].iloc[0]
    assert row["measurement_complete"] is True or row["measurement_complete"] == True  # noqa: E712
    assert row["outer_cube_mm3"] == pytest.approx(0.13 * 0.085 * 0.165 * 1e9)


def test_load_cc_dims_blank_dims_row_unmeasured(minimal_sheet: Path):
    out = load_cc_dims(minimal_sheet)
    row = out[out["product_code"] == "TC-2CC"].iloc[0]
    assert row["measurement_complete"] is False or row["measurement_complete"] == False  # noqa: E712
    assert pd.isna(row["outer_cube_mm3"])


def test_load_cc_dims_cube_only_columns_are_blank(minimal_sheet: Path):
    out = load_cc_dims(minimal_sheet)
    assert out["cartons_per_pallet"].isna().all()
    assert out["inner_pack_qty"].isna().all()
    assert out["pickbench"].isna().all() or (out["pickbench"] == None).all()  # noqa: E711


def test_load_cc_dims_skips_non_each_conversion_row(tmp_path: Path):
    """A row where Conversion Measurement (1) isn't 'Each' must be logged and skipped,
    since df["Length"] is only guaranteed to be the Each block when that holds."""
    df = pd.DataFrame({
        "Code": ["AE-BLA", "WEIRD-ROW"],
        "Active": ["Yes", "Yes"],
        "Conversion Measurement (1)": ["Each", "Carton"],
        "Length": [0.13, 0.5],
        "Width": [0.085, 0.5],
        "Height": [0.165, 0.5],
    })
    path = tmp_path / "product-master.xlsx"
    df.to_excel(path, sheet_name="Worksheet", index=False)
    out = load_cc_dims(path)
    assert "WEIRD-ROW" not in set(out["product_code"])
    assert "AE-BLA" in set(out["product_code"])


def test_load_cc_dims_dedups_on_product_code(tmp_path: Path):
    df = pd.DataFrame({
        "Code": ["AE-BLA", "AE-BLA"],
        "Active": ["Yes", "Yes"],
        "Conversion Measurement (1)": ["Each", "Each"],
        "Length": [0.13, 0.13],
        "Width": [0.085, 0.085],
        "Height": [0.165, 0.165],
    })
    path = tmp_path / "product-master.xlsx"
    df.to_excel(path, sheet_name="Worksheet", index=False)
    out = load_cc_dims(path)
    assert len(out) == 1


# ---------- optional real-sheet check ----------

@pytest.mark.skipif(not _REAL_SHEET.exists(), reason="real product-master.xlsx not present in this checkout")
def test_load_cc_dims_real_sheet_sanity():
    out = load_cc_dims(_REAL_SHEET)
    measured = int(out["measurement_complete"].sum())
    assert measured >= 440  # ~445/449 per ground truth
    assert (out["outer_cube_mm3"].dropna() > 2.0 * 1e9).sum() == 0
