from __future__ import annotations

import pandas as pd

from analysis.address_profile import build_address_size_profile, order_address_key


def test_order_address_key_normalises():
    assert order_address_key("Mount Eliza", "VIC", "3930") == "mount eliza vic 3930"
    assert order_address_key("  Laverton ", "Vic", " 3028 ") == "laverton vic 3028"


def _po(suburb, pf):
    return {"delivery_suburb": suburb, "delivery_state": "VIC",
            "delivery_postcode": "3930" if suburb == "eliza" else "3028",
            "pallet_fraction": pf}


def test_habitually_large_detected_above_threshold():
    rows = [_po("eliza", pf) for pf in [0.6, 0.7, 0.55, 0.8, 0.65]]  # 5 orders, median 0.65
    prof = build_address_size_profile(pd.DataFrame(rows))
    row = prof[prof.address_key == "eliza vic 3930"].iloc[0]
    assert row.order_count == 5
    assert row.is_habitually_large == True


def test_min_orders_guard_excludes_one_off_big_order():
    rows = [_po("laverton", 2.0)]  # single huge order, below min_orders=5
    prof = build_address_size_profile(pd.DataFrame(rows))
    row = prof[prof.address_key == "laverton vic 3028"].iloc[0]
    assert row.order_count == 1
    assert row.is_habitually_large == False


def test_small_address_not_flagged():
    rows = [_po("eliza", pf) for pf in [0.1, 0.2, 0.15, 0.05, 0.2]]  # median 0.15
    prof = build_address_size_profile(pd.DataFrame(rows))
    row = prof[prof.address_key == "eliza vic 3930"].iloc[0]
    assert row.is_habitually_large == False
