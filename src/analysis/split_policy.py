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
