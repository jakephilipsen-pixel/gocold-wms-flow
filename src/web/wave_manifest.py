"""Run ONE wave poll read-only and return the NEW waves as cover-sheet data.

Mirrors run_wave_generation's classification (velocity -> full_pallet ->
metrics -> dispatch-run link -> split_classify) but with an EMPTY soh_by_expiry
(no SOH read) and no pick-sheet generation — the cover sheet needs only the
order->driver mapping, so a poll makes a single read-only CC call for open
orders.
"""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd

from analysis import (
    apply_tags, attach_dispatch_runs, compute_order_metrics, compute_velocity,
    find_latest_dispatch_plan, load_consignee_rules, load_dispatch_link,
    plan_waves, run_full_pallet_analysis)
from analysis.cc_dims import load_cc_dims
from analysis.mlor import load_mlor_policy
from analysis.routing import STREAM_BENCH, StreamClassification
from analysis.split_policy import classify as split_classify
from wave_runner import (
    _build_snapshot, _get_flatten_fn, _latest_file, _pull_open_orders,
    load_address_profile)


@dataclass
class ManifestOrder:
    ref: str
    driver: str
    bench: bool
    so_id: str


@dataclass
class ManifestWave:
    name: str
    poll: str
    run_summary: str
    n_orders: int
    pallets: float
    cartons: int
    orders: list[ManifestOrder]


def waves_from_classification(
    classification: StreamClassification, *, poll: str, final: bool,
    already_released: set[str],
) -> list[ManifestWave]:
    per_order = classification.per_order
    if per_order.empty:
        return []
    keep = per_order[~per_order["so_id"].astype(str).isin(
        {str(x) for x in already_released})].copy()
    if keep.empty:
        return []
    filtered = StreamClassification(
        per_order=keep, counts_by_stream=keep["stream"].value_counts(),
        rule_hit_counts=classification.rule_hit_counts,
        threshold_used=classification.threshold_used)
    plan = plan_waves(
        filtered, run_group_col="run_group", combine_zones=True,
        hold_underfilled=not final)
    if plan.per_wave.empty:
        return []

    info = {str(r.so_id): r for r in keep.itertuples(index=False)}
    assign = plan.per_order_assignment
    waves: list[ManifestWave] = []
    for n, wave_id in enumerate(plan.per_wave["wave_id"], start=1):
        so_ids = assign.loc[assign["wave_id"] == wave_id, "so_id"].tolist()
        orders, runs, pallets, cartons = [], [], 0.0, 0
        for sid in so_ids:
            r = info[str(sid)]
            run = str(getattr(r, "run_group", "") or "?")
            orders.append(ManifestOrder(
                ref=str(r.so_ref), driver=run,
                bench=str(r.stream) == STREAM_BENCH, so_id=str(sid)))
            runs.append(run)
            pf = getattr(r, "pallet_fraction", 0.0)
            pallets += 0.0 if pd.isna(pf) else float(pf)
            cartons += int(round(float(r.total_cartons)))
        uniq = list(dict.fromkeys(runs))
        run_summary = uniq[0] if len(uniq) == 1 else "MIXED: " + " + ".join(uniq)
        waves.append(ManifestWave(
            name=f"Wave {n:02d}", poll=poll, run_summary=run_summary,
            n_orders=len(orders), pallets=round(pallets, 2),
            cartons=cartons, orders=orders))
    return waves


def classify_open_orders(settings, client) -> StreamClassification:
    repo_root = settings.repo_root
    raw_dir = settings.raw_dir or repo_root / "data" / "raw"
    statuses = [s.strip() for s in settings.status.split(",") if s.strip()]
    flatten_fn = _get_flatten_fn(repo_root)
    so_lines = _pull_open_orders(
        client, status=statuses, customer_name=settings.customer_name,
        out_path=raw_dir / "so_lines_manifest_poll.parquet", flatten_fn=flatten_fn)
    if so_lines.empty:
        return StreamClassification(
            per_order=pd.DataFrame(), counts_by_stream=pd.Series(dtype=int),
            rule_hit_counts=pd.Series(dtype=int),
            threshold_used=settings.pallet_fraction_threshold)
    snap = _build_snapshot(so_lines, raw_dir)
    dims = load_cc_dims(settings.dims_path or repo_root / "data" / "dims" / "product-master.xlsx")
    dims["pickbench"] = dims["pickbench"].fillna(False)
    rules = load_consignee_rules(_latest_file(repo_root / "data" / "routing", "consignee_rules*.csv"))
    raw_vel = compute_velocity(snap)
    apply_tags(raw_vel.sku_metrics, dims)
    full_pallet = run_full_pallet_analysis(snap, dims, raw_vel.sku_metrics, ratio=settings.pallet_ratio)
    metrics = compute_order_metrics(snap, dims, full_pallet)
    plan_dir = settings.dispatch_plan_dir or find_latest_dispatch_plan(repo_root)
    if plan_dir is not None and plan_dir.exists():
        metrics.per_order = attach_dispatch_runs(metrics.per_order, load_dispatch_link(plan_dir))
    else:
        metrics.per_order["dispatch_flag"] = "no_plan"
    profile = load_address_profile(repo_root)
    mlor_policy = load_mlor_policy(repo_root / "config" / "mlor_policy.toml")
    empty_soh = pd.DataFrame(columns=["product_code", "expiry_date", "qty"])
    return split_classify(
        metrics, rules, pallet_fraction_threshold=settings.pallet_fraction_threshold,
        address_profile=profile, so_lines=snap.so_lines,
        soh_by_expiry=empty_soh, mlor_policy=mlor_policy)


def run_poll(settings, client, *, poll: str, final: bool,
             already_released: set[str]) -> list[ManifestWave]:
    classification = classify_open_orders(settings, client)
    return waves_from_classification(
        classification, poll=poll, final=final, already_released=already_released)
