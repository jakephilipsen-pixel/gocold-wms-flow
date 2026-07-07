from __future__ import annotations

from pathlib import Path

from analysis.mlor import load_mlor_policy, required_days


def _write(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "mlor_policy.toml"
    p.write_text(body)
    return p


def test_company_and_address_rules_load(tmp_path):
    p = _write(tmp_path, '[company]\n"WOOLWORTHS DC" = 90\n'
                         '[address]\n"mount eliza vic 3930" = 45\n')
    policy = load_mlor_policy(p)
    assert policy.by_company["WOOLWORTHS DC"] == 90
    assert policy.by_address["mount eliza vic 3930"] == 45


def test_address_rule_beats_company_rule(tmp_path):
    p = _write(tmp_path, '[company]\n"WOOLWORTHS DC" = 90\n'
                         '[address]\n"mount eliza vic 3930" = 45\n')
    policy = load_mlor_policy(p)
    got = required_days(policy, delivery_company_norm="WOOLWORTHS DC",
                        address_key="mount eliza vic 3930")
    assert got == 45


def test_unlisted_destination_returns_none(tmp_path):
    p = _write(tmp_path, '[company]\n"WOOLWORTHS DC" = 90\n')
    policy = load_mlor_policy(p)
    assert required_days(policy, delivery_company_norm="SOME CAFE",
                         address_key="fitzroy vic 3065") is None


def test_absent_file_is_empty_policy(tmp_path):
    policy = load_mlor_policy(tmp_path / "missing.toml")
    assert policy.by_company == {} and policy.by_address == {}
    assert required_days(policy, delivery_company_norm="X", address_key="y") is None


from datetime import date

import pandas as pd

from analysis.mlor import MlorPolicy, evaluate_mlor


def _per_order(rows):
    return pd.DataFrame(rows, columns=["so_id", "delivery_company_norm", "address_key"])


def test_unlisted_order_not_evaluated():
    per_order = _per_order([["1", "SOME CAFE", "fitzroy vic 3065"]])
    so_lines = pd.DataFrame([["1", "FP-A"]], columns=["so_id", "product_code"])
    soh = pd.DataFrame([["FP-A", "2026-08-01", 10]],
                       columns=["product_code", "expiry_date", "qty"])
    out = evaluate_mlor(per_order, so_lines, soh, MlorPolicy(), as_of=date(2026, 7, 7))
    row = out.iloc[0]
    assert row.mlor_listed is False and row.mlor_flag is False


def test_listed_order_with_enough_life_not_flagged():
    per_order = _per_order([["1", "WOOLWORTHS DC", "laverton vic 3028"]])
    so_lines = pd.DataFrame([["1", "FP-A"]], columns=["so_id", "product_code"])
    soh = pd.DataFrame([["FP-A", "2026-12-01", 10]],
                       columns=["product_code", "expiry_date", "qty"])
    policy = MlorPolicy(by_company={"WOOLWORTHS DC": 90})
    out = evaluate_mlor(per_order, so_lines, soh, policy, as_of=date(2026, 7, 7))
    row = out.iloc[0]
    assert row.mlor_listed is True and row.mlor_flag is False
    assert row.mlor_best_life_days >= 90


def test_listed_order_with_short_life_flagged():
    per_order = _per_order([["1", "WOOLWORTHS DC", "laverton vic 3028"]])
    so_lines = pd.DataFrame([["1", "FP-A"]], columns=["so_id", "product_code"])
    soh = pd.DataFrame([["FP-A", "2026-08-01", 10]],  # ~25 days
                       columns=["product_code", "expiry_date", "qty"])
    policy = MlorPolicy(by_company={"WOOLWORTHS DC": 90})
    out = evaluate_mlor(per_order, so_lines, soh, policy, as_of=date(2026, 7, 7))
    row = out.iloc[0]
    assert row.mlor_flag is True and "FP-A" in row.mlor_reason


def test_listed_sku_with_no_stock_flags_soh_unavailable():
    per_order = _per_order([["1", "WOOLWORTHS DC", "laverton vic 3028"]])
    so_lines = pd.DataFrame([["1", "FP-A"]], columns=["so_id", "product_code"])
    soh = pd.DataFrame([], columns=["product_code", "expiry_date", "qty"])
    policy = MlorPolicy(by_company={"WOOLWORTHS DC": 90})
    out = evaluate_mlor(per_order, so_lines, soh, policy, as_of=date(2026, 7, 7))
    row = out.iloc[0]
    assert row.mlor_flag is True and "soh_unavailable" in row.mlor_reason


def test_numeric_so_id_still_joins_and_flags():
    """Regression: so_id keys must be dtype-robust (int64 should match str lookup)."""
    per_order = _per_order([[1, "WOOLWORTHS DC", "laverton vic 3028"]])  # int, not str
    so_lines = pd.DataFrame([[1, "FP-A"]], columns=["so_id", "product_code"])  # int
    soh = pd.DataFrame([["FP-A", "2026-08-01", 10]],  # ~25 days, < 90 day requirement
                       columns=["product_code", "expiry_date", "qty"])
    policy = MlorPolicy(by_company={"WOOLWORTHS DC": 90})
    out = evaluate_mlor(per_order, so_lines, soh, policy, as_of=date(2026, 7, 7))
    row = out.iloc[0]
    # With numeric so_id, the dict key is int but lookup was str, so no match,
    # offenders stays empty, and flag was False. Must be True now.
    assert row.mlor_flag is True and "FP-A" in row.mlor_reason


def test_listed_order_with_columnless_empty_soh_flags_unavailable():
    """Regression: column-less empty SOH frame should flag soh_unavailable, not crash."""
    per_order = _per_order([["1", "WOOLWORTHS DC", "laverton vic 3028"]])
    so_lines = pd.DataFrame([["1", "FP-A"]], columns=["so_id", "product_code"])
    soh = pd.DataFrame([])  # Column-less empty frame (reproduces the crash)
    policy = MlorPolicy(by_company={"WOOLWORTHS DC": 90})
    out = evaluate_mlor(per_order, so_lines, soh, policy, as_of=date(2026, 7, 7))
    row = out.iloc[0]
    assert row.mlor_flag is True and "soh_unavailable" in row.mlor_reason
