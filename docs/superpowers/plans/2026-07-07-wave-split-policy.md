# History-informed Wave Split Policy — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enrich how open orders are split into waves with four historically-informed signals — 180d run learning, habitually-large addresses, destination-DC consolidation, and an MLOR advisory — behind a single `split_policy` seam feeding the existing generator unchanged.

**Architecture:** Four small pure units (`address_profile`, `mlor`, `run_group`, `split_policy`) plus one read-only CC query (`get_soh_by_expiry`). A separate manually-triggered `build_history` step produces two cached parquets (`run_history.parquet`, `address_profile.parquet`); the daily wave run reads them, calls `split_policy.classify`, and groups by a resolved `run_group` column. `plan_waves` FIFO accumulation is untouched.

**Tech Stack:** Python 3.11, pandas, pyarrow, httpx, `tomllib` (stdlib). Existing `src/analysis/routing.py`, `src/dispatch/`, `src/wave_runner.py`, `src/cc_client/queries.py`.

**Spec:** `docs/superpowers/specs/2026-07-07-wave-split-policy-design.md`

## Global Constraints

*(Every task's requirements implicitly include this section.)*

- **Python 3.11+**; `from __future__ import annotations` at the top of every module.
- **No new dependencies.** Config is TOML via stdlib `tomllib` (the `src/dispatch/zones.py` pattern).
- **CartonCloud is READ-ONLY.** `write_enabled` stays `False`. The only non-GET is the existing SOH report-run POST inside `get_stock_on_hand` (already whitelisted). No PATCH/PUT/DELETE. No new write path.
- **All output is local files** (parquet/CSV/PDF/MD under `data/` and `docs/`). Never mutate CC state.
- **House style:** type hints; `@dataclass` result objects; `compute_*` / `build_*` / `generate_*` / `resolve_*` / `load_*` naming; structured logging via `log = logging.getLogger(__name__)`; **no `print` in library code** (scripts under `scripts/` may print); Australian English in comments; **no emojis**.
- **TDD:** write the failing test first, watch it fail, implement minimally, watch it pass, commit. Run the suite with `.venv/bin/python -m pytest`.
- **No placeholders / no stubs.** Every function fully implemented.
- End commit messages with the trailer `Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>`.
- Work on branch `feature/wave-split-policy` (already created; the spec is committed there).

---

### Task 1: MLOR policy config + loading

**Files:**
- Create: `config/mlor_policy.toml`
- Create: `src/analysis/mlor.py`
- Test: `tests/test_mlor.py`

**Interfaces:**
- Produces: `MlorPolicy` (dataclass: `by_company: dict[str, int]`, `by_address: dict[str, int]`), `load_mlor_policy(path: Path) -> MlorPolicy`, `required_days(policy: MlorPolicy, *, delivery_company_norm: str, address_key: str) -> int | None` (most-specific wins: address_key over company; `None` when the destination is not listed).

- [ ] **Step 1: Write the config file**

`config/mlor_policy.toml`:
```toml
# Minimum Life On Receipt (MLOR) — selected destinations only.
# A destination NOT listed here gets no MLOR evaluation and no flag.
# Keys are matched most-specific first: an [address."<address_key>"] entry
# overrides a [company."<normalised company>"] entry.
# address_key = lower-cased "suburb state postcode" (e.g. "mount eliza vic 3930").
# company key = routing._normalise_consignee output (UPPER, e.g. "WOOLWORTHS DC").
# v1 supports absolute min_days only (min_life_pct needs a shelf-life master).

[company]
# "WOOLWORTHS DC" = 90
# "COLES RDC" = 60

[address]
# "mount eliza vic 3930" = 45
```

- [ ] **Step 2: Write the failing test**

`tests/test_mlor.py`:
```python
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
```

- [ ] **Step 3: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_mlor.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'analysis.mlor'`).

- [ ] **Step 4: Write minimal implementation**

`src/analysis/mlor.py`:
```python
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
```

- [ ] **Step 5: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_mlor.py -v`
Expected: PASS (4 tests).

- [ ] **Step 6: Commit**

```bash
git add config/mlor_policy.toml src/analysis/mlor.py tests/test_mlor.py
git commit -m "feat(mlor): MLOR policy config + loading (selected destinations only)

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 2: MLOR evaluation against available stock

**Files:**
- Modify: `src/analysis/mlor.py`
- Test: `tests/test_mlor.py`

**Interfaces:**
- Consumes: `MlorPolicy`, `required_days` (Task 1); `order_address_key` will exist in Task 4 — **do not import it here**; this function receives a precomputed `address_key` column on `per_order` (the caller attaches it).
- Produces: `evaluate_mlor(per_order: pd.DataFrame, so_lines: pd.DataFrame, soh_by_expiry: pd.DataFrame, policy: MlorPolicy, *, as_of: date | None = None) -> pd.DataFrame`. Returns `per_order` plus columns `mlor_listed: bool`, `mlor_flag: bool`, `mlor_best_life_days: float` (NaN when unlisted), `mlor_reason: str`.
  - `per_order` must carry `so_id`, `delivery_company_norm`, `address_key`.
  - `so_lines` must carry `so_id`, `product_code`.
  - `soh_by_expiry` must carry `product_code`, `expiry_date` (ISO str), `qty`.
  - Semantic: for a listed order, best available life for a SKU = `max(expiry) - as_of` over batches with `qty > 0`; `mlor_flag = True` when any line's best available life `< required` OR a line has no available stock (`reason="soh_unavailable"`).

- [ ] **Step 1: Write the failing test**

Append to `tests/test_mlor.py`:
```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_mlor.py -v`
Expected: FAIL (`ImportError: cannot import name 'evaluate_mlor'`).

- [ ] **Step 3: Write minimal implementation**

Add to `src/analysis/mlor.py` (imports at top: `from datetime import date`; `import pandas as pd`):
```python
def _best_life_days(soh_for_sku: pd.DataFrame, as_of: date) -> float | None:
    """Max remaining-life days across in-stock batches, or None if no stock."""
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
    lines_by_order = {sid: g["product_code"].dropna().unique().tolist()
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

    out["mlor_listed"] = listed
    out["mlor_flag"] = flags
    out["mlor_best_life_days"] = best_days
    out["mlor_reason"] = reasons
    return out
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_mlor.py -v`
Expected: PASS (8 tests total).

- [ ] **Step 5: Commit**

```bash
git add src/analysis/mlor.py tests/test_mlor.py
git commit -m "feat(mlor): evaluate MLOR against available SOH-by-expiry (advisory flag)

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 3: `get_soh_by_expiry` read-only query

**Files:**
- Modify: `src/cc_client/queries.py` (add after `get_sku_locations`, ~line 390)
- Test: `tests/test_soh_by_expiry.py`

**Interfaces:**
- Consumes: existing `get_stock_on_hand` (queries.py:214).
- Produces: `get_soh_by_expiry(client, *, customer_id: str, product_codes: list[str] | None = None, poll_interval: float = 10.0, max_wait: float = 300.0) -> list[dict]`. Each dict: `{product_code, expiry_date, qty}`. Aggregates by `expiryDate` + `productType`.

- [ ] **Step 1: Write the failing test**

`tests/test_soh_by_expiry.py`:
```python
from __future__ import annotations

from cc_client.queries import get_soh_by_expiry


class _FakeClient:
    """Stands in for CartonCloudClient; get_stock_on_hand drives POST+poll,
    which we bypass by injecting items directly through a monkeypatched call."""
    write_enabled = False


def test_parses_expiry_qty_per_sku(monkeypatch):
    items = [
        {"details": {"product": {"references": {"code": "FP-A"}}},
         "properties": {"expiryDate": "2026-12-01"},
         "measures": {"quantity": 10}},
        {"details": {"product": {"references": {"code": "FP-A"}}},
         "properties": {"expiryDate": {"date": "2026-08-01"}},
         "measures": {"quantity": 4}},
        {"product": {"code": "FP-B"},
         "properties": {"expiryDate": "2027-01-15"},
         "quantity": 2},
    ]
    monkeypatch.setattr("cc_client.queries.get_stock_on_hand",
                        lambda *a, **k: items)
    rows = get_soh_by_expiry(_FakeClient(), customer_id="c1")
    by = {(r["product_code"], r["expiry_date"]): r["qty"] for r in rows}
    assert by[("FP-A", "2026-12-01")] == 10
    assert by[("FP-A", "2026-08-01")] == 4
    assert by[("FP-B", "2027-01-15")] == 2


def test_product_codes_filter(monkeypatch):
    items = [
        {"product": {"code": "FP-A"}, "properties": {"expiryDate": "2026-12-01"},
         "quantity": 1},
        {"product": {"code": "FP-B"}, "properties": {"expiryDate": "2026-12-01"},
         "quantity": 1},
    ]
    monkeypatch.setattr("cc_client.queries.get_stock_on_hand",
                        lambda *a, **k: items)
    rows = get_soh_by_expiry(_FakeClient(), customer_id="c1",
                             product_codes=["FP-A"])
    assert {r["product_code"] for r in rows} == {"FP-A"}
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_soh_by_expiry.py -v`
Expected: FAIL (`ImportError: cannot import name 'get_soh_by_expiry'`).

- [ ] **Step 3: Write minimal implementation**

Add to `src/cc_client/queries.py` (after `get_sku_locations`):
```python
def get_soh_by_expiry(
    client: CartonCloudClient,
    *,
    customer_id: str,
    product_codes: list[str] | None = None,
    poll_interval: float = 10.0,
    max_wait: float = 300.0,
) -> list[dict[str, Any]]:
    """Resolve available stock life per SKU via CC stock-on-hand.

    Returns ``{product_code, expiry_date, qty}`` rows — one per (product,
    expiry-batch) bucket. Aggregates by ``expiryDate`` + ``productType`` (both
    in CC's accepted aggregate set; see get_sku_locations). Read-only: reuses
    the existing SOH report-run plumbing. ``product_codes`` filters client-side.
    """
    items = get_stock_on_hand(
        client,
        customer_id=customer_id,
        aggregate_by=["expiryDate", "productType"],
        poll_interval=poll_interval,
        max_wait=max_wait,
    )
    wanted = set(product_codes) if product_codes else None
    out: list[dict[str, Any]] = []
    for item in items:
        props = item.get("properties") or {}
        product = item.get("details", {}).get("product") or item.get("product") or {}
        product_code = (product.get("references") or {}).get("code") or product.get("code")
        if not product_code:
            continue
        if wanted is not None and product_code not in wanted:
            continue
        expiry = props.get("expiryDate") or item.get("expiryDate")
        if isinstance(expiry, dict):
            expiry = expiry.get("date") or expiry.get("value")
        measures = item.get("measures") or item.get("quantity") or {}
        qty = measures.get("quantity") if isinstance(measures, dict) else measures
        out.append({"product_code": product_code,
                    "expiry_date": expiry, "qty": qty})
    log.info("get_soh_by_expiry: %d batch rows across %d SKUs",
             len(out), len({r["product_code"] for r in out}))
    return out
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_soh_by_expiry.py -v`
Expected: PASS (2 tests).

- [ ] **Step 5: Commit**

```bash
git add src/cc_client/queries.py tests/test_soh_by_expiry.py
git commit -m "feat(cc): get_soh_by_expiry read-only query (aggregateBy expiryDate)

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 4: Habitually-large address profile

**Files:**
- Create: `src/analysis/address_profile.py`
- Test: `tests/test_address_profile.py`

**Interfaces:**
- Produces: `order_address_key(suburb, state, postcode) -> str` (lower-cased, whitespace-collapsed `"suburb state postcode"`, mirroring `dispatch.addresses.normalise_address` for the no-street SO case). `build_address_size_profile(per_order: pd.DataFrame, *, large_fraction: float = 0.5, min_orders: int = 5) -> pd.DataFrame` with columns `address_key, order_count, median_pallet_fraction, is_habitually_large`.
  - `per_order` is `compute_order_metrics(...).per_order` (one row per order) carrying `delivery_suburb, delivery_state, delivery_postcode, pallet_fraction`.

- [ ] **Step 1: Write the failing test**

`tests/test_address_profile.py`:
```python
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
    assert row.is_habitually_large is True


def test_min_orders_guard_excludes_one_off_big_order():
    rows = [_po("laverton", 2.0)]  # single huge order, below min_orders=5
    prof = build_address_size_profile(pd.DataFrame(rows))
    row = prof[prof.address_key == "laverton vic 3028"].iloc[0]
    assert row.order_count == 1
    assert row.is_habitually_large is False


def test_small_address_not_flagged():
    rows = [_po("eliza", pf) for pf in [0.1, 0.2, 0.15, 0.05, 0.2]]  # median 0.15
    prof = build_address_size_profile(pd.DataFrame(rows))
    row = prof[prof.address_key == "eliza vic 3930"].iloc[0]
    assert row.is_habitually_large is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_address_profile.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'analysis.address_profile'`).

- [ ] **Step 3: Write minimal implementation**

`src/analysis/address_profile.py`:
```python
"""Per-address order-size profile — which delivery points habitually receive
large orders. Built over ~6 months of dispatched orders; consumed by the split
policy to route a habitually-large address to the individual-pick stream even
on a day its order looks small.
"""
from __future__ import annotations

import logging

import pandas as pd

log = logging.getLogger(__name__)

DEFAULT_LARGE_FRACTION = 0.5
DEFAULT_MIN_ORDERS = 5


def order_address_key(suburb: object, state: object, postcode: object) -> str:
    """Lower-cased, whitespace-collapsed 'suburb state postcode' key.

    Mirrors dispatch.addresses.normalise_address for orders (which carry no
    street line), so the profile joins to open orders consistently.
    """
    parts = [" ".join(str(x).lower().split())
             for x in (suburb, state, postcode)
             if x is not None and str(x).strip()]
    return " ".join(parts)


def build_address_size_profile(
    per_order: pd.DataFrame,
    *,
    large_fraction: float = DEFAULT_LARGE_FRACTION,
    min_orders: int = DEFAULT_MIN_ORDERS,
) -> pd.DataFrame:
    """Aggregate per-order pallet_fraction to a per-address size profile.

    An address is habitually large when its median order pallet_fraction is at
    least ``large_fraction`` AND it has at least ``min_orders`` orders (the
    guard stops a single one-off big order tainting an address).
    """
    cols = ["address_key", "order_count", "median_pallet_fraction",
            "is_habitually_large"]
    if per_order.empty:
        return pd.DataFrame(columns=cols)

    df = per_order.copy()
    df["address_key"] = [
        order_address_key(r.delivery_suburb, r.delivery_state, r.delivery_postcode)
        for r in df.itertuples(index=False)
    ]
    df["pallet_fraction"] = pd.to_numeric(df["pallet_fraction"], errors="coerce").fillna(0.0)
    df = df[df["address_key"] != ""]

    grouped = df.groupby("address_key")["pallet_fraction"]
    prof = grouped.agg(order_count="count", median_pallet_fraction="median").reset_index()
    prof["is_habitually_large"] = (
        (prof["median_pallet_fraction"] >= large_fraction)
        & (prof["order_count"] >= min_orders)
    )
    log.info("address profile: %d addresses, %d habitually-large",
             len(prof), int(prof["is_habitually_large"].sum()))
    return prof[cols]
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_address_profile.py -v`
Expected: PASS (4 tests).

- [ ] **Step 5: Commit**

```bash
git add src/analysis/address_profile.py tests/test_address_profile.py
git commit -m "feat(split): habitually-large address size profile (6mo history)

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 5: DC-consolidation run-group resolver

**Files:**
- Create: `src/analysis/run_group.py`
- Test: `tests/test_run_group.py`

**Interfaces:**
- Consumes: `routing._DC_TOKENS`, `routing._normalise_consignee`.
- Produces: `is_dc(delivery_company_norm: str) -> bool`; `resolve_run_group(per_order: pd.DataFrame) -> pd.Series` (name `run_group`). Rule: DC → `delivery_company_norm`; else a usable `predicted_run` (not empty/`no_run`); else `STATE:{delivery_state or 'UNKNOWN'}`.

- [ ] **Step 1: Write the failing test**

`tests/test_run_group.py`:
```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_run_group.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'analysis.run_group'`).

- [ ] **Step 3: Write minimal implementation**

`src/analysis/run_group.py`:
```python
"""Resolve the wave grouping key: destination-DC consolidation vs predicted run.

Orders to the same customer distribution centre ship together, so they share
one run_group (the DC name) regardless of predicted run. Everything else groups
by predicted delivery run, falling back to state when there's no run history.
"""
from __future__ import annotations

import pandas as pd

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
            values.append(run)
            continue
        state = str(getattr(row, "delivery_state", "") or "").strip() or "UNKNOWN"
        values.append(f"STATE:{state}")
    return pd.Series(values, index=per_order.index, name="run_group")
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_run_group.py -v`
Expected: PASS (3 tests).

- [ ] **Step 5: Commit**

```bash
git add src/analysis/run_group.py tests/test_run_group.py
git commit -m "feat(split): DC-consolidation run-group resolver

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 6: `classify_streams` — habitually-large rule (R2c)

**Files:**
- Modify: `src/analysis/routing.py` (`classify_streams`, ~line 502, after the R2b block)
- Test: `tests/test_classify_streams.py`

**Interfaces:**
- Consumes: existing `classify_streams` machinery; reads a per-order boolean column `is_habitually_large` via `getattr` (absent → `False`, back-compatible).
- Produces: an order with `is_habitually_large=True` classifies as `STREAM_PALLET` with rule id `R2c_habitually_large`.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_classify_streams.py` (reuse that file's existing metrics-builder helpers; if it builds an `OrderMetricsResult` via a local factory, follow the same pattern — the snippet below assumes a helper `make_metrics(per_order_df)` exists there; if the file names it differently, adapt the call):
```python
def test_habitually_large_address_routes_to_pallet():
    import pandas as pd
    from analysis.routing import classify_streams, STREAM_PALLET, OrderMetricsResult

    per_order = pd.DataFrame([{
        "so_id": "1", "so_ref": "R1",
        "delivery_company_norm": "JOES CAFE",
        "delivery_state": "VIC", "delivery_postcode": "3930", "delivery_suburb": "ELIZA",
        "total_cartons": 5, "pallet_fraction": 0.1,
        "has_pickbench_sku": False, "all_direct_skus": True,
        "has_unknown_pickbench": False, "has_full_pallet_line": False,
        "full_pallet_line_count": 0,
        "is_habitually_large": True,
    }])
    metrics = OrderMetricsResult(per_order=per_order, n_orders=1,
                                 n_orders_with_dims=1, n_orders_partial_dims=0,
                                 pallet_fraction_method_summary={})
    out = classify_streams(metrics, pd.DataFrame())
    assert out.per_order.iloc[0]["stream"] == STREAM_PALLET
    assert "R2c" in out.per_order.iloc[0]["rule_fired"]
```

*(Verified against `routing.py:82-99` and `classify_streams` tail: `OrderMetricsResult(per_order, n_orders, n_orders_with_dims, n_orders_partial_dims, pallet_fraction_method_summary)`; the classifier writes columns `stream`, `stream_reason`, `rule_fired` onto `per_order`. The assertions above use those exact names.)*

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_classify_streams.py::test_habitually_large_address_routes_to_pallet -v`
Expected: FAIL (order classified as bypass/bench, not pallet; no `R2c`).

- [ ] **Step 3: Write minimal implementation**

In `src/analysis/routing.py`, inside `classify_streams`' per-row loop, **after** the R2b block (`rules_fired.append("R2b_dispatch_flagged")` … `continue`) and **before** R3 (`# R3: any line flagged as full pallet`):
```python
        # R2c: this delivery address habitually receives large orders -> build
        # to a pallet even if today's order looks small (address history signal).
        if bool(getattr(row, "is_habitually_large", False)):
            streams.append(STREAM_PALLET)
            reasons.append("address habitually receives large orders -> pallet")
            rules_fired.append("R2c_habitually_large")
            continue
```
Also add the rule to the docstring rule list (after the R2b line):
```
      R2c. Order's address is habitually-large       -> STREAM_PALLET
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_classify_streams.py -v`
Expected: PASS (new test + all existing classify tests still green — the `getattr` default keeps orders without the column unaffected).

- [ ] **Step 5: Commit**

```bash
git add src/analysis/routing.py tests/test_classify_streams.py
git commit -m "feat(routing): R2c — habitually-large address routes to pallet

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 7: `split_policy` seam

**Files:**
- Create: `src/analysis/split_policy.py`
- Test: `tests/test_split_policy.py`

**Interfaces:**
- Consumes: `routing.classify_streams`, `routing.OrderMetricsResult`, `routing.StreamClassification`, `routing.DEFAULT_PALLET_FRACTION_THRESHOLD`; `address_profile.order_address_key`; `run_group.resolve_run_group`; `mlor.evaluate_mlor`, `mlor.MlorPolicy`.
- Produces: `classify(metrics, consignee_rules, *, pallet_fraction_threshold=DEFAULT_PALLET_FRACTION_THRESHOLD, address_profile=None, so_lines=None, soh_by_expiry=None, mlor_policy=None, as_of=None) -> StreamClassification`. The returned `.per_order` gains `is_habitually_large`, `address_key`, `run_group`, and the four MLOR columns. Grouping downstream uses `run_group_col="run_group"`.

- [ ] **Step 1: Write the failing test**

`tests/test_split_policy.py`:
```python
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_split_policy.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'analysis.split_policy'`).

- [ ] **Step 3: Write minimal implementation**

`src/analysis/split_policy.py`:
```python
"""The wave split policy seam.

Composes the existing stream classifier with three history-informed signals:
  * habitually-large addresses  -> individual-pick (via classify_streams R2c)
  * destination-DC consolidation -> run_group = DC name
  * MLOR                         -> additive advisory flag (never moves a stream)

One entry point, ``classify``, so wave_runner's diff is a single call. Pure:
all live data (address profile, SOH-by-expiry) is injected by the caller.
"""
from __future__ import annotations

import logging
from datetime import date

import pandas as pd

from .address_profile import order_address_key
from .mlor import MlorPolicy, evaluate_mlor
from .routing import (
    DEFAULT_PALLET_FRACTION_THRESHOLD,
    OrderMetricsResult,
    StreamClassification,
    classify_streams,
)
from .run_group import resolve_run_group

log = logging.getLogger(__name__)


def classify(
    metrics: OrderMetricsResult,
    consignee_rules: pd.DataFrame,
    *,
    pallet_fraction_threshold: float = DEFAULT_PALLET_FRACTION_THRESHOLD,
    address_profile: pd.DataFrame | None = None,
    so_lines: pd.DataFrame | None = None,
    soh_by_expiry: pd.DataFrame | None = None,
    mlor_policy: MlorPolicy | None = None,
    as_of: date | None = None,
) -> StreamClassification:
    """Enriched split: streams + run_group + advisory flags."""
    per = metrics.per_order.copy()
    if per.empty:
        return classify_streams(metrics, consignee_rules,
                                pallet_fraction_threshold=pallet_fraction_threshold)

    # address_key + habitually-large flag (attached BEFORE classify so R2c sees it)
    per["address_key"] = [
        order_address_key(r.delivery_suburb, r.delivery_state, r.delivery_postcode)
        for r in per.itertuples(index=False)
    ]
    if address_profile is not None and not address_profile.empty:
        large = address_profile.loc[address_profile["is_habitually_large"],
                                    "address_key"]
        per["is_habitually_large"] = per["address_key"].isin(set(large))
    else:
        per["is_habitually_large"] = False

    enriched = OrderMetricsResult(
        per_order=per, n_orders=metrics.n_orders,
        n_orders_with_dims=metrics.n_orders_with_dims,
        n_orders_partial_dims=metrics.n_orders_partial_dims,
        pallet_fraction_method_summary=metrics.pallet_fraction_method_summary,
    )
    classification = classify_streams(
        enriched, consignee_rules,
        pallet_fraction_threshold=pallet_fraction_threshold)

    out = classification.per_order
    # DC-consolidation grouping key
    out["run_group"] = resolve_run_group(out)

    # MLOR advisory (selected destinations only; additive)
    if (mlor_policy is not None and so_lines is not None
            and soh_by_expiry is not None):
        out = evaluate_mlor(out, so_lines, soh_by_expiry, mlor_policy, as_of=as_of)
    else:
        out["mlor_listed"] = False
        out["mlor_flag"] = False
        out["mlor_best_life_days"] = float("nan")
        out["mlor_reason"] = ""

    log.info("split policy: %d orders, %d run_groups, %d MLOR-flagged",
             len(out), out["run_group"].nunique(), int(out["mlor_flag"].sum()))
    return StreamClassification(
        per_order=out,
        counts_by_stream=classification.counts_by_stream,
        rule_hit_counts=classification.rule_hit_counts,
        threshold_used=classification.threshold_used,
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_split_policy.py -v`
Expected: PASS (4 tests).

*(Verified: `StreamClassification(per_order, counts_by_stream, rule_hit_counts, threshold_used)` — `routing.py:92-99`. The constructor call above matches exactly.)*

- [ ] **Step 5: Commit**

```bash
git add src/analysis/split_policy.py tests/test_split_policy.py
git commit -m "feat(split): split_policy seam composing large/DC/MLOR signals

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 8: 180d run window + `build_history` pure core

**Files:**
- Modify: `src/dispatch/history.py:44` (default `window_days`), `src/dispatch/runner.py:45` (default `history_days`)
- Create: `src/analysis/history_build.py`
- Test: `tests/test_dispatch_history.py` (add), `tests/test_history_build.py`

**Interfaces:**
- Consumes: `dispatch.history.compute_run_history`, `RunHistoryModel`; `analysis.address_profile.build_address_size_profile`.
- Produces: `build_history_artifacts(consignment_records: list[dict], per_order_history: pd.DataFrame, *, as_of=None, window_days=180, large_fraction=0.5, min_orders=5) -> tuple[RunHistoryModel, pd.DataFrame, dict]`. The dict `report` carries `n_consignments`, `n_addresses`, `n_habitually_large`, and `address_runs` (a DataFrame with per-address `delivery_runs` + `run_sheets` — preserving BOTH fields).

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_dispatch_history.py`:
```python
def test_default_window_is_180_days():
    import inspect
    from dispatch.history import compute_run_history
    assert inspect.signature(compute_run_history).parameters["window_days"].default == 180
```

`tests/test_history_build.py`:
```python
from __future__ import annotations

from datetime import date

import pandas as pd

from analysis.history_build import build_history_artifacts


def _rec(key, run, run_sheet, run_date):
    return {"address_key": key, "run": run, "run_sheet": run_sheet,
            "run_date": run_date}


def _po(suburb, pf):
    return {"delivery_suburb": suburb, "delivery_state": "VIC",
            "delivery_postcode": "3930", "pallet_fraction": pf}


def test_builds_model_profile_and_preserves_both_run_fields():
    records = [
        _rec("eliza vic 3930", "PENINSULA", "DriverA (2026-06-03)", "2026-06-03"),
        _rec("eliza vic 3930", "PENINSULA", "DriverA (2026-06-01)", "2026-06-01"),
    ]
    per_order = pd.DataFrame([_po("eliza", pf) for pf in [0.6, 0.7, 0.8, 0.9, 0.65]])
    model, profile, report = build_history_artifacts(
        records, per_order, as_of=date(2026, 6, 5))
    assert model.by_address["eliza vic 3930"][0].run == "PENINSULA"
    assert profile[profile.address_key == "eliza vic 3930"].iloc[0].is_habitually_large
    # both delivery_runs and run_sheets preserved per address
    ar = report["address_runs"]
    row = ar[ar.address_key == "eliza vic 3930"].iloc[0]
    assert "PENINSULA" in row.delivery_runs
    assert "DriverA" in row.run_sheets
    assert report["n_consignments"] == 2
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_history_build.py tests/test_dispatch_history.py::test_default_window_is_180_days -v`
Expected: FAIL (module missing; window default still 90).

- [ ] **Step 3: Write minimal implementation**

Edit `src/dispatch/history.py` line 44: `window_days: int = 90,` → `window_days: int = 180,`.
Edit `src/dispatch/runner.py` line 45: `history_days: int = 90` → `history_days: int = 180`.

Create `src/analysis/history_build.py`:
```python
"""Pure core of the manual history-rebuild step.

Turns 180d of consignment records + 6mo of per-order history into the two
cached artifacts the wave run consumes (run model + address size profile) plus
a report that preserves BOTH delivery_run and run_sheet per address.
"""
from __future__ import annotations

import logging
from datetime import date

import pandas as pd

from dispatch.history import RunHistoryModel, compute_run_history

from .address_profile import build_address_size_profile

log = logging.getLogger(__name__)


def _address_runs(records: list[dict]) -> pd.DataFrame:
    """Per-address distinct delivery_runs + run_sheets (both fields preserved)."""
    if not records:
        return pd.DataFrame(columns=["address_key", "delivery_runs", "run_sheets"])
    df = pd.DataFrame(records)
    rows = []
    for key, g in df.groupby("address_key"):
        runs = sorted({str(r) for r in g.get("run", pd.Series()).dropna() if str(r)})
        sheets = sorted({str(s).split(" (")[0]
                         for s in g.get("run_sheet", pd.Series()).dropna() if str(s)})
        rows.append({"address_key": key,
                     "delivery_runs": ", ".join(runs),
                     "run_sheets": ", ".join(sheets)})
    return pd.DataFrame(rows)


def build_history_artifacts(
    consignment_records: list[dict],
    per_order_history: pd.DataFrame,
    *,
    as_of: date | None = None,
    window_days: int = 180,
    large_fraction: float = 0.5,
    min_orders: int = 5,
) -> tuple[RunHistoryModel, pd.DataFrame, dict]:
    """Build the run model + address profile + report from history inputs."""
    model = compute_run_history(consignment_records, as_of=as_of,
                                window_days=window_days)
    profile = build_address_size_profile(
        per_order_history, large_fraction=large_fraction, min_orders=min_orders)
    address_runs = _address_runs(consignment_records)
    report = {
        "n_consignments": len(consignment_records),
        "n_addresses": len(model.by_address),
        "n_habitually_large": int(profile["is_habitually_large"].sum())
        if not profile.empty else 0,
        "address_runs": address_runs,
    }
    log.info("history artifacts: %d consignments, %d addresses, %d habitually-large",
             report["n_consignments"], report["n_addresses"],
             report["n_habitually_large"])
    return model, profile, report
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_history_build.py tests/test_dispatch_history.py -v`
Expected: PASS (existing history tests still green; new ones pass).

- [ ] **Step 5: Commit**

```bash
git add src/dispatch/history.py src/dispatch/runner.py src/analysis/history_build.py tests/test_history_build.py tests/test_dispatch_history.py
git commit -m "feat(history): 180d run window + build_history pure core (preserves both run fields)

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 9: `scripts/build_history.py` CLI + cache helpers

**Files:**
- Create: `scripts/build_history.py`
- Modify: `src/wave_runner.py` (add `load_address_profile` + `address_profile_age_days` helpers near `_latest_file`, ~line 244)
- Test: `tests/test_wave_cache.py`

**Interfaces:**
- Produces (wave_runner): `load_address_profile(repo_root: Path) -> pd.DataFrame` (raises `CartonCloudError` "rebuild history first" if the cache is absent) and `address_profile_age_days(repo_root: Path) -> float | None`. Cache path: `data/dispatch/address_profile.parquet`.
- `scripts/build_history.py` is a thin CLI: pulls 180d consignments + 6mo dispatched orders from CC (read-only), computes `per_order_history` via `compute_order_metrics`, calls `build_history_artifacts`, writes `run_history.parquet` + `address_profile.parquet` + `docs`/`data` report. It reuses `run_dispatch`'s learn path for the consignment side and the extract flatten for the order side.

- [ ] **Step 1: Write the failing test (cache helpers)**

`tests/test_wave_cache.py`:
```python
from __future__ import annotations

import pandas as pd
import pytest

from cc_client.client import CartonCloudError
from wave_runner import address_profile_age_days, load_address_profile


def test_missing_profile_raises_rebuild_message(tmp_path):
    with pytest.raises(CartonCloudError, match="rebuild history"):
        load_address_profile(tmp_path)
    assert address_profile_age_days(tmp_path) is None


def test_present_profile_loads_and_reports_age(tmp_path):
    p = tmp_path / "data" / "dispatch" / "address_profile.parquet"
    p.parent.mkdir(parents=True)
    pd.DataFrame([{"address_key": "a", "order_count": 6,
                   "median_pallet_fraction": 0.7,
                   "is_habitually_large": True}]).to_parquet(p, index=False)
    prof = load_address_profile(tmp_path)
    assert prof.iloc[0].is_habitually_large
    assert address_profile_age_days(tmp_path) is not None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_wave_cache.py -v`
Expected: FAIL (`ImportError: cannot import name 'load_address_profile'`).

- [ ] **Step 3: Write minimal implementation (helpers)**

Add to `src/wave_runner.py` (near `_latest_file`, and note `import time` is already present via the file's imports — if not, add `import time` and `from datetime import datetime` at the top):
```python
ADDRESS_PROFILE_REL = Path("data") / "dispatch" / "address_profile.parquet"


def load_address_profile(repo_root: Path) -> pd.DataFrame:
    """Load the cached habitually-large address profile, or clean-fail.

    The profile is produced by the manual ``scripts/build_history.py`` step; we
    never rebuild it inside a wave run.
    """
    path = Path(repo_root) / ADDRESS_PROFILE_REL
    if not path.exists():
        raise CartonCloudError(
            f"no address profile at {path} — run build_history first "
            "(rebuild history), then generate waves")
    return pd.read_parquet(path)


def address_profile_age_days(repo_root: Path) -> float | None:
    """Age in days of the cached address profile, or None if absent."""
    path = Path(repo_root) / ADDRESS_PROFILE_REL
    if not path.exists():
        return None
    return (time.time() - path.stat().st_mtime) / 86400.0
```

- [ ] **Step 4: Run test to verify it passes**

Run: `.venv/bin/python -m pytest tests/test_wave_cache.py -v`
Expected: PASS (2 tests).

- [ ] **Step 5: Write the CLI script**

`scripts/build_history.py`:
```python
#!/usr/bin/env python3
"""Manual history rebuild — the ONLY step that pulls 6 months from CC.

Read-only. Produces the two caches the wave run consumes:
  data/dispatch/run_history.parquet   (180d address->run model)
  data/dispatch/address_profile.parquet (6mo habitually-large profile)
and a report data/dispatch/history_report.md (coverage + address runs/sheets,
BOTH delivery_run and run_sheet preserved).

Usage:
  python3 scripts/build_history.py                 # 180d / 6mo defaults
  python3 scripts/build_history.py --history-days 180 --order-days 180
"""
from __future__ import annotations

import argparse
import logging
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from analysis.history_build import build_history_artifacts
from analysis.routing import compute_order_metrics
from cc_client.client import CartonCloudClient
from cc_client.queries import search_consignments, search_outbound_orders
from dispatch.consignments import parse_consignment
from dispatch.history import save_model
from wave_runner import (_build_snapshot, _get_flatten_fn, _load_dotenv,
                         ADDRESS_PROFILE_REL)

logging.basicConfig(level=logging.INFO, format="%(message)s")
REPO_ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--history-days", type=int, default=180)
    ap.add_argument("--order-days", type=int, default=180)
    ap.add_argument("--large-fraction", type=float, default=0.5)
    ap.add_argument("--min-orders", type=int, default=5)
    args = ap.parse_args()

    _load_dotenv(REPO_ROOT / ".env")
    client = CartonCloudClient.from_env()
    as_of = date.today()

    # 1. consignments (180d) -> run-history records
    cutoff = (as_of - timedelta(days=args.history_days)).isoformat()
    print(f"pulling consignments since {cutoff}...")
    records = [parse_consignment(c)
               for c in search_consignments(client, run_sheet_date_from=cutoff)]
    print(f"  + {len(records)} consignments")

    # 2. dispatched orders (6mo) -> per-order metrics for the size profile
    packed_from = (as_of - timedelta(days=args.order_days))
    print(f"pulling packed orders since {packed_from.isoformat()}...")
    flatten = _get_flatten_fn(REPO_ROOT)
    rows: list[dict] = []
    for order in search_outbound_orders(client, packed_from=packed_from):
        rows.extend(flatten(order))
    so_hist = pd.DataFrame(rows)
    print(f"  + {len(so_hist)} order lines")
    snap = _build_snapshot(so_hist, REPO_ROOT / "data" / "raw")
    dims_path = REPO_ROOT / "data" / "dims"
    dims = pd.read_parquet(next(dims_path.glob("dims_*.parquet"))) \
        if any(dims_path.glob("dims_*.parquet")) else pd.DataFrame()
    per_order = compute_order_metrics(snap, dims).per_order

    # 3. build + persist
    model, profile, report = build_history_artifacts(
        records, per_order, as_of=as_of,
        window_days=args.history_days,
        large_fraction=args.large_fraction, min_orders=args.min_orders)

    out_model = REPO_ROOT / "data" / "dispatch" / "run_history.parquet"
    out_profile = REPO_ROOT / ADDRESS_PROFILE_REL
    save_model(model, out_model)
    out_profile.parent.mkdir(parents=True, exist_ok=True)
    profile.to_parquet(out_profile, index=False)

    report_md = REPO_ROOT / "data" / "dispatch" / "history_report.md"
    lines = [
        "# History rebuild report", "",
        f"- generated: {as_of.isoformat()}",
        f"- consignments (180d): {report['n_consignments']}",
        f"- addresses with run history: {report['n_addresses']}",
        f"- habitually-large addresses: {report['n_habitually_large']}", "",
        "## Address runs (delivery_run + run_sheet preserved)", "",
        report["address_runs"].to_markdown(index=False),
    ]
    report_md.write_text("\n".join(lines))
    print(f"wrote {out_model.name}, {out_profile.name}, {report_md.name}")


if __name__ == "__main__":
    main()
```

*(Before running live, confirm `_get_flatten_fn` and `_load_dotenv` are importable names in `wave_runner.py` — they are per `wave_runner.py:207,224`. If a `dims_*.parquet` is not present, the profile still builds; missing-dim orders degrade to the positions pallet_fraction, as designed.)*

- [ ] **Step 6: Commit**

```bash
git add scripts/build_history.py src/wave_runner.py tests/test_wave_cache.py
git commit -m "feat(history): build_history CLI + wave-run cache helpers (manual rebuild)

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 10: Wire `split_policy` into `wave_runner`

**Files:**
- Modify: `src/wave_runner.py` (imports; the classify block ~line 503; run_group default; MLOR pull)
- Modify: `src/wave_runner.py` `WaveRunSettings` (~line 70): default `run_group_col = "run_group"`; add `mlor_policy_path: Path | None = None`
- Test: `tests/test_wave_runner.py` (add an integration test using existing fixtures)

**Interfaces:**
- Consumes: `analysis.split_policy.classify`, `analysis.mlor.load_mlor_policy`, `analysis.mlor.required_days`, `cc_client.queries.get_soh_by_expiry`, `load_address_profile`, `address_profile_age_days` (Task 9).
- Produces: a wave run that groups by `run_group`, surfaces the profile cache age, pulls SOH-by-expiry only when an order hits an MLOR-listed destination, and attaches the split-policy columns to the sheets.

- [ ] **Step 1: Write the failing test**

Add to `tests/test_wave_runner.py` (mirror that file's existing fixture-driven test setup — it already builds a `Snapshot` + dims + a dispatch plan; extend it to assert the new grouping/columns). Minimal targeted test:
```python
def test_run_group_column_present_and_used(monkeypatch, tmp_path):
    # Reuse the module's existing helper that assembles metrics.per_order with a
    # dispatch link (see the existing end-to-end test in this file). After
    # classification, assert the per_order frame carries run_group + mlor columns.
    import pandas as pd
    from analysis.split_policy import classify
    from analysis.routing import OrderMetricsResult

    per = pd.DataFrame([{
        "so_id": "1", "so_ref": "R1", "delivery_company_norm": "WOOLWORTHS DC",
        "delivery_suburb": "laverton", "delivery_state": "VIC",
        "delivery_postcode": "3028", "predicted_run": "WEST",
        "total_cartons": 3, "pallet_fraction": 0.1, "has_pickbench_sku": False,
        "all_direct_skus": True, "has_unknown_pickbench": False,
        "has_full_pallet_line": False, "full_pallet_line_count": 0,
    }])
    m = OrderMetricsResult(per_order=per, n_orders=1, n_orders_with_dims=1,
                           n_orders_partial_dims=0, pallet_fraction_method_summary={})
    out = classify(m, pd.DataFrame())
    assert "run_group" in out.per_order.columns
    assert "mlor_flag" in out.per_order.columns
    assert out.per_order.iloc[0]["run_group"] == "WOOLWORTHS DC"
```

*(This locks the contract wave_runner depends on. A fuller end-to-end assertion should extend the existing `test_wave_runner` fixture test to run `run_wave_generation` with `run_group_col="run_group"` and a seeded `address_profile.parquet`.)*

- [ ] **Step 2: Run test to verify it fails / passes appropriately**

Run: `.venv/bin/python -m pytest tests/test_wave_runner.py::test_run_group_column_present_and_used -v`
Expected: PASS once Task 7 is in (this test exercises `split_policy` directly). It documents the wave_runner contract; the wiring below makes `run_wave_generation` actually call it.

- [ ] **Step 3: Edit `WaveRunSettings`**

`src/wave_runner.py` ~line 70:
```python
    run_group_col: str = "run_group"
```
Add a field in the same dataclass (after `include_pallet_sheets`):
```python
    mlor_policy_path: Path | None = None
```

- [ ] **Step 4: Add imports**

At the top of `src/wave_runner.py`, alongside the other `from analysis...` imports:
```python
from analysis.split_policy import classify as split_classify
from analysis.mlor import load_mlor_policy, required_days
from analysis.address_profile import order_address_key
from cc_client.queries import get_soh_by_expiry
```

- [ ] **Step 5: Replace the classify block**

In `run_wave_generation`, replace the step-5 `classify_streams(...)` call (lines ~504-509) with the split-policy call. Insert BEFORE it: load the profile (with age), load the MLOR policy, and conditionally pull SOH-by-expiry.
```python
        # 5. split policy: streams + run_group + advisory flags
        profile = load_address_profile(repo_root)
        age = address_profile_age_days(repo_root)
        emit("classify", f"address profile loaded "
                         f"(rebuilt {age:.0f} days ago)"
             if age is not None else "address profile loaded", level="ok")

        mlor_policy_path = (settings.mlor_policy_path
                            or repo_root / "config" / "mlor_policy.toml")
        mlor_policy = load_mlor_policy(mlor_policy_path)

        # Pull SOH-by-expiry ONLY if some order hits an MLOR-listed destination.
        po = metrics.per_order
        listed_mask = [
            required_days(
                mlor_policy,
                delivery_company_norm=str(getattr(r, "delivery_company_norm", "") or ""),
                address_key=order_address_key(r.delivery_suburb, r.delivery_state,
                                              r.delivery_postcode),
            ) is not None
            for r in po.itertuples(index=False)
        ]
        soh_by_expiry = pd.DataFrame(columns=["product_code", "expiry_date", "qty"])
        if any(listed_mask):
            emit("classify", "MLOR-listed destination present — pulling SOH-by-expiry")
            soh_by_expiry = pd.DataFrame(get_soh_by_expiry(
                client, customer_id=soh_customer_id, product_codes=codes))

        classification = split_classify(
            metrics, rules,
            pallet_fraction_threshold=settings.pallet_fraction_threshold,
            address_profile=profile, so_lines=snap.so_lines,
            soh_by_expiry=soh_by_expiry, mlor_policy=mlor_policy)
        emit("classify", "streams classified: " + ", ".join(
            f"{k}={int(v)}" for k, v in classification.counts_by_stream.items()),
            level="ok")
```
Note: `soh_customer_id` and `codes` are computed in step 6 today (lines ~523-526); **move those two lines up** to just before this block so they are available here (they only read `so_lines`, no CC call). The existing `get_sku_locations` call in step 6 keeps using them.

- [ ] **Step 6: Run the suite**

Run: `.venv/bin/python -m pytest tests/test_wave_runner.py tests/test_split_policy.py -v`
Expected: PASS. If the existing end-to-end `test_wave_runner` seeds no `address_profile.parquet`, add one to its fixture setup (write a one-row parquet to `<repo_root>/data/dispatch/address_profile.parquet`) so `load_address_profile` succeeds; assert the produced `index.md`/manifest groups by `run_group`.

- [ ] **Step 7: Commit**

```bash
git add src/wave_runner.py tests/test_wave_runner.py
git commit -m "feat(wave): wire split_policy into wave_runner (run_group + MLOR-gated SOH)

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

### Task 11: Surface badges + console rebuild button

**Files:**
- Modify: `src/output/csv_picksheet.py` (orders CSV columns)
- Modify: `src/output/pdf_picksheet.py` (order-summary page columns)
- Modify: `src/web/templates/wave_detail.html` (+ `run_detail.html`) badges
- Modify: `src/web/app.py` + `src/web/templates/index.html` (a "Rebuild history" button/route)
- Test: `tests/test_csv_picksheet.py` (add)

**Interfaces:**
- Consumes: the per-order columns produced in Task 7/10 (`mlor_flag`, `mlor_best_life_days`, `is_habitually_large`, `run_group`, `predicted_run`, `confidence`).
- Produces: the orders CSV/PDF summary and wave console show `MLOR risk (Nd)`, `habitually-large`, and the run/run_group; a console button shells `scripts/build_history.py` (read-only) like `peak_wave_watch.py` shells other scripts.

- [ ] **Step 1: Write the failing test (orders CSV plumbing)**

Add to `tests/test_csv_picksheet.py` (follow the file's existing `write_wave_csvs` fixture; the snippet assumes the orders frame on a `WavePickSheet` carries the new columns — thread them through in `wave_picks.py` where the orders frame is assembled if they are not already present):
```python
def test_orders_csv_includes_mlor_and_large_badges(tmp_path):
    import pandas as pd
    from output.csv_picksheet import _orders_rows  # or the public writer

    orders = pd.DataFrame([{
        "so_ref": "R1", "customer_name": "Acme", "delivery_suburb": "laverton",
        "delivery_state": "VIC", "total_cartons": 3, "line_count": 4,
        "run_group": "WOOLWORTHS DC", "mlor_flag": True,
        "mlor_best_life_days": 25.0, "is_habitually_large": False,
    }])
    rows = _orders_rows(orders)  # helper that maps the frame to CSV dict rows
    assert rows[0]["mlor_risk"] in ("yes", "Y", True, "true")
    assert "25" in str(rows[0]["mlor_best_life_days"])
```

*(If `csv_picksheet.py` writes directly from the frame without a `_orders_rows` helper, add a small pure helper that selects/renames the columns — including `run_group`, `mlor_risk` (from `mlor_flag`), `mlor_best_life_days`, `habitually_large` (from `is_habitually_large`) — and test that helper. This keeps the CSV contract under test without rendering.)*

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/python -m pytest tests/test_csv_picksheet.py -v`
Expected: FAIL (new columns/helper absent).

- [ ] **Step 3: Implement**

1. In `src/analysis/wave_picks.py`, where the per-wave `orders` frame is assembled (the `WavePickSheet.orders` DataFrame), carry these columns through from `classification.per_order`: `run_group, predicted_run, confidence, is_habitually_large, mlor_flag, mlor_best_life_days, mlor_reason`. (They already ride on `per_order`; include them in the column selection that builds each wave's order list.)
2. In `src/output/csv_picksheet.py`, add a pure helper:
```python
def _orders_rows(orders: pd.DataFrame) -> list[dict]:
    """Map the wave's order frame to CSV rows incl. split-policy badges."""
    out = []
    for r in orders.itertuples(index=False):
        out.append({
            "so_ref": getattr(r, "so_ref", ""),
            "customer": getattr(r, "customer_name", ""),
            "suburb": getattr(r, "delivery_suburb", ""),
            "state": getattr(r, "delivery_state", ""),
            "run_group": getattr(r, "run_group", ""),
            "cartons": getattr(r, "total_cartons", ""),
            "lines": getattr(r, "line_count", ""),
            "habitually_large": "yes" if getattr(r, "is_habitually_large", False) else "",
            "mlor_risk": "yes" if getattr(r, "mlor_flag", False) else "",
            "mlor_best_life_days": getattr(r, "mlor_best_life_days", ""),
        })
    return out
```
   and use it in the orders-CSV writer.
3. In `src/output/pdf_picksheet.py`, add a `MLOR`/`Large` column to the order-summary table (render `MLOR {n}d` when `mlor_flag`, `LARGE` when `is_habitually_large`).
4. In `src/web/templates/wave_detail.html` (and `run_detail.html`), render an `MLOR risk (Nd)` pill (reuse the existing NO RESERVE/CHECK QTY pill styling in `static/app.css`) and a `habitually-large` pill; show `run_group` in the wave header.
5. In `src/web/app.py`, add `POST /history/rebuild` that launches `scripts/build_history.py` via `subprocess` (read-only) through the existing `JobManager` pattern, and a button in `index.html`:
```html
<form method="post" action="/history/rebuild">
  <button type="submit">Rebuild history (6mo · run + size profiles)</button>
</form>
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_csv_picksheet.py tests/test_web.py -v`
Expected: PASS (new CSV columns present; web tests still green).

- [ ] **Step 5: Full suite**

Run: `.venv/bin/python -m pytest -q`
Expected: no new failures beyond the pre-existing known `test_dim_loader::test_june_ods_template_loads` fixture failure (GROUND_TRUTH.md §4). Data-dependent `test_wave_runner` tests require local `data/` parquet fixtures.

- [ ] **Step 6: Commit**

```bash
git add src/analysis/wave_picks.py src/output/csv_picksheet.py src/output/pdf_picksheet.py src/web/ tests/test_csv_picksheet.py
git commit -m "feat(wave): surface MLOR/habitually-large badges + rebuild-history button

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

---

## Self-Review

**Spec coverage:**
- 180d run learning + preserve both fields → Task 8 (window) + Task 8 `_address_runs` (both fields in report). ✓
- Habitually-large addresses → Task 4 (profile) + Task 6 (R2c rule) + Task 7 (join). ✓
- DC consolidation → Task 5 + Task 7. ✓
- MLOR selected-only, min_days, additive → Task 1 (policy) + Task 2 (evaluate) + Task 3 (SOH query) + Task 7 (compose) + Task 10 (MLOR-gated pull). ✓
- Manual rebuild, no daily pull, cache age surfaced → Task 8 (core) + Task 9 (CLI + cache helpers) + Task 10 (age emit) + Task 11 (button). ✓
- Pallet size from dims → reuses `compute_order_metrics` (Task 4/8), no new sizing. ✓
- Read-only, local output, no new deps → Global Constraints; only CC non-GET is the existing SOH report-run. ✓
- Accumulation unchanged → `plan_waves` untouched; `run_group_col` swap only. ✓

**Placeholder scan:** No TBD/TODO in code steps. All dataclass constructors and classifier output column names were verified against `src/analysis/routing.py:82-99` and the tail of `classify_streams` (`stream`, `stream_reason`, `rule_fired`) — the code blocks and test assertions use the exact names. The remaining italic notes are one-line "verified against routing.py" confirmations, not open work.

**Type consistency:** `MlorPolicy`, `required_days`, `evaluate_mlor` signatures match across Tasks 1/2/7/10. `order_address_key` defined once (Task 4), reused in Task 7 and Task 10. `run_group` column produced in Task 5/7, consumed by `run_group_col="run_group"` in Task 10. `get_soh_by_expiry` return shape `{product_code, expiry_date, qty}` matches `evaluate_mlor`/`split_policy` inputs. `OrderMetricsResult` and `StreamClassification` constructor fields match `routing.py:82-99`. `build_history_artifacts` return tuple matches Task 9's CLI usage.

**Residual verification for the implementer (non-blocking):** Task 11 assumes `output/csv_picksheet.py` and `analysis/wave_picks.py` assemble the per-wave orders frame in a spot where the new columns can be threaded — read those two files first and place the column pass-through where the `WavePickSheet.orders` frame is built.
