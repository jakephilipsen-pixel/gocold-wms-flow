"""Order-level stream classification + wave release planning.

This module sits on top of velocity / full_pallet / dim_loader to answer:

    "For each open SO, which pick stream does it belong to, and when
     should we release it to the floor?"

Three streams, locked with operator (May 2026):

    1. STREAM 1 - pick-to-pallet, wrap, pallet label.
       Big orders. Picker builds a pallet directly. No bench involvement.

    2. STREAM 2 - wave pick, bench bypass.
       Smaller orders made entirely of direct-to-pallet SKUs (pickbench=N).
       Wave together, skip the bench, straight to dispatch staging.

    3. STREAM 3 - wave pick via bench.
       Smaller orders containing at least one repack SKU (pickbench=Y).
       Wave together, route through the bench for scan/repack, then staging.

Stream 1 triggers (whichever fires first):
  A. Computed pallet fraction >= threshold (cube method OR position method,
     whichever is greater - belt and braces).
  B. Consignee override rule (e.g. Coles/Woolies VIC/NSW chocolate always
     pallet; Adelaide >= 20 cartons triggers pallet).
  C. Any SO line already flagged by full_pallet_analysis as a full-pallet
     shipment (TC brand line at >= 90% of a pallet).

Streams 2 & 3 hold until 13:00 final cutoff unless accumulated carton total
crosses an early-release threshold (configurable).

Output is read-only - CSVs/xlsx/Parquet for human review. No writes to CC.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import time as dt_time
from pathlib import Path

import numpy as np
import pandas as pd

from .loaders import Snapshot
from .full_pallet import FullPalletAnalysis

log = logging.getLogger(__name__)

# Standard AU pallet footprint (CHEP / Loscam) in mm.
# Used as the denominator in the cube-based pallet-fraction calculation.
# Height is the max stack height for tier 3 (Pallet height 3 = 1400mm cap per
# operator), giving us a "useable carton stack volume" reference.
PALLET_FOOTPRINT_L_MM = 1165
PALLET_FOOTPRINT_W_MM = 1165
PALLET_USABLE_HEIGHT_MM = 1400
PALLET_USABLE_CUBE_MM3 = (
    PALLET_FOOTPRINT_L_MM * PALLET_FOOTPRINT_W_MM * PALLET_USABLE_HEIGHT_MM
)

# Default Stream 1 trigger — an order at/above this cube-fraction is SPLIT OFF as
# its own pallet job (picks its own pallet, releases on its own) rather than going
# into a combined batch wave. Originally calibrated 0.51 (2026-06-08, the
# 90th-percentile knee over a 90-day / 6,085-order window). Operator dropped it to
# 0.31 on 2026-07-07 to split more mid-size orders off the combined waves. Full
# pallets are caught regardless via the position method (cartons /
# cartons_per_pallet); this threshold only governs partial pallets. Retune with
# scripts/calibrate_pallet_cube.py; override per-run via the flag.
DEFAULT_PALLET_FRACTION_THRESHOLD = 0.31

# Default wave release rule - polled hourly 09:10..13:10 (Melbourne local),
# releasing earlier if accumulated cartons reach the threshold; 13:10 is the
# final cutoff that releases whatever is left (operator schedule 2026-07-07).
DEFAULT_WAVE_CUTOFF = dt_time(13, 10)
# Poll times the wave generator is triggered at (a fixed schedule, not a loop).
WAVE_POLL_TIMES = (dt_time(9, 10), dt_time(10, 10), dt_time(11, 10),
                   dt_time(12, 10), dt_time(13, 10))
DEFAULT_EARLY_RELEASE_CARTONS = 30
# A run's UNDERSIZED wave orders release once they accumulate this many pallets
# of cube; a run under it is held in "awaiting pick and pack" for the next poll
# and only released at the final (13:10) cutoff. Pallet jobs release on their own
# and are not subject to this (operator rule 2026-07-07).
DEFAULT_MIN_PALLET_FRACTION = 0.81

# Run groups exempt from the accumulation hold: their undersized wave orders
# release on every poll without waiting to fill a pallet (operator rule
# 2026-07-07 — SubZero orders must go out each poll, never held). The names must
# match the canonical run label produced by dispatch.run_alias.canonicalise_run.
DEFAULT_NO_ACCUMULATE_RUNS: frozenset[str] = frozenset({"SUB ZERO"})

# Stream identifiers - used in output and downstream tooling.
STREAM_PALLET = "1_pallet_pick"
STREAM_BYPASS = "2_wave_bypass"
STREAM_BENCH = "3_wave_bench"
STREAM_UNCLASSIFIED = "0_unclassified"  # missing dims; needs measurement

# Labels for combine-zones mode: undersized bypass+bench orders from many runs
# are pooled into one batch-pick wave, then sorted to drivers afterwards. The
# wave spans runs, so its run_group is MIXED and each order carries its own
# driver on the per-order sheet.
STREAM_COMBINED = "combined"
MIXED_RUN = "MIXED"
# Cube ceiling for one combined batch-pick wave (a full pallet). A wave closes
# and releases once its accumulated cube reaches this; the trailing remainder is
# held for the next poll (operator 2026-07-07: "up to 1.0 per wave").
DEFAULT_COMBINE_CAP = 1.0


@dataclass
class OrderMetricsResult:
    """Per-order roll-up of cartons, cube, pallet-fraction, routing flags."""
    per_order: pd.DataFrame
    n_orders: int
    n_orders_with_dims: int
    n_orders_partial_dims: int
    pallet_fraction_method_summary: dict[str, int]


@dataclass
class StreamClassification:
    """Stream assignment with reason tracking."""
    per_order: pd.DataFrame  # per_order + stream + reason
    counts_by_stream: pd.Series
    rule_hit_counts: pd.Series  # which rule fired most often
    threshold_used: float


@dataclass
class ConsigneeProfile:
    """Annotation-ready per-consignee profile (the human-fillable template)."""
    profile: pd.DataFrame


@dataclass
class WavePlan:
    """Wave release schedule."""
    per_wave: pd.DataFrame  # one row per (date, run_group, stream, wave_index)
    per_order_assignment: pd.DataFrame  # order_id -> wave_id mapping
    cutoff_used: dt_time
    early_release_cartons: int
    held_order_ids: list = field(default_factory=list)  # under 1.0 pallet — wait for next poll


# ---------- name normalisation ----------

_WS_RE = re.compile(r"\s+")
_PUNCT_RE = re.compile(r"[.,/&'\"`]+")
# common multi-word DC keywords to keep grouping coherent
_DC_TOKENS = ("DC", "DISTRIBUTION", "DEPOT", "WAREHOUSE", "RDC")


def _normalise_consignee(name: object) -> str:
    """Loose normalisation for grouping consignees with minor variation.

    'Woolworths NSW DC' / 'WOOLWORTHS  N.S.W DC' / 'woolworths nsw dc'
    all collapse to 'WOOLWORTHS NSW DC'. Single source of truth so we don't
    have eight rows per real-world destination.
    """
    if name is None or (isinstance(name, float) and np.isnan(name)):
        return ""
    s = str(name).strip().upper()
    if not s:
        return ""
    s = _PUNCT_RE.sub(" ", s)
    s = _WS_RE.sub(" ", s).strip()
    return s


# ---------- per-order metrics ----------

def compute_order_metrics(
    snap: Snapshot,
    dims: pd.DataFrame,
    full_pallet: FullPalletAnalysis | None = None,
) -> OrderMetricsResult:
    """Roll SO lines up to per-order metrics with cube + pallet-fraction.

    Output frame columns:
        so_id, so_ref, customer_id, customer_name,
        delivery_company, delivery_company_norm,
        delivery_state, delivery_postcode, delivery_suburb,
        ts_packed,
        line_count, sku_count, total_cartons,
        cartons_with_dims, cartons_missing_dims, dims_coverage,
        total_cube_mm3,
        pallet_fraction_cube,       # cube sum / pallet usable cube
        pallet_fraction_positions,  # sum(qty / cartons_per_pallet)
        pallet_fraction,            # max of the two (belt + braces)
        has_pickbench_sku,          # any SKU pickbench=True
        all_direct_skus,            # every SKU pickbench=False
        has_unknown_pickbench,      # any SKU with pickbench=None
        has_full_pallet_line,       # any line flagged by full_pallet
        full_pallet_line_count
    """
    if snap.so_lines.empty:
        log.warning("snapshot has no SO lines")
        return OrderMetricsResult(
            per_order=pd.DataFrame(),
            n_orders=0,
            n_orders_with_dims=0,
            n_orders_partial_dims=0,
            pallet_fraction_method_summary={},
        )

    so = snap.so_lines.copy()
    so["quantity"] = pd.to_numeric(so["quantity"], errors="coerce").fillna(0)

    # Join dims onto every SO line. We need cube + cartons_per_pallet +
    # pickbench. Use a left join so missing-dim SKUs still show up; we'll
    # track coverage explicitly below.
    dim_cols = [
        "product_code",
        "outer_cube_mm3",
        "cartons_per_pallet",
        "pickbench",
        "measurement_complete",
    ]
    dim_cols = [c for c in dim_cols if c in dims.columns]
    dims_subset = dims[dim_cols].drop_duplicates("product_code")
    so = so.merge(dims_subset, on="product_code", how="left")

    # Per-line cube contribution = qty * outer_cube_mm3
    so["line_cube_mm3"] = so["quantity"] * so["outer_cube_mm3"]
    # Per-line pallet-position contribution
    so["line_pallet_positions"] = np.where(
        so["cartons_per_pallet"].fillna(0) > 0,
        so["quantity"] / so["cartons_per_pallet"],
        np.nan,
    )

    # Flag rows with full dims (used for coverage stats).
    so["has_line_dims"] = so["measurement_complete"].fillna(False)

    # Tag full-pallet lines if we have that analysis.
    if full_pallet is not None and not full_pallet.flagged_so_lines.empty:
        fp_ids = set(
            zip(
                full_pallet.flagged_so_lines["so_id"],
                full_pallet.flagged_so_lines["product_code"],
            )
        )
        so["is_full_pallet_line"] = [
            (sid, pc) in fp_ids
            for sid, pc in zip(so["so_id"], so["product_code"])
        ]
    else:
        so["is_full_pallet_line"] = False

    # Group up to per-order
    # We pick delivery fields with `first` since they're SO-level not line-level.
    grouped = so.groupby("so_id", sort=False)

    per_order = grouped.agg(
        so_ref=("so_ref", "first"),
        customer_id=("customer_id", "first"),
        customer_name=("customer_name", "first"),
        delivery_company=("delivery_company", "first"),
        delivery_state=("delivery_state", "first"),
        delivery_postcode=("delivery_postcode", "first"),
        delivery_suburb=("delivery_suburb", "first"),
        ts_packed=("ts_packed", "first"),
        line_count=("product_code", "size"),
        sku_count=("product_code", "nunique"),
        total_cartons=("quantity", "sum"),
        total_cube_mm3=("line_cube_mm3", "sum"),
        sum_pallet_positions=("line_pallet_positions", "sum"),
        cartons_with_dims=(
            "has_line_dims",
            lambda s: int(
                (s.values * so.loc[s.index, "quantity"].values).sum()
            ),
        ),
        has_full_pallet_line=("is_full_pallet_line", "any"),
        full_pallet_line_count=("is_full_pallet_line", "sum"),
    ).reset_index()

    per_order["cartons_missing_dims"] = (
        per_order["total_cartons"] - per_order["cartons_with_dims"]
    )
    per_order["dims_coverage"] = np.where(
        per_order["total_cartons"] > 0,
        per_order["cartons_with_dims"] / per_order["total_cartons"],
        0.0,
    )

    # Two methods of pallet fraction
    per_order["pallet_fraction_cube"] = (
        per_order["total_cube_mm3"] / PALLET_USABLE_CUBE_MM3
    )
    per_order["pallet_fraction_positions"] = per_order["sum_pallet_positions"]
    # belt-and-braces: max of the two (treat NaN as 0 so we don't lose orders
    # purely because one method couldn't be computed)
    per_order["pallet_fraction"] = np.maximum(
        per_order["pallet_fraction_cube"].fillna(0),
        per_order["pallet_fraction_positions"].fillna(0),
    )

    # Pickbench rollups: any/all/unknown across the order's lines.
    pickbench_rollup = grouped["pickbench"].agg(
        has_pickbench_sku=lambda s: bool((s == True).any()),  # noqa: E712
        all_direct_skus=lambda s: bool(
            (s == False).all() and s.notna().all()  # noqa: E712
        ),
        has_unknown_pickbench=lambda s: bool(s.isna().any()),
    ).reset_index()
    per_order = per_order.merge(pickbench_rollup, on="so_id", how="left")

    # Normalised consignee for grouping
    per_order["delivery_company_norm"] = per_order["delivery_company"].map(
        _normalise_consignee
    )

    # Drop the intermediate sum_pallet_positions column (it's reflected in
    # pallet_fraction_positions)
    per_order = per_order.drop(columns=["sum_pallet_positions"])

    # Coverage stats
    n = len(per_order)
    full_cov = int((per_order["dims_coverage"] >= 0.999).sum())
    partial = int(
        ((per_order["dims_coverage"] > 0) & (per_order["dims_coverage"] < 0.999)).sum()
    )

    cube_only = int(
        (per_order["pallet_fraction_cube"] > per_order["pallet_fraction_positions"])
        .fillna(False).sum()
    )
    pos_only = int(
        (per_order["pallet_fraction_positions"] > per_order["pallet_fraction_cube"])
        .fillna(False).sum()
    )
    tied = n - cube_only - pos_only
    method_summary = {
        "cube_method_higher": cube_only,
        "position_method_higher": pos_only,
        "tied_or_missing": tied,
    }

    log.info(
        "rolled up %d orders: %d fully dim-covered, %d partial, %d no dims",
        n, full_cov, partial, n - full_cov - partial,
    )

    return OrderMetricsResult(
        per_order=per_order,
        n_orders=n,
        n_orders_with_dims=full_cov,
        n_orders_partial_dims=partial,
        pallet_fraction_method_summary=method_summary,
    )


# ---------- consignee rules ----------

_RULE_OVERRIDE_STREAM = "override_stream"
_RULE_MIN_CARTONS = "min_cartons_override"

# Columns we expect in the operator-annotated rules CSV. We accept either the
# raw display name or the normalised name; we re-normalise here so rule lookup
# always uses the canonical form.
_RULE_REQUIRED_COLS = {"delivery_company"}
_RULE_OPTIONAL_COLS = {
    "delivery_company_norm",
    _RULE_OVERRIDE_STREAM,
    _RULE_MIN_CARTONS,
    "notes",
}


def load_consignee_rules(path: Path | None) -> pd.DataFrame:
    """Load operator-annotated consignee rules CSV.

    Returns DataFrame keyed by normalised consignee name with columns:
        delivery_company_norm, override_stream, min_cartons_override, notes

    If path is None or doesn't exist, returns an empty frame so callers can
    just merge against it without special-casing.
    """
    if path is None or not Path(path).exists():
        log.info(
            "no consignee rules file (path=%s); using defaults only",
            path,
        )
        return pd.DataFrame(
            columns=[
                "delivery_company_norm",
                _RULE_OVERRIDE_STREAM,
                _RULE_MIN_CARTONS,
                "notes",
            ]
        )

    df = pd.read_csv(path)
    missing = _RULE_REQUIRED_COLS - set(df.columns)
    if missing:
        raise ValueError(
            f"consignee rules CSV missing required columns: {sorted(missing)}. "
            f"got: {list(df.columns)}"
        )

    df["delivery_company_norm"] = (
        df.get("delivery_company_norm")
        .fillna(df["delivery_company"].map(_normalise_consignee))
        if "delivery_company_norm" in df.columns
        else df["delivery_company"].map(_normalise_consignee)
    )

    # Validate override_stream values
    if _RULE_OVERRIDE_STREAM in df.columns:
        bad = (
            ~df[_RULE_OVERRIDE_STREAM].isna()
            & ~df[_RULE_OVERRIDE_STREAM].isin(
                [STREAM_PALLET, STREAM_BYPASS, STREAM_BENCH, ""]
            )
        )
        if bad.any():
            bad_vals = df.loc[bad, _RULE_OVERRIDE_STREAM].unique()
            raise ValueError(
                f"consignee rules has invalid override_stream values: "
                f"{list(bad_vals)}. Allowed: {STREAM_PALLET}, "
                f"{STREAM_BYPASS}, {STREAM_BENCH}, or blank."
            )
    else:
        df[_RULE_OVERRIDE_STREAM] = pd.NA

    if _RULE_MIN_CARTONS in df.columns:
        df[_RULE_MIN_CARTONS] = pd.to_numeric(
            df[_RULE_MIN_CARTONS], errors="coerce"
        )
    else:
        df[_RULE_MIN_CARTONS] = pd.NA

    if "notes" not in df.columns:
        df["notes"] = ""

    # If a consignee has multiple rows, the LAST one wins (give the operator
    # an obvious way to edit by appending), but warn so they know.
    dupes = df["delivery_company_norm"].duplicated(keep=False)
    if dupes.any():
        log.warning(
            "consignee rules has %d duplicate consignee entries; "
            "last-wins applied. Edit the CSV to dedupe.",
            int(dupes.sum()),
        )
    df = df.drop_duplicates("delivery_company_norm", keep="last")

    log.info(
        "loaded %d consignee rules (%d always-pallet, %d threshold-based)",
        len(df),
        int((df[_RULE_OVERRIDE_STREAM] == STREAM_PALLET).sum()),
        int(df[_RULE_MIN_CARTONS].notna().sum()),
    )
    return df[
        ["delivery_company_norm", _RULE_OVERRIDE_STREAM, _RULE_MIN_CARTONS, "notes"]
    ].reset_index(drop=True)


# ---------- stream classification ----------

def classify_streams(
    order_metrics: OrderMetricsResult,
    consignee_rules: pd.DataFrame,
    pallet_fraction_threshold: float = DEFAULT_PALLET_FRACTION_THRESHOLD,
) -> StreamClassification:
    """Apply stream rules in priority order.

    Rule priority (first match wins):
      R1. Consignee override_stream is set            -> use that
      R2. Consignee min_cartons override is set
          AND order.total_cartons >= min_cartons      -> STREAM_PALLET
      R2b. (removed 2026-07-07) dispatch_flag no longer forces pallet —
           run confidence is a dispatcher advisory, size dictates pallet
      R2c. Order's address is habitually-large       -> STREAM_PALLET
      R3. Order has a full_pallet_line flag           -> STREAM_PALLET
      R4. Order pallet_fraction >= threshold          -> STREAM_PALLET
      R5. Order has_unknown_pickbench (any SKU
          with no pickbench dim captured)             -> STREAM_UNCLASSIFIED
      R6. Order has_pickbench_sku                     -> STREAM_BENCH
      R7. Order all_direct_skus                       -> STREAM_BYPASS
      R8. Fallback (shouldn't happen)                 -> STREAM_UNCLASSIFIED
    """
    if order_metrics.per_order.empty:
        return StreamClassification(
            per_order=order_metrics.per_order.copy(),
            counts_by_stream=pd.Series(dtype=int),
            rule_hit_counts=pd.Series(dtype=int),
            threshold_used=pallet_fraction_threshold,
        )

    df = order_metrics.per_order.copy()

    # Merge consignee rules
    if not consignee_rules.empty:
        df = df.merge(
            consignee_rules,
            on="delivery_company_norm",
            how="left",
        )
    else:
        df[_RULE_OVERRIDE_STREAM] = pd.NA
        df[_RULE_MIN_CARTONS] = pd.NA

    streams: list[str] = []
    reasons: list[str] = []
    rules_fired: list[str] = []

    for row in df.itertuples(index=False):
        override = getattr(row, _RULE_OVERRIDE_STREAM, None)
        min_cartons = getattr(row, _RULE_MIN_CARTONS, None)

        # R1: explicit override
        if isinstance(override, str) and override.strip():
            streams.append(override.strip())
            reasons.append(f"consignee override -> {override.strip()}")
            rules_fired.append("R1_consignee_override")
            continue

        # R2: min_cartons threshold via consignee rule
        if (
            pd.notna(min_cartons)
            and min_cartons > 0
            and row.total_cartons >= min_cartons
        ):
            streams.append(STREAM_PALLET)
            reasons.append(
                f"consignee min_cartons {int(min_cartons)} hit "
                f"(order has {int(row.total_cartons)})"
            )
            rules_fired.append("R2_consignee_min_cartons")
            continue

        # R2b (removed 2026-07-07): an untrustworthy predicted run no longer
        # forces the order to pallet — size dictates the pallet stream, not run
        # confidence. The `dispatch_flag` remains on the order as a dispatcher
        # advisory (surfaced in the console/review), it just doesn't hijack the
        # size decision. Backtest 16-19 Jun showed R2b was pulling 54 tiny orders
        # (3-14 eaches) onto pallets purely on a conservative confidence flag.

        # R2c: this delivery address habitually receives large orders -> build
        # to a pallet even if today's order looks small (address history signal).
        if bool(getattr(row, "is_habitually_large", False)):
            streams.append(STREAM_PALLET)
            reasons.append("address habitually receives large orders -> pallet")
            rules_fired.append("R2c_habitually_large")
            continue

        # R3: any line flagged as full pallet
        if bool(row.has_full_pallet_line):
            streams.append(STREAM_PALLET)
            reasons.append(
                f"order contains {int(row.full_pallet_line_count)} "
                f"full-pallet line(s)"
            )
            rules_fired.append("R3_full_pallet_line")
            continue

        # R4: computed pallet fraction over threshold
        if (
            pd.notna(row.pallet_fraction)
            and row.pallet_fraction >= pallet_fraction_threshold
        ):
            streams.append(STREAM_PALLET)
            reasons.append(
                f"pallet_fraction {row.pallet_fraction:.2f} >= "
                f"{pallet_fraction_threshold:.2f}"
            )
            rules_fired.append("R4_pallet_fraction")
            continue

        # R5: missing dim data - can't classify safely
        if bool(row.has_unknown_pickbench):
            streams.append(STREAM_UNCLASSIFIED)
            reasons.append("order has SKU(s) with no pickbench dim captured")
            rules_fired.append("R5_unknown_pickbench")
            continue

        # R6: bench-required
        if bool(row.has_pickbench_sku):
            streams.append(STREAM_BENCH)
            reasons.append("contains pickbench SKU -> wave via bench")
            rules_fired.append("R6_has_pickbench")
            continue

        # R7: pure direct-to-pallet wave
        if bool(row.all_direct_skus):
            streams.append(STREAM_BYPASS)
            reasons.append("all SKUs direct-to-pallet -> wave bypass")
            rules_fired.append("R7_all_direct")
            continue

        # R8: shouldn't happen given R5/R6/R7 partition
        streams.append(STREAM_UNCLASSIFIED)
        reasons.append("no rule matched")
        rules_fired.append("R8_no_match")

    df["stream"] = streams
    df["stream_reason"] = reasons
    df["rule_fired"] = rules_fired

    counts = df["stream"].value_counts()
    rule_counts = df["rule_fired"].value_counts()

    log.info(
        "stream classification: %s",
        ", ".join(f"{k}={v}" for k, v in counts.items()),
    )
    return StreamClassification(
        per_order=df,
        counts_by_stream=counts,
        rule_hit_counts=rule_counts,
        threshold_used=pallet_fraction_threshold,
    )


# ---------- consignee profile (annotation template) ----------

def build_consignee_profile(
    classification: StreamClassification,
) -> ConsigneeProfile:
    """Aggregate per-order data into a per-consignee annotation template.

    One row per delivery_company_norm with carton stats, pallet-fraction
    stats, current auto-classification mix, and blank columns the operator
    fills in to override the defaults.

    Output is xlsx-ready: includes the raw display name (most common form
    seen), normalised name (the join key), and blank override columns.
    """
    df = classification.per_order
    if df.empty:
        return ConsigneeProfile(profile=pd.DataFrame())

    def _mode(s: pd.Series) -> object:
        s = s.dropna()
        if s.empty:
            return ""
        try:
            return s.mode().iloc[0]
        except (IndexError, AttributeError):
            return s.iloc[0]

    grp = df.groupby("delivery_company_norm", dropna=False)

    profile = grp.agg(
        delivery_company=("delivery_company", _mode),
        state_main=("delivery_state", _mode),
        postcode_main=("delivery_postcode", _mode),
        suburb_main=("delivery_suburb", _mode),
        orders=("so_id", "nunique"),
        total_cartons=("total_cartons", "sum"),
        cartons_mean=("total_cartons", "mean"),
        cartons_median=("total_cartons", "median"),
        cartons_p90=("total_cartons", lambda s: float(np.percentile(s, 90))),
        cartons_max=("total_cartons", "max"),
        pallet_frac_mean=("pallet_fraction", "mean"),
        pallet_frac_median=("pallet_fraction", "median"),
        pallet_frac_p90=(
            "pallet_fraction", lambda s: float(np.percentile(s.fillna(0), 90))
        ),
        pct_orders_stream_1=(
            "stream",
            lambda s: 100.0 * (s == STREAM_PALLET).sum() / len(s),
        ),
        pct_orders_stream_2=(
            "stream",
            lambda s: 100.0 * (s == STREAM_BYPASS).sum() / len(s),
        ),
        pct_orders_stream_3=(
            "stream",
            lambda s: 100.0 * (s == STREAM_BENCH).sum() / len(s),
        ),
        pct_orders_unclassified=(
            "stream",
            lambda s: 100.0 * (s == STREAM_UNCLASSIFIED).sum() / len(s),
        ),
    ).reset_index()

    # round + clean for human reading
    for c in (
        "cartons_mean",
        "cartons_median",
        "cartons_p90",
        "cartons_max",
    ):
        profile[c] = profile[c].round(1)
    for c in (
        "pallet_frac_mean",
        "pallet_frac_median",
        "pallet_frac_p90",
    ):
        profile[c] = profile[c].round(3)
    for c in (
        "pct_orders_stream_1",
        "pct_orders_stream_2",
        "pct_orders_stream_3",
        "pct_orders_unclassified",
    ):
        profile[c] = profile[c].round(1)

    profile = profile.sort_values("orders", ascending=False).reset_index(drop=True)

    # blank columns for the operator to fill in
    profile[_RULE_OVERRIDE_STREAM] = ""
    profile[_RULE_MIN_CARTONS] = pd.NA
    profile["notes"] = ""

    # reorder columns for readability
    cols = [
        "delivery_company",
        "delivery_company_norm",
        "state_main",
        "postcode_main",
        "suburb_main",
        "orders",
        "total_cartons",
        "cartons_mean",
        "cartons_median",
        "cartons_p90",
        "cartons_max",
        "pallet_frac_mean",
        "pallet_frac_median",
        "pallet_frac_p90",
        "pct_orders_stream_1",
        "pct_orders_stream_2",
        "pct_orders_stream_3",
        "pct_orders_unclassified",
        _RULE_OVERRIDE_STREAM,
        _RULE_MIN_CARTONS,
        "notes",
    ]
    profile = profile[cols]

    log.info(
        "built consignee profile: %d distinct consignees",
        len(profile),
    )
    return ConsigneeProfile(profile=profile)


# ---------- wave planning ----------

def plan_waves(
    classification: StreamClassification,
    cutoff: dt_time = DEFAULT_WAVE_CUTOFF,
    early_release_cartons: int = DEFAULT_EARLY_RELEASE_CARTONS,
    run_group_col: str = "delivery_state",
    include_immediate_streams: bool = False,
    min_pallet_fraction: float = DEFAULT_MIN_PALLET_FRACTION,
    hold_underfilled: bool = False,
    no_accumulate_runs: frozenset[str] = DEFAULT_NO_ACCUMULATE_RUNS,
    combine_zones: bool = False,
    combine_cap: float = DEFAULT_COMBINE_CAP,
) -> WavePlan:
    """Group wave-eligible orders into release waves.

    Undersized bypass/bench orders accumulate FIFO by ts_packed within each
    (received_date, run_group) group and release a wave once their cube reaches
    min_pallet_fraction (0.81) pallets; a run still under that is HELD for the
    next poll (hold_underfilled) and flushed only at the final 13:10 cutoff.
    Runs in ``no_accumulate_runs`` (e.g. SubZero) skip the hold entirely — their
    undersized orders release as one wave every poll, never accumulating.
    Pallet jobs (>= the pallet threshold) release on their own, grouped by run —
    they never wait (operator 2026-07-07).

    ``combine_zones`` switches the undersized handling from per-run waves to
    cross-run batch picks: all non-SubZero bypass+bench orders (fully combined,
    both streams) are pooled per received_date and packed WHOLE-run into waves of
    up to ``combine_cap`` (1.0) pallet of cube — small runs share a wave, a run
    larger than the cap splits, and no run ever straddles a wave boundary (so a
    driver's orders come off one pick). Each wave is MIXED-run; every order keeps
    its own driver so the sheet can sort picks to drivers afterwards. SubZero
    still releases every poll; pallet jobs still release on their own. This cuts
    wave count when many small runs would otherwise each spawn a near-empty wave.

    When ``include_immediate_streams`` is True, stream 0 (unclassified /
    missing-dims) emits ONE immediate side-sheet per (received_date, run_group)
    so those SKUs get surfaced for measurement. When False (default) it's
    excluded.

    run_group_col defaults to delivery_state; pass "predicted_run" to group by
    the dispatch-predicted delivery run.
    """
    df = classification.per_order
    if df.empty:
        return WavePlan(
            per_wave=pd.DataFrame(),
            per_order_assignment=pd.DataFrame(),
            cutoff_used=cutoff,
            early_release_cartons=early_release_cartons,
        )

    work = df.copy()

    # received_date for grouping - use ts_packed (the timestamp we have),
    # localised to Melbourne for the cutoff comparison.
    ts = pd.to_datetime(work["ts_packed"], errors="coerce", utc=True)
    try:
        ts_local = ts.dt.tz_convert("Australia/Melbourne")
    except (TypeError, AttributeError):
        ts_local = ts
    work["receive_date"] = ts_local.dt.date

    if run_group_col not in work.columns:
        log.warning(
            "run_group_col %r not in per_order; falling back to delivery_state",
            run_group_col,
        )
        run_group_col = "delivery_state"

    waves_per_order_rows: list[dict] = []
    waves_summary_rows: list[dict] = []
    group_keys = ["receive_date", run_group_col, "stream"]

    # --- undersized (bypass/bench) accumulate by run; release at >= min_pallet_fraction ---
    # Operator rule 2026-07-07: a run's UNDERSIZED wave orders accumulate cube
    # and release once they reach min_pallet_fraction (0.81) pallets; a run still
    # under that is HELD in awaiting-pick-and-pack for the next poll
    # (hold_underfilled) and only released at the final 13:10 cutoff. Pallet jobs
    # do NOT wait — they release on their own (see the pallet block below).
    # Runs in no_accumulate_runs (SubZero) are exempt from the hold: their
    # undersized orders release as one wave immediately, every poll.
    held_ids: list = []
    eligible = work[work["stream"].isin([STREAM_BYPASS, STREAM_BENCH])].copy()
    if not eligible.empty and combine_zones:
        _plan_combined_waves(
            eligible, run_group_col, no_accumulate_runs, combine_cap,
            hold_underfilled, held_ids,
            waves_per_order_rows, waves_summary_rows,
        )
    elif not eligible.empty:
        eligible = eligible.sort_values(
            ["receive_date", run_group_col, "stream", "ts_packed"]
        ).reset_index(drop=True)
        for keys, group in eligible.groupby(group_keys, sort=False, dropna=False):
            receive_date, run_group, stream = keys

            # No-accumulate runs (SubZero): release everything now, never held.
            if run_group in no_accumulate_runs:
                wave_orders = [{
                    "so_id": row.so_id,
                    "cartons": float(row.total_cartons),
                    "ts_packed": row.ts_packed,
                } for row in group.itertuples(index=False)]
                wave_id = _make_wave_id(receive_date, run_group, stream, 1)
                _emit_wave(
                    wave_id, receive_date, run_group, stream, 1,
                    wave_orders, "no_accumulate",
                    waves_per_order_rows, waves_summary_rows,
                )
                continue

            accumulated = 0.0
            wave_idx = 1
            wave_orders: list[dict] = []
            for row in group.itertuples(index=False):
                wave_orders.append({
                    "so_id": row.so_id,
                    "cartons": float(row.total_cartons),
                    "ts_packed": row.ts_packed,
                })
                pf = getattr(row, "pallet_fraction", 0.0)
                accumulated += 0.0 if pd.isna(pf) else float(pf)
                if accumulated >= min_pallet_fraction:
                    wave_id = _make_wave_id(
                        receive_date, run_group, stream, wave_idx)
                    _emit_wave(
                        wave_id, receive_date, run_group, stream, wave_idx,
                        wave_orders, "filled_pallet",
                        waves_per_order_rows, waves_summary_rows,
                    )
                    wave_orders = []
                    accumulated = 0.0
                    wave_idx += 1
            if wave_orders:
                # Under a full pallet. Hold for the next poll unless this is the
                # final cutoff run (hold_underfilled=False), which flushes it.
                if hold_underfilled:
                    held_ids.extend(o["so_id"] for o in wave_orders)
                else:
                    wave_id = _make_wave_id(
                        receive_date, run_group, stream, wave_idx)
                    _emit_wave(
                        wave_id, receive_date, run_group, stream, wave_idx,
                        wave_orders, "cutoff_release",
                        waves_per_order_rows, waves_summary_rows,
                    )

    # --- pallet jobs: release on their own, grouped by run (never held) ---
    # A pallet-classified order (>= the pallet threshold, ~0.51 pallet) is a
    # pallet, so it ships without waiting to top up to a full pallet — one wave
    # per (date, run) holding that run's pallet jobs (operator 2026-07-07).
    pallet = work[work["stream"] == STREAM_PALLET].copy()
    if not pallet.empty:
        pallet = pallet.sort_values(
            ["receive_date", run_group_col, "stream", "ts_packed"]
        ).reset_index(drop=True)
        for keys, group in pallet.groupby(group_keys, sort=False, dropna=False):
            receive_date, run_group, stream = keys
            wave_orders = [{
                "so_id": row.so_id,
                "cartons": float(row.total_cartons),
                "ts_packed": row.ts_packed,
            } for row in group.itertuples(index=False)]
            wave_id = _make_wave_id(receive_date, run_group, stream, 1)
            _emit_wave(
                wave_id, receive_date, run_group, stream, 1,
                wave_orders, "pallet",
                waves_per_order_rows, waves_summary_rows,
            )

    # --- stream 0 (unclassified / missing dims): one immediate side sheet ---
    if include_immediate_streams:
        immediate = work[
            work["stream"].isin([STREAM_UNCLASSIFIED])
        ].copy()
        if not immediate.empty:
            immediate = immediate.sort_values(
                ["receive_date", run_group_col, "stream", "ts_packed"]
            ).reset_index(drop=True)
            for keys, group in immediate.groupby(
                group_keys, sort=False, dropna=False
            ):
                receive_date, run_group, stream = keys
                wave_orders = [{
                    "so_id": row.so_id,
                    "cartons": float(row.total_cartons),
                    "ts_packed": row.ts_packed,
                } for row in group.itertuples(index=False)]
                wave_id = _make_wave_id(receive_date, run_group, stream, 1)
                _emit_wave(
                    wave_id, receive_date, run_group, stream, 1,
                    wave_orders, "immediate",
                    waves_per_order_rows, waves_summary_rows,
                )

    per_order_df = pd.DataFrame(waves_per_order_rows)
    per_wave_df = pd.DataFrame(waves_summary_rows)

    log.info(
        "planned %d waves across %d orders (min_pallet=%.2f, cutoff=%s, "
        "held for next poll=%d orders, immediate=%s)",
        len(per_wave_df), len(per_order_df), min_pallet_fraction,
        cutoff.strftime("%H:%M"), len(held_ids), include_immediate_streams,
    )

    return WavePlan(
        per_wave=per_wave_df,
        per_order_assignment=per_order_df,
        cutoff_used=cutoff,
        held_order_ids=held_ids,
        early_release_cartons=early_release_cartons,
    )


def _slug(value: str) -> str:
    """Reduce a label to a filesystem-safe single path segment.

    Keeps letters, digits, dot, underscore, dash; every other run of
    characters (spaces, slashes, punctuation) collapses to a single dash.
    Leading/trailing dashes are stripped. Empty result -> "UNK".
    """
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", str(value)).strip("-")
    return cleaned or "UNK"


def _make_wave_id(
    receive_date: object, run_group: object, stream: str, idx: int
) -> str:
    d = receive_date.isoformat() if hasattr(receive_date, "isoformat") else str(receive_date)
    rg = _slug(run_group) if run_group is not None and not (
        isinstance(run_group, float) and np.isnan(run_group)
    ) else "UNK"
    stream_short = stream.split("_", 1)[0]  # 2 or 3
    return f"{d}_{rg}_S{stream_short}_W{idx:02d}"


def _emit_wave(
    wave_id: str,
    receive_date,
    run_group,
    stream: str,
    wave_idx: int,
    wave_orders: list[dict],
    release_reason: str,
    per_order_rows: list[dict],
    summary_rows: list[dict],
) -> None:
    total_cartons = sum(o["cartons"] for o in wave_orders)
    for o in wave_orders:
        per_order_rows.append({
            "wave_id": wave_id,
            "so_id": o["so_id"],
            "cartons": o["cartons"],
            "ts_packed": o["ts_packed"],
            "stream": stream,
            # In combine-zones mode the wave is MIXED-run; each order keeps its
            # own driver so pickers can sort to drivers after the batch pick.
            # None on single-run waves (the wave's run_group already names it).
            "driver": o.get("driver"),
        })
    summary_rows.append({
        "wave_id": wave_id,
        "receive_date": receive_date,
        "run_group": run_group,
        "stream": stream,
        "wave_index": wave_idx,
        "release_reason": release_reason,
        "order_count": len(wave_orders),
        "total_cartons": total_cartons,
    })


def _plan_combined_waves(
    eligible: pd.DataFrame,
    run_group_col: str,
    no_accumulate_runs: frozenset[str],
    combine_cap: float,
    hold_underfilled: bool,
    held_ids: list,
    per_order_rows: list[dict],
    summary_rows: list[dict],
) -> None:
    """Cross-run batch-pick planning (combine_zones=True).

    SubZero (no_accumulate) runs still release every poll, one wave per
    (date, run), never held. Every other undersized order — both streams,
    fully combined — is pooled per received_date and packed into MIXED-run
    waves of up to ``combine_cap`` pallet of cube.

    Runs are packed WHOLE (a run's orders never straddle a wave boundary, so a
    driver's orders come off a single pick): each run is one unit, and units are
    next-fit packed largest-first into <= cap waves. Only a run whose own cube
    exceeds the cap is pre-split into <= cap chunks (the legit "big run stays
    split"). Each order carries its own ``driver``. The trailing open wave (the
    remainder that couldn't be closed) is held for the next poll unless
    hold_underfilled is False (final cutoff), which flushes it.
    """
    def _order_dict(row) -> dict:
        return {
            "so_id": row.so_id,
            "cartons": float(row.total_cartons),
            "ts_packed": row.ts_packed,
            "driver": getattr(row, run_group_col),
        }

    def _pf(row) -> float:
        pf = getattr(row, "pallet_fraction", 0.0)
        return 0.0 if pd.isna(pf) else float(pf)

    is_subzero = eligible[run_group_col].isin(no_accumulate_runs)

    # SubZero: exempt from the hold — one combined wave per (date, run) now.
    subz = eligible[is_subzero].sort_values(
        ["receive_date", run_group_col, "ts_packed"])
    for keys, group in subz.groupby(
        ["receive_date", run_group_col], sort=False, dropna=False
    ):
        receive_date, run_group = keys
        wave_orders = [_order_dict(r) for r in group.itertuples(index=False)]
        wave_id = _make_wave_id(receive_date, run_group, STREAM_COMBINED, 1)
        _emit_wave(
            wave_id, receive_date, run_group, STREAM_COMBINED, 1,
            wave_orders, "no_accumulate", per_order_rows, summary_rows,
        )

    # Everyone else: pack WHOLE runs across zones into <= cap waves.
    rest = eligible[~is_subzero].sort_values(
        ["receive_date", run_group_col, "ts_packed"])
    for receive_date, group in rest.groupby(
        "receive_date", sort=False, dropna=False
    ):
        # 1. one unit per run (FIFO within run); a run whose cube exceeds the
        #    cap is pre-split into <= cap chunks.
        units: list[dict] = []
        for _run, rg in group.groupby(run_group_col, sort=False, dropna=False):
            chunk: list[dict] = []
            acc = 0.0
            for row in rg.itertuples(index=False):
                pf = _pf(row)
                if chunk and acc + pf > combine_cap:
                    units.append({"orders": chunk, "pf": acc})
                    chunk = []
                    acc = 0.0
                chunk.append(_order_dict(row))
                acc += pf
            if chunk:
                units.append({"orders": chunk, "pf": acc})

        # 2. next-fit pack units (largest run first) into <= cap waves. A wave
        #    closes (releases) when the next run won't fit; the last still-open
        #    wave is the remainder.
        units.sort(key=lambda u: -u["pf"])
        closed: list[dict] = []
        cur: dict | None = None
        for u in units:
            if cur is None:
                cur = {"orders": list(u["orders"]), "pf": u["pf"]}
            elif cur["pf"] + u["pf"] <= combine_cap + 1e-9:
                cur["orders"].extend(u["orders"])
                cur["pf"] += u["pf"]
            else:
                closed.append(cur)
                cur = {"orders": list(u["orders"]), "pf": u["pf"]}

        # 3. closed waves release; the trailing remainder holds (or flushes).
        wave_idx = 1
        for b in closed:
            wave_id = _make_wave_id(
                receive_date, MIXED_RUN, STREAM_COMBINED, wave_idx)
            _emit_wave(
                wave_id, receive_date, MIXED_RUN, STREAM_COMBINED, wave_idx,
                b["orders"], "combined_pallet", per_order_rows, summary_rows,
            )
            wave_idx += 1
        if cur is not None:
            if hold_underfilled:
                held_ids.extend(o["so_id"] for o in cur["orders"])
            else:
                wave_id = _make_wave_id(
                    receive_date, MIXED_RUN, STREAM_COMBINED, wave_idx)
                _emit_wave(
                    wave_id, receive_date, MIXED_RUN, STREAM_COMBINED, wave_idx,
                    cur["orders"], "cutoff_release", per_order_rows, summary_rows,
                )
