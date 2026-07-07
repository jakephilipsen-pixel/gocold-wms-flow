"""Render one day's wave split (orders + consolidated pick lists) to HTML."""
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

DAY = sys.argv[1] if len(sys.argv) > 1 else "2026-06-17"
FORAGE = "The Forage Company"   # exact — NOT "...Brands"
from dispatch.run_alias import DEFAULT_ALIASES, canonicalise_run
def canon_run(run):
    return canonicalise_run(run, DEFAULT_ALIASES)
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
po["predicted_run"] = [canon_run(model.by_address.get(k)[0].run) if model.by_address.get(k) else "no_run" for k in po["akey"]]
po["dispatch_flag"] = "stable"
cp = split_classify(m, rules, address_profile=prof).per_order
STREAM = {"2_wave_bypass": "wave", "1_pallet_pick": "pallet", "0_unclassified": "unclassified"}
cp["strm"] = cp["stream"].map(STREAM)
lines = dl.merge(cp[["so_id", "run_group", "strm"]], on="so_id", how="left")

waves = []
for (rg, strm), g in cp.groupby(["run_group", "strm"]):
    gl = lines[(lines["run_group"] == rg) & (lines["strm"] == strm)]
    picks = (gl.groupby(["product_code", "product_name"], dropna=False)
             .agg(qty=("quantity", "sum"), n=("so_id", "nunique")).reset_index()
             .sort_values("qty", ascending=False))
    ords = (gl.groupby("so_id").agg(ref=("so_ref", "first"), cons=("delivery_company", "first"),
                                    sub=("delivery_suburb", "first"),
                                    units=("quantity", "sum"), nlines=("product_code", "nunique"))
            .reset_index().sort_values("units", ascending=False))
    waves.append({"rg": str(rg), "strm": strm, "n_orders": len(ords),
                  "units": int(gl["quantity"].sum()), "n_sku": int(gl["product_code"].nunique()),
                  "orders": ords, "picks": picks})
waves.sort(key=lambda w: -w["units"])
n_orders = cp["so_id"].nunique()
tot_units = int(lines["quantity"].sum())


def pick_table(picks):
    rows = []
    for r in picks.itertuples(index=False):
        multi = f'<span class="mult">×{r.n} orders</span>' if r.n > 1 else ''
        rows.append(f'<tr><td class="mono">{e(str(r.product_code))}</td>'
                    f'<td>{e(str(r.product_name)[:44])}</td>'
                    f'<td class="num"><b>{int(r.qty)}</b></td><td>{multi}</td></tr>')
    return "\n".join(rows)


def order_chips(ords):
    out = []
    for r in ords.itertuples(index=False):
        out.append(f'<span class="oc"><b>{e(str(r.ref)[:24])}</b> '
                   f'{e(str(r.cons)[:26])}<span class="ou">{int(r.units)}u · {int(r.nlines)} lines</span></span>')
    return "".join(out)


def wave_block(w):
    tag = "pallet" if w["strm"] == "pallet" else ("unclass" if w["strm"] == "unclassified" else "wave")
    return f"""<details{' open' if w is waves[0] else ''}>
      <summary>
        <span class="rg">{e(w['rg'])}</span>
        <span class="tag {tag}">{e(w['strm'])}</span>
        <span class="meta">{w['n_orders']} order{'s' if w['n_orders']!=1 else ''} · {w['n_sku']} SKUs · <b>{w['units']:,}</b> units</span>
      </summary>
      <div class="body">
        <div class="ords-label">Orders in this wave</div>
        <div class="ords">{order_chips(w['orders'])}</div>
        <div class="pick-label">Consolidated pick list <span class="pl-sub">— pick once, splits across the orders above</span></div>
        <div class="scroll"><table class="pick">
          <thead><tr><th>SKU</th><th>Product</th><th class="num">Pick qty</th><th>Serves</th></tr></thead>
          <tbody>{pick_table(w['picks'])}</tbody></table></div>
      </div>
    </details>"""


import datetime
dow = datetime.date.fromisoformat(DAY).strftime("%A %-d %B %Y")

HTML = f"""<title>Day split — {e(DAY)} — Go Cold</title>
<style>
:root {{
  --bg:#f4f7f9; --panel:#ffffff; --ink:#0f2740; --ink-2:#3f5a72; --dim:#7d93a6;
  --line:#e2e9f0; --line-2:#eef3f7; --navy:#003366; --accent:#0096cc;
  --wave:#0076a8; --wave-bg:#e6f2f9; --pallet:#7a6ad6; --pallet-bg:#efecfb; --unclass:#c47f0a; --unclass-bg:#fbf0dc;
  --mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace; --sans:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
}}
@media (prefers-color-scheme:dark){{:root{{
  --bg:#0a1622; --panel:#0f2033; --ink:#e6eef6; --ink-2:#a7bcce; --dim:#6f869a;
  --line:#1c3247; --line-2:#16283a; --navy:#7fc4e8; --accent:#39b6e6;
  --wave:#5bb8e0; --wave-bg:#0e2a3d; --pallet:#a99bf0; --pallet-bg:#241f3d; --unclass:#e6b45a; --unclass-bg:#3a2e12;
}}}}
:root[data-theme="light"]{{--bg:#f4f7f9;--panel:#fff;--ink:#0f2740;--ink-2:#3f5a72;--dim:#7d93a6;--line:#e2e9f0;--line-2:#eef3f7;--navy:#003366;--accent:#0096cc;--wave:#0076a8;--wave-bg:#e6f2f9;--pallet:#7a6ad6;--pallet-bg:#efecfb;--unclass:#c47f0a;--unclass-bg:#fbf0dc;}}
:root[data-theme="dark"]{{--bg:#0a1622;--panel:#0f2033;--ink:#e6eef6;--ink-2:#a7bcce;--dim:#6f869a;--line:#1c3247;--line-2:#16283a;--navy:#7fc4e8;--accent:#39b6e6;--wave:#5bb8e0;--wave-bg:#0e2a3d;--pallet:#a99bf0;--pallet-bg:#241f3d;--unclass:#e6b45a;--unclass-bg:#3a2e12;}}
*{{box-sizing:border-box;}}
body{{margin:0;background:var(--bg);color:var(--ink);font-family:var(--sans);line-height:1.5;-webkit-font-smoothing:antialiased;}}
.wrap{{max-width:940px;margin:0 auto;padding:clamp(20px,4vw,48px) clamp(14px,4vw,28px) 72px;}}
.eyebrow{{font-size:12px;letter-spacing:.14em;text-transform:uppercase;color:var(--wave);font-weight:600;}}
h1{{font-size:clamp(24px,4vw,34px);margin:10px 0 6px;letter-spacing:-.02em;color:var(--navy);font-weight:800;text-wrap:balance;}}
.lede{{font-size:15px;color:var(--ink-2);margin:0 0 4px;max-width:66ch;}}
.lede b{{color:var(--ink);}}
.tot{{display:flex;flex-wrap:wrap;gap:8px 22px;margin:18px 0 8px;padding:14px 18px;background:var(--panel);border:1px solid var(--line);border-radius:12px;}}
.tot div{{font-size:13px;color:var(--dim);}} .tot b{{display:block;font-size:22px;color:var(--navy);font-weight:800;font-variant-numeric:tabular-nums;letter-spacing:-.01em;}}
.hint{{font-size:12.5px;color:var(--dim);margin:2px 0 20px;}}
details{{background:var(--panel);border:1px solid var(--line);border-radius:12px;margin-bottom:9px;overflow:hidden;}}
details[open]{{border-color:var(--wave);}}
summary{{list-style:none;cursor:pointer;display:flex;align-items:center;gap:11px;padding:13px 16px;user-select:none;}}
summary::-webkit-details-marker{{display:none;}}
summary::before{{content:"";width:7px;height:7px;border-right:2px solid var(--dim);border-bottom:2px solid var(--dim);transform:rotate(-45deg);transition:transform .15s;flex:none;margin-right:1px;}}
details[open] summary::before{{transform:rotate(45deg);}}
summary:hover{{background:var(--line-2);}}
.rg{{font-weight:700;font-size:15px;color:var(--ink);}}
.tag{{font-size:11px;font-weight:600;padding:2px 9px;border-radius:999px;text-transform:uppercase;letter-spacing:.03em;}}
.tag.wave{{color:var(--wave);background:var(--wave-bg);}} .tag.pallet{{color:var(--pallet);background:var(--pallet-bg);}} .tag.unclass{{color:var(--unclass);background:var(--unclass-bg);}}
.meta{{margin-left:auto;font-size:13px;color:var(--dim);font-variant-numeric:tabular-nums;white-space:nowrap;}} .meta b{{color:var(--ink);}}
.body{{padding:4px 16px 18px;border-top:1px solid var(--line-2);}}
.ords-label,.pick-label{{font-size:11px;text-transform:uppercase;letter-spacing:.07em;color:var(--dim);font-weight:600;margin:14px 0 8px;}}
.pl-sub{{text-transform:none;letter-spacing:0;font-weight:400;}}
.ords{{display:flex;flex-wrap:wrap;gap:7px;}}
.oc{{font-size:12px;background:var(--line-2);border:1px solid var(--line);border-radius:8px;padding:5px 9px;color:var(--ink-2);}}
.oc b{{color:var(--ink);font-family:var(--mono);font-size:11.5px;}}
.ou{{display:block;color:var(--dim);font-size:11px;font-variant-numeric:tabular-nums;}}
.scroll{{overflow-x:auto;border:1px solid var(--line);border-radius:10px;}}
table.pick{{width:100%;border-collapse:collapse;font-size:13px;}}
.pick th{{text-align:left;font-size:10.5px;letter-spacing:.06em;text-transform:uppercase;color:var(--dim);font-weight:600;padding:8px 12px;background:var(--line-2);border-bottom:1px solid var(--line);white-space:nowrap;}}
.pick td{{padding:6px 12px;border-bottom:1px solid var(--line-2);}}
.pick tbody tr:last-child td{{border-bottom:0;}}
.pick .num{{text-align:right;font-variant-numeric:tabular-nums;}}
.mono{{font-family:var(--mono);font-size:12px;}}
.mult{{font-size:11px;color:var(--accent);background:var(--wave-bg);padding:1px 7px;border-radius:6px;font-variant-numeric:tabular-nums;}}
footer{{margin-top:34px;font-size:12.5px;color:var(--dim);border-top:1px solid var(--line);padding-top:16px;}}
footer b{{color:var(--ink-2);}}
</style>
<div class="wrap">
  <div class="eyebrow">Go Cold · Forage · wave split</div>
  <h1>{e(dow)} — how the day splits</h1>
  <p class="lede">Every Forage order that came in, run through the engine and grouped into <b>waves</b>.
  Each wave below expands to show the shops in it and the <b>one consolidated pick list</b> a picker walks —
  same SKU across several orders is picked once.</p>
  <div class="tot">
    <div><b>{n_orders}</b>orders</div>
    <div><b>{len(waves)}</b>waves</div>
    <div><b>{tot_units:,}</b>units to pick</div>
    <div><b>{sum(1 for w in waves if w['strm']=='pallet')}</b>pallet jobs</div>
  </div>
  <p class="hint">Grouped by delivery run × pick stream. Tap a wave to open it. Sorted by size.</p>
  {"".join(wave_block(w) for w in waves)}
  <footer><b>What you're seeing.</b> A read-only replay of a real trading day (dims from the CartonCloud
  product-master, runs predicted from history up to 15 Jun). No live stock locations here, so this shows the
  <b>split and the pick contents</b>, not the walk-ordered shelf sequence — that comes from live SOH on the day.</footer>
</div>
"""
out = SP / "daysplit.html"
out.write_text(HTML)
print("wrote", out, len(HTML), "bytes |", n_orders, "orders,", len(waves), "waves,", tot_units, "units")
