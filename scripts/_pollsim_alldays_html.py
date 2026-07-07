"""Replay EVERY cached day (16-19 + 23-26 Jun) through the wave release engine
and render one combined poll-by-poll report. Same rules as _pollsim_html.py:
undersized runs accumulate to 0.81 pallet or wait; pallet jobs release on their
own; SubZero is exempt from the hold and releases every poll."""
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

FORAGE = "The Forage Company"
POLLS = ["09:10", "10:10", "11:10", "12:10", "13:10"]
MIN_PALLET = 0.81
NO_ACCUM = {"SUB ZERO"}
SP = Path("/tmp/claude-1000/-home-pop-os-wms-project-gocold-wms-gocold-wms-flow/"
          "f8092d68-58d0-43c7-8df5-4b442988700e/scratchpad")
e = html.escape

# day -> cached order file
FILES = {d: "orders_1619" for d in ("2026-06-16", "2026-06-17", "2026-06-18", "2026-06-19")}
FILES.update({d: "orders_2326" for d in ("2026-06-23", "2026-06-24", "2026-06-25", "2026-06-26")})
DAYS = sorted(FILES)

# ---- day-independent inputs, loaded once ----
dims = load_cc_dims(REPO / "data/dims/product-master.xlsx")
dims["pickbench"] = dims["pickbench"].fillna(False)
rules = load_consignee_rules(None)
model = load_model(REPO / "data/dispatch/run_history.parquet")
fm = pd.read_parquet(REPO / "data/raw/so_lines_20260510_221318.parquet")
fm = fm[fm["customer_name"].fillna("").str.strip() == FORAGE]
prof = build_address_size_profile(
    compute_order_metrics(wr._build_snapshot(fm, REPO / "data/raw"), dims).per_order)

# cache the two parquets, filtered to Forage / no-adjustment, with a pack-day col
_cache: dict[str, pd.DataFrame] = {}
def day_lines(day: str) -> pd.DataFrame:
    key = FILES[day]
    if key not in _cache:
        o = pd.read_parquet(REPO / f"data/backtest/{key}.parquet")
        o = o[o["customer_name"].fillna("").str.strip() == FORAGE]
        o = o[~o["so_ref"].astype(str).str.contains("adjustment", case=False, na=False)]
        o["_pday"] = pd.to_datetime(o["ts_packed"], errors="coerce", utc=True).dt.strftime("%Y-%m-%d")
        _cache[key] = o
    o = _cache[key]
    return o[o["_pday"] == day].copy()


def classify_day(day: str) -> list[dict]:
    dl = day_lines(day)
    if dl.empty:
        return []
    m = compute_order_metrics(wr._build_snapshot(dl, REPO / "data/raw"), dims)
    po = m.per_order
    po["akey"] = [order_address_key(r.delivery_suburb, r.delivery_state, r.delivery_postcode)
                  for r in po.itertuples(index=False)]
    po["predicted_run"] = [canonicalise_run(model.by_address.get(k)[0].run, DEFAULT_ALIASES)
                           if model.by_address.get(k) else "no_run" for k in po["akey"]]
    po["dispatch_flag"] = "stable"
    cp = split_classify(m, rules, address_profile=prof).per_order
    created = pd.to_datetime(
        dl.drop_duplicates("so_id").set_index("so_id")["ts_created"],
        errors="coerce", utc=True).dt.tz_convert("Australia/Melbourne")
    out = []
    for r in cp.itertuples(index=False):
        out.append({"so_id": r.so_id, "run": str(r.run_group), "stream": str(r.stream),
                    "pf": 0.0 if pd.isna(r.pallet_fraction) else float(r.pallet_fraction),
                    "ref": str(r.so_ref), "created": created.get(r.so_id)})
    return out


def simulate(day: str, orders: list[dict]) -> dict:
    poll_dt = [pd.Timestamp(f"{day} {t}", tz="Australia/Melbourne") for t in POLLS]
    held: dict[str, list] = {}
    arrived: set = set()
    timeline = []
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
                    poll_pallet.setdefault(od["run"], []).append(od)
                elif od["run"] in NO_ACCUM:
                    poll_subzero.setdefault(od["run"], []).append(od)
                else:
                    held.setdefault(od["run"], []).append(od)
        for run, pjs in poll_pallet.items():
            waves.append({"run": run, "n": len(pjs), "pallets": round(sum(x["pf"] for x in pjs), 2), "reason": "pallet"})
        for run, szs in poll_subzero.items():
            waves.append({"run": run, "n": len(szs), "pallets": round(sum(x["pf"] for x in szs), 2), "reason": "subzero"})
        for run in list(held):
            pool = sorted(held[run], key=lambda x: (x["created"] is None, x["created"]))
            acc = 0.0; batch: list = []
            for od in pool:
                batch.append(od); acc += od["pf"]
                if acc >= MIN_PALLET:
                    waves.append({"run": run, "n": len(batch), "pallets": round(acc, 2), "reason": "filled"})
                    batch, acc = [], 0.0
            if batch and final:
                waves.append({"run": run, "n": len(batch), "pallets": round(acc, 2), "reason": "flushed"})
                held[run] = []
            else:
                held[run] = batch
        held_now = sorted(({"run": r, "n": len(p), "fill": round(sum(x["pf"] for x in p), 2)}
                           for r, p in held.items() if p), key=lambda x: -x["fill"])
        timeline.append({"time": POLLS[i], "final": final, "arrived": len(arrived),
                         "waves": sorted(waves, key=lambda w: -w["pallets"]), "held": held_now})
    cnt = lambda reason: sum(1 for t in timeline for w in t["waves"] if w["reason"] == reason)
    return {"day": day, "n_orders": len(orders), "timeline": timeline,
            "n_waves": sum(len(t["waves"]) for t in timeline),
            "n_pallet": cnt("pallet"), "n_subzero": cnt("subzero"),
            "n_filled": cnt("filled"), "n_flushed": cnt("flushed")}


results = []
for day in DAYS:
    orders = classify_day(day)
    r = simulate(day, orders)
    results.append(r)
    print(f"{day}: orders={r['n_orders']:3d} waves={r['n_waves']:2d} "
          f"pallet={r['n_pallet']} subzero={r['n_subzero']} "
          f"filled={r['n_filled']} flushed={r['n_flushed']}")


# ---------------- render ----------------
def wave_chip(w):
    cls = {"filled": "filled", "flushed": "flushed", "pallet": "pallet", "subzero": "subzero"}[w["reason"]]
    return (f'<span class="wv {cls}"><b>{e(w["run"])}</b>'
            f'<span class="wm">{w["n"]} order{"s" if w["n"]!=1 else ""} · {w["pallets"]:g} pallet{"s" if w["pallets"]>=2 else ""}</span></span>')


def held_chip(h):
    pct = min(h["fill"] / MIN_PALLET, 1.0) * 100
    return (f'<span class="hd"><span class="hbar"><span class="hfill" style="width:{pct:.0f}%"></span></span>'
            f'<b>{e(h["run"])}</b><span class="hm">{h["fill"]:g} / 0.81 · {h["n"]}</span></span>')


def poll_block(t):
    rel = "".join(wave_chip(w) for w in t["waves"]) or '<span class="none">— nothing released —</span>'
    hld = "".join(held_chip(h) for h in t["held"]) or '<span class="none">— none waiting —</span>'
    flush = ' · final poll: sweep everything left' if t["final"] else ''
    n_rel = sum(w["n"] for w in t["waves"])
    return f"""<section class="poll{' final' if t['final'] else ''}">
      <div class="ptime"><span class="pt">{e(t['time'])}</span><span class="pmeta">{t['arrived']} in / {n_rel} released{flush}</span></div>
      <div class="pbody">
        <div class="grp"><div class="glabel rel">Released</div><div class="chips">{rel}</div></div>
        <div class="grp"><div class="glabel hold">Held for next poll</div><div class="chips">{hld}</div></div>
      </div>
    </section>"""


def day_section(r):
    dow = datetime.date.fromisoformat(r["day"]).strftime("%A %-d %B")
    polls = "".join(poll_block(t) for t in r["timeline"])
    return f"""<details class="day">
      <summary><span class="dname">{e(dow)}</span>
        <span class="dstat">{r['n_orders']} orders · {r['n_waves']} waves ·
        <span class="k pallet">{r['n_pallet']} pallet</span>
        <span class="k subzero">{r['n_subzero']} SubZero</span>
        <span class="k filled">{r['n_filled']} filled</span>
        <span class="k flushed">{r['n_flushed']} swept</span></span></summary>
      <div class="tl">{polls}</div>
    </details>"""


rows = "".join(
    f"""<tr><td class="d">{e(datetime.date.fromisoformat(r['day']).strftime('%a %-d %b'))}</td>
    <td>{r['n_orders']}</td><td>{r['n_waves']}</td>
    <td class="pallet">{r['n_pallet']}</td><td class="subzero">{r['n_subzero']}</td>
    <td class="filled">{r['n_filled']}</td><td class="flushed">{r['n_flushed']}</td></tr>"""
    for r in results)
tot = {k: sum(r[k] for r in results) for k in ("n_orders", "n_waves", "n_pallet", "n_subzero", "n_filled", "n_flushed")}
trow = (f"""<tr class="tot"><td class="d">8 days</td><td>{tot['n_orders']}</td><td>{tot['n_waves']}</td>
    <td class="pallet">{tot['n_pallet']}</td><td class="subzero">{tot['n_subzero']}</td>
    <td class="filled">{tot['n_filled']}</td><td class="flushed">{tot['n_flushed']}</td></tr>""")

sections = "".join(day_section(r) for r in results)

HTML = f"""<title>Wave release — all cached days — Go Cold</title>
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
.wrap{{max-width:960px;margin:0 auto;padding:clamp(20px,4vw,48px) clamp(14px,4vw,28px) 72px;}}
.eyebrow{{font-size:12px;letter-spacing:.14em;text-transform:uppercase;color:var(--hold);font-weight:600;}}
h1{{font-size:clamp(24px,4vw,34px);margin:10px 0 6px;letter-spacing:-.02em;color:var(--navy);font-weight:800;text-wrap:balance;}}
.lede{{font-size:15px;color:var(--ink-2);margin:0 0 22px;max-width:70ch;}} .lede b{{color:var(--ink);}}
.tbl-wrap{{overflow-x:auto;margin-bottom:30px;}}
table{{border-collapse:collapse;width:100%;font-size:13.5px;background:var(--panel);border:1px solid var(--line);border-radius:12px;overflow:hidden;}}
th,td{{padding:9px 12px;text-align:right;font-variant-numeric:tabular-nums;border-bottom:1px solid var(--line-2);}}
th:first-child,td.d{{text-align:left;font-weight:600;color:var(--ink);}}
thead th{{background:var(--line-2);color:var(--ink-2);font-size:11px;text-transform:uppercase;letter-spacing:.05em;position:sticky;top:0;}}
tr.tot td{{border-top:2px solid var(--line);font-weight:800;background:var(--line-2);}}
td.pallet{{color:var(--pallet);font-weight:700;}} td.subzero{{color:var(--sub);font-weight:700;}}
td.filled{{color:var(--good);font-weight:700;}} td.flushed{{color:var(--flush);font-weight:700;}}
details.day{{background:var(--panel);border:1px solid var(--line);border-radius:12px;margin-bottom:12px;overflow:hidden;}}
details.day[open]{{border-color:var(--accent);}}
summary{{cursor:pointer;padding:14px 18px;display:flex;flex-wrap:wrap;align-items:baseline;gap:8px 16px;list-style:none;}}
summary::-webkit-details-marker{{display:none;}}
summary::before{{content:"▸";color:var(--accent);font-weight:700;margin-right:2px;}}
details[open] summary::before{{content:"▾";}}
.dname{{font-size:16px;font-weight:800;color:var(--navy);}}
.dstat{{font-size:12.5px;color:var(--dim);font-variant-numeric:tabular-nums;}}
.k{{font-weight:700;padding:1px 6px;border-radius:5px;margin-left:2px;}}
.k.pallet{{color:var(--pallet);background:var(--pallet-bg);}} .k.subzero{{color:var(--sub);background:var(--sub-bg);}}
.k.filled{{color:var(--good);background:var(--good-bg);}} .k.flushed{{color:var(--flush);background:var(--flush-bg);}}
.tl{{padding:6px 18px 18px;border-top:1px solid var(--line-2);}}
.poll{{margin:14px 0;}}
.ptime{{display:flex;align-items:baseline;gap:12px;margin-bottom:8px;}}
.pt{{font-size:16px;font-weight:800;font-family:var(--mono);color:var(--navy);font-variant-numeric:tabular-nums;}}
.pmeta{{font-size:12px;color:var(--dim);}}
.pbody{{display:grid;gap:10px;background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:12px 14px;}}
.poll.final .pbody{{border-color:var(--flush);}}
.glabel{{font-size:10px;text-transform:uppercase;letter-spacing:.07em;font-weight:700;margin-bottom:6px;}}
.glabel.rel{{color:var(--good);}} .glabel.hold{{color:var(--hold);}}
.chips{{display:flex;flex-wrap:wrap;gap:6px;}}
.wv{{display:inline-flex;flex-direction:column;font-size:12px;padding:4px 9px;border-radius:8px;border:1px solid transparent;}}
.wv.filled{{background:var(--good-bg);border-color:var(--good);}} .wv.filled b{{color:var(--good);}}
.wv.flushed{{background:var(--flush-bg);border-color:var(--flush);}} .wv.flushed b{{color:var(--flush);}}
.wv.pallet{{background:var(--pallet-bg);border-color:var(--pallet);}} .wv.pallet b{{color:var(--pallet);}}
.wv.subzero{{background:var(--sub-bg);border-color:var(--sub);}} .wv.subzero b{{color:var(--sub);}}
.wm{{font-size:10.5px;color:var(--ink-2);font-variant-numeric:tabular-nums;}}
.hd{{display:inline-flex;flex-direction:column;font-size:12px;padding:4px 9px;border-radius:8px;background:var(--hold-bg);min-width:116px;}}
.hd b{{color:var(--hold);}} .hm{{font-size:10.5px;color:var(--ink-2);font-variant-numeric:tabular-nums;}}
.hbar{{height:4px;background:var(--track);border-radius:3px;overflow:hidden;margin-bottom:4px;}}
.hfill{{display:block;height:100%;background:var(--hold);}}
.none{{font-size:12px;color:var(--dim);font-style:italic;}}
footer{{margin-top:30px;font-size:12.5px;color:var(--dim);border-top:1px solid var(--line);padding-top:16px;}}
footer b{{color:var(--ink-2);}}
.legend{{display:flex;flex-wrap:wrap;gap:6px;margin:0 0 22px;}}
</style>
<div class="wrap">
  <div class="eyebrow">Go Cold · Forage · release simulation</div>
  <h1>Wave release — all cached days</h1>
  <p class="lede">Every cached day (Tue–Fri, 16–19 &amp; 23–26 June) replayed through the wave engine,
  polling <b>09:10 → 13:10</b>. Undersized runs accumulate to <b>0.81 pallet</b> or wait; pallet jobs
  release on their own; <b>SubZero</b> is exempt from the hold and goes out every poll. The <b>13:10</b>
  poll sweeps whatever's left. Expand a day for its poll-by-poll detail.</p>
  <div class="legend">
    <span class="wv pallet"><b>pallet</b><span class="wm">≥ 0.31 pallet, own wave</span></span>
    <span class="wv subzero"><b>SubZero</b><span class="wm">exempt · every poll</span></span>
    <span class="wv filled"><b>filled</b><span class="wm">run hit 0.81, early</span></span>
    <span class="wv flushed"><b>swept</b><span class="wm">13:10 cutoff</span></span>
  </div>
  <div class="tbl-wrap">
    <table>
      <thead><tr><th>Day</th><th>Orders</th><th>Waves</th><th>Pallet</th><th>SubZero</th><th>Filled early</th><th>Swept 13:10</th></tr></thead>
      <tbody>{rows}{trow}</tbody>
    </table>
  </div>
  {sections}
  <footer><b>Model.</b> Read-only replay from cached CartonCloud pulls; order arrival = its CC create
  time (Melbourne). Classification, run aliases (REG → SubZero, SURF COAST folded) and dims (product-master
  cube) are exactly the live engine's. No writes to CC.</footer>
</div>
"""
out = SP / "pollsim_alldays.html"
out.write_text(HTML)
print("wrote", out, len(HTML), "bytes")
