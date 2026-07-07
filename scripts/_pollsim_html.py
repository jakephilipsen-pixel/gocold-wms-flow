"""Replay one day 09:10->13:10 and render how each run accumulates & releases."""
from __future__ import annotations

import html
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))
import pandas as pd
import wave_runner as wr
from analysis.address_profile import build_address_size_profile, order_address_key
from analysis.cc_dims import load_cc_dims
from analysis.routing import compute_order_metrics, load_consignee_rules
from analysis.split_policy import classify as split_classify
from dispatch.history import load_model
from dispatch.run_alias import DEFAULT_ALIASES, canonicalise_run

DAY = sys.argv[1] if len(sys.argv) > 1 else "2026-06-17"
FORAGE = "The Forage Company"
POLLS = ["09:10", "10:10", "11:10", "12:10", "13:10"]
MIN_PALLET = 0.81
NO_ACCUM = {"SUB ZERO"}   # runs exempt from the hold — release every poll
SP = Path("/tmp/claude-1000/-home-pop-os-wms-project-gocold-wms-gocold-wms-flow/"
          "f8092d68-58d0-43c7-8df5-4b442988700e/scratchpad")
e = html.escape

o = pd.read_parquet(REPO / "data/backtest/orders_1619.parquet")
o = o[o["customer_name"].fillna("").str.strip() == FORAGE]
o = o[~o["so_ref"].astype(str).str.contains("adjustment", case=False, na=False)]
o["_pday"] = pd.to_datetime(o["ts_packed"], errors="coerce", utc=True).dt.strftime("%Y-%m-%d")
dl = o[o["_pday"] == DAY].copy()
dims = load_cc_dims(REPO / "data/dims/product-master.xlsx"); dims["pickbench"] = dims["pickbench"].fillna(False)
rules = load_consignee_rules(None); model = load_model(REPO / "data/dispatch/run_history.parquet")
fm = pd.read_parquet(REPO / "data/raw/so_lines_20260510_221318.parquet")
fm = fm[fm["customer_name"].fillna("").str.strip() == FORAGE]
prof = build_address_size_profile(compute_order_metrics(wr._build_snapshot(fm, REPO / "data/raw"), dims).per_order)
m = compute_order_metrics(wr._build_snapshot(dl, REPO / "data/raw"), dims); po = m.per_order
po["akey"] = [order_address_key(r.delivery_suburb, r.delivery_state, r.delivery_postcode) for r in po.itertuples(index=False)]
po["predicted_run"] = [canonicalise_run(model.by_address.get(k)[0].run, DEFAULT_ALIASES) if model.by_address.get(k) else "no_run" for k in po["akey"]]
po["dispatch_flag"] = "stable"
cp = split_classify(m, rules, address_profile=prof).per_order
created = pd.to_datetime(dl.drop_duplicates("so_id").set_index("so_id")["ts_created"], errors="coerce", utc=True).dt.tz_convert("Australia/Melbourne")

orders = []
for r in cp.itertuples(index=False):
    orders.append({"so_id": r.so_id, "run": str(r.run_group), "stream": str(r.stream),
                   "pf": 0.0 if pd.isna(r.pallet_fraction) else float(r.pallet_fraction),
                   "cons": str(getattr(r, "delivery_company", "")),
                   "ref": str(r.so_ref), "created": created.get(r.so_id)})

poll_dt = [pd.Timestamp(f"{DAY} {t}", tz="Australia/Melbourne") for t in POLLS]
held: dict[str, list] = {}
arrived: set = set()
timeline = []
released_at: dict[str, tuple] = {}   # run -> (poll, reason) first release
for i, T in enumerate(poll_dt):
    final = i == len(poll_dt) - 1
    waves = []
    poll_pallet: dict[str, list] = {}
    poll_subzero: dict[str, list] = {}
    for od in orders:
        if od["so_id"] in arrived:
            continue
        c = od["created"]
        if final or (c is not None and c <= T):
            arrived.add(od["so_id"])
            if od["stream"] == "1_pallet_pick":
                poll_pallet.setdefault(od["run"], []).append(od)   # releases on its own
            elif od["run"] in NO_ACCUM:
                poll_subzero.setdefault(od["run"], []).append(od)  # never held
            else:
                held.setdefault(od["run"], []).append(od)
    for run, pjs in poll_pallet.items():
        waves.append({"run": run, "n": len(pjs), "pallets": round(sum(x["pf"] for x in pjs), 2), "reason": "pallet"})
        released_at.setdefault(run, (POLLS[i], "pallet"))
    for run, szs in poll_subzero.items():
        waves.append({"run": run, "n": len(szs), "pallets": round(sum(x["pf"] for x in szs), 2), "reason": "subzero"})
        released_at.setdefault(run, (POLLS[i], "subzero"))
    for run in list(held):
        pool = sorted(held[run], key=lambda x: (x["created"] is None, x["created"]))
        acc = 0.0; batch: list = []; keep: list = []
        for od in pool:
            batch.append(od); acc += od["pf"]
            if acc >= MIN_PALLET:
                waves.append({"run": run, "n": len(batch), "pallets": round(acc, 2), "reason": "filled"})
                released_at.setdefault(run, (POLLS[i], "filled"))
                batch, acc = [], 0.0
        if batch and final:
            waves.append({"run": run, "n": len(batch), "pallets": round(acc, 2), "reason": "flushed"})
            released_at.setdefault(run, (POLLS[i], "flushed"))
            keep = []
        else:
            keep = batch
        held[run] = keep
    held_now = sorted(({"run": r, "n": len(p), "fill": round(sum(x["pf"] for x in p), 2)}
                       for r, p in held.items() if p), key=lambda x: -x["fill"])
    timeline.append({"time": POLLS[i], "final": final, "arrived": len(arrived),
                     "waves": sorted(waves, key=lambda w: -w["pallets"]), "held": held_now})

n_orders = len(orders)
n_waves = sum(len(t["waves"]) for t in timeline)
n_pallet = sum(1 for t in timeline for w in t["waves"] if w["reason"] == "pallet")
n_filled = sum(1 for t in timeline for w in t["waves"] if w["reason"] == "filled")
n_flushed = sum(1 for t in timeline for w in t["waves"] if w["reason"] == "flushed")
n_subzero = sum(1 for t in timeline for w in t["waves"] if w["reason"] == "subzero")


def wave_chip(w):
    cls = {"filled": "filled", "flushed": "flushed", "pallet": "pallet",
           "subzero": "subzero"}[w["reason"]]
    return (f'<span class="wv {cls}"><b>{e(w["run"])}</b>'
            f'<span class="wm">{w["n"]} order{"s" if w["n"]!=1 else ""} · {w["pallets"]:g} pallet{"s" if w["pallets"]>=2 else ""}</span></span>')


def held_chip(h):
    pct = min(h["fill"] / MIN_PALLET, 1.0) * 100
    return (f'<span class="hd"><span class="hbar"><span class="hfill" style="width:{pct:.0f}%"></span></span>'
            f'<b>{e(h["run"])}</b><span class="hm">{h["fill"]:g} / 0.81 · {h["n"]}</span></span>')


def poll_block(t):
    rel = "".join(wave_chip(w) for w in t["waves"]) or '<span class="none">— nothing filled a pallet —</span>'
    hld = "".join(held_chip(h) for h in t["held"]) or '<span class="none">— none waiting —</span>'
    flush = ' · final poll: sweep everything left' if t["final"] else ''
    n_rel = sum(w["n"] for w in t["waves"])
    return f"""<section class="poll{' final' if t['final'] else ''}">
      <div class="ptime"><span class="pt">{e(t['time'])}</span><span class="pmeta">{t['arrived']} orders in / {n_rel} released{flush}</span></div>
      <div class="pbody">
        <div class="grp"><div class="glabel rel">Released this poll</div><div class="chips">{rel}</div></div>
        <div class="grp"><div class="glabel hold">Still filling — held for next poll</div><div class="chips">{hld}</div></div>
      </div>
    </section>"""


import datetime
dow = datetime.date.fromisoformat(DAY).strftime("%A %-d %B %Y")

HTML = f"""<title>Poll-by-poll — {e(DAY)} — Go Cold</title>
<style>
:root{{--bg:#f4f7f9;--panel:#fff;--ink:#0f2740;--ink-2:#3f5a72;--dim:#7d93a6;--line:#e2e9f0;--line-2:#eef3f7;
--navy:#003366;--accent:#0096cc;--good:#00a651;--good-bg:#e2f5ea;--flush:#c47f0a;--flush-bg:#fbf0dc;--pallet:#7a6ad6;--pallet-bg:#efecfb;
--sub:#0a8a9f;--sub-bg:#e0f3f6;--hold:#0076a8;--hold-bg:#e6f2f9;--track:#e7eef4;
--mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace;--sans:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0a1622;--panel:#0f2033;--ink:#e6eef6;--ink-2:#a7bcce;--dim:#6f869a;--line:#1c3247;--line-2:#16283a;--navy:#7fc4e8;--accent:#39b6e6;--good:#3ad48b;--good-bg:#0e3626;--flush:#e6b45a;--flush-bg:#3a2e12;--pallet:#a99bf0;--pallet-bg:#241f3d;--sub:#4fc7d8;--sub-bg:#0c3138;--hold:#5bb8e0;--hold-bg:#0e2a3d;--track:#16293a;}}}}
:root[data-theme="light"]{{--bg:#f4f7f9;--panel:#fff;--ink:#0f2740;--ink-2:#3f5a72;--dim:#7d93a6;--line:#e2e9f0;--line-2:#eef3f7;--navy:#003366;--accent:#0096cc;--good:#00a651;--good-bg:#e2f5ea;--flush:#c47f0a;--flush-bg:#fbf0dc;--pallet:#7a6ad6;--pallet-bg:#efecfb;--sub:#0a8a9f;--sub-bg:#e0f3f6;--hold:#0076a8;--hold-bg:#e6f2f9;--track:#e7eef4;}}
:root[data-theme="dark"]{{--bg:#0a1622;--panel:#0f2033;--ink:#e6eef6;--ink-2:#a7bcce;--dim:#6f869a;--line:#1c3247;--line-2:#16283a;--navy:#7fc4e8;--accent:#39b6e6;--good:#3ad48b;--good-bg:#0e3626;--flush:#e6b45a;--flush-bg:#3a2e12;--pallet:#a99bf0;--pallet-bg:#241f3d;--sub:#4fc7d8;--sub-bg:#0c3138;--hold:#5bb8e0;--hold-bg:#0e2a3d;--track:#16293a;}}
*{{box-sizing:border-box;}}
body{{margin:0;background:var(--bg);color:var(--ink);font-family:var(--sans);line-height:1.5;-webkit-font-smoothing:antialiased;}}
.wrap{{max-width:900px;margin:0 auto;padding:clamp(20px,4vw,48px) clamp(14px,4vw,28px) 72px;}}
.eyebrow{{font-size:12px;letter-spacing:.14em;text-transform:uppercase;color:var(--hold);font-weight:600;}}
h1{{font-size:clamp(24px,4vw,34px);margin:10px 0 6px;letter-spacing:-.02em;color:var(--navy);font-weight:800;text-wrap:balance;}}
.lede{{font-size:15px;color:var(--ink-2);margin:0;max-width:66ch;}} .lede b{{color:var(--ink);}}
.tot{{display:flex;flex-wrap:wrap;gap:8px 22px;margin:18px 0 26px;padding:14px 18px;background:var(--panel);border:1px solid var(--line);border-radius:12px;}}
.tot div{{font-size:13px;color:var(--dim);}} .tot b{{display:block;font-size:22px;color:var(--navy);font-weight:800;font-variant-numeric:tabular-nums;}}
.tl{{position:relative;margin-left:8px;padding-left:26px;border-left:2px solid var(--line);}}
.poll{{position:relative;margin-bottom:22px;}}
.poll::before{{content:"";position:absolute;left:-33px;top:5px;width:12px;height:12px;border-radius:50%;background:var(--accent);border:2px solid var(--bg);}}
.poll.final::before{{background:var(--flush);}}
.ptime{{display:flex;align-items:baseline;gap:12px;margin-bottom:10px;}}
.pt{{font-size:19px;font-weight:800;font-family:var(--mono);color:var(--navy);font-variant-numeric:tabular-nums;}}
.pmeta{{font-size:12.5px;color:var(--dim);}}
.pbody{{display:grid;gap:12px;background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:14px 16px;}}
.poll.final .pbody{{border-color:var(--flush);}}
.glabel{{font-size:10.5px;text-transform:uppercase;letter-spacing:.07em;font-weight:700;margin-bottom:7px;}}
.glabel.rel{{color:var(--good);}} .glabel.hold{{color:var(--hold);}}
.chips{{display:flex;flex-wrap:wrap;gap:7px;}}
.wv{{display:inline-flex;flex-direction:column;font-size:12.5px;padding:5px 10px;border-radius:9px;border:1px solid transparent;}}
.wv.filled{{background:var(--good-bg);border-color:var(--good);}} .wv.filled b{{color:var(--good);}}
.wv.flushed{{background:var(--flush-bg);border-color:var(--flush);}} .wv.flushed b{{color:var(--flush);}}
.wv.pallet{{background:var(--pallet-bg,#efecfb);border-color:var(--pallet,#7a6ad6);}} .wv.pallet b{{color:var(--pallet,#7a6ad6);}}
.wv.subzero{{background:var(--sub-bg);border-color:var(--sub);}} .wv.subzero b{{color:var(--sub);}}
.wm{{font-size:11px;color:var(--ink-2);font-variant-numeric:tabular-nums;}}
.hd{{display:inline-flex;flex-direction:column;font-size:12.5px;padding:5px 10px;border-radius:9px;background:var(--hold-bg);min-width:120px;}}
.hd b{{color:var(--hold);}} .hm{{font-size:11px;color:var(--ink-2);font-variant-numeric:tabular-nums;}}
.hbar{{height:4px;background:var(--track);border-radius:3px;overflow:hidden;margin-bottom:4px;}}
.hfill{{display:block;height:100%;background:var(--hold);}}
.none{{font-size:12px;color:var(--dim);font-style:italic;}}
footer{{margin-top:30px;font-size:12.5px;color:var(--dim);border-top:1px solid var(--line);padding-top:16px;}}
footer b{{color:var(--ink-2);}}
</style>
<div class="wrap">
  <div class="eyebrow">Go Cold · Forage · release simulation</div>
  <h1>{e(dow)} — hour by hour</h1>
  <p class="lede">The wave engine polled at <b>09:10 → 13:10</b>. A run only releases a wave once its
  waiting orders add up to <b>0.81 of a pallet</b> of cube; anything short stays in
  <b>awaiting pick &amp; pack</b> for the next poll. The <b>13:10</b> poll sweeps whatever's left.
  <b>SubZero</b> is exempt — its orders release every poll, never held.</p>
  <div class="tot">
    <div><b>{n_orders}</b>orders</div>
    <div><b>{n_waves}</b>waves released</div>
    <div><b>{n_pallet}</b>pallet jobs (own)</div>
    <div><b>{n_subzero}</b>SubZero (every poll)</div>
    <div><b>{n_filled}</b>filled 0.81 early</div>
    <div><b>{n_flushed}</b>swept at 13:10</div>
  </div>
  <div class="tl">
    {"".join(poll_block(t) for t in timeline)}
  </div>
  <footer><b>Model.</b> A read-only replay: order arrival = its CartonCloud create time (Melbourne);
  each run accumulates cube per <code>pallet_fraction</code> and releases at ≥ 0.81 pallet (pallet jobs release on their own at 0.31;
  SubZero orders are exempt from the hold and release every poll); the final 13:10
  poll flushes the remainder. Grouping uses the same run aliases as the live engine (REG → SubZero, SURF COAST folded).</footer>
</div>
"""
out = SP / "pollsim.html"
out.write_text(HTML)
print("wrote", out, len(HTML), "bytes |", n_orders, "orders,", n_waves, "waves,",
      n_filled, "filled,", n_flushed, "flushed")
for t in timeline:
    print(f"  {t['time']}: in={t['arrived']:3} released={sum(w['n'] for w in t['waves']):3} "
          f"waves={len(t['waves'])} held_runs={len(t['held'])}")
