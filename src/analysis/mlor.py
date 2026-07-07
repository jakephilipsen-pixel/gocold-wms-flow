"""Minimum Life On Receipt (MLOR) — selected-destination shelf-life advisory.

A maintained allow-list (config/mlor_policy.toml) names the destinations that
carry a minimum-remaining-life requirement. Everything else is unlisted and
never flagged. v1 is absolute ``min_days`` only.
"""
from __future__ import annotations

import logging
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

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
