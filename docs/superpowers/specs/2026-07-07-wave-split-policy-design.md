# History-informed wave split policy — design

**Date:** 2026-07-07
**Status:** approved (brainstorm) — grounded against code + data
**Author:** Jake + Claude
**Extends:** `2026-06-07-run-grouped-two-stream-wave-picking-design.md`,
`2026-06-05-dispatch-run-prediction-design.md`
**Relates to:** `docs/GROUND_TRUTH1.md` (zone≠run, runsheet-as-labelled-data,
open questions), `docs/ROADMAP.md` §3.A/§3.B

> **Framing.** The wave-pick generator (`wave_runner.py` + `analysis/wave_picks.py`)
> and the address→run learner (`src/dispatch/`) are both built and read-only. Today
> the split is: per-order stream classification (`routing.classify_streams`) grouped
> by `predicted_run`, accumulated by `plan_waves`. This spec **enriches how orders are
> split** with four historically-informed signals — extended run learning, habitually
> large-order addresses, destination-DC consolidation, and an MLOR advisory. It does
> **not** change *when* a wave releases: the FIFO carton-accumulation step
> (`plan_waves`) is kept exactly as-is (operator decision, 2026-07-07). This is
> GROUND_TRUTH1.md's "Shape B (learning)" — built now with the accumulation/surfacing
> behaviour of Shape A preserved.

## Problem

The current split keys off two things: a per-order size/bench classification, and a
`predicted_run` label. Four operator realities are not yet captured:

1. **Some addresses habitually receive large orders.** Today an order is only routed
   to pick-to-pallet when *that day's* order is big (cube/positions/full-pallet-line).
   An address that reliably places pallet-sized orders isn't recognised until each
   order is re-measured — and a genuinely-large destination's occasional small day can
   land on the bench.
2. **Destination DCs should ship together.** Orders to the same customer distribution
   centre (Woolworths/Coles RDC, etc.) are dispatched as one consolidated drop, but the
   split groups them only by predicted run, so they can scatter across waves.
3. **Run history is shallow and collapses two real fields.** The learner uses a 90-day
   window and flattens CC's two distinct consignment fields — `deliveryRun.name`
   (geographic run) and `runSheet.name` (driver) — into one `run`. Jake wants a
   6-month view that keeps both.
4. **Minimum Life On Receipt (MLOR) is invisible.** Selected destinations require stock
   with a minimum remaining shelf life. Nothing checks whether available stock can
   satisfy that, so a short-life risk only surfaces at (or after) pack.

## Goals

- **Extend run learning to 6 months** (180d), recency-weighted (unchanged 30d
  half-life), preserving **both** `delivery_run` (primary grouping key) and `run_sheet`
  (secondary/driver signal, surfaced not grouped-on).
- **Learn habitually-large addresses** from 6mo of dispatched order history and route
  their orders to the **individual-pick / pallet stream** proactively.
- **Consolidate destination-DC orders** into a single wave group per DC.
- **Flag MLOR risk** for a **maintained allow-list of selected destinations** — an
  additive advisory badge, never an auto-exclude and never a change to the pick stream.
- Compose all of the above behind one **`split_policy`** seam that `wave_runner` calls;
  keep each signal small, pure, and independently tested.
- **Read-only against CartonCloud throughout. Local file output only. No new
  dependencies** (`tomllib` is stdlib on 3.11).

## Non-goals (explicitly out of this cut)

- **No change to wave release / accumulation.** `plan_waves` FIFO carton-accumulation,
  the 13:00 cutoff, and `early_release_cartons` stay exactly as-is (the "worthwhile
  wave" threshold, GROUND_TRUTH1.md open-Q2, is a separate track).
- **No daily/automatic history pull.** The 6mo profile and 180d run model are rebuilt
  only on an explicit manual trigger (see "History rebuild — manual only").
- **No `%`-of-shelf-life MLOR.** v1 supports absolute **`min_days`** only;
  `min_life_pct` needs a per-SKU total-shelf-life master that does not exist yet
  (deferred).
- **No CC writes.** `CartonCloudSink` stays refused; `write_enabled` stays off; the
  read-only guard test stays green.
- No line-level stream splitting; whole-order routing as today.

## The split decision (per open order)

**Stream + group — mutually exclusive, evaluated in this precedence:**

```
1. INDIVIDUAL-PICK (1_pallet_pick) if any of:
     - full-pallet SO line                         (existing R3)
     - order pallet_fraction >= threshold          (existing R4, cube/positions — see below)
     - delivery address ∈ habitually-large set     (NEW)
     - consignee override / dispatch-flag           (existing R1/R2/R2b)
2. else DC-CONSOLIDATION WAVE if is_DC(delivery_company):
     - run_group = normalised DC name (all same-DC orders share one wave group)
     - stream (2_wave_bypass / 3_wave_bench) still from the bench-SKU logic
3. else WAVE grouped by predicted delivery_run (2/3), fallback zone/state when the
     address has no history.
```

**Advisory flags — additive, never change the stream or group:**
`mlor_flag` (+ `best_available_life_days`, offending SKUs), `dispatch_flag`
(mixed/new_address/stale/no_run), `habitually_large` badge, `run_confidence`.

Consequence checks: a **big** order to a DC → individual-pick (rule 1 wins — you don't
wave a pallet); a **small** order to a DC → DC-consolidation wave; a **small** order to
a habitually-large address → individual-pick (proactive). MLOR risk rides whatever
stream the order lands in.

### What determines pallet size — dims

`pallet_fraction` is unchanged from `routing.compute_order_metrics`: the **max** of
- **cube:** `Σ(qty × outer_cube_mm3) / PALLET_USABLE_CUBE_MM3`, from the **local
  captured carton dims** in `data/dims/*.xlsx` (L/W/H ~100% coverage), and
- **positions:** `Σ(qty / cartons_per_pallet)` (fallback for SKUs without cube).

The habitually-large profile (below) uses this same sizing on historical orders — no
new sizing method. A SKU with no dims degrades to the coarser positions estimate; that
is the only dims dependency introduced.

## Signals

### 1 · Run learning — 180d, both fields (`src/dispatch/`, changed)

- `dispatch/runner.py` `DispatchRunSettings.history_days` and `dispatch/history.py`
  `compute_run_history(window_days=...)` default **90 → 180**. Recency weight (30d
  half-life) unchanged, so stale/seasonal data self-decays (GROUND_TRUTH1.md open-Q5).
- `dispatch/consignments.py` already parses both `deliveryRun.name` and `runSheet.name`;
  stop collapsing them. `run_history.parquet` carries `delivery_run` (primary) alongside
  the retained `run_sheet`. `predict.py` mechanics unchanged; grouping keys on
  `delivery_run`, `run_sheet` surfaced as a secondary column.
- **Coverage stats** (consignment count, % of open-order addresses with history) written
  to the rebuild report → GROUND_TRUTH1.md open-Q4 (history depth) becomes observable.

### 2 · Habitually-large address profile (`analysis/address_profile.py`, new, pure)

```python
def build_address_size_profile(so_history, dims, *,
        large_fraction=0.5, min_orders=5) -> pd.DataFrame:
    # columns: address_key, order_count, median_pallet_fraction, is_habitually_large
```

- Compute each historical order's `pallet_fraction` by **reusing
  `routing.compute_order_metrics`** on the 6mo dispatched SO lines (not a
  reimplementation), group by normalised `address_key`.
- `is_habitually_large = median_pallet_fraction >= large_fraction AND
  order_count >= min_orders`. The min-orders guard stops a single one-off big order
  tainting an address.
- Thresholds are CLI-tunable (`--large-addr-fraction`, `--large-addr-min-orders`).
  Output cached to `data/dispatch/address_profile.parquet`.
- `split_policy` joins this onto `per_order` as an `is_habitually_large` boolean;
  `classify_streams` gains one rule reading it (via `getattr`, harmless if absent) →
  `1_pallet_pick`, mirroring the existing R2b dispatch-flag rule.

### 3 · DC consolidation (`analysis/run_group.py`, new, pure)

```python
def resolve_run_group(per_order) -> pd.Series:  # the run_group value per order
    # is_DC(delivery_company) via routing._DC_TOKENS + _normalise_consignee
    # -> normalised DC name ; else predicted_run ; else zone/state fallback
```

- Reuses the existing `_DC_TOKENS = (DC, DISTRIBUTION, DEPOT, WAREHOUSE, RDC)` and
  `_normalise_consignee`. Same-DC orders share a `run_group` → `plan_waves` accumulates
  them into one wave. Stream (2/3) still from bench logic; a big/habitually-large DC
  order is already individual-pick (rule 1) and never reaches this branch.

### 4 · MLOR advisory — selected destinations only (`analysis/mlor.py`, new)

- **`config/mlor_policy.toml`** is an explicit **allow-list** of destinations that carry
  a requirement (same TOML pattern as `config/dispatch_zones.toml`):

  ```toml
  # keyable by normalised delivery_company OR a specific address_key; most-specific wins
  ["woolworths dc"]        # delivery_company match
  min_days = 90
  ["mount eliza vic 3930"] # address_key match (overrides a company match)
  min_days = 60
  ```

  **No universal default.** An order whose destination is **not** listed gets **no MLOR
  evaluation and no flag**.
- Available-stock side: **`get_soh_by_expiry(client, customer_id, product_codes)`** (new
  read-only query, below). For each order line to a *listed* destination,
  `mlor_flag = True` when **no available batch satisfies the requirement**
  (`not ∃ batch with (expiry − today) >= required`). Surface
  `best_available_life_days` and the offending SKUs.
- **Efficiency:** `get_soh_by_expiry` runs **only** when at least one of today's open
  orders goes to a listed destination; otherwise the SOH-by-expiry pull is skipped
  entirely.
- Additive badge only — it does not change stream or group.

## History rebuild — manual only

The 6mo address profile and 180d run model are **not** rebuilt on every wave run or on a
timer (operator decision, 2026-07-07 — matches "no agent loops on the pick bench").

- A **`scripts/build_history.py`** step (extends the existing `build_dispatch.py`
  pattern) pulls 180d consignments + 6mo dispatched SO history and writes
  `data/dispatch/run_history.parquet` + `data/dispatch/address_profile.parquet` + a
  coverage report. Triggered by CLI `--rebuild-history` and a **console button**.
- The daily wave run **reads the cached parquets** and **surfaces their age**
  (e.g. "history last rebuilt 9 days ago"); it never silently re-pulls 6 months. Missing
  cache → clean-fail with a "rebuild history first" message (consistent with the
  existing no-dispatch-plan clean-fail).

## Components

| Component | Type | Responsibility |
|---|---|---|
| `analysis/split_policy.py` | **new** | The seam. Joins `address_profile` + `run_history`/plan onto `per_order`; calls `classify_streams` (with the habitually-large column attached); calls `resolve_run_group`; attaches MLOR + advisory flags. Returns the enriched per-order frame `wave_runner` feeds to `plan_waves`. Pure (frames in / frame out). |
| `analysis/address_profile.py` | **new, pure** | 6mo per-address size profile → `is_habitually_large`. |
| `analysis/mlor.py` | **new** | Load `mlor_policy.toml`; evaluate `can_satisfy` against injected SOH-by-expiry → `mlor_flag`. Policy parsing pure; SOH injected. |
| `analysis/run_group.py` | **new, pure** | DC-consolidation vs predicted-run resolution. |
| `routing.classify_streams` | **change** | One new rule: `is_habitually_large` → `1_pallet_pick` (via `getattr`, back-compatible). |
| `dispatch/history.py`, `dispatch/runner.py` | **change** | Default window 180d; preserve `delivery_run` + `run_sheet`; emit coverage stats. |
| `cc_client/queries.py` `get_soh_by_expiry` | **new, read-only** | SOH report-run `aggregateBy` incl. `expiryDate` (+ location), parsed to earliest available expiry per SKU. Uses the existing report-run POST path (already whitelisted as a read; CLAUDE.md gotcha #8). |
| `scripts/build_history.py` | **new** | Manual rebuild of both cached models + coverage report. |
| `wave_runner.py` | **change** | Read `address_profile.parquet` + `run_history`; call `split_policy`; surface cache age; skip MLOR SOH pull when no listed destination present; thread new columns to sheets. |
| `web/` + `output/` (PDF/CSV) | **change** | Render badges: `MLOR risk (Nd)`, `habitually-large`, `run confidence`, driver/`run_sheet`. Add a "Rebuild history" console button. |

Everything downstream of `split_policy` — `plan_waves` accumulation, location
resolution, consolidation, walk-sort, `WavePickSheet`, `generate_wave_pdf`,
`write_wave_csvs` — is reused **unchanged**.

## Data flow (through `wave_runner`, all reads)

```
[manual] build_history ─▶ run_history.parquet (180d, delivery_run+run_sheet)
                          address_profile.parquet (6mo, is_habitually_large)
                          + coverage report
                              │  (cached; reused until next manual rebuild)
CartonCloud (read-only)       ▼
   live open-order pull ─▶ routing.compute_order_metrics (pallet_fraction from dims)
                              │
   wave_runner: IF any open order → MLOR-listed dest:
                    get_soh_by_expiry (CC read)   else skip → empty frame
                              │
   read cached models  ─────▶ split_policy.classify(per_order, address_profile,
                              │        run_model, soh_by_expiry, mlor_policy):   # pure
                              │   attach is_habitually_large, predicted delivery_run,
                              │   run_confidence, dispatch_flag
                              │   classify_streams (+ habitually-large rule)
                              │   resolve_run_group (DC consolidation)
                              │   mlor.evaluate(injected soh_by_expiry) → mlor flags
                              ▼
                          plan_waves  (FIFO carton-accumulation — UNCHANGED)
                              ▼
                          generate_wave_pick_sheets ─▶ PDF/CSV + index.md + console
                              (now surfacing badges)
```

## Error handling (read-only)

- **Missing/stale history cache** → clean-fail "rebuild history first"; wave run always
  reports cache age.
- **No MLOR-listed destinations today** → skip `get_soh_by_expiry`; no flags; not an
  error.
- **SOH-by-expiry miss for a listed SKU** → treat as "cannot confirm life" →
  `mlor_flag` with reason `soh_unavailable` (surfaced, never silently passed).
- **Address with no run history** → existing `no_run`/zone-state fallback; unaffected.
- No CC writes anywhere; `write_enabled` stays off.

## Testing (TDD, CC-mocked, house style)

- `test_address_profile`: median-threshold detection; `min_orders` guard; a single
  one-off big order is **not** flagged; dims-missing line degrades to positions.
- `test_mlor`: policy load (company + address_key, most-specific wins); **selected-only**
  (unlisted dest → no flag); `can_satisfy` semantic; `soh_unavailable` reason; SOH
  injected as a fixture.
- `test_run_group`: DC name grouping; non-DC → predicted_run; zone/state fallback.
- `test_split_policy`: **precedence** — big-DC → individual; small-DC → DC-wave;
  habitually-large-small → individual; MLOR flag is additive and does **not** move the
  stream/group.
- `test_soh_by_expiry`: mocked report-run `aggregateBy=expiryDate` parse → earliest
  available expiry per SKU.
- extend `test_dispatch_history`: 180d default; `delivery_run` **and** `run_sheet`
  preserved.
- `test_wave_runner` integration: fixtures (SOs + dims + cached models + mlor policy) →
  expected per-(run/DC, stream) sheet set; cache-age surfaced; clean-fail on missing
  cache; MLOR pull skipped when no listed dest.
- existing read-only guard + full suite stay green.

## Assumptions & open questions

- **`delivery_run` as grouping key.** We group on the geographic run label as-learned;
  the dispatcher-review step (existing runs console) remains the human correction gate.
- **MLOR `min_days` v1.** `%`-of-shelf-life deferred until a per-SKU total-shelf-life
  master exists. Woolworths-style "75%" is expressed as `min_days` for now.
- **6mo in a seasonal cold chain** (GROUND_TRUTH1.md open-Q5): recency weighting is the
  mitigation; the 180d model is a *suggestion*, surfaced with confidence, never gospel.
- **Order size is an estimate** (open-Q1): dims-based cube/positions, not a CC field —
  stated on every large-address determination.

## Phasing

1. **Phase 1 (this spec):** the four signals behind `split_policy`, manual history
   rebuild, badges on existing sheets/console. Read-only.
2. **Phase 2 (candidate):** `min_life_pct` MLOR once a shelf-life master exists;
   seasonality-aware run weighting; per-order override in the console.

---

## Amendment 2026-07-07 — dims source = CartonCloud (supersedes local xlsx)

**Decision (Jake):** the pipeline reads carton dims from **CartonCloud**, not the local
`data/dims/*.xlsx` capture sheet. Scope: **whole pipeline** (build_history's size profile
*and* wave_runner). CC is now the dims source of truth (the dims task is CLOSED/hand-entered
in CC, ~421 SKUs, magnitude-verified — GROUND_TRUTH §6).

- **UoM & units:** read L/W/H off the **Each/Base UoM** (`defaultUnitOfMeasure`), values are
  **METRES** (per `DIMS_UOM_STATE.md`; the `dims_write/approve.py:20,38` "mm" comments are
  stale carry-over). Convert **metres→mm (×1000)** per dimension, then
  `outer_cube_mm3 = L_mm × W_mm × H_mm`.
- **Read mechanism:** CC L/W/H exist **only under v8**; `warehouse-products/search` runs at v1
  (no dims). So enumerate active products via `search_warehouse_products`, then read each under
  **v8** (`read_product_for_dims` + `resolve_base_uom`, reused from `dims_write`). One-off per
  manual rebuild.
- **Cube-only:** CC carries L/W/H/weight per UoM but **not** `cartons_per_pallet`, `pickbench`,
  or `inner_pack_qty`. Those columns are emitted as NaN/None. Consequence: `pallet_fraction` is
  **cube-only** (the positions term drops); `pickbench`-based bench/bypass classification is
  unavailable — handled explicitly at the wave_runner wiring (open item, resolve at Task 10).
- **Caching:** dims are stable, so the manual `build_history` step pulls CC dims **once** and
  caches `data/dims/cc_dims.parquet`; both the size profile and wave_runner read that cache
  (no per-wave-run product pulls). A **magnitude sanity check** (raw metres dim > ~5 m ⇒
  probable mm-as-metres entry) guards the historical unit trap.
