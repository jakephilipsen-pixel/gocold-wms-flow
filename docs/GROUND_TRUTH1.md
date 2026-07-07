# Ground Truth — gocold-wms-flow

> The load-bearing facts the WMS-flow build sits on. Established through planning, not
> assumed. If something here is wrong, the build is wrong — correct this doc first,
> then the code. Open questions are flagged and must be closed before building past them.

**Status:** Draft for review
**Date:** 2026-07-05
**Owner:** Jake

---

## 1. Architecture philosophy

- **Surfacing machine, not deciding machine.** The tool shows the human what's true and
  lets them act. It does not auto-generate waves, auto-assign runs, or enforce cut-offs on
  its own. The human makes every operational call.
- **Read-only off CartonCloud.** SAP B1 owns writes. The wrapper only ever performs GET
  reads (OAuth2 client-credentials, `Accept-Version` header required).
- **The model formats truth, it never invents it.** Every figure — stock, expiry, location,
  allocation — comes from a live query. The model's only job is language in / language out.
  Tool-calling, never recitation from the model's own head.
- **Two surfaces stay separate.** The operational wrapper (this doc) and the personal staff
  chatbot are deliberately decoupled. One won't poison the other; once merged they can't be
  un-merged. (Personal chatbot adoption is a separate track — see §8.)

---

## 2. Order lifecycle (domain facts)

1. Sales orders arrive **09:00–17:00**.
2. Unless there's an issue (**no stock**, **address not found**, etc.), an order moves to
   **"awaiting pick and pack."**
3. From there it's fulfilled one of two ways:
   - **Wave pick** — picker logs into the job on a device, picks all items, labels all
     items, packs to a **delivery run**.
   - **Individual pick** (larger orders) — picked individually on a device, **top capped**,
     wrapped, with a label on the front of the dispatch-ready order.
4. **Invoice is a post-pack event.** An order can only be invoiced once packed — wave or
   individual. This is correct, not a limitation: quantities are only *confirmed* at pack
   (short-picks, substitutions, light pallets resolve there). Invoicing earlier = invoicing
   a guess.

---

## 3. Zones, runs, and vehicles — the core distinction

**Zone ≠ delivery run.** This is the single most important fact in the build.

- **Zones** ("Zone 1"–"Zone 12", plus some named runs) live in CartonCloud on the order.
  This is *geography* — where it's going. Readable, no problem.
- **The actual delivery run / vehicle is NOT a CartonCloud field.** It's decided by
  **zone + order size + the day's total volume**, and that decision lives in the ops
  person's head.
- **Run composition is a daily optimisation, not a threshold.** The 6-pallet truck carries
  **large *and* small** orders depending on volume. There is **no fixed rule** (e.g.
  "≥2 pallets → truck"). A quiet day and a peak day load differently.

**Iron rule:** the tool must **never present zone-as-run.** Grouping purely by zone would
confidently show a big order sitting on the wrong vehicle — every field accurate, the
grouping wrong, looks perfect. That's the trust-killer.

---

## 4. Historical data — what it does and doesn't capture

- **Allocation IS persisted** via **runsheets**. The loading decision left a trace.
- Runsheets are **named to a driver**, not a vehicle.
- **Drivers run their own vehicles** → driver name is a **reliable proxy** for vehicle/run.
  Therefore historical runsheets are effectively **labelled data**: order → driver →
  vehicle → run.
- **Caveat (noise):** the proxy decouples on cover days (leave/sick — someone else drives
  a given vehicle). High-signal label, small amount of noise. Learned patterns are treated
  as **suggestions, never gospel.**

This is what makes "previous data will be advantageous" true rather than a mirage.

---

## 5. Build shapes

**Shape A — Surfacing (build first).**
Read the order pool and today's runsheets; display zone **with pallet size front and
centre**; surface what's unallocated in "awaiting pick and pack" and which runs are light.
Asserts nothing about the vehicle — lays the inputs out cleanly so the human's diversion
call is instant. Read-only, holds no state of its own, cannot be wrong. The grown-up
version of the stock-query tool. Includes plain **runsheet read-back** ("here's what's
currently allocated to each run") — useful on its own regardless of §4.

**Shape B — Learning (later, once A has earned trust).**
Learn allocation patterns from runsheet history ("on a day like today we've historically
loaded like this"). Viable because labelled data exists (§4). **Suggestion only.** Holds
its own planning state — this is the boundary where it stops being pure-read-off-CartonCloud.

---

## 6. Reliability rules (iron)

- Never present zone-as-run (§3).
- Never invent or recite figures — always live query, model formats (§1).
- **Honest refusal beats confident wrong.** The three trust-killers all look identical to
  the user ("the AI's wrong"):
  - **Stale** — right an hour ago, wrong now.
  - **Not found** — returns nothing/zero instead of "couldn't find that."
  - **Wrong match** — right number for the *wrong product* (e.g. "apple" vs
    "apple & pomegranate"). Every digit correct, answer wrong. The nasty one.
- Surface freshness explicitly — "showing 252 as of 6 minutes ago."
- The wrapper's job is "return the right number **or clearly refuse**," not "always answer."

---

## 7. Data sourcing — proposed (UNCONFIRMED)

Split by volatility:
- **Catalogue** (products, names, SKUs — change rarely) → fast **local mirror** for instant
  fuzzy matching.
- **Quantities & locations** (change constantly, trust-critical) → **live query** each time.

Fast where it's safe; live where it must be. *Proposed, not yet confirmed — see Q3.*

---

## 8. Deferred / separate track

**Personal staff chatbot** — a separate surface with a separate adoption path. Floor is at
"why's the company putting AI in front of me" (at best) to active avoidance (at worst).
Adoption strategy: **seed with 1–2 curious staff, via personal-life value, peer-to-peer,
never manager-pushed.** Success is *not* 100% uptake. Not part of wms-flow; cross-referenced
only so the line stays clean.

---

## 9. OPEN QUESTIONS — do not build past these

1. **Order size availability** *(blocks even Shape A's size display).* Does CartonCloud hold
   reliable order **pallet count** as a clean/derivable field — or is it a physical dock
   eyeball? If it lives in a human's eyes, not the data, Shape A can't surface it.
2. **"Worthwhile wave" threshold** *(this threshold IS the product).* What tips a wave over
   the line — order count on a run, total line count, pick-density, run grouping, or a mix?
   We're externalising Jake's in-head judgement; needs defining.
3. **Live vs mirror** — confirm the §7 volatility split, or go fully live for peace of mind
   at a latency cost.
4. **History depth & consistency** — how much runsheet history exists, and has the process
   stayed consistent across it?
5. **Seasonality** — cold chain is seasonal; a pattern learned in winter volumes may mislead
   at summer peak. Bounds how far Shape B can be trusted.

---

## Sign-off

Drafted collaboratively (Jake + Claude), planning session 2026-07-05. Living document —
correct here first, then downstream.
