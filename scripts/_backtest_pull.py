"""One-off read-only pull for the 16-19 Jun 2026 backtest. Caches to data/backtest/."""
from __future__ import annotations

import os
import sys
from datetime import date
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
for line in (REPO / ".env").read_text().splitlines():
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, _, v = line.partition("=")
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

from cc_client.client import CartonCloudClient  # noqa: E402
from cc_client.queries import search_consignments, search_outbound_orders  # noqa: E402
from dispatch.consignments import parse_consignment  # noqa: E402
import wave_runner as wr  # noqa: E402

OUT = REPO / "data" / "backtest"
OUT.mkdir(parents=True, exist_ok=True)
c = CartonCloudClient.from_env()

# 1. trial-day orders, packed 16-19 Jun (one pull spanning the window)
print("pulling orders packed 2026-06-16 .. 2026-06-20 ...", flush=True)
flatten = wr._get_flatten_fn(REPO)
rows = []
n = 0
for o in search_outbound_orders(c, packed_from=date(2026, 6, 16), packed_to=date(2026, 6, 20)):
    n += 1
    rows.extend(flatten(o))
orders = pd.DataFrame(rows)
orders.to_parquet(OUT / "orders_1619.parquet", index=False)
print(f"  orders: {n} orders -> {len(orders)} lines, cols={list(orders.columns)}", flush=True)

# 2. ground-truth consignments run_sheet_date from 16 Jun (filter to 16-19 after)
print("pulling consignments run_sheet_date_from 2026-06-16 ...", flush=True)
recs = [parse_consignment(x) for x in search_consignments(c, run_sheet_date_from="2026-06-16")]
cons = pd.DataFrame(recs)
cons.to_parquet(OUT / "consignments_from16.parquet", index=False)
in_window = cons[cons["run_date"].astype(str).str[:10].between("2026-06-16", "2026-06-19")]
print(f"  consignments: {len(cons)} from-16-onward, {len(in_window)} within 16-19", flush=True)
print("DONE", flush=True)
