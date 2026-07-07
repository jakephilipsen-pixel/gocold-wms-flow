"""Delivery-run label aliases.

CartonCloud's ``deliveryRun.name`` carries variants that are operationally one
run — REG-* regional runs all travel via SubZero freight; SURF COAST is one run
regardless of the day-of-week suffix. Folding them to a canonical name means
orders that ship together also group into one wave, and the run-prediction
signal for an address consolidates instead of splitting across labels.

Config lives in ``config/run_aliases.toml`` (see that file). A missing config
is a no-op (identity), so the pipeline still runs unaliased if it's absent.
"""
from __future__ import annotations

import logging
import tomllib
from pathlib import Path

log = logging.getLogger(__name__)

# canonical name -> list of upper-cased prefixes that map to it
RunAliases = dict[str, list[str]]

_DEFAULT_PATH = Path(__file__).resolve().parents[2] / "config" / "run_aliases.toml"


def load_run_aliases(path: Path | None = None) -> RunAliases:
    """Load run-alias rules from TOML. Absent file -> empty (identity)."""
    path = Path(path) if path is not None else _DEFAULT_PATH
    if not path.exists():
        log.info("no run aliases at %s — runs used verbatim", path)
        return {}
    data = tomllib.loads(path.read_text())
    aliases = {canon: [str(p).upper() for p in (spec.get("prefixes") or [])]
               for canon, spec in data.items()}
    log.info("run aliases: %d canonical runs", len(aliases))
    return aliases


def canonicalise_run(run: object, aliases: RunAliases) -> str:
    """Fold a run label to its canonical run; trims whitespace; identity if no match."""
    r = str(run).strip()
    ru = r.upper()
    for canon, prefixes in aliases.items():
        if any(ru.startswith(p) for p in prefixes):
            return canon
    return r


# Loaded once from the default config; runtime callers (run_group) use this.
DEFAULT_ALIASES: RunAliases = load_run_aliases()
