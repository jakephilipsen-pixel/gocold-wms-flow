from __future__ import annotations

import pandas as pd

from analysis.mlor import MlorPolicy
from analysis.routing import OrderMetricsResult, STREAM_PALLET, STREAM_BYPASS
from analysis.split_policy import classify


def _metrics(rows):
    df = pd.DataFrame(rows)
    return OrderMetricsResult(per_order=df, n_orders=len(df),
                              n_orders_with_dims=len(df), n_orders_partial_dims=0,
                              pallet_fraction_method_summary={})


def _order(so_id, company, suburb, postcode, pf, run):
    return {"so_id": so_id, "so_ref": "R" + so_id,
            "delivery_company_norm": company, "delivery_suburb": suburb,
            "delivery_state": "VIC", "delivery_postcode": postcode,
            "predicted_run": run, "total_cartons": 5, "pallet_fraction": pf,
            "has_pickbench_sku": False, "all_direct_skus": True,
            "has_unknown_pickbench": False, "has_full_pallet_line": False,
            "full_pallet_line_count": 0}


def test_big_dc_order_is_individual_pick_not_dc_wave():
    m = _metrics([_order("1", "WOOLWORTHS DC", "laverton", "3028", 0.9, "WEST")])
    out = classify(m, pd.DataFrame())
    row = out.per_order.iloc[0]
    assert row["stream"] == STREAM_PALLET          # rule 1 wins (big)
    assert row["run_group"] == "WOOLWORTHS DC"     # still consolidated for grouping


def test_small_dc_order_is_dc_consolidation_wave():
    m = _metrics([_order("1", "WOOLWORTHS DC", "laverton", "3028", 0.1, "WEST")])
    out = classify(m, pd.DataFrame())
    row = out.per_order.iloc[0]
    assert row["stream"] == STREAM_BYPASS
    assert row["run_group"] == "WOOLWORTHS DC"


def test_habitually_large_small_order_is_individual_pick():
    prof = pd.DataFrame([{"address_key": "eliza vic 3930", "order_count": 6,
                          "median_pallet_fraction": 0.7, "is_habitually_large": True}])
    m = _metrics([_order("1", "JOES CAFE", "eliza", "3930", 0.1, "PENINSULA")])
    out = classify(m, pd.DataFrame(), address_profile=prof)
    row = out.per_order.iloc[0]
    assert row["stream"] == STREAM_PALLET
    assert row["run_group"] == "PENINSULA"


def test_mlor_flag_is_additive_and_does_not_change_stream():
    from datetime import date
    m = _metrics([_order("1", "WOOLWORTHS DC", "laverton", "3028", 0.1, "WEST")])
    so_lines = pd.DataFrame([{"so_id": "1", "product_code": "FP-A"}])
    soh = pd.DataFrame([{"product_code": "FP-A", "expiry_date": "2026-08-01", "qty": 5}])
    policy = MlorPolicy(by_company={"WOOLWORTHS DC": 90})
    out = classify(m, pd.DataFrame(), so_lines=so_lines, soh_by_expiry=soh,
                   mlor_policy=policy, as_of=date(2026, 7, 7))
    row = out.per_order.iloc[0]
    assert row["mlor_flag"] is True
    assert row["stream"] == STREAM_BYPASS          # unchanged by MLOR
    assert row["run_group"] == "WOOLWORTHS DC"
