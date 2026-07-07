"""Machine-readable CSV companions for each wave pick sheet.

Two files per wave:

  ``<wave_id>_picks.csv``
      One row per consolidated pick line — location, SKU, total qty,
      contributing SO refs. Useful for the bench team to scan-confirm.

  ``<wave_id>_orders.csv``
      One row per order in the wave — so_ref, customer_name, destination,
      run_group, plus the split-policy advisory badges (habitually_large,
      mlor_risk, mlor_best_life_days). This is what the operator pastes
      into CC's wave creation flow; the web console also reads it back
      verbatim for the wave/run detail pages.

The CSVs intentionally mirror the columns visible on the PDF so any
discrepancy is obvious. Numeric columns are integers (no floats) to
match how CC's UI presents them.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from analysis.wave_picks import WavePickSheet

log = logging.getLogger(__name__)

# Column order written to <wave_id>_orders.csv (and, by extension, the keys
# the web console reads back off that CSV for the wave/run detail pages).
#
# Base identity columns keep their ORIGINAL (pre-Task-11) names — customer_name,
# delivery_company, delivery_suburb, delivery_state, delivery_postcode — so a
# new CSV is a backward-compatible superset of the old one: historical runs on
# disk (data/processed/waves/<old>/*_orders.csv) were written under these
# names, and the wave/run detail templates read them back verbatim. Renaming
# them would blank Customer/Suburb/State for every historical run in the
# console. The split-policy columns (run_group, habitually_large, mlor_risk,
# mlor_best_life_days) are new and additive.
_ORDERS_CSV_COLS = [
    "so_ref",
    "customer_name",
    "delivery_company",
    "delivery_suburb",
    "delivery_state",
    "delivery_postcode",
    "run_group",
    "cartons",
    "lines",
    "habitually_large",
    "mlor_risk",
    "mlor_best_life_days",
]


@dataclass
class WaveCsvPaths:
    """The two CSV paths written for a single wave."""
    picks: Path
    orders: Path


def _truthy(value: object) -> bool:
    """NA-safe truthiness for boolean-ish columns (mirrors
    ``pdf_picksheet._flag``) — a CSV round-trip or an unset split-policy
    column can leave float NaN sitting where a bool is expected, and
    ``bool(nan)`` is True, which would falsely badge every order."""
    return bool(pd.notna(value) and value)


def _orders_rows(orders: pd.DataFrame) -> list[dict]:
    """Map the wave's order frame to CSV row dicts, incl. split-policy badges.

    Pure and defensive: this is the single seam deciding what the orders
    CSV — and, by extension, the web console, which reads that CSV back
    verbatim (see ``web.runs.get_wave``) — shows for each order. Columns
    absent from ``orders`` (older callers, or a ``WavePickSheet`` built
    before Task 11 threaded split_policy's columns through) read as their
    default rather than raising ``KeyError``.
    """
    out: list[dict] = []
    for r in orders.itertuples(index=False):
        out.append({
            "so_ref": getattr(r, "so_ref", ""),
            "customer_name": getattr(r, "customer_name", ""),
            "delivery_company": getattr(r, "delivery_company", ""),
            "delivery_suburb": getattr(r, "delivery_suburb", ""),
            "delivery_state": getattr(r, "delivery_state", ""),
            "delivery_postcode": getattr(r, "delivery_postcode", ""),
            "run_group": getattr(r, "run_group", ""),
            "cartons": getattr(r, "cartons", ""),
            "lines": getattr(r, "lines", ""),
            "habitually_large": (
                "yes" if _truthy(getattr(r, "is_habitually_large", False)) else ""
            ),
            "mlor_risk": "yes" if _truthy(getattr(r, "mlor_flag", False)) else "",
            "mlor_best_life_days": getattr(r, "mlor_best_life_days", ""),
        })
    return out


def write_wave_csvs(sheet: WavePickSheet, out_dir: Path) -> WaveCsvPaths:
    """Write the picks + orders CSVs for ``sheet`` into ``out_dir``."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    picks_cols = [
        "walk_index",
        "location",
        "aisle",
        "bay",
        "level",
        "sublevel",
        "product_code",
        "product_name",
        "pick_uom",
        "qty_cartons",
        "qty_eaches",
        "cartons_running_total",
        "contributing_so_refs",
        "unallocated",
        "reserve_unavailable",
        "qty_short",
    ]
    picks_path = out_dir / f"{sheet.wave_id}_picks.csv"
    # reindex fills any absent column (e.g. unallocated) with NaN rather
    # than raising KeyError — safe for frames built before the flag existed.
    picks_view = sheet.pick_lines.reindex(columns=picks_cols)
    picks_view.to_csv(picks_path, index=False)

    orders_path = out_dir / f"{sheet.wave_id}_orders.csv"
    orders_view = pd.DataFrame(
        _orders_rows(sheet.orders), columns=_ORDERS_CSV_COLS
    )
    orders_view.to_csv(orders_path, index=False)

    log.info(
        "wrote CSVs for wave %s (%d pick lines, %d orders)",
        sheet.wave_id, len(picks_view), len(orders_view),
    )
    return WaveCsvPaths(picks=picks_path, orders=orders_path)
