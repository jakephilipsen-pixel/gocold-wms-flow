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
