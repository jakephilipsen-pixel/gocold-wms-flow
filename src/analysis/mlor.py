"""Minimum Life On Receipt (MLOR) — selected-destination shelf-life advisory.

A maintained allow-list (config/mlor_policy.toml) names the destinations that
carry a minimum-remaining-life requirement. Everything else is unlisted and
never flagged. v1 is absolute ``min_days`` only.
"""
from __future__ import annotations

import logging
import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import pandas as pd

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class MlorPolicy:
    by_company: dict[str, int] = field(default_factory=dict)   # normalised company -> min_days
    by_address: dict[str, int] = field(default_factory=dict)   # address_key -> min_days


def load_mlor_policy(path: Path) -> MlorPolicy:
    """Load the MLOR allow-list from TOML. Absent file -> empty policy."""
    path = Path(path)
    if not path.exists():
        log.info("no MLOR policy at %s — MLOR disabled (empty allow-list)", path)
        return MlorPolicy()
    data = tomllib.loads(path.read_text())
    by_company = {str(k): int(v) for k, v in (data.get("company") or {}).items()}
    by_address = {str(k): int(v) for k, v in (data.get("address") or {}).items()}
    log.info("MLOR policy: %d company rules, %d address rules",
             len(by_company), len(by_address))
    return MlorPolicy(by_company=by_company, by_address=by_address)


def required_days(policy: MlorPolicy, *, delivery_company_norm: str,
                  address_key: str) -> int | None:
    """Required remaining-life days for a destination, most-specific first.

    An address_key rule overrides a company rule. Returns ``None`` when the
    destination is not on the allow-list (no MLOR evaluation).
    """
    if address_key and address_key in policy.by_address:
        return policy.by_address[address_key]
    if delivery_company_norm and delivery_company_norm in policy.by_company:
        return policy.by_company[delivery_company_norm]
    return None


def _best_life_days(soh_for_sku: pd.DataFrame, as_of: date) -> float | None:
    """Max remaining-life days across in-stock batches, or None if no stock."""
    if soh_for_sku is None or soh_for_sku.empty or "qty" not in soh_for_sku.columns:
        return None
    avail = soh_for_sku[pd.to_numeric(soh_for_sku["qty"], errors="coerce").fillna(0) > 0]
    if avail.empty:
        return None
    lives = []
    for iso in avail["expiry_date"]:
        try:
            exp = date.fromisoformat(str(iso)[:10])
        except (ValueError, TypeError):
            continue
        lives.append((exp - as_of).days)
    return max(lives) if lives else None


def evaluate_mlor(per_order: pd.DataFrame, so_lines: pd.DataFrame,
                  soh_by_expiry: pd.DataFrame, policy: MlorPolicy, *,
                  as_of: date | None = None) -> pd.DataFrame:
    """Attach MLOR advisory columns. Selected (listed) destinations only."""
    as_of = as_of or date.today()
    out = per_order.copy()
    if out.empty:
        for col, val in (("mlor_listed", False), ("mlor_flag", False),
                         ("mlor_best_life_days", float("nan")), ("mlor_reason", "")):
            out[col] = pd.Series(dtype=object) if col == "mlor_reason" else val
        return out

    soh_by_sku = {code: g for code, g in soh_by_expiry.groupby("product_code")} \
        if not soh_by_expiry.empty else {}
    lines_by_order = {str(sid): g["product_code"].dropna().unique().tolist()
                      for sid, g in so_lines.groupby("so_id")} \
        if not so_lines.empty else {}

    listed, flags, best_days, reasons = [], [], [], []
    for row in out.itertuples(index=False):
        req = required_days(policy,
                            delivery_company_norm=str(getattr(row, "delivery_company_norm", "") or ""),
                            address_key=str(getattr(row, "address_key", "") or ""))
        if req is None:
            listed.append(False); flags.append(False)
            best_days.append(float("nan")); reasons.append("")
            continue
        listed.append(True)
        order_best = None
        offenders: list[str] = []
        for sku in lines_by_order.get(str(row.so_id), []):
            life = _best_life_days(soh_by_sku.get(sku, soh_by_expiry.iloc[0:0]), as_of)
            if life is None:
                offenders.append(f"{sku}:soh_unavailable")
                continue
            if life < req:
                offenders.append(f"{sku}:{life}d")
            order_best = life if order_best is None else min(order_best, life)
        flags.append(bool(offenders))
        best_days.append(float(order_best) if order_best is not None else float("nan"))
        reasons.append(
            "" if not offenders
            else f"MLOR {req}d: " + ", ".join(offenders))

    out["mlor_listed"] = pd.Series([bool(x) for x in listed], index=out.index, dtype=object)
    out["mlor_flag"] = pd.Series([bool(x) for x in flags], index=out.index, dtype=object)
    out["mlor_best_life_days"] = best_days
    out["mlor_reason"] = reasons
    return out
