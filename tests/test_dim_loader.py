"""Regression guard for dim-template column resolution (AUDIT R6).

Operators hand-edit the capture-sheet headers between captures. The June-2026
sheet renamed three columns ("Inner Pack Qty" -> "Inner Pack Qty per outer",
"Outer Carton Qty per pallet" -> "...for putawsay", "layers per pallet" ->
"total leyers per pallet ...") — the carton-qty rename used to raise a hard
ValueError and stop the whole file loading. These tests lock the tolerant
(exact -> prefix) matching that lets such drift through without silently
grabbing the wrong column.
"""
from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from analysis.dim_loader import _find_col, load_dimensions


# ---------- the matcher ----------

def test_exact_match_wins():
    df = pd.DataFrame(columns=["Outer L (mm)", "Outer W (mm)"])
    assert _find_col(df, "Outer L (mm)") == "Outer L (mm)"


def test_exact_is_case_and_space_insensitive():
    df = pd.DataFrame(columns=["  outer l (MM) "])
    assert _find_col(df, "Outer L (mm)") == "  outer l (MM) "


def test_prefix_match_tolerates_trailing_notes():
    """The real June-2026 drift: a descriptive suffix appended to a header."""
    df = pd.DataFrame(columns=["Inner Pack Qty per outer"])
    assert _find_col(df, "Inner Pack Qty") == "Inner Pack Qty per outer"

    df2 = pd.DataFrame(columns=["Outer Carton Qty per pallet for putawsay"])
    assert (
        _find_col(df2, "Outer Carton Qty per pallet", "Outer Carton Qty")
        == "Outer Carton Qty per pallet for putawsay"
    )


def test_exact_beats_prefix_when_both_present():
    """A precise header must not be shadowed by a longer prefixed one."""
    df = pd.DataFrame(columns=["Outer Carton Qty per pallet for putawsay",
                               "Outer Carton Qty per pallet"])
    assert (
        _find_col(df, "Outer Carton Qty per pallet")
        == "Outer Carton Qty per pallet"
    )


def test_candidate_order_is_respected():
    df = pd.DataFrame(columns=["Outer Carton Qty per pallet for putawsay"])
    # First candidate that matches (in any tier) wins.
    assert (
        _find_col(df, "Outer Carton Qty per pallet", "Outer Carton Qty")
        == "Outer Carton Qty per pallet for putawsay"
    )


def test_no_match_returns_none():
    df = pd.DataFrame(columns=["Something Else"])
    assert _find_col(df, "Outer Weight (kg)") is None


def test_no_false_substring_match():
    """Prefix only — a candidate appearing mid-header must NOT match."""
    df = pd.DataFrame(columns=["Total layers per pallet"])
    # "layers per pallet" is a substring but not a prefix -> no match...
    assert _find_col(df, "layers per pallet") is None
    # ...which is exactly why the loader adds the "total ..." candidate.
    assert _find_col(df, "total layers per pallet") == "Total layers per pallet"


# ---------- each-rework header resolution (synthetic sheet) ----------

def test_each_rework_headers_resolve(monkeypatch):
    """The Jun-2026 each-rework relabelled the kept per-each dims "Each * (mm)" and the
    carton-qty column "CT Qty per pallet" (carton/"Outer" dims split out). These must resolve to
    the same normalised columns the write path reads — still mm (÷1000 to metres happens at the CC
    boundary, not here)."""
    sheet = pd.DataFrame({
        "Product Code": ["BB-2CH", "AE-2CB"],
        "Each L (mm)": [230, None],          # AE-2CB's carton dims were deleted → blank → skipped
        "Each W (mm)": [140, None],
        "Each H (mm)": [205, None],
        "Each Weight (kg)": [1.3, None],
        "Inner Pack Qty Per CT": [6, 6],
        "CT Qty per pallet": [40, 40],
        "Pallet height 1, 2 or 3": [2, 2],
        "layers per pallet": [5, 5],
    })
    monkeypatch.setattr("analysis.dim_loader.pd.read_excel", lambda *a, **k: sheet)

    df = load_dimensions(Path("ignored.xlsx"))

    row = df.set_index("product_code").loc["BB-2CH"]
    assert (row["outer_l_mm"], row["outer_w_mm"], row["outer_h_mm"]) == (230, 140, 205)
    assert row["outer_weight_kg"] == 1.3
    assert int(df.set_index("product_code").loc["AE-2CB", "cartons_per_pallet"]) == 40
    # BB-2CH is fully measured; AE-2CB (dims deleted) is not → the write path skips it.
    assert bool(row["measurement_complete"]) is True
    assert bool(df.set_index("product_code").loc["AE-2CB", "measurement_complete"]) is False


def test_june_ods_template_loads(tmp_path):
    """A real .ods carrying the June-2026 renamed headers loads through the odf
    engine and its prefix-renamed columns resolve (not raise, not silently NA).

    Hermetic: we round-trip the sheet through the odf engine ourselves rather
    than read a stray, untracked file from the repo root, so the guard is
    reproducible on a clean checkout / CI / the NUC.
    """
    pytest.importorskip("odf")  # gate on the ODF engine (used to write and read)

    # The renames operators actually produced (AUDIT R6): the carton-qty and
    # inner-pack headers only resolve via the tolerant prefix tier, and "leyers"
    # is the operator typo. The carton-qty rename used to raise a hard ValueError.
    sheet = pd.DataFrame({
        "Product Code": ["RK-001", "RK-002", "RK-003"],
        "Outer L (mm)": [230, 255, 300],
        "Outer W (mm)": [140, 230, 200],
        "Outer H (mm)": [205, 150, 180],
        "Outer Weight (kg)": [1.3, 2.2, 3.0],
        "Inner Pack Qty per outer": [6, 12, 8],
        "Outer Carton Qty per pallet for putawsay": [40, 36, 48],
        "total leyers per pallet": [5, 4, 6],
        "Measured By": ["A", "A", "B"],
        "Date Measured": ["2026-06-01", "2026-06-01", "2026-06-01"],
    })
    path = tmp_path / "june_template.ods"
    # Real templates carry the header on row 4; read_capture_sheet uses header=3.
    with pd.ExcelWriter(path, engine="odf") as writer:
        sheet.to_excel(writer, sheet_name="SKU Capture", startrow=3, index=False)

    df = load_dimensions(path)

    assert len(df) == 3
    # required dims resolved
    assert df["outer_l_mm"].notna().all()
    # the previously-fatal carton-qty rename now resolves for every row
    assert df["cartons_per_pallet"].notna().all()
    # the renamed inner-pack column resolves (was silently NA before)
    assert df["inner_pack_qty"].notna().all()
    # the "total leyers" typo'd layers column resolves
    assert df["layers_per_pallet"].notna().all()


# ---------- exposed helpers reused by the read-only preflight validator ----------

def test_resolve_capture_columns_maps_each_rework_headers():
    from analysis.dim_loader import resolve_capture_columns
    df = pd.DataFrame(columns=[
        "Product Code", "Each L (mm)", "Each W (mm)", "Each H (mm)",
        "Each Weight (kg)", "Inner Pack Qty Per CT", "CT Qty per pallet",
    ])
    cols = resolve_capture_columns(df)
    assert cols["outer_l_mm"] == "Each L (mm)"
    assert cols["outer_w_mm"] == "Each W (mm)"
    assert cols["outer_h_mm"] == "Each H (mm)"
    assert cols["outer_weight_kg"] == "Each Weight (kg)"
    assert cols["inner_pack_qty"] == "Inner Pack Qty Per CT"   # prefix match
    assert cols["cartons_per_pallet"] == "CT Qty per pallet"


def test_resolve_capture_columns_none_for_absent():
    from analysis.dim_loader import resolve_capture_columns
    cols = resolve_capture_columns(pd.DataFrame(columns=["Product Code", "Outer L (mm)"]))
    assert cols["outer_l_mm"] == "Outer L (mm)"        # the v1 header still resolves
    assert cols["cartons_per_pallet"] is None          # absent -> None, not a crash
    assert cols["outer_weight_kg"] is None


def test_read_capture_sheet_keeps_only_rows_with_product_code(monkeypatch):
    from analysis.dim_loader import read_capture_sheet
    sheet = pd.DataFrame({
        "Product Code": ["FP-1", None, "FP-2"],
        "Outer L (mm)": [100, 200, 300],
    })
    monkeypatch.setattr("analysis.dim_loader.pd.read_excel", lambda *a, **k: sheet)
    raw = read_capture_sheet(Path("ignored.xlsx"))
    assert list(raw["Product Code"]) == ["FP-1", "FP-2"]
