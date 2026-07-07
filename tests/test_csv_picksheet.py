"""Tests for output.csv_picksheet — specifically that the unallocated flag
survives into picks.csv and is correctly valued for located vs. unallocated
pick lines.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from analysis.wave_picks import WavePickSheet
from output.csv_picksheet import _orders_rows, write_wave_csvs


def _make_sheet(wave_id: str = "VIC-bench-01") -> WavePickSheet:
    """Build a minimal WavePickSheet with one located and one unallocated line."""
    pick_lines = pd.DataFrame([
        {
            "walk_index": 1,
            "location": "A-01-1-1",
            "aisle": "A",
            "bay": "01",
            "level": "1",
            "sublevel": "1",
            "product_code": "FRG-0001",
            "product_name": "Oats",
            "qty_cartons": 5,
            "cartons_running_total": 5,
            "contributing_so_refs": "SO-1",
            "unallocated": False,
        },
        {
            "walk_index": 2,
            "location": "UNALLOCATED",
            "aisle": pd.NA,
            "bay": pd.NA,
            "level": pd.NA,
            "sublevel": pd.NA,
            "product_code": "FRG-0099",
            "product_name": "Mystery Item",
            "qty_cartons": 2,
            "cartons_running_total": 7,
            "contributing_so_refs": "SO-2",
            "unallocated": True,
        },
    ])
    orders = pd.DataFrame([
        {
            "so_id": "SO-1",
            "so_ref": "SO-1",
            "customer_name": "Forage",
            "delivery_company": "",
            "delivery_suburb": "Scoresby",
            "delivery_state": "VIC",
            "delivery_postcode": "3179",
            "cartons": 5,
            "lines": 1,
        },
    ])
    return WavePickSheet(
        wave_id=wave_id,
        stream="3_wave_bench",
        run_group="VIC",
        receive_date=date(2026, 6, 5),
        orders=orders,
        pick_lines=pick_lines,
        total_cartons=7,
        total_lines=2,
        estimated_walk_distance_m=10.0,
    )


def test_unallocated_column_present_in_picks_csv(tmp_path: Path) -> None:
    """The unallocated flag must survive write_wave_csvs into picks.csv."""
    sheet = _make_sheet()
    paths = write_wave_csvs(sheet, tmp_path)

    result = pd.read_csv(paths.picks)
    assert "unallocated" in result.columns, (
        "picks.csv is missing the 'unallocated' column"
    )


def test_unallocated_values_correct_in_picks_csv(tmp_path: Path) -> None:
    """Located line must be False; unallocated line must be True."""
    sheet = _make_sheet()
    paths = write_wave_csvs(sheet, tmp_path)

    result = pd.read_csv(paths.picks)
    located_row = result[result["product_code"] == "FRG-0001"].iloc[0]
    unalloc_row = result[result["product_code"] == "FRG-0099"].iloc[0]

    assert located_row["unallocated"] == False, (  # noqa: E712
        "located line should have unallocated=False"
    )
    assert unalloc_row["unallocated"] == True, (  # noqa: E712
        "unallocated line should have unallocated=True"
    )
    assert unalloc_row["location"] == "UNALLOCATED"


def test_picks_csv_column_order_ends_with_qty_short(tmp_path: Path) -> None:
    """qty_short should be the final column in picks.csv."""
    sheet = _make_sheet()
    paths = write_wave_csvs(sheet, tmp_path)

    result = pd.read_csv(paths.picks)
    assert result.columns[-1] == "qty_short", (
        f"Expected 'qty_short' as last column; got '{result.columns[-1]}'"
    )


def test_picks_csv_no_crash_when_unallocated_absent(tmp_path: Path) -> None:
    """If pick_lines happens to lack the unallocated column, reindex fills NaN
    rather than raising KeyError — frame must still be written."""
    sheet = _make_sheet()
    sheet.pick_lines = sheet.pick_lines.drop(columns=["unallocated"])
    paths = write_wave_csvs(sheet, tmp_path)

    result = pd.read_csv(paths.picks)
    # Column present (reindex adds it), all values are NaN.
    assert "unallocated" in result.columns
    assert result["unallocated"].isna().all()


def test_picks_csv_carries_carton_columns(tmp_path: Path) -> None:
    """pick_uom, qty_eaches, reserve_unavailable and qty_short survive into
    picks.csv when the frame carries those columns."""
    pick_lines = pd.DataFrame([
        {"walk_index": 1, "location": "AB-04-03", "aisle": "AB", "bay": 4,
         "level": 3, "sublevel": None, "product_code": "FD-BAR",
         "product_name": "Choc Bar 6pk", "pick_uom": "CTN",
         "qty_cartons": 4, "qty_eaches": 24, "cartons_running_total": 4,
         "contributing_so_refs": "SO-1", "unallocated": False,
         "reserve_unavailable": False, "qty_short": False},
    ])
    orders = pd.DataFrame([
        {"so_ref": "SO-1", "customer_name": "Forage",
         "delivery_company": "Shop", "delivery_suburb": "Scoresby",
         "delivery_state": "VIC", "delivery_postcode": "3179",
         "cartons": 4, "lines": 1},
    ])
    sheet = WavePickSheet(
        wave_id="W-CTN", stream="3_wave_bench", run_group="VIC",
        receive_date=None, orders=orders, pick_lines=pick_lines,
        total_cartons=4, total_lines=1, estimated_walk_distance_m=5.0,
    )
    paths = write_wave_csvs(sheet, tmp_path)
    out = pd.read_csv(paths.picks)
    assert "pick_uom" in out.columns
    assert out.iloc[0]["pick_uom"] == "CTN"
    assert out.iloc[0]["qty_eaches"] == 24
    assert "reserve_unavailable" in out.columns
    assert "qty_short" in out.columns


def test_orders_rows_maps_mlor_and_large_badges():
    """_orders_rows maps the split-policy columns to CSV-friendly badges,
    and keeps the ORIGINAL base identity column names (customer_name,
    delivery_suburb, delivery_state) so old runs on disk stay readable."""
    orders = pd.DataFrame([{
        "so_ref": "R1", "customer_name": "Acme", "delivery_suburb": "Laverton",
        "delivery_state": "VIC", "cartons": 3, "lines": 4,
        "run_group": "WOOLWORTHS DC", "mlor_flag": True,
        "mlor_best_life_days": 25.0, "is_habitually_large": False,
    }])
    rows = _orders_rows(orders)

    assert rows[0]["customer_name"] == "Acme"
    assert rows[0]["delivery_suburb"] == "Laverton"
    assert rows[0]["delivery_state"] == "VIC"
    assert rows[0]["mlor_risk"] == "yes"
    assert rows[0]["run_group"] == "WOOLWORTHS DC"
    assert rows[0]["habitually_large"] == ""
    assert "25" in str(rows[0]["mlor_best_life_days"])


def test_orders_rows_defaults_when_columns_absent():
    """A frame built before Task 11 (no split_policy columns) must not
    KeyError — every new field reads as its safe default."""
    orders = pd.DataFrame([{
        "so_ref": "R2", "customer_name": "Legacy Co",
        "delivery_suburb": "Scoresby", "delivery_state": "VIC",
        "cartons": 1, "lines": 1,
    }])
    rows = _orders_rows(orders)

    assert rows[0]["run_group"] == ""
    assert rows[0]["mlor_risk"] == ""
    assert rows[0]["habitually_large"] == ""
    assert rows[0]["mlor_best_life_days"] == ""


def test_orders_csv_includes_split_policy_columns(tmp_path: Path) -> None:
    """write_wave_csvs threads the badges through into orders.csv end-to-end."""
    orders = pd.DataFrame([{
        "so_ref": "SO-1", "customer_name": "Forage",
        "delivery_suburb": "Scoresby", "delivery_state": "VIC",
        "cartons": 5, "lines": 1, "run_group": "WOOLWORTHS DC",
        "mlor_flag": True, "mlor_best_life_days": 18.0,
        "is_habitually_large": True,
    }])
    sheet = WavePickSheet(
        wave_id="W-BADGES", stream="3_wave_bench", run_group="WOOLWORTHS DC",
        receive_date=date(2026, 7, 1), orders=orders,
        pick_lines=pd.DataFrame(columns=["walk_index"]),
        total_cartons=5, total_lines=0, estimated_walk_distance_m=0.0,
    )
    paths = write_wave_csvs(sheet, tmp_path)
    out = pd.read_csv(paths.orders)

    assert out.iloc[0]["run_group"] == "WOOLWORTHS DC"
    assert out.iloc[0]["mlor_risk"] == "yes"
    assert out.iloc[0]["habitually_large"] == "yes"
    assert out.iloc[0]["mlor_best_life_days"] == 18.0
