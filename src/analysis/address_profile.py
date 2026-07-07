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
