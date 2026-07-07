"""Resolve the wave grouping key: destination-DC consolidation vs predicted run.

Orders to the same customer distribution centre ship together, so they share
one run_group (the DC name) regardless of predicted run. Everything else groups
by predicted delivery run, falling back to state when there's no run history.
"""
from __future__ import annotations

import pandas as pd

from dispatch.run_alias import DEFAULT_ALIASES, canonicalise_run

from .routing import _DC_TOKENS, _normalise_consignee

_UNUSABLE_RUNS = {"", "no_run", "no_plan", "none", "nan"}


def is_dc(delivery_company_norm: str) -> bool:
    """True when the (already normalised) consignee name reads as a DC."""
    tokens = set(str(delivery_company_norm).split())
    return any(tok in tokens for tok in _DC_TOKENS)


def resolve_run_group(per_order: pd.DataFrame) -> pd.Series:
    """One run_group value per order (see module docstring)."""
    if per_order.empty:
        return pd.Series([], dtype=object, name="run_group")
    values: list[str] = []
    for row in per_order.itertuples(index=False):
        company = _normalise_consignee(getattr(row, "delivery_company_norm", ""))
        if company and is_dc(company):
            values.append(company)
            continue
        run = str(getattr(row, "predicted_run", "") or "").strip()
        if run and run.lower() not in _UNUSABLE_RUNS:
            # fold run-label variants (REG-* -> SUB ZERO, SURF COAST day-variants)
            # so orders that ship together also wave together
            values.append(canonicalise_run(run, DEFAULT_ALIASES))
            continue
        state = str(getattr(row, "delivery_state", "") or "").strip() or "UNKNOWN"
        values.append(f"STATE:{state}")
    return pd.Series(values, index=per_order.index, name="run_group")
