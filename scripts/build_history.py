#!/usr/bin/env python3
"""Manual history rebuild — the ONLY step that pulls 6 months from CC.

Read-only. Produces the two caches the wave run consumes:
  data/dispatch/run_history.parquet     (180d address->run model)
  data/dispatch/address_profile.parquet (6mo habitually-large profile)
and a report data/dispatch/history_report.md (coverage + address runs/sheets,
BOTH delivery_run and run_sheet preserved).

Carton dims for the order-size profile come from CartonCloud's
product-master export (``data/dims/product-master.xlsx``), NOT from the
capture-template xlsx and NOT from a per-SKU CC pull — see
``analysis.cc_dims.load_cc_dims``.

Usage:
  python3 scripts/build_history.py                 # 180d / 180d defaults
  python3 scripts/build_history.py --history-days 180 --order-days 180
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from analysis.cc_dims import load_cc_dims  # noqa: E402
from analysis.history_build import build_history_artifacts  # noqa: E402
from analysis.routing import compute_order_metrics  # noqa: E402
from cc_client.client import CartonCloudClient  # noqa: E402
from cc_client.queries import (  # noqa: E402
    search_consignments,
    search_outbound_orders,
)
from dispatch.consignments import parse_consignment  # noqa: E402
from dispatch.history import save_model  # noqa: E402
from wave_runner import (  # noqa: E402
    ADDRESS_PROFILE_REL,
    _build_snapshot,
    _get_flatten_fn,
    _load_dotenv,
)

logging.basicConfig(level=logging.INFO, format="%(message)s")
REPO_ROOT = Path(__file__).resolve().parents[1]


def _md_table(df: pd.DataFrame) -> str:
    """Render a DataFrame as a GitHub-style Markdown pipe table.

    Pure dependency-free implementation (no tabulate required).

    Args:
        df: DataFrame to render.

    Returns:
        Markdown-formatted table string (header | separator | rows),
        or "(none)" if the DataFrame is empty.
    """
    if df.empty:
        return "(none)"

    # Header row
    header = " | ".join(str(col) for col in df.columns)

    # Separator row
    separator = " | ".join("---" for _ in df.columns)

    # Data rows
    rows = []
    for row in df.itertuples(index=False, name=None):
        row_str = " | ".join(str(cell) for cell in row)
        rows.append(row_str)

    lines = [header, separator] + rows
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--history-days", type=int, default=180,
                     help="consignment lookback window for the run model")
    ap.add_argument("--order-days", type=int, default=180,
                     help="packed-order lookback window for the size profile")
    ap.add_argument("--large-fraction", type=float, default=0.5)
    ap.add_argument("--min-orders", type=int, default=5)
    args = ap.parse_args()

    _load_dotenv(REPO_ROOT / ".env")
    client = CartonCloudClient.from_env()
    as_of = date.today()

    # 1. consignments (history-days) -> run-history records
    cutoff = (as_of - timedelta(days=args.history_days)).isoformat()
    print(f"pulling consignments since {cutoff}...")
    records = [r for r in (parse_consignment(c)
               for c in search_consignments(client, run_sheet_date_from=cutoff))
               if str(r.get("customer", "")).strip() == "The Forage Company"]
    print(f"  + {len(records)} consignments")

    # 2. dispatched orders (order-days) -> per-order metrics for the size profile
    packed_from = as_of - timedelta(days=args.order_days)
    print(f"pulling packed orders since {packed_from.isoformat()}...")
    flatten = _get_flatten_fn(REPO_ROOT)
    rows: list[dict] = []
    n_orders = 0
    for order in search_outbound_orders(client, packed_from=packed_from, customer_name="The Forage Company"):
        n_orders += 1
        rows.extend(flatten(order))
    so_hist = pd.DataFrame(rows)
    print(f"  + {n_orders} orders -> {len(so_hist)} order lines")

    # 3. dims from the CC product-master export (cube-only; NOT the capture
    # template, NOT a per-SKU CC pull).
    dims_path = REPO_ROOT / "data" / "dims" / "product-master.xlsx"
    print(f"loading dims from {dims_path}...")
    dims = load_cc_dims(dims_path)
    print(f"  + {int(dims['measurement_complete'].sum())}/{len(dims)} SKUs measured")

    # 4. per-order metrics (cube + pallet fraction) from the live order pull
    snap = _build_snapshot(so_hist, REPO_ROOT / "data" / "raw")
    per_order = compute_order_metrics(snap, dims).per_order

    # 5. build + persist the two caches + report
    model, profile, report = build_history_artifacts(
        records, per_order, as_of=as_of,
        window_days=args.history_days,
        large_fraction=args.large_fraction, min_orders=args.min_orders)

    out_model = REPO_ROOT / "data" / "dispatch" / "run_history.parquet"
    out_profile = REPO_ROOT / ADDRESS_PROFILE_REL
    save_model(model, out_model)
    profile.to_parquet(out_profile, index=False)

    report_md = REPO_ROOT / "data" / "dispatch" / "history_report.md"
    lines = [
        "# History rebuild report", "",
        f"- generated: {as_of.isoformat()}",
        f"- consignments ({args.history_days}d): {report['n_consignments']}",
        f"- addresses with run history: {report['n_addresses']}",
        f"- habitually-large addresses: {report['n_habitually_large']}", "",
        "## Address runs (delivery_run + run_sheet preserved)", "",
        _md_table(report["address_runs"]),
    ]
    report_md.write_text("\n".join(lines))
    print(f"wrote {out_model.name}, {out_profile.name}, {report_md.name}")


if __name__ == "__main__":
    main()
