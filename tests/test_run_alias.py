from __future__ import annotations

from dispatch.run_alias import DEFAULT_ALIASES, canonicalise_run, load_run_aliases


def test_reg_runs_fold_to_subzero():
    a = DEFAULT_ALIASES
    for r in ("REG - BALLARAT", "REG - BENDIGO", "REG - NORTH EAST", "REG - GIPPSLAND SOUTH"):
        assert canonicalise_run(r, a) == "SUB ZERO"


def test_sub_zero_variants_fold():
    a = DEFAULT_ALIASES
    assert canonicalise_run("SUB ZERO ", a) == "SUB ZERO"   # trailing space
    assert canonicalise_run("SUBZERO", a) == "SUB ZERO"


def test_surf_coast_day_variants_fold():
    a = DEFAULT_ALIASES
    assert canonicalise_run("SURF COAST - Tuesday", a) == "SURF COAST"
    assert canonicalise_run("SURF COAST - Wednesday/Thursday", a) == "SURF COAST"


def test_zones_and_named_runs_unchanged():
    a = DEFAULT_ALIASES
    assert canonicalise_run("Zone 3", a) == "Zone 3"
    assert canonicalise_run("PENINSULA", a) == "PENINSULA"
    assert canonicalise_run("PICKUP FROM WAREHOUSE", a) == "PICKUP FROM WAREHOUSE"


def test_missing_config_is_identity(tmp_path):
    empty = load_run_aliases(tmp_path / "none.toml")
    assert empty == {}
    assert canonicalise_run("REG - BALLARAT", empty) == "REG - BALLARAT"
