"""Pure core of the manual history-rebuild step.

Turns 180d of consignment records + 6mo of per-order history into the two
cached artifacts the wave run consumes (run model + address size profile) plus
a report that preserves BOTH delivery_run and run_sheet per address.
"""
from __future__ import annotations

import logging
from datetime import date

import pandas as pd

from dispatch.history import RunHistoryModel, compute_run_history

from .address_profile import build_address_size_profile

log = logging.getLogger(__name__)


def _address_runs(records: list[dict]) -> pd.DataFrame:
    """Per-address distinct delivery_runs + run_sheets (both fields preserved)."""
    if not records:
        return pd.DataFrame(columns=["address_key", "delivery_runs", "run_sheets"])
    df = pd.DataFrame(records)
    rows = []
    for key, g in df.groupby("address_key"):
        runs = sorted({str(r) for r in g.get("run", pd.Series()).dropna() if str(r)})
        sheets = sorted({str(s).split(" (")[0]
                         for s in g.get("run_sheet", pd.Series()).dropna() if str(s)})
        rows.append({"address_key": key,
                     "delivery_runs": ", ".join(runs),
                     "run_sheets": ", ".join(sheets)})
    return pd.DataFrame(rows)


def build_history_artifacts(
    consignment_records: list[dict],
    per_order_history: pd.DataFrame,
    *,
    as_of: date | None = None,
    window_days: int = 180,
    large_fraction: float = 0.5,
    min_orders: int = 5,
) -> tuple[RunHistoryModel, pd.DataFrame, dict]:
    """Build the run model + address profile + report from history inputs."""
    model = compute_run_history(consignment_records, as_of=as_of,
                                window_days=window_days)
    profile = build_address_size_profile(
        per_order_history, large_fraction=large_fraction, min_orders=min_orders)
    address_runs = _address_runs(consignment_records)
    report = {
        "n_consignments": len(consignment_records),
        "n_addresses": len(model.by_address),
        "n_habitually_large": int(profile["is_habitually_large"].sum())
        if not profile.empty else 0,
        "address_runs": address_runs,
    }
    log.info("history artifacts: %d consignments, %d addresses, %d habitually-large",
             report["n_consignments"], report["n_addresses"],
             report["n_habitually_large"])
    return model, profile, report
