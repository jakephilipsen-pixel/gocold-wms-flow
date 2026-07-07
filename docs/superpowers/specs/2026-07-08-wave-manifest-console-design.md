# Scheduled Wave-Manifest Console — Design

**Date:** 2026-07-08
**Status:** Approved (Jake, 2026-07-08)

## Goal

Give the wave pick console a self-running poll schedule and a one-click
**Download waves** button that hands staff a merged PDF of driver-sort cover
sheets — one page per wave — which they staple to CartonCloud's own printed
pick sheets. Read-only against CartonCloud throughout.

## Context

- The wave engine (`plan_waves(combine_zones=True)`, merged to master) already
  pools undersized orders across runs into whole-run ~1-pallet batch waves,
  keeps SubZero exempt (every poll), and splits off pallet jobs at the 0.31
  cube trigger. Each order carries its own `driver` (run).
- CartonCloud already exports/prints the real pick sheets (SKU/qty/bin). Our
  sheet is **not** a pick sheet — it is a lightweight **driver-allocation cover
  sheet** that tells pickers which driver/run each order in the batch goes to,
  and which need the repack bench.
- Because it carries no pick list, a poll needs **no SOH/location read** — the
  only CC call is the open-orders pull. Fewer failure modes, lighter on the API.

## Decisions (locked)

- **Download format:** one merged PDF, one wave per page.
- **Trigger:** the app runs the polls itself on a fixed schedule; the button
  goes green when a poll produces waves; HTMX auto-refresh flips it without a
  manual reload. (Browser security still requires the one click to save files —
  no true zero-click auto-save.) This **replaces the NUC's external wave cron**;
  that cron entry must be removed so we don't double-run.
- **Sheet content:** wave name + order ref(s) + BENCH flag + run/driver. **No
  pick list.** A light header with order/pallet/carton counts is fine.
- **Poll times:** 09:10, 10:10, 11:10, 12:10, 13:10 Australia/Melbourne
  (`WAVE_POLL_TIMES`). 13:10 is the final flush.

## Architecture

```
FastAPI startup ──> async scheduler task (sleeps to next poll time)
                          │  at each poll:
                          ▼
                    run_poll()  ── read-only ──> CartonCloud (open orders)
                          │
                          ▼
         classify + plan_waves(combine_zones=True)   [local dims/model/aliases]
                          │  minus orders already released today (state.json)
                          ▼
                 new waves this poll ──> manifest_pdf (merged, page-per-wave)
                          │                     │
                          ▼                     ▼
              released_state (per-day json)   data/processed/wave_manifests/
                                              <date>/poll_<HHMM>.pdf + latest
                          │
                          ▼
          dashboard "Today's waves" panel + green Download button (HTMX poll)
                          │  operator clicks
                          ▼
              merged PDF downloads ──> print ──> staple to CC pick sheets
```

## Components (each its own unit, testable in isolation)

### `wave_schedule` (new, `src/web/wave_schedule.py`)
- **Does:** poll-time math. Given "now" (Melbourne), returns the ordered poll
  times for today, which have passed, and the seconds until the next one.
- **Interface:** `poll_times() -> list[time]`; `next_fire(now) -> (time, seconds)
  | None`; `is_final(poll_time) -> bool`.
- **Depends on:** `analysis.routing.WAVE_POLL_TIMES`, stdlib `datetime`/zoneinfo.
- Pure/deterministic — `now` is injected so tests don't touch the clock.

### `released_state` (new, `src/web/released_state.py`)
- **Does:** per-day persistence of which order ids we've already released and a
  pointer to each poll's PDF, so polls compute a delta and the app survives a
  restart. Resets on date rollover.
- **Interface:** `load(date) -> DayState`; `DayState.released: set[str]`;
  `DayState.polls: list[PollRecord]`; `record_poll(poll_time, wave_ids,
  order_ids, pdf_path)`; `save()`.
- **Storage:** `data/processed/wave_manifests/<YYYY-MM-DD>/state.json`.
- **Depends on:** stdlib json/pathlib only.

### `wave_manifest` (new, `src/web/wave_manifest.py`)
- **Does:** run ONE poll read-only and return the new waves. Pull open Forage
  orders → `compute_order_metrics(dims)` → predicted_run (local model) →
  `split_classify` → `plan_waves(combine_zones=True, hold_underfilled=not
  final)`; drop any wave whose orders are all already-released; return
  `list[ManifestWave]`.
- **`ManifestWave`:** `name: str`, `poll_time: time`, `receive_date: date`,
  `run_summary: str` (e.g. "MIXED: Zone 3 + SUB ZERO" or "SUB ZERO"),
  `n_orders`, `pallets: float`, `cartons: int`,
  `orders: list[{ref, driver, bench: bool}]`.
- **Depends on:** `cc_client` (read-only), `analysis` (metrics/classify/
  plan_waves), `analysis.cc_dims`, `dispatch` (model + aliases). Reuses
  `wave_runner._build_snapshot` / dims loading so behaviour matches the CLI.
- **CC access:** exactly one paginated `search_outbound_orders`. No SOH. The
  `CartonCloudClient` stays read-only (`write_enabled=False`).

### `manifest_pdf` (new, `src/output/manifest_pdf.py`)
- **Does:** render `list[ManifestWave]` → one merged PDF, one page per wave,
  Go Cold branded (reuse the palette/logo handling from `pdf_picksheet`).
- **Interface:** `build_manifest_pdf(waves, out_path, logo_path=None) -> Path`.
- **Page:** header band "GO COLD · Wave NN · HH:MM · <date>" + counts line;
  table `Order ref | Run / Driver | Bench`. Empty-waves input → a single
  "No new waves this poll" page (never a zero-page/corrupt PDF).
- **Depends on:** reportlab (already used by `pdf_picksheet`).

### Web wiring (`src/web/app.py`, templates, `src/web/jobs.py` or a small
`poll_service`)
- **Startup:** launch the scheduler task; on each fire call `wave_manifest` +
  `manifest_pdf` + `released_state.record_poll`. Guarded so an exception in one
  poll is logged and never kills the task or the app.
- **Index panel "Today's waves":** poll schedule with ✓ done / next-at HH:MM,
  the latest poll's "N waves ready", and the **Download waves** button
  (grey→green via `data`-state + CSS). HTMX `hx-get` every ~20s refreshes the
  panel so the button greens without a manual reload.
- **Endpoints:**
  - `GET /waves/today` → the panel fragment (HTMX target).
  - `GET /waves/download` → latest poll's merged PDF (`FileResponse`).
  - `GET /waves/download/{poll}` → a specific poll's PDF (re-download).
- **State on `app.state`:** current `DayState` + "latest ready" pointer.

## Poll / delta semantics

Each poll re-pulls ALL open orders (we never write status back, so CC keeps
showing already-released orders). Correctness comes from our own per-day
`released` set: `plan_waves` runs on `open − released`, `hold_underfilled` holds
the sub-pallet remainder for the next poll, and only the resulting **new** waves
are emitted and their order ids added to `released`. 13:10 sets
`hold_underfilled=False` to flush the remainder. Date rollover starts a fresh
`DayState`.

## Error handling

- CC/auth/network failure in a poll: catch, log, keep last-good state; panel
  shows "poll HH:MM failed — last good <earlier>". Scheduler continues to the
  next poll. Never a CC write, never a crashed task.
- No open orders / no new waves: panel shows "no new waves this poll"; button
  reflects the last poll that DID produce waves (still downloadable).
- App restart mid-day: `released_state.load(today)` restores the released set +
  poll PDFs, so the schedule resumes without re-emitting released waves.

## Testing

- `wave_schedule`: next-fire and is_final across boundaries (before 09:10,
  between polls, after 13:10) with injected `now`.
- `released_state`: round-trip load/save; delta excludes released ids; date
  rollover resets.
- `wave_manifest`: on a mocked classification, poll 1 emits waves + records
  ids; poll 2 with the same open set emits nothing new; 13:10 flushes the held
  remainder; BENCH flag set from the bench stream; asserts the CC client is
  read-only.
- `manifest_pdf`: N waves → an N-page PDF (page count / smoke); empty → 1-page
  "no new waves".
- Web: `/waves/today` renders grey then green after a recorded poll;
  `/waves/download` returns the PDF; a poll exception leaves the app up.

## Rollout (shadow first, per house rules)

Ship read-only in shadow: the scheduler produces PDFs and the button works, but
nothing is written to CC and the floor keeps its current process. Validate the
sheets against a few real mornings, then tell the floor to start stapling them.
Remove the NUC wave-cron entry when the in-app scheduler goes live.

## Out of scope (YAGNI)

- Writing pick/wave status back to CC (stays read-only).
- SKU pick lists / bin locations on the sheet (CC's export owns that).
- Reordering drops within a run (no CC data for it — separate conversation).
- Auth on the console (it stays on the LAN / tunnel as today).
