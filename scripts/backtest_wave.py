"""Read-only backtest of the wave split engine over past days.

Feeds each trial day's real (already-dispatched) orders through the engine and
scores the predicted delivery run against where each order ACTUALLY went. No CC
writes, no live pulls here — reads the cached pulls + local history + the CC
product-master dims sheet.

Leakage guard: the run model (data/dispatch/run_history.parquet) is trained to a
2026-06-15 cutoff, and the habitually-large profile is built from the Feb–May
extract — both strictly before the 16–19 Jun trial window.
"""
from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

import wave_runner as wr  # noqa: E402
from analysis.address_profile import build_address_size_profile, order_address_key  # noqa: E402
from analysis.cc_dims import load_cc_dims  # noqa: E402
from analysis.routing import compute_order_metrics, load_consignee_rules  # noqa: E402
from analysis.split_policy import classify as split_classify  # noqa: E402
from dispatch.history import load_model  # noqa: E402
from dispatch.run_alias import DEFAULT_ALIASES, canonicalise_run  # noqa: E402

TRIAL_DAYS = ["2026-06-16", "2026-06-17", "2026-06-18", "2026-06-19"]
STABLE_SHARE, STABLE_MIN_N, STALE_DAYS = 0.8, 3, 30
BT = REPO / "data" / "backtest"
FORAGE = "The Forage Company"   # exact — NOT "The Forage Company Brands" (separate co.)


def canon_run(run: object) -> str:
    """Fold run-label variants via config/run_aliases.toml (REG-*, SUB ZERO, SURF COAST)."""
    return canonicalise_run(run, DEFAULT_ALIASES)


def _akey_col(df: pd.DataFrame) -> pd.Series:
    return pd.Series(
        [order_address_key(r.delivery_suburb, r.delivery_state, r.delivery_postcode)
         for r in df.itertuples(index=False)],
        index=df.index)


def predict_run(akey: str, model, as_of: date) -> tuple[str | None, float, str]:
    """Replicate dispatch.predict logic, keyed on the flat address key."""
    cands = model.by_address.get(akey)
    if not cands:
        return (None, 0.0, "new_address")
    best = cands[0]
    total = sum(c.score for c in cands) or 1.0
    conf = best.score / total
    if best.last_seen and (as_of - best.last_seen).days > STALE_DAYS:
        return (best.run, conf, "stale")
    if best.n >= STABLE_MIN_N and conf >= STABLE_SHARE:
        return (best.run, conf, "stable")
    return (best.run, conf, "mixed")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--orders", default="orders_1619.parquet")
    ap.add_argument("--days", default="2026-06-16,2026-06-17,2026-06-18,2026-06-19")
    ap.add_argument("--gt-end", default="2026-06-30", help="end of the ground-truth run window")
    ap.add_argument("--tag", default="1619")
    args = ap.parse_args()
    trial_days = args.days.split(",")
    gt_start, gt_end = min(trial_days), args.gt_end
    # --- inputs (all local / cached) --- Forage-scoped (the tooling's only target)
    orders = pd.read_parquet(BT / args.orders)
    orders = orders[orders["customer_name"].fillna("").str.strip() == FORAGE].copy()
    # drop stock adjustments — they are not sale orders and never go on a run
    orders = orders[~orders["so_ref"].astype(str).str.contains("adjustment", case=False, na=False)]
    orders["_pday"] = pd.to_datetime(orders["ts_packed"], errors="coerce", utc=True).dt.strftime("%Y-%m-%d")
    cons = pd.read_parquet(BT / "consignments_from16.parquet")
    if "customer" in cons.columns:
        cons = cons[cons["customer"].fillna("").str.strip() == FORAGE].copy()
    cons["_cday"] = cons["run_date"].astype(str).str[:10]
    cons["akey"] = _akey_col(cons.rename(columns={"suburb": "delivery_suburb", "state": "delivery_state",
                                                  "postcode": "delivery_postcode"}))
    # Ground truth: each address's ACTUAL run over the whole trial window (the run
    # is an address property — every order to an address rides the same run). Mode
    # run per address, observed 16-30 Jun (orders packed 16-19 dispatch within days).
    # 100% coverage of real orders vs ~30% for same-packed-day.
    win = cons[cons["_cday"].between(gt_start, gt_end)
               & (cons["run"].astype(str).str.len() > 0)].copy()
    win["run"] = win["run"].map(canon_run)
    addr2run = win.groupby("akey")["run"].agg(
        lambda s: s.mode().iat[0] if len(s.mode()) else None).to_dict()
    model = load_model(REPO / "data" / "dispatch" / "run_history.parquet")
    dims = load_cc_dims(REPO / "data" / "dims" / "product-master.xlsx")
    dims["pickbench"] = dims["pickbench"].fillna(False)
    rules = load_consignee_rules(None)

    # habitually-large profile from the leak-free Feb–May extract
    feb_may = pd.read_parquet(REPO / "data" / "raw" / "so_lines_20260510_221318.parquet")
    if "customer_name" in feb_may.columns:
        feb_may = feb_may[feb_may["customer_name"].fillna("").str.strip() == FORAGE].copy()
    hist_snap = wr._build_snapshot(feb_may, REPO / "data" / "raw")
    hist_per_order = compute_order_metrics(hist_snap, dims).per_order
    profile = build_address_size_profile(hist_per_order)
    print(f"profile: {len(profile)} addresses, "
          f"{int(profile['is_habitually_large'].sum())} habitually-large\n")

    lines = [f"# Wave engine backtest — {trial_days[0]} .. {trial_days[-1]}",
             "",
             "Model trained to 2026-06-15 (no trial-day leakage). Dims: CC product-master (cube-only).",
             ""]
    tot_orders = tot_scored = tot_correct = 0
    for day in trial_days:
        as_of = date.fromisoformat(day)
        day_lines = orders[orders["_pday"] == day].copy()
        n_orders = day_lines["so_id"].nunique()
        if not n_orders:
            lines.append(f"## {day}: no orders\n")
            continue
        snap = wr._build_snapshot(day_lines, REPO / "data" / "raw")
        metrics = compute_order_metrics(snap, dims)
        po = metrics.per_order
        po["akey"] = _akey_col(po)
        preds = [predict_run(k, model, as_of) for k in po["akey"]]
        po["predicted_run"] = [canon_run(p[0]) if p[0] else "no_run" for p in preds]
        po["confidence"] = [p[1] for p in preds]
        po["dispatch_flag"] = [p[2] for p in preds]

        classification = split_classify(metrics, rules, address_profile=profile)
        cp = classification.per_order

        # ground truth: each address's actual run over the window (see addr2run)
        cp["actual_run"] = cp["akey"].map(addr2run)
        scored = cp[cp["actual_run"].notna()]
        correct = (scored["predicted_run"] == scored["actual_run"]).sum()
        acc = 100 * correct / len(scored) if len(scored) else float("nan")

        stream_ct = cp["stream"].value_counts().to_dict()
        n_dc = (cp["run_group"] == cp["delivery_company_norm"]).sum() if "delivery_company_norm" in cp else 0
        n_large = int(cp["is_habitually_large"].sum())
        n_mlor = int(cp["mlor_flag"].sum())
        tot_orders += n_orders
        tot_scored += len(scored)
        tot_correct += int(correct)
        lines += [
            f"## {day} — {n_orders} orders",
            f"- streams: {stream_ct}",
            f"- run groups: {cp['run_group'].nunique()} distinct  ·  DC-consolidated orders: {int(n_dc)}",
            f"- habitually-large: {n_large}  ·  MLOR-flagged: {n_mlor}",
            f"- **predicted run vs actual: {correct}/{len(scored)} = {acc:.0f}%** "
            f"(ground truth for {len(scored)}/{n_orders} orders)",
            "",
        ]

    overall = 100 * tot_correct / tot_scored if tot_scored else float("nan")
    lines += ["## Overall",
              f"- {tot_orders} orders across {len(trial_days)} days",
              f"- **predicted run vs actual: {tot_correct}/{tot_scored} = {overall:.0f}%**", ""]
    out = BT / f"report_{args.tag}.md"
    out.write_text("\n".join(lines))
    print("\n".join(lines))
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
