# Scheduled Wave-Manifest Console Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a self-running poll schedule and a one-click "Download waves" button to the wave pick console that hands staff a merged PDF of driver-sort cover sheets (one page per wave), read-only against CartonCloud.

**Architecture:** A FastAPI startup task fires one read-only poll at each scheduled time (09:10–13:10 Melbourne). A poll pulls open Forage orders, runs the existing `plan_waves(combine_zones=True)` engine, computes the *new* waves versus a per-day released set, renders them to a merged page-per-wave PDF, and records state. The dashboard shows the schedule and a Download button that greens (via HTMX auto-refresh) when waves are ready.

**Tech Stack:** Python 3.11, FastAPI + Jinja2 + HTMX (existing console), reportlab (existing PDF), pandas. No new dependencies.

## Global Constraints

- **Read-only against CartonCloud.** The only CC call in a poll is `_pull_open_orders` (open sale orders). No SOH, no writes. `CartonCloudClient` stays `write_enabled=False`.
- **Customer scope:** exactly `"The Forage Company"` (never `"…Brands"`).
- **Poll times:** `analysis.routing.WAVE_POLL_TIMES` = 09:10, 10:10, 11:10, 12:10, 13:10; timezone `Australia/Melbourne`. The 13:10 poll is the final flush (`hold_underfilled=False`); all earlier polls hold the sub-pallet remainder (`hold_underfilled=True`).
- **Wave engine:** reuse `analysis.plan_waves(combine_zones=True, run_group_col="run_group")` — do not reimplement grouping. Pallet trigger, SubZero exemption, and combine-cap are the engine's current defaults.
- **Sheet content:** wave name + order ref + run/driver + BENCH flag only. No SKU pick list. Header may show order/pallet/carton counts.
- **Go Cold palette (locked):** GREEN `#00C452`, BLUE `#0096CC`, DARK `#003366`, MID `#0076A8` — reuse `output.pdf_picksheet.THEME`.
- **Do not modify `run_wave_generation`** or the SOH pick-sheet path — this feature is additive.
- **State storage:** `data/processed/wave_manifests/<YYYY-MM-DD>/` (`state.json` + `poll_<HHMM>.pdf`).
- Australian English in copy. No agent loops — the scheduler is a fixed timed task.

---

### Task 1: Poll-time schedule math (`wave_schedule`)

**Files:**
- Create: `src/web/wave_schedule.py`
- Test: `tests/test_wave_schedule.py`

**Interfaces:**
- Consumes: `analysis.routing.WAVE_POLL_TIMES: tuple[time, ...]`
- Produces:
  - `MELBOURNE: ZoneInfo`
  - `poll_times() -> list[time]`
  - `poll_key(t: time) -> str` — e.g. `time(9,10)` → `"0910"`
  - `passed_polls(now: datetime) -> list[time]` — poll times whose datetime ≤ now (today, Melbourne)
  - `next_fire(now: datetime) -> tuple[time, float] | None` — next poll `time` and seconds until it, or `None` if all today's polls have passed
  - `is_final(t: time) -> bool` — `t` is the last poll of the day

- [ ] **Step 1: Write the failing test**

```python
# tests/test_wave_schedule.py
from datetime import datetime, time
from zoneinfo import ZoneInfo

from web import wave_schedule as ws

MEL = ZoneInfo("Australia/Melbourne")


def _at(h, m):
    return datetime(2026, 7, 8, h, m, tzinfo=MEL)


def test_poll_key_and_times():
    assert ws.poll_key(time(9, 10)) == "0910"
    assert ws.poll_times()[0] == time(9, 10)
    assert ws.is_final(ws.poll_times()[-1]) is True
    assert ws.is_final(time(9, 10)) is False


def test_passed_polls_midmorning():
    assert ws.passed_polls(_at(10, 15)) == [time(9, 10), time(10, 10)]


def test_next_fire_before_first():
    t, secs = ws.next_fire(_at(8, 0))
    assert t == time(9, 10)
    assert secs == 70 * 60  # 08:00 -> 09:10 is 70 minutes


def test_next_fire_after_last_is_none():
    assert ws.next_fire(_at(13, 30)) is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/test_wave_schedule.py -q`
Expected: FAIL (module `web.wave_schedule` not found).

- [ ] **Step 3: Write minimal implementation**

```python
# src/web/wave_schedule.py
"""Fixed poll-time math for the wave-manifest scheduler (Australia/Melbourne).

Pure and deterministic — ``now`` is always injected so nothing here reads the
clock; the scheduler in ``poll_service`` supplies the real time.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from analysis.routing import WAVE_POLL_TIMES

MELBOURNE = ZoneInfo("Australia/Melbourne")


def poll_times() -> list[time]:
    return list(WAVE_POLL_TIMES)


def poll_key(t: time) -> str:
    return f"{t.hour:02d}{t.minute:02d}"


def is_final(t: time) -> bool:
    return t == poll_times()[-1]


def _dt(now: datetime, t: time) -> datetime:
    local = now.astimezone(MELBOURNE)
    return local.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)


def passed_polls(now: datetime) -> list[time]:
    local = now.astimezone(MELBOURNE)
    return [t for t in poll_times() if _dt(local, t) <= local]


def next_fire(now: datetime) -> tuple[time, float] | None:
    local = now.astimezone(MELBOURNE)
    for t in poll_times():
        target = _dt(local, t)
        if target > local:
            return t, (target - local).total_seconds()
    return None
```

- [ ] **Step 4: Run test to verify it passes**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/test_wave_schedule.py -q`
Expected: PASS (4 passed).

- [ ] **Step 5: Commit**

```bash
git add src/web/wave_schedule.py tests/test_wave_schedule.py
git commit -m "feat(web): poll-time schedule math for wave-manifest polls"
```

---

### Task 2: Per-day released state (`released_state`)

**Files:**
- Create: `src/web/released_state.py`
- Test: `tests/test_released_state.py`

**Interfaces:**
- Produces:
  - `@dataclass PollRecord(poll: str, wave_ids: list[str], order_ids: list[str], pdf_path: str, n_waves: int, at: str)`
  - `@dataclass DayState(date: str, released: set[str], polls: list[PollRecord])` with `add_poll(rec: PollRecord) -> None` (appends and unions `order_ids` into `released`) and `latest() -> PollRecord | None`
  - `state_path(base: Path, date: str) -> Path` → `base/<date>/state.json`
  - `load(base: Path, date: str) -> DayState` (empty state if absent)
  - `save(base: Path, state: DayState) -> None`

- [ ] **Step 1: Write the failing test**

```python
# tests/test_released_state.py
from web import released_state as rs


def test_add_poll_unions_released_and_latest():
    st = rs.DayState(date="2026-07-08", released=set(), polls=[])
    st.add_poll(rs.PollRecord("0910", ["w1"], ["o1", "o2"], "/p/0910.pdf", 1, "t0"))
    st.add_poll(rs.PollRecord("1010", ["w2"], ["o3"], "/p/1010.pdf", 1, "t1"))
    assert st.released == {"o1", "o2", "o3"}
    assert st.latest().poll == "1010"


def test_round_trip(tmp_path):
    st = rs.DayState(date="2026-07-08", released={"o1"}, polls=[
        rs.PollRecord("0910", ["w1"], ["o1"], "/p/0910.pdf", 1, "t0")])
    rs.save(tmp_path, st)
    back = rs.load(tmp_path, "2026-07-08")
    assert back.released == {"o1"}
    assert back.polls[0].wave_ids == ["w1"]


def test_load_absent_is_empty(tmp_path):
    st = rs.load(tmp_path, "2026-07-08")
    assert st.released == set() and st.polls == [] and st.latest() is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/test_released_state.py -q`
Expected: FAIL (module not found).

- [ ] **Step 3: Write minimal implementation**

```python
# src/web/released_state.py
"""Per-day persistence of released order ids + poll PDFs.

Each poll re-pulls ALL open orders (we never write status back to CC), so
correctness of the "new waves only" delta comes from this per-day released set.
Survives a mid-day app restart; a new date starts a fresh state.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class PollRecord:
    poll: str
    wave_ids: list[str]
    order_ids: list[str]
    pdf_path: str
    n_waves: int
    at: str


@dataclass
class DayState:
    date: str
    released: set[str] = field(default_factory=set)
    polls: list[PollRecord] = field(default_factory=list)

    def add_poll(self, rec: PollRecord) -> None:
        self.polls.append(rec)
        self.released.update(rec.order_ids)

    def latest(self) -> PollRecord | None:
        return self.polls[-1] if self.polls else None


def state_path(base: Path, date: str) -> Path:
    return Path(base) / date / "state.json"


def load(base: Path, date: str) -> DayState:
    path = state_path(base, date)
    if not path.exists():
        return DayState(date=date)
    data = json.loads(path.read_text())
    return DayState(
        date=data["date"],
        released=set(data.get("released", [])),
        polls=[PollRecord(**p) for p in data.get("polls", [])],
    )


def save(base: Path, state: DayState) -> None:
    path = state_path(base, state.date)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "date": state.date,
        "released": sorted(state.released),
        "polls": [vars(p) for p in state.polls],
    }, indent=2))
```

- [ ] **Step 4: Run test to verify it passes**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/test_released_state.py -q`
Expected: PASS (3 passed).

- [ ] **Step 5: Commit**

```bash
git add src/web/released_state.py tests/test_released_state.py
git commit -m "feat(web): per-day released-order state for wave polls"
```

---

### Task 3: One poll → new waves (`wave_manifest`)

**Files:**
- Create: `src/web/wave_manifest.py`
- Test: `tests/test_wave_manifest.py`

**Interfaces:**
- Consumes: `analysis.plan_waves`, `analysis.routing.STREAM_BENCH`, `wave_runner` helpers (`_pull_open_orders`, `_get_flatten_fn`, `_build_snapshot`, `load_address_profile`, `_latest_file`), `analysis.cc_dims.load_cc_dims`, `analysis.split_policy.classify as split_classify`, `analysis.compute_velocity`, `analysis.apply_tags`, `analysis.run_full_pallet_analysis`, `analysis.compute_order_metrics`, `analysis.attach_dispatch_runs`, `analysis.load_dispatch_link`, `analysis.find_latest_dispatch_plan`, `analysis.load_consignee_rules`, `analysis.mlor.load_mlor_policy`
- Produces:
  - `@dataclass ManifestOrder(ref: str, driver: str, bench: bool, so_id: str)` — `ref`/`driver`/`bench` are display; `so_id` is the delta identity the released set is keyed on
  - `@dataclass ManifestWave(name: str, poll: str, run_summary: str, n_orders: int, pallets: float, cartons: int, orders: list[ManifestOrder])`
  - `waves_from_classification(classification, *, poll: str, final: bool, already_released: set[str]) -> list[ManifestWave]`
  - `classify_open_orders(settings: WaveRunSettings, client) -> StreamClassification`
  - `run_poll(settings, client, *, poll: str, final: bool, already_released: set[str]) -> list[ManifestWave]`

The new logic (delta + wave building) lives in `waves_from_classification` and is tested directly with a synthetic `StreamClassification` — the same pattern as `tests/test_plan_waves_immediate.py`. `classify_open_orders` mirrors `run_wave_generation` steps 3–5 (velocity → full_pallet → metrics → dispatch link → `split_classify` with an EMPTY `soh_by_expiry`, i.e. no SOH read) and is exercised only in the integration smoke.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_wave_manifest.py
import pandas as pd

from analysis.routing import (
    STREAM_BENCH, STREAM_BYPASS, STREAM_PALLET, StreamClassification)
from web import wave_manifest as wm


def _order(so_id, ref, stream, pf, run, cons="Acme"):
    return {"so_id": so_id, "so_ref": ref, "stream": stream,
            "total_cartons": pf * 60, "pallet_fraction": pf,
            "ts_packed": "2026-07-08T08:00:00+10:00", "run_group": run,
            "delivery_company": cons}


def _classification(rows):
    df = pd.DataFrame(rows)
    return StreamClassification(
        per_order=df, counts_by_stream=df["stream"].value_counts(),
        rule_hit_counts=pd.Series(dtype=int), threshold_used=0.31)


def test_combined_wave_carries_ref_driver_and_bench():
    c = _classification([
        _order("o1", "SO-1", STREAM_BYPASS, 0.5, "Zone 3"),
        _order("o2", "SO-2", STREAM_BENCH, 0.5, "Zone 3"),
    ])
    waves = wm.waves_from_classification(c, poll="0910", final=False, already_released=set())
    assert len(waves) == 1
    w = waves[0]
    assert w.name == "Wave 01" and w.poll == "0910"
    refs = {o.ref: o for o in w.orders}
    assert refs["SO-1"].driver == "Zone 3" and refs["SO-1"].bench is False
    assert refs["SO-2"].bench is True


def test_already_released_orders_are_excluded():
    c = _classification([
        _order("o1", "SO-1", STREAM_BYPASS, 0.5, "Zone 3"),
        _order("o2", "SO-2", STREAM_BYPASS, 0.5, "Zone 3"),
    ])
    waves = wm.waves_from_classification(
        c, poll="1010", final=False, already_released={"o1"})
    # only o2 remains -> 0.5 pallet, under cap, held (final=False) -> no wave
    assert waves == []


def test_final_poll_flushes_remainder():
    c = _classification([_order("o1", "SO-1", STREAM_BYPASS, 0.3, "Zone 3")])
    waves = wm.waves_from_classification(
        c, poll="1310", final=True, already_released=set())
    assert len(waves) == 1 and waves[0].orders[0].ref == "SO-1"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/test_wave_manifest.py -q`
Expected: FAIL (module not found).

- [ ] **Step 3: Write minimal implementation**

```python
# src/web/wave_manifest.py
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
```

- [ ] **Step 4: Run test to verify it passes**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/test_wave_manifest.py -q`
Expected: PASS (3 passed). Only `waves_from_classification` is exercised here; `classify_open_orders`/`run_poll` are covered by the smoke in Task 5.

- [ ] **Step 5: Commit**

```bash
git add src/web/wave_manifest.py tests/test_wave_manifest.py
git commit -m "feat(web): one read-only poll -> new combined waves with driver allocation"
```

---

### Task 4: Merged page-per-wave PDF (`manifest_pdf`)

**Files:**
- Create: `src/output/manifest_pdf.py`
- Test: `tests/test_manifest_pdf.py`

**Interfaces:**
- Consumes: `output.pdf_picksheet.THEME`, `web.wave_manifest.ManifestWave/ManifestOrder`, reportlab
- Produces: `build_manifest_pdf(waves: list[ManifestWave], out_path: Path, *, date_label: str, logo_path: Path | None = None, generated_at: str | None = None) -> Path`

One page per wave: header band (`GO COLD · <wave name> · <poll HH:MM> · <date_label>`), a counts line (`n orders · pallets pallet · cartons cartons · run_summary`), then a table `Order ref | Run / Driver | Bench`. Empty `waves` → a single "No new waves this poll" page (never a 0-page PDF).

- [ ] **Step 1: Write the failing test**

```python
# tests/test_manifest_pdf.py
from web.wave_manifest import ManifestOrder, ManifestWave
from output.manifest_pdf import build_manifest_pdf


def _wave(name, orders):
    return ManifestWave(name=name, poll="0910", run_summary="Zone 3",
                        n_orders=len(orders), pallets=0.9, cartons=40, orders=orders)


def test_builds_pdf_with_pages(tmp_path):
    waves = [
        _wave("Wave 01", [ManifestOrder("SO-1", "Zone 3", False, "o1"),
                          ManifestOrder("SO-2", "Zone 3", True, "o2")]),
        _wave("Wave 02", [ManifestOrder("SO-9", "SUB ZERO", False, "o9")]),
    ]
    out = build_manifest_pdf(waves, tmp_path / "m.pdf", date_label="Wed 8 Jul")
    data = out.read_bytes()
    assert out.exists() and data[:4] == b"%PDF"
    assert data.count(b"/Type /Page") >= 2 or data.count(b"/Type/Page") >= 2


def test_empty_waves_still_valid_pdf(tmp_path):
    out = build_manifest_pdf([], tmp_path / "e.pdf", date_label="Wed 8 Jul")
    assert out.read_bytes()[:4] == b"%PDF"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/test_manifest_pdf.py -q`
Expected: FAIL (module not found).

- [ ] **Step 3: Write minimal implementation**

```python
# src/output/manifest_pdf.py
"""Merged, one-page-per-wave driver-allocation cover sheet PDF (Go Cold theme).

Companion to CartonCloud's own pick sheet: it carries no SKU pick list, only
which orders are in the wave and which driver/run each goes to (+ BENCH flag).
"""
from __future__ import annotations

from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import (
    PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle)
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet

from output.pdf_picksheet import THEME

# Duck-typed: ``waves`` are web.wave_manifest.ManifestWave objects, but this
# module stays in the output layer and does not import from web (no layering
# cycle) — it only reads .name/.poll/.run_summary/.n_orders/.pallets/.cartons
# /.orders[].ref/.driver/.bench.

_STYLES = getSampleStyleSheet()
_TITLE = ParagraphStyle("mtitle", parent=_STYLES["Title"], fontName=THEME.body_font_bold,
                        fontSize=22, leading=25, textColor=colors.white)
_META = ParagraphStyle("mmeta", parent=_STYLES["Normal"], fontName=THEME.body_font,
                       fontSize=11, leading=14, textColor=THEME.dark)
_NONE = ParagraphStyle("mnone", parent=_STYLES["Normal"], fontName=THEME.body_font,
                       fontSize=14, leading=18, textColor=THEME.mid)


def _wave_flowables(w, date_label: str) -> list:
    header = Table([[Paragraph(f"GO COLD &nbsp; · &nbsp; {w.name}", _TITLE),
                     Paragraph(f"{w.poll[:2]}:{w.poll[2:]} · {date_label}",
                               ParagraphStyle("r", parent=_META, textColor=colors.white,
                                              alignment=2))]],
                    colWidths=[110 * mm, 60 * mm])
    header.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), THEME.dark),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 10), ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
        ("LEFTPADDING", (0, 0), (0, 0), 12), ("RIGHTPADDING", (-1, -1), (-1, -1), 12)]))
    meta = Paragraph(
        f"<b>{w.n_orders}</b> orders &nbsp;·&nbsp; <b>{w.pallets:g}</b> pallet "
        f"&nbsp;·&nbsp; <b>{w.cartons}</b> cartons &nbsp;·&nbsp; {w.run_summary}", _META)
    rows = [["Order ref", "Run / Driver", "Bench"]]
    for o in w.orders:
        rows.append([o.ref, o.driver, "BENCH" if o.bench else ""])
    table = Table(rows, colWidths=[55 * mm, 90 * mm, 25 * mm], repeatRows=1)
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), THEME.blue),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), THEME.body_font_bold),
        ("FONTNAME", (0, 1), (0, -1), THEME.mono_font),
        ("FONTNAME", (1, 1), (1, -1), THEME.body_font_bold),
        ("TEXTCOLOR", (2, 1), (2, -1), THEME.mid),
        ("FONTSIZE", (0, 0), (-1, -1), 11),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, THEME.light_grey]),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor("#DBE6EF")),
        ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("LEFTPADDING", (0, 0), (-1, -1), 8)]))
    return [header, Spacer(1, 6 * mm), meta, Spacer(1, 5 * mm), table]


def build_manifest_pdf(waves, out_path: Path, *, date_label: str,
                       logo_path: Path | None = None,
                       generated_at: str | None = None) -> Path:
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc = SimpleDocTemplate(str(out_path), pagesize=A4,
                            topMargin=14 * mm, bottomMargin=14 * mm,
                            leftMargin=16 * mm, rightMargin=16 * mm)
    story: list = []
    if not waves:
        story.append(Paragraph("No new waves this poll.", _NONE))
    else:
        for i, w in enumerate(waves):
            if i:
                story.append(PageBreak())
            story.extend(_wave_flowables(w, date_label))
    doc.build(story)
    return out_path
```

- [ ] **Step 4: Run test to verify it passes**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/test_manifest_pdf.py -q`
Expected: PASS (2 passed).

- [ ] **Step 5: Commit**

```bash
git add src/output/manifest_pdf.py tests/test_manifest_pdf.py
git commit -m "feat(output): merged page-per-wave driver-allocation cover PDF"
```

---

### Task 5: Poll orchestration + scheduler (`poll_service`)

**Files:**
- Create: `src/web/poll_service.py`
- Test: `tests/test_poll_service.py`

**Interfaces:**
- Consumes: `web.wave_schedule`, `web.released_state`, `web.wave_manifest.run_poll`, `output.manifest_pdf.build_manifest_pdf`, `wave_runner.WaveRunSettings`, `cc_client.CartonCloudClient`
- Produces:
  - `class PollService(settings, manifests_base: Path, *, client_factory=CartonCloudClient.from_env, run_poll_fn=wave_manifest.run_poll, logo_path=None)`
    - `run_once(now: datetime) -> PollRecord | None` — fires the poll whose time is the most recent passed poll at `now`; classifies, builds the PDF, records state; returns the record, or `None` on handled error / no waves
    - `status(now: datetime) -> dict` — schedule + ready flag for the panel
    - `async run_scheduler()` — sleep to `next_fire`, `run_once`, repeat
  - `date_label(now) -> str` helper (e.g. "Wed 8 Jul")

`run_once` never raises: any exception from the poll is logged and returns `None`, leaving prior state intact.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_poll_service.py
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from web.poll_service import PollService
from web.wave_manifest import ManifestOrder, ManifestWave
from wave_runner import WaveRunSettings

MEL = ZoneInfo("Australia/Melbourne")


def _svc(tmp_path, run_poll_fn):
    settings = WaveRunSettings(repo_root=tmp_path)
    return PollService(settings, tmp_path / "manifests",
                       client_factory=lambda: object(), run_poll_fn=run_poll_fn)


def test_run_once_writes_pdf_and_records_state(tmp_path):
    waves = [ManifestWave("Wave 01", "0910", "Zone 3", 1, 0.9, 40,
                          [ManifestOrder("SO-1", "Zone 3", False, "o1")])]
    svc = _svc(tmp_path, lambda *a, **k: waves)
    rec = svc.run_once(datetime(2026, 7, 8, 9, 11, tzinfo=MEL))
    assert rec is not None and rec.poll == "0910" and rec.n_waves == 1
    assert Path(rec.pdf_path).exists()
    st = svc.status(datetime(2026, 7, 8, 9, 12, tzinfo=MEL))
    assert st["ready"] is True and st["latest"]["n_waves"] == 1


def test_run_once_swallows_errors(tmp_path):
    def boom(*a, **k):
        raise RuntimeError("CC down")
    svc = _svc(tmp_path, boom)
    rec = svc.run_once(datetime(2026, 7, 8, 9, 11, tzinfo=MEL))
    assert rec is None
    assert svc.status(datetime(2026, 7, 8, 9, 12, tzinfo=MEL))["ready"] is False


def test_final_poll_flag_passed_through(tmp_path):
    seen = {}
    def spy(settings, client, *, poll, final, already_released):
        seen["final"] = final; return []
    svc = _svc(tmp_path, spy)
    svc.run_once(datetime(2026, 7, 8, 13, 11, tzinfo=MEL))
    assert seen["final"] is True
```

- [ ] **Step 2: Run test to verify it fails**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/test_poll_service.py -q`
Expected: FAIL (module not found).

- [ ] **Step 3: Write minimal implementation**

```python
# src/web/poll_service.py
"""Fires one read-only wave poll per scheduled time and holds the latest result
for the dashboard. Fixed timed task — never an agent loop; never writes to CC.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from pathlib import Path

from cc_client import CartonCloudClient

from . import released_state as rs
from . import wave_manifest
from . import wave_schedule as ws
from output.manifest_pdf import build_manifest_pdf

log = logging.getLogger("wave_poll")


def date_label(now: datetime) -> str:
    return now.astimezone(ws.MELBOURNE).strftime("%a %-d %b")


class PollService:
    def __init__(self, settings, manifests_base: Path, *,
                 client_factory=CartonCloudClient.from_env,
                 run_poll_fn=wave_manifest.run_poll, logo_path: Path | None = None):
        self.settings = settings
        self.base = Path(manifests_base)
        self.client_factory = client_factory
        self.run_poll_fn = run_poll_fn
        self.logo_path = logo_path

    def _today(self, now: datetime) -> str:
        return now.astimezone(ws.MELBOURNE).strftime("%Y-%m-%d")

    def run_once(self, now: datetime) -> rs.PollRecord | None:
        passed = ws.passed_polls(now)
        if not passed:
            return None
        poll_time = passed[-1]
        poll = ws.poll_key(poll_time)
        date = self._today(now)
        try:
            state = rs.load(self.base, date)
            client = self.client_factory()
            waves = self.run_poll_fn(
                self.settings, client, poll=poll, final=ws.is_final(poll_time),
                already_released=state.released)
            if not waves:
                return None
            pdf_path = self.base / date / f"poll_{poll}.pdf"
            build_manifest_pdf(waves, pdf_path, date_label=date_label(now),
                               logo_path=self.logo_path)
            order_ids = [o.so_id for w in waves for o in w.orders]
            rec = rs.PollRecord(
                poll=poll, wave_ids=[w.name for w in waves],
                order_ids=order_ids, pdf_path=str(pdf_path),
                n_waves=len(waves), at=now.isoformat())
            state.add_poll(rec)
            rs.save(self.base, state)
            return rec
        except Exception:  # noqa: BLE001
            log.exception("wave poll %s failed", poll)
            return None

    def status(self, now: datetime) -> dict:
        date = self._today(now)
        state = rs.load(self.base, date)
        latest = state.latest()
        done = {p.poll for p in state.polls}
        schedule = [{"poll": ws.poll_key(t), "label": f"{t.hour:02d}:{t.minute:02d}",
                     "done": ws.poll_key(t) in done} for t in ws.poll_times()]
        return {
            "ready": latest is not None and latest.n_waves > 0,
            "latest": ({"poll": latest.poll, "n_waves": latest.n_waves}
                       if latest else None),
            "schedule": schedule,
            "polls": [{"poll": p.poll, "n_waves": p.n_waves} for p in state.polls],
        }

    async def run_scheduler(self):
        while True:
            now = datetime.now(ws.MELBOURNE)
            nxt = ws.next_fire(now)
            if nxt is None:
                # past the final poll — sleep to just after midnight, new day
                await asyncio.sleep(600)
                continue
            _poll_time, secs = nxt
            await asyncio.sleep(max(1.0, secs) + 2)
            self.run_once(datetime.now(ws.MELBOURNE))
```

`run_once` records `order_ids` as the wave orders' **so_id** (the delta identity `waves_from_classification` filters `already_released` on). `so_ref` is display-only. `ManifestOrder.so_id` (defined in Task 3) carries it.

- [ ] **Step 4: Run tests to verify they pass**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/test_poll_service.py tests/test_wave_manifest.py -q`
Expected: PASS (all).

- [ ] **Step 5: Commit**

```bash
git add src/web/poll_service.py tests/test_poll_service.py
git commit -m "feat(web): poll service — fire one read-only poll, render PDF, hold latest"
```

---

### Task 6: Dashboard wiring — panel, green button, downloads, scheduler

**Files:**
- Modify: `src/web/app.py` (add `start_scheduler` flag, PollService on state, startup task, 3 routes)
- Create: `src/web/templates/_waves_today.html`
- Modify: `src/web/templates/index.html` (embed the panel with HTMX auto-refresh)
- Test: `tests/test_web_waves.py`

**Interfaces:**
- Consumes: `web.poll_service.PollService`, `web.wave_schedule` (for `MELBOURNE`)
- Produces routes: `GET /waves/today` (panel fragment), `GET /waves/download` (latest PDF), `GET /waves/download/{poll}` (specific poll PDF)

- [ ] **Step 1: Write the failing test**

```python
# tests/test_web_waves.py
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from web.app import create_app
from web.wave_manifest import ManifestOrder, ManifestWave

MEL = ZoneInfo("Australia/Melbourne")


def _client(tmp_path):
    app = create_app(tmp_path, start_scheduler=False)
    return app, TestClient(app)


def test_panel_waiting_then_ready(tmp_path):
    app, client = _client(tmp_path)
    svc = app.state.poll_service
    # override run_poll to return one wave, fire a poll
    svc.run_poll_fn = lambda *a, **k: [ManifestWave(
        "Wave 01", "0910", "Zone 3", 1, 0.9, 40,
        [ManifestOrder("SO-1", "Zone 3", False, so_id="o1")])]
    svc.client_factory = lambda: object()

    r0 = client.get("/waves/today")
    assert "Download waves" in r0.text and 'data-ready="false"' in r0.text

    svc.run_once(datetime(2026, 7, 8, 9, 11, tzinfo=MEL))
    r1 = client.get("/waves/today")
    assert 'data-ready="true"' in r1.text

    dl = client.get("/waves/download")
    assert dl.status_code == 200 and dl.content[:4] == b"%PDF"


def test_download_404_when_nothing_ready(tmp_path):
    _, client = _client(tmp_path)
    assert client.get("/waves/download").status_code == 404
```

- [ ] **Step 2: Run test to verify it fails**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/test_web_waves.py -q`
Expected: FAIL (`create_app` has no `start_scheduler`, routes missing).

- [ ] **Step 3: Implement — app wiring**

In `src/web/app.py`: add imports `from datetime import datetime`, `from .poll_service import PollService`, `from .wave_schedule import MELBOURNE`, and `import asyncio`. Change the signature to `def create_app(repo_root: Path | None = None, *, start_scheduler: bool = True) -> FastAPI:`. After the existing `app.state` assignments add:

```python
    manifests_base = repo_root / "data" / "processed" / "wave_manifests"
    poll_service = PollService(
        WaveRunSettings(repo_root=repo_root), manifests_base,
        logo_path=(repo_root / "assets" / "gocold_logo.png"
                   if (repo_root / "assets" / "gocold_logo.png").exists() else None))
    app.state.poll_service = poll_service

    if start_scheduler:
        @app.on_event("startup")
        async def _start_polls():  # pragma: no cover - timing loop
            app.state.poll_task = asyncio.create_task(poll_service.run_scheduler())
```

Add the routes (before `return app`):

```python
    @app.get("/waves/today", response_class=HTMLResponse)
    def waves_today(request: Request):
        status = poll_service.status(datetime.now(MELBOURNE))
        return templates.TemplateResponse(
            request, "_waves_today.html", {"waves": status})

    @app.get("/waves/download")
    def waves_download():
        status = poll_service.status(datetime.now(MELBOURNE))
        if not status["ready"]:
            raise HTTPException(status_code=404, detail="no waves ready")
        rec = rs.load(manifests_base, datetime.now(MELBOURNE)
                      .strftime("%Y-%m-%d")).latest()
        return FileResponse(rec.pdf_path, filename=f"waves_{rec.poll}.pdf",
                            media_type="application/pdf")

    @app.get("/waves/download/{poll}")
    def waves_download_poll(poll: str):
        date = datetime.now(MELBOURNE).strftime("%Y-%m-%d")
        for rec in rs.load(manifests_base, date).polls:
            if rec.poll == poll:
                return FileResponse(rec.pdf_path, filename=f"waves_{poll}.pdf",
                                    media_type="application/pdf")
        raise HTTPException(status_code=404, detail="poll not found")
```

Add `from . import released_state as rs` to the imports.

- [ ] **Step 4: Implement — the panel template**

```html
<!-- src/web/templates/_waves_today.html -->
<div id="waves-today" data-ready="{{ 'true' if waves.ready else 'false' }}"
     hx-get="/waves/today" hx-trigger="every 20s" hx-swap="outerHTML">
  <div class="wt-head">
    <h2>Today's waves</h2>
    <div class="wt-sched">
      {% for p in waves.schedule %}
        <span class="poll {{ 'done' if p.done else '' }}">{{ p.label }}</span>
      {% endfor %}
    </div>
  </div>
  {% if waves.ready %}
    <a class="dl-btn green" href="/waves/download">⬇ Download waves
      <span>({{ waves.latest.n_waves }} ready)</span></a>
  {% else %}
    <span class="dl-btn grey">Download waves <span>— waiting for next poll</span></span>
  {% endif %}
  {% if waves.polls %}
    <div class="wt-polls">
      {% for p in waves.polls %}
        <a href="/waves/download/{{ p.poll }}">{{ p.poll[:2] }}:{{ p.poll[2:] }} · {{ p.n_waves }} waves</a>
      {% endfor %}
    </div>
  {% endif %}
</div>
```

Add minimal styles to `src/web/static` (or the existing stylesheet): `.dl-btn.green{background:#00C452;color:#fff}` `.dl-btn.grey{background:#e2e9f0;color:#7d93a6;pointer-events:none}` `.poll.done{color:#00a651;font-weight:700}` — match the existing console's CSS conventions (inspect `src/web/static` / `base.html` and follow them).

- [ ] **Step 5: Implement — embed in index**

In `src/web/templates/index.html`, add near the top of the main content:
```html
{% include "_waves_today.html" with context %}
```
so the panel renders on load (with `waves` supplied by the index route). Update the index route in `app.py` to pass `waves`:
```python
        return templates.TemplateResponse(request, "index.html", {
            "runs": runs_mod.list_runs(waves_base),
            "history_job": history_manager.latest(),
            "waves": poll_service.status(datetime.now(MELBOURNE)),
        })
```

- [ ] **Step 6: Run tests to verify they pass**

Run: `env PYTHONPATH=src .venv/bin/python -m pytest tests/test_web_waves.py tests/test_web.py -q`
Expected: PASS (new waves tests + existing web tests still green).

- [ ] **Step 7: Commit**

```bash
git add src/web/app.py src/web/templates/_waves_today.html src/web/templates/index.html tests/test_web_waves.py
git commit -m "feat(web): Today's waves panel + green Download button + poll scheduler"
```

---

## Final verification

- [ ] Run the whole suite: `env PYTHONPATH=src .venv/bin/python -m pytest -q` — expect all green except the pre-existing `tests/test_dim_loader.py::test_june_ods_template_loads` failure (old capture-template loader, unrelated).
- [ ] Manual smoke (optional, shadow): `env PYTHONPATH=src .venv/bin/python scripts/serve_web.py`, open the console, confirm the "Today's waves" panel renders and the button is grey before any poll.
- [ ] Update `CLAUDE.md` "Current capabilities" with the scheduled wave-manifest console, and note the NUC wave-cron entry must be removed when this goes live (avoid double-run).

## Notes for the implementer

- **Read-only is sacred.** No task enables CC writes or adds a second CC call. `classify_open_orders` makes exactly one `_pull_open_orders` call.
- The delta identity is **so_id** throughout (`released` set, `already_released` filter, `order_ids` recorded). `so_ref` is display-only.
- `plan_waves(combine_zones=True)` and its tests already exist on master — do not modify the engine.
- If `reportlab`'s page-count byte check in Task 4 is flaky across versions, fall back to asserting `%PDF` magic + non-empty; page-count is a nicety, not the contract.
