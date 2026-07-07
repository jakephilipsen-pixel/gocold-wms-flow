"""Combine-zones wave picks for one day: pool undersized orders across runs into
<=1.0-pallet batch waves, then render ONE sheet per wave — a driver-allocation
manifest (each order tagged with its run/driver + bench flag) plus the
consolidated batch pick list. SubZero releases every poll; pallet jobs on their
own. Mirrors plan_waves(combine_zones=True)."""
from __future__ import annotations

import datetime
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
CAP = 1.0
PALLET_TRIGGER = 0.31
NO_ACCUM = {"SUB ZERO"}
BENCH = "3_wave_bench"
PALLET = "1_pallet_pick"
SP = Path("/tmp/claude-1000/-home-pop-os-wms-project-gocold-wms-gocold-wms-flow/"
          "f8092d68-58d0-43c7-8df5-4b442988700e/scratchpad")
e = html.escape
FILE = "orders_1619" if DAY <= "2026-06-19" else "orders_2326"

o = pd.read_parquet(REPO / f"data/backtest/{FILE}.parquet")
o = o[o["customer_name"].fillna("").str.strip() == FORAGE]
o = o[~o["so_ref"].astype(str).str.contains("adjustment", case=False, na=False)]
o["_pday"] = pd.to_datetime(o["ts_packed"], errors="coerce", utc=True).dt.strftime("%Y-%m-%d")
dl = o[o["_pday"] == DAY].copy()
lines = dl[["so_id", "product_code", "product_name", "quantity", "uom_name"]].copy()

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

orders = {}
for r in cp.itertuples(index=False):
    orders[r.so_id] = {"so_id": r.so_id, "run": str(r.run_group), "stream": str(r.stream),
                       "pf": 0.0 if pd.isna(r.pallet_fraction) else float(r.pallet_fraction),
                       "cartons": float(r.total_cartons), "ref": str(r.so_ref),
                       "cons": str(getattr(r, "delivery_company", "")), "created": created.get(r.so_id)}

# ---- simulate polls with combine-zones logic ----
poll_dt = [pd.Timestamp(f"{DAY} {t}", tz="Australia/Melbourne") for t in POLLS]
held_pool: list = []
arrived: set = set()
waves: list = []   # {poll, reason, orders:[...]}

def _emit(poll, reason, ods):
    waves.append({"poll": poll, "reason": reason, "orders": list(ods)})

for i, T in enumerate(poll_dt):
    final = i == len(poll_dt) - 1
    newly = [od for od in orders.values()
             if od["so_id"] not in arrived and (final or (od["created"] is not None and od["created"] <= T))]
    for od in newly:
        arrived.add(od["so_id"])
    # pallet jobs: own wave per run, this poll
    pj = [od for od in newly if od["stream"] == PALLET]
    for run in dict.fromkeys(od["run"] for od in pj):
        _emit(POLLS[i], "pallet", [od for od in pj if od["run"] == run])
    # SubZero (non-pallet): own wave, never held
    sz = [od for od in newly if od["stream"] != PALLET and od["run"] in NO_ACCUM]
    if sz:
        _emit(POLLS[i], "subzero", sz)
    # everyone else -> held pool, then pack WHOLE runs across zones to <= CAP
    held_pool.extend(od for od in newly if od["stream"] != PALLET and od["run"] not in NO_ACCUM)
    # 1. one unit per run (FIFO); split a run whose cube exceeds the cap
    runs: dict = {}
    for od in sorted(held_pool, key=lambda x: (x["run"], x["created"] is None, x["created"])):
        runs.setdefault(od["run"], []).append(od)
    units = []
    for _run, ods in runs.items():
        chunk: list = []; acc = 0.0
        for od in ods:
            if chunk and acc + od["pf"] > CAP:
                units.append(chunk); chunk = []; acc = 0.0
            chunk.append(od); acc += od["pf"]
        if chunk:
            units.append(chunk)
    # 2. next-fit pack largest run first; a wave closes when the next won't fit
    units.sort(key=lambda u: -sum(o["pf"] for o in u))
    closed: list = []; cur = None
    for u in units:
        upf = sum(o["pf"] for o in u)
        if cur is None:
            cur = list(u)
        elif sum(o["pf"] for o in cur) + upf <= CAP + 1e-9:
            cur.extend(u)
        else:
            closed.append(cur); cur = list(u)
    for b in closed:
        _emit(POLLS[i], "combined", b)
    remainder: list = []
    if cur is not None:
        if final:
            _emit(POLLS[i], "flushed", cur)
        else:
            remainder = cur
    held_pool = remainder

for n, w in enumerate(waves, 1):
    w["no"] = n
    w["pallets"] = round(sum(od["pf"] for od in w["orders"]), 2)
    w["cartons"] = sum(od["cartons"] for od in w["orders"])
    w["runs"] = list(dict.fromkeys(od["run"] for od in w["orders"]))

n_comb = sum(1 for w in waves if w["reason"] in ("combined", "flushed"))
print(f"{DAY}: {len(orders)} orders -> {len(waves)} waves "
      f"({n_comb} combined/flushed, {sum(1 for w in waves if w['reason']=='subzero')} subzero, "
      f"{sum(1 for w in waves if w['reason']=='pallet')} pallet)")

# ---------------- render ----------------
REASON = {"combined": ("combined", "Combined batch — up to 1 pallet, mixed runs"),
          "flushed": ("flushed", "13:10 sweep — remainder under a pallet"),
          "subzero": ("subzero", "SubZero — releases every poll"),
          "pallet": ("pallet", "Pallet job — picks its own pallet")}


def pick_list(so_ids):
    wl = lines[lines["so_id"].isin(so_ids)]
    g = (wl.groupby(["product_code", "product_name"], as_index=False)["quantity"].sum()
         .sort_values("quantity", ascending=False))
    rows = "".join(
        f'<tr><td class="sku">{e(str(r.product_code))}</td><td class="nm">{e(str(r.product_name))}</td>'
        f'<td class="q">{r.quantity:g}</td></tr>'
        for r in g.itertuples(index=False))
    return len(g), rows


def manifest(ods):
    rows = ""
    for od in sorted(ods, key=lambda x: (x["run"], x["ref"])):
        bench = '<span class="tag bench">BENCH</span>' if od["stream"] == BENCH else ''
        rows += (f'<tr><td class="ref">{e(od["ref"])}</td>'
                 f'<td class="drv">{e(od["run"])} {bench}</td>'
                 f'<td class="cons">{e(od["cons"])}</td>'
                 f'<td class="q">{od["cartons"]:g}</td>'
                 f'<td class="q">{od["pf"]:.2f}</td></tr>')
    return rows


def wave_card(w):
    cls, blurb = REASON[w["reason"]]
    n_sku, picks = pick_list([od["so_id"] for od in w["orders"]])
    runtags = "".join(f'<span class="rt">{e(r)}</span>' for r in w["runs"])
    return f"""<section class="wave {cls}">
      <div class="whead">
        <div class="wl"><span class="wno">Wave {w['no']:02d}</span>
          <span class="wtag {cls}">{e(cls)}</span>
          <span class="wpoll">released {e(w['poll'])}</span></div>
        <div class="wr"><b>{w['pallets']:g}</b> pallet · <b>{len(w['orders'])}</b> orders ·
          <b>{w['cartons']:g}</b> cartons · <b>{n_sku}</b> SKUs</div>
      </div>
      <div class="wblurb">{blurb}. Runs on this wave: {runtags}</div>
      <div class="wbody">
        <div class="col">
          <div class="ct">Driver allocation — sort after pick</div>
          <table class="mf"><thead><tr><th>Order</th><th>Driver / run</th><th>Consignee</th><th>Ctns</th><th>Pal</th></tr></thead>
            <tbody>{manifest(w['orders'])}</tbody></table>
        </div>
        <div class="col">
          <div class="ct">Batch pick list — {n_sku} SKUs</div>
          <table class="pk"><thead><tr><th>SKU</th><th>Product</th><th>Qty</th></tr></thead>
            <tbody>{picks}</tbody></table>
        </div>
      </div>
    </section>"""


# group cards by poll for the timeline
by_poll = {t: [w for w in waves if w["poll"] == t] for t in POLLS}
poll_sections = ""
for t in POLLS:
    ws = by_poll[t]
    if not ws:
        continue
    cards = "".join(wave_card(w) for w in ws)
    poll_sections += f'<div class="pollrow"><div class="plabel">{e(t)}<span>{len(ws)} wave{"s" if len(ws)!=1 else ""}</span></div>{cards}</div>'

dow = datetime.date.fromisoformat(DAY).strftime("%A %-d %B %Y")
HTML = f"""<title>Combined wave sheets — {e(DAY)} — Go Cold</title>
<style>
:root{{--bg:#f4f7f9;--panel:#fff;--ink:#0f2740;--ink-2:#3f5a72;--dim:#7d93a6;--line:#e2e9f0;--line-2:#eef3f7;
--navy:#003366;--accent:#0096cc;--good:#00a651;--good-bg:#e2f5ea;--flush:#c47f0a;--flush-bg:#fbf0dc;--pallet:#7a6ad6;--pallet-bg:#efecfb;
--sub:#0a8a9f;--sub-bg:#e0f3f6;--track:#e7eef4;
--mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace;--sans:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0a1622;--panel:#0f2033;--ink:#e6eef6;--ink-2:#a7bcce;--dim:#6f869a;--line:#1c3247;--line-2:#16283a;--navy:#7fc4e8;--accent:#39b6e6;--good:#3ad48b;--good-bg:#0e3626;--flush:#e6b45a;--flush-bg:#3a2e12;--pallet:#a99bf0;--pallet-bg:#241f3d;--sub:#4fc7d8;--sub-bg:#0c3138;--track:#16293a;}}}}
:root[data-theme="light"]{{--bg:#f4f7f9;--panel:#fff;--ink:#0f2740;--ink-2:#3f5a72;--dim:#7d93a6;--line:#e2e9f0;--line-2:#eef3f7;--navy:#003366;--accent:#0096cc;--good:#00a651;--good-bg:#e2f5ea;--flush:#c47f0a;--flush-bg:#fbf0dc;--pallet:#7a6ad6;--pallet-bg:#efecfb;--sub:#0a8a9f;--sub-bg:#e0f3f6;--track:#e7eef4;}}
:root[data-theme="dark"]{{--bg:#0a1622;--panel:#0f2033;--ink:#e6eef6;--ink-2:#a7bcce;--dim:#6f869a;--line:#1c3247;--line-2:#16283a;--navy:#7fc4e8;--accent:#39b6e6;--good:#3ad48b;--good-bg:#0e3626;--flush:#e6b45a;--flush-bg:#3a2e12;--pallet:#a99bf0;--pallet-bg:#241f3d;--sub:#4fc7d8;--sub-bg:#0c3138;--track:#16293a;}}
*{{box-sizing:border-box;}}
body{{margin:0;background:var(--bg);color:var(--ink);font-family:var(--sans);line-height:1.45;-webkit-font-smoothing:antialiased;}}
.wrap{{max-width:1020px;margin:0 auto;padding:clamp(20px,4vw,48px) clamp(14px,4vw,26px) 72px;}}
.eyebrow{{font-size:12px;letter-spacing:.14em;text-transform:uppercase;color:var(--accent);font-weight:600;}}
h1{{font-size:clamp(23px,4vw,32px);margin:10px 0 6px;letter-spacing:-.02em;color:var(--navy);font-weight:800;text-wrap:balance;}}
.lede{{font-size:15px;color:var(--ink-2);margin:0 0 18px;max-width:72ch;}} .lede b{{color:var(--ink);}}
.tot{{display:flex;flex-wrap:wrap;gap:8px 22px;margin:0 0 26px;padding:14px 18px;background:var(--panel);border:1px solid var(--line);border-radius:12px;}}
.tot div{{font-size:13px;color:var(--dim);}} .tot b{{display:block;font-size:22px;color:var(--navy);font-weight:800;font-variant-numeric:tabular-nums;}}
.tot .drop b{{color:var(--good);}}
.pollrow{{margin-bottom:8px;}}
.plabel{{font-family:var(--mono);font-size:15px;font-weight:800;color:var(--navy);margin:22px 0 10px;display:flex;align-items:baseline;gap:10px;}}
.plabel span{{font-family:var(--sans);font-size:11.5px;font-weight:600;color:var(--dim);}}
.wave{{background:var(--panel);border:1px solid var(--line);border-left:4px solid var(--accent);border-radius:11px;margin-bottom:12px;overflow:hidden;}}
.wave.combined{{border-left-color:var(--good);}} .wave.flushed{{border-left-color:var(--flush);}}
.wave.subzero{{border-left-color:var(--sub);}} .wave.pallet{{border-left-color:var(--pallet);}}
.whead{{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:baseline;gap:6px 16px;padding:12px 16px 8px;}}
.wl{{display:flex;align-items:baseline;gap:9px;flex-wrap:wrap;}}
.wno{{font-size:16px;font-weight:800;color:var(--navy);font-variant-numeric:tabular-nums;}}
.wtag{{font-size:10px;text-transform:uppercase;letter-spacing:.06em;font-weight:800;padding:2px 7px;border-radius:5px;}}
.wtag.combined{{color:var(--good);background:var(--good-bg);}} .wtag.flushed{{color:var(--flush);background:var(--flush-bg);}}
.wtag.subzero{{color:var(--sub);background:var(--sub-bg);}} .wtag.pallet{{color:var(--pallet);background:var(--pallet-bg);}}
.wpoll{{font-size:11.5px;color:var(--dim);}}
.wr{{font-size:12.5px;color:var(--ink-2);font-variant-numeric:tabular-nums;}} .wr b{{color:var(--navy);}}
.wblurb{{font-size:11.5px;color:var(--dim);padding:0 16px 10px;border-bottom:1px solid var(--line-2);}}
.rt{{display:inline-block;font-size:10.5px;font-weight:600;color:var(--ink-2);background:var(--line-2);border-radius:4px;padding:1px 6px;margin:0 2px;}}
.wbody{{display:grid;grid-template-columns:1fr 1fr;gap:0;}}
@media (max-width:720px){{.wbody{{grid-template-columns:1fr;}}}}
.col{{padding:12px 16px;min-width:0;}} .col+.col{{border-left:1px solid var(--line-2);}}
@media (max-width:720px){{.col+.col{{border-left:none;border-top:1px solid var(--line-2);}}}}
.ct{{font-size:10.5px;text-transform:uppercase;letter-spacing:.06em;font-weight:700;color:var(--accent);margin-bottom:8px;}}
table{{border-collapse:collapse;width:100%;font-size:12.5px;}}
th{{text-align:left;font-size:10px;text-transform:uppercase;letter-spacing:.04em;color:var(--dim);font-weight:700;padding:3px 8px 5px;border-bottom:1px solid var(--line);}}
td{{padding:4px 8px;border-bottom:1px solid var(--line-2);vertical-align:top;}}
td.q,th:last-child{{text-align:right;font-variant-numeric:tabular-nums;}}
td.ref,td.sku{{font-family:var(--mono);font-size:11.5px;color:var(--navy);white-space:nowrap;}}
td.drv{{font-weight:600;color:var(--ink);}} td.cons,td.nm{{color:var(--ink-2);}}
.tag{{font-size:9px;font-weight:800;padding:1px 4px;border-radius:3px;letter-spacing:.03em;}}
.tag.bench{{color:var(--flush);background:var(--flush-bg);}}
footer{{margin-top:30px;font-size:12.5px;color:var(--dim);border-top:1px solid var(--line);padding-top:16px;}}
footer b{{color:var(--ink-2);}}
</style>
<div class="wrap">
  <div class="eyebrow">Go Cold · Forage · combined wave sheets</div>
  <h1>{e(dow)} — batch picks by driver</h1>
  <p class="lede">Undersized orders from every run are pooled and packed into <b>batch waves of up to
  one pallet</b> — a busy run fills whole waves, quiet runs share one. Each wave is <b>one pick</b>;
  the driver-allocation column sorts every order to its run afterwards. <b>SubZero</b> releases every
  poll on its own; orders ≥ {PALLET_TRIGGER:g} pallet <b>split off as pallet jobs</b> that pick their own pallet. Orders needing repack are flagged
  <span class="tag bench">BENCH</span>.</p>
  <div class="tot">
    <div class="drop"><b>{len(waves)}</b>waves total</div>
    <div><b>{n_comb}</b>combined batches</div>
    <div><b>{sum(1 for w in waves if w['reason']=='subzero')}</b>SubZero</div>
    <div><b>{sum(1 for w in waves if w['reason']=='pallet')}</b>pallet jobs</div>
    <div><b>{len(orders)}</b>orders</div>
  </div>
  {poll_sections}
  <footer><b>Model.</b> Read-only replay of {e(DAY)} through <code>plan_waves(combine_zones=True)</code>;
  order arrival = its CartonCloud create time (Melbourne). Batch pick list is the SKU roll-up across the
  wave's orders (bin locations attach live from SOH at pick time). Run aliases match the live engine
  (REG → SubZero, SURF COAST folded). No writes to CC.</footer>
</div>
"""
out = SP / "combined_sheets.html"
out.write_text(HTML)
print("wrote", out, len(HTML), "bytes")
