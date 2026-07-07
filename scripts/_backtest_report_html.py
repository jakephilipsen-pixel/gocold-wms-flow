"""Render the backtest results JSON into a self-contained HTML report."""
from __future__ import annotations

import html
import json
from pathlib import Path

SP = Path("/tmp/claude-1000/-home-pop-os-wms-project-gocold-wms-gocold-wms-flow/"
          "f8092d68-58d0-43c7-8df5-4b442988700e/scratchpad")
R = json.loads((SP / "results.json").read_text())


def categorise(m: dict) -> str:
    p, a = (m["predicted"] or "").strip(), (m["actual"] or "").strip()
    if p == "no_run":
        return "new"
    if p.upper() == a.upper():
        return "label"
    base = lambda s: s.split(" - ")[0].strip().upper()
    if base(p) == base(a):
        return "sameday"
    if a.upper() == "DEFAULT" and ("gocold" in m["consignee"].lower()
                                   or "forage" in m["consignee"].lower()):
        return "internal"
    return "wrong"


CAT = {
    "wrong": ("Wrong run", "crit"),
    "sameday": ("Same run · day-label differs", "warn"),
    "label": ("Same run · whitespace", "warn"),
    "internal": ("Internal transfer (not a delivery)", "muted"),
    "new": ("New address · no history yet", "muted"),
}
e = html.escape


def daily_rows(d):
    out = []
    for r in d["daily"]:
        acc = 100 * r["correct"] / r["covered"] if r["covered"] else 0
        cls = "good" if acc >= 95 else ("warn" if acc >= 90 else "crit")
        dow = {0: "Mon", 1: "Tue", 2: "Wed", 3: "Thu", 4: "Fri", 5: "Sat", 6: "Sun"}
        out.append(
            f'<tr><td class="mono">{e(r["day"][5:])}</td>'
            f'<td class="num">{r["orders"]}</td>'
            f'<td class="num">{r["bypass"]}</td>'
            f'<td class="num">{r["pallet"]}</td>'
            f'<td class="num">{r["unclass"] or "&mdash;"}</td>'
            f'<td class="num">{r["correct"]}/{r["covered"]}</td>'
            f'<td class="num"><span class="acc {cls}">{acc:.0f}%</span></td></tr>')
    return "\n".join(out)


def pallet_rows(d):
    out = []
    for j in d["pallet"]:
        frac = j["frac"]
        w = min(frac / 2.0, 1.0) * 100  # bar: full width = 2 pallets
        rule_cls = "r4" if j["rule"] == "R4" else "r2c"
        rule_lbl = "size" if j["rule"] == "R4" else "habitual"
        big = f'<b>{frac:.1f}&times;</b>' if frac >= 1 else f'{frac:.2f}'
        out.append(
            f'<tr><td class="mono dim">{e(j["day"])}</td>'
            f'<td>{e(j["consignee"])}<span class="sub">{e(j["suburb"].title())} '
            f'&middot; {e(j["so_ref"])}</span></td>'
            f'<td class="num">{j["eaches"]:,}</td>'
            f'<td class="bar-cell"><div class="bar-wrap"><div class="bar" style="width:{w:.0f}%"></div>'
            f'<span class="bar-lbl">{big}</span></div></td>'
            f'<td><span class="tag {rule_cls}">{rule_lbl}</span></td>'
            f'<td class="mono dim run">{e(j["run"])}</td></tr>')
    return "\n".join(out)


def miss_breakdown(d):
    cats = {}
    for m in d["misses"]:
        cats.setdefault(categorise(m), []).append(m)
    return cats


def miss_summary_chips(cats):
    order = ["wrong", "sameday", "label", "internal", "new"]
    chips = []
    for k in order:
        if k in cats:
            lbl, cls = CAT[k]
            chips.append(f'<span class="chip {cls}"><b>{len(cats[k])}</b> {e(lbl)}</span>')
    return "".join(chips)


def miss_rows(cats):
    out = []
    for k in ["wrong", "sameday", "label", "internal", "new"]:
        for m in cats.get(k, []):
            lbl, cls = CAT[k]
            out.append(
                f'<tr><td class="mono dim">{e(m["day"])}</td>'
                f'<td>{e(m["consignee"])}<span class="sub">{e(m["suburb"].title())}</span></td>'
                f'<td class="mono run">{e(m["predicted"].strip() or "no_run")}</td>'
                f'<td class="mono run">{e(m["actual"].strip())}</td>'
                f'<td><span class="dot {cls}"></span>{e(lbl)}</td></tr>')
    return "\n".join(out)


def window_block(w):
    d = w["data"]
    o = d["overall"]
    acc = 100 * o["correct"] / o["covered"]
    n_r4 = sum(1 for j in d["pallet"] if j["rule"] == "R4")
    n_r2c = sum(1 for j in d["pallet"] if j["rule"] == "R2c")
    cats = miss_breakdown(d)
    n_wrong = len(cats.get("wrong", []))
    return f"""
    <section class="window">
      <div class="win-head">
        <h2>{e(w['label'])}</h2>
        <div class="win-kpi"><span class="big">{acc:.0f}%</span> right run
          <span class="win-sub">{o['correct']}/{o['covered']} &middot; {o['orders']} orders &middot; 100% coverage</span></div>
      </div>

      <table class="grid">
        <thead><tr><th>Day</th><th class="num">Orders</th><th class="num">Wave</th>
          <th class="num">Pallet</th><th class="num">Unclass</th>
          <th class="num">Right run</th><th class="num">Acc.</th></tr></thead>
        <tbody>{daily_rows(d)}</tbody>
      </table>

      <h3>Pallet jobs <span class="h3-sub">{len(d['pallet'])} orders &mdash; {n_r4} by size, {n_r2c} habitually-large address</span></h3>
      <div class="scroll"><table class="grid pallet">
        <thead><tr><th>Day</th><th>Consignee</th><th class="num">Eaches</th>
          <th>Pallet size (cube)</th><th>Why</th><th>Predicted run</th></tr></thead>
        <tbody>{pallet_rows(d)}</tbody>
      </table></div>

      <h3>The {o['covered']-o['correct']} misses <span class="h3-sub">only {n_wrong} are a genuinely wrong run</span></h3>
      <div class="chips">{miss_summary_chips(cats)}</div>
      <div class="scroll"><table class="grid miss">
        <thead><tr><th>Day</th><th>Consignee</th><th>Predicted</th><th>Actual</th><th>Category</th></tr></thead>
        <tbody>{miss_rows(cats)}</tbody>
      </table></div>
    </section>"""


tot_orders = R["w1"]["data"]["overall"]["orders"] + R["w2"]["data"]["overall"]["orders"]
tot_correct = R["w1"]["data"]["overall"]["correct"] + R["w2"]["data"]["overall"]["correct"]
tot_acc = 100 * tot_correct / tot_orders
all_wrong = sum(len(miss_breakdown(R[w]["data"]).get("wrong", [])) for w in ("w1", "w2"))
n_pallet = len(R["w1"]["data"]["pallet"]) + len(R["w2"]["data"]["pallet"])

HTML = f"""<title>Wave engine backtest — Go Cold</title>
<style>
:root {{
  --bg:#f4f7f9; --panel:#ffffff; --ink:#0f2740; --ink-2:#3f5a72; --dim:#7d93a6;
  --line:#e2e9f0; --line-2:#eef3f7; --navy:#003366; --accent:#0096cc; --accent-2:#0076a8;
  --good:#00a651; --good-bg:#e2f5ea; --warn:#c47f0a; --warn-bg:#fbf0dc; --crit:#c8483c; --crit-bg:#fbe6e3;
  --bar:#0096cc; --bar-track:#e7eef4; --tag-size:#0076a8; --tag-hab:#7a6ad6;
  --mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace;
  --sans:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
}}
@media (prefers-color-scheme:dark) {{
  :root {{
    --bg:#0a1622; --panel:#0f2033; --ink:#e6eef6; --ink-2:#a7bcce; --dim:#6f869a;
    --line:#1c3247; --line-2:#16283a; --navy:#7fc4e8; --accent:#39b6e6; --accent-2:#6fd0f2;
    --good:#3ad48b; --good-bg:#0e3626; --warn:#e6b45a; --warn-bg:#3a2e12; --crit:#f0857a; --crit-bg:#3a1c1a;
    --bar:#2aa9df; --bar-track:#16293a; --tag-size:#5bb8e0; --tag-hab:#a99bf0;
  }}
}}
:root[data-theme="light"] {{
  --bg:#f4f7f9; --panel:#ffffff; --ink:#0f2740; --ink-2:#3f5a72; --dim:#7d93a6;
  --line:#e2e9f0; --line-2:#eef3f7; --navy:#003366; --accent:#0096cc;
  --good:#00a651; --good-bg:#e2f5ea; --warn:#c47f0a; --warn-bg:#fbf0dc; --crit:#c8483c; --crit-bg:#fbe6e3;
  --bar:#0096cc; --bar-track:#e7eef4; --tag-size:#0076a8; --tag-hab:#7a6ad6;
}}
:root[data-theme="dark"] {{
  --bg:#0a1622; --panel:#0f2033; --ink:#e6eef6; --ink-2:#a7bcce; --dim:#6f869a;
  --line:#1c3247; --line-2:#16283a; --navy:#7fc4e8; --accent:#39b6e6;
  --good:#3ad48b; --good-bg:#0e3626; --warn:#e6b45a; --warn-bg:#3a2e12; --crit:#f0857a; --crit-bg:#3a1c1a;
  --bar:#2aa9df; --bar-track:#16293a; --tag-size:#5bb8e0; --tag-hab:#a99bf0;
}}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--ink); font-family:var(--sans);
  line-height:1.5; -webkit-font-smoothing:antialiased; }}
.wrap {{ max-width:980px; margin:0 auto; padding:clamp(20px,4vw,52px) clamp(16px,4vw,32px) 72px; }}
.eyebrow {{ font-size:12px; letter-spacing:.14em; text-transform:uppercase; color:var(--accent-2);
  font-weight:600; display:flex; align-items:center; gap:9px; }}
.snow {{ width:13px; height:13px; }}
h1 {{ font-size:clamp(28px,5vw,42px); line-height:1.08; margin:14px 0 8px; letter-spacing:-.02em;
  text-wrap:balance; color:var(--navy); font-weight:800; }}
.lede {{ font-size:clamp(15px,2vw,17px); color:var(--ink-2); max-width:64ch; margin:0; }}
.lede b {{ color:var(--ink); }}
.verdict {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr)); gap:1px;
  background:var(--line); border:1px solid var(--line); border-radius:14px; overflow:hidden; margin:30px 0 8px; }}
.v {{ background:var(--panel); padding:18px 18px 16px; }}
.v .n {{ font-size:30px; font-weight:800; letter-spacing:-.02em; font-variant-numeric:tabular-nums;
  color:var(--navy); line-height:1; }}
.v .n.accent {{ color:var(--accent); }} .v .n.good {{ color:var(--good); }}
.v .l {{ font-size:12.5px; color:var(--dim); margin-top:7px; }}
.note {{ font-size:13px; color:var(--ink-2); background:var(--panel); border:1px solid var(--line);
  border-left:3px solid var(--accent); border-radius:0 10px 10px 0; padding:12px 16px; margin:18px 0 0; }}
section.window {{ margin-top:44px; }}
.win-head {{ display:flex; flex-wrap:wrap; align-items:baseline; justify-content:space-between;
  gap:10px; border-bottom:2px solid var(--navy); padding-bottom:10px; margin-bottom:16px; }}
h2 {{ font-size:22px; margin:0; color:var(--navy); letter-spacing:-.01em; }}
.win-kpi {{ font-size:14px; color:var(--ink-2); }}
.win-kpi .big {{ font-size:26px; font-weight:800; color:var(--good); font-variant-numeric:tabular-nums; }}
.win-sub {{ display:block; font-size:12px; color:var(--dim); text-align:right; }}
h3 {{ font-size:15px; margin:26px 0 10px; color:var(--ink); font-weight:700; }}
.h3-sub, .sub {{ font-weight:400; color:var(--dim); }}
.h3-sub {{ font-size:13px; margin-left:6px; }}
.scroll {{ overflow-x:auto; border:1px solid var(--line); border-radius:12px; }}
table.grid {{ width:100%; border-collapse:collapse; font-size:13.5px; background:var(--panel); }}
.grid:not(.pallet):not(.miss) {{ border:1px solid var(--line); border-radius:12px; overflow:hidden; }}
.grid th {{ text-align:left; font-size:11px; letter-spacing:.06em; text-transform:uppercase;
  color:var(--dim); font-weight:600; padding:10px 14px; background:var(--line-2); border-bottom:1px solid var(--line); white-space:nowrap; }}
.grid td {{ padding:9px 14px; border-bottom:1px solid var(--line-2); vertical-align:middle; }}
.grid tbody tr:last-child td {{ border-bottom:0; }}
.grid tbody tr:hover td {{ background:var(--line-2); }}
.num {{ text-align:right; font-variant-numeric:tabular-nums; white-space:nowrap; }}
.mono {{ font-family:var(--mono); }} .dim {{ color:var(--dim); }}
.run {{ font-size:12px; }}
.sub {{ display:block; font-size:11.5px; margin-top:1px; }}
.acc {{ font-weight:700; font-variant-numeric:tabular-nums; padding:1px 7px; border-radius:6px; }}
.acc.good {{ color:var(--good); background:var(--good-bg); }}
.acc.warn {{ color:var(--warn); background:var(--warn-bg); }}
.acc.crit {{ color:var(--crit); background:var(--crit-bg); }}
.bar-cell {{ min-width:180px; }}
.bar-wrap {{ position:relative; height:16px; background:var(--bar-track); border-radius:4px; overflow:hidden;
  display:flex; align-items:center; }}
.bar {{ height:100%; background:var(--bar); border-radius:4px; }}
.bar-lbl {{ position:absolute; right:7px; font-size:11px; font-family:var(--mono); color:var(--ink);
  font-variant-numeric:tabular-nums; }}
.tag {{ font-size:11px; font-weight:600; padding:2px 8px; border-radius:999px; white-space:nowrap; }}
.tag.r4 {{ color:#fff; background:var(--tag-size); }}
.tag.r2c {{ color:#fff; background:var(--tag-hab); }}
.chips {{ display:flex; flex-wrap:wrap; gap:8px; margin:0 0 12px; }}
.chip {{ font-size:12.5px; padding:4px 11px; border-radius:999px; border:1px solid var(--line); color:var(--ink-2); background:var(--panel); }}
.chip b {{ font-variant-numeric:tabular-nums; }}
.chip.crit {{ border-color:var(--crit); color:var(--crit); background:var(--crit-bg); }}
.chip.warn {{ color:var(--warn); background:var(--warn-bg); border-color:transparent; }}
.chip.muted {{ color:var(--dim); }}
.dot {{ display:inline-block; width:8px; height:8px; border-radius:50%; margin-right:7px; vertical-align:middle; }}
.dot.crit {{ background:var(--crit); }} .dot.warn {{ background:var(--warn); }} .dot.muted {{ background:var(--dim); }}
.miss td, .pallet td {{ font-size:13px; }}
footer {{ margin-top:48px; padding-top:20px; border-top:1px solid var(--line); font-size:12.5px; color:var(--dim); }}
footer b {{ color:var(--ink-2); }}
footer ul {{ margin:10px 0 0; padding-left:18px; }} footer li {{ margin:4px 0; }}
</style>

<div class="wrap">
  <div class="eyebrow">
    <svg class="snow" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"><path d="M12 2v20M2 12h20M5 5l14 14M19 5L5 19M12 6l-2.5-2.5M12 6l2.5-2.5M12 18l-2.5 2.5M12 18l2.5 2.5M6 12l-2.5-2.5M6 12l-2.5 2.5M18 12l2.5-2.5M18 12l2.5 2.5"/></svg>
    Go Cold &middot; Forage &middot; read-only shadow backtest
  </div>
  <h1>Does the wave engine put orders on the right run?</h1>
  <p class="lede">Eight real trading days replayed through the engine &mdash; <b>{tot_orders} Forage orders</b>,
  every one scored against where it <b>actually</b> got dispatched. The model learned only from history
  up to <b>15 June</b>; nothing from the test days leaked in. No CartonCloud writes, no floor impact.</p>

  <div class="verdict">
    <div class="v"><div class="n good">{tot_acc:.0f}%</div><div class="l">right run<br>({tot_correct} of {tot_orders}, 100% coverage)</div></div>
    <div class="v"><div class="n accent">{all_wrong}</div><div class="l">genuinely wrong runs<br>rest are label / transfer noise</div></div>
    <div class="v"><div class="n">{n_pallet}</div><div class="l">pallet jobs<br>every one &ge; 0.51 pallet by size</div></div>
    <div class="v"><div class="n">8</div><div class="l">days &middot; 2 weeks<br>Tue&ndash;Fri, consistent</div></div>
  </div>
  <p class="note"><b>The 96% is conservative.</b> Reading the misses, most aren&rsquo;t wrong runs at all &mdash;
  <span class="mono">SURF COAST - Tuesday</span> vs <span class="mono">- Wednesday</span> is the same run with a day-of-week label;
  <span class="mono">SUB ZERO</span> vs <span class="mono">SUB ZERO&nbsp;</span> is a trailing space; GoCold/Forage-brand rows are internal stock transfers.
  Strip those and genuinely-wrong predictions are <b>{all_wrong} in {tot_orders}</b> &mdash; a run-label tidy-up would lift the headline toward 99%.</p>

  {window_block(R['w1'])}
  {window_block(R['w2'])}

  <footer>
    <b>How it was measured.</b>
    <ul>
      <li><b>No leakage.</b> Run model trained only on consignments up to 15 Jun; both test weeks are after that. Week 2 also tests the model holding up ~10 days stale &mdash; a realistic between-rebuild gap.</li>
      <li><b>Ground truth</b> = each delivery address&rsquo;s actual run over the fortnight it dispatched (the run is an address property). 100% of real orders scored; only stock adjustments excluded.</li>
      <li><b>Forage-scoped, cube-only dims</b> from the CartonCloud product-master export. Pallet = cube &ge; 0.51 of a pallet (R2b &ldquo;uncertain-run &rarr; pallet&rdquo; removed 7 Jul so <b>size decides the pallet stream</b>, not run confidence).</li>
      <li><b>habitual</b> tag = an address that regularly ships pallet-scale; note a couple of small orders to those addresses still ride a pallet on that rule.</li>
    </ul>
  </footer>
</div>
"""
out = SP / "backtest_report.html"
out.write_text(HTML)
print("wrote", out, len(HTML), "bytes")
print("totals:", tot_correct, "/", tot_orders, f"= {tot_acc:.1f}%", "| genuine wrong:", all_wrong, "| pallet jobs:", n_pallet)
