from __future__ import annotations

import pandas as pd

from analysis.run_group import is_dc, resolve_run_group


def test_is_dc_matches_tokens():
    assert is_dc("WOOLWORTHS DC") is True
    assert is_dc("COLES RDC") is True
    assert is_dc("JOES CAFE") is False


def test_dc_orders_group_by_dc_name():
    per_order = pd.DataFrame([
        {"delivery_company_norm": "WOOLWORTHS DC", "predicted_run": "PENINSULA",
         "delivery_state": "VIC"},
        {"delivery_company_norm": "WOOLWORTHS DC", "predicted_run": "no_run",
         "delivery_state": "VIC"},
    ])
    rg = resolve_run_group(per_order)
    assert list(rg) == ["WOOLWORTHS DC", "WOOLWORTHS DC"]


def test_non_dc_uses_predicted_run_then_state_fallback():
    per_order = pd.DataFrame([
        {"delivery_company_norm": "JOES CAFE", "predicted_run": "PENINSULA",
         "delivery_state": "VIC"},
        {"delivery_company_norm": "JOES CAFE", "predicted_run": "no_run",
         "delivery_state": "NSW"},
    ])
    rg = resolve_run_group(per_order)
    assert list(rg) == ["PENINSULA", "STATE:NSW"]
