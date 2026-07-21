# EDES Simulation Continuity — Rolling Relevance Window & Causal Basal (Plan)

**Status:** design-of-record plan; not yet in the code. Companion to
[edes-architecture.md](edes-architecture.md) (the accumulate flow) and
[data-architecture.md](data-architecture.md) §6 (the `prediction` data model).

This plan resolves the one physiological defect behind the former §6 note *"EDES SHOULD NOT
RESET AT NIGHT — we need a rolling window as long as it is relevant; basal glucose stays relevant
across runs; overnight fast works for this but not for a general case."* The fix is a rolling
**relevance** window on the *simulation inputs* of the cumulative (accumulate) predictor. It changes
**only how the predicted curve is generated**, never how a `prediction` row is stored or scored
— that stays **day-bounded and bitemporal** ([data-architecture.md](data-architecture.md) §6).

> **Scope.** This is the **simulation axis** only (EDES anchor + carry-over). The **scoring axis**
> (VVUQ) deliberately stays day-bounded; "accuracy updates as data arrives" is realised there by
> bitemporal supersede, not a sliding multi-day window (§6). The two were conflated in the original
> note; they live in different layers and get different answers.

---

## 1 · The defect: a calendar-day reset in the accumulate step

The EDES ODE itself is **continuous within a solve** — meals superpose as Weibull gut kernels and the
state (`Ggut, Gpl, Ipl, Irem`) integrates without reset, so meal *i+1* already rides the carried-over
state of meals 1..*i*. The reset is **platform-side**, in two inputs the accumulate step is fed:

1. **The verified meal sequence is scoped to `[day-start, day-start + 24h)`** and re-clocked from that
   day's start. A late-evening meal whose absorption tail is still live at the boundary is **dropped**
   from the next day's solve.
2. **The day-replay is cold-started at a flat basal**, and that basal is a single resting-floor
   (p10) computed over the **whole** CGM stream, with **no window**.

> **Consequences.** (a) Post-meal tails are **amputated** at the boundary — a 22:00 meal contributes
> nothing to the modelled 01:00 glucose. (b) The early-morning state is a **fiction** pinned to flat
> basal instead of the true carried-over state. (c) The anchor is either **stale** (a whole-stream p10
> drifts with sensor swaps and the dawn phenomenon) or **undefined** for patients with no clean
> overnight fast (night-shift, continuous grazing) — precisely the *"not a general case"* caveat.

*This describes the design-of-record mechanism; confirm the current function names / locations against
the live code before implementing (the code trails the docs).*

---

## 2 · Principle: relevance, not the calendar

*"As long as it is relevant"* = the **meal-response horizon**, not the wall clock. Two mechanisms,
both applied **per leaf observable term** (glucose and insulin get independent windows and anchors —
their kinetics and cadence differ).

### 2a · Relevance-windowed meal sequence (continuity across the boundary)

- Gather meals in `[day-start − τ_carry, day-end)`, where **τ_carry = the meal-response horizon** (the
  Weibull kernel is numerically dead beyond ~4h; use the model's own horizon rather than a magic
  number).
- **Clock all meals from `day-start`**, so a carried pre-boundary meal gets a **negative** time (a
  22:00 meal on the prior day → t = −120 min).
- **Warm-start the solve from the reconstructed boundary state**: integrate from a basal anchor placed
  τ_carry before the earliest carried meal, so the boundary state is *derived*, not pinned to flat
  basal. **No cross-run state is persisted** — the lead-in re-integration reconstructs it
  deterministically, which keeps the `prediction` table self-contained (§6).
- **Grazing / no-fast fallback:** if no ≥τ_carry meal-free gap exists in the lead-in, extend the
  look-back to the last such gap, **bounded** (e.g. ≤12h), and **flag** the day as "no clean anchor"
  rather than fabricate one.
- **Emit only the `[day-start = 0, horizon]` portion** — the persisted predicted series stays
  clocked-from-day-start, so §6 day-bounding and the alignment epoch are unchanged.

### 2b · Causal rolling basal (a relevant, non-lurching anchor)

- Replace the whole-stream flat p10 with a **trailing low-percentile over a rolling window** (activate
  the evaluator's existing sliding low-percentile method — it *"gently follows slow drift, e.g. the
  dawn phenomenon"* and, being a **low** percentile, does not lurch up into postprandial peaks).
- **Causal / forward-only:** `basal(day)` uses only CGM **before** that day's start, so re-simulating a
  past day is deterministic under forward CGM growth. A backfill landing *before* that day's start
  changes the anchor → handled by §6 bitemporal supersede.
- **Frozen per row** at write time (unchanged), so old rows keep their anchor regardless.
- For a patient **with** a clean overnight fast, the trailing low-percentile collapses to essentially
  today's overnight-fast floor — a **strict generalization**, no regression for the clean case.

---

## 3 · Why the stored prediction stays day-bounded

Continuity is a property of **how the series is generated**; the stored `prediction` row stays
**day-bounded** (`day_iso` is its day-grained valid time, §6). The rolling relevance window feeds the
*generator* — it never becomes a stored window. Cross-day tournament standings remain a **derived
rollup**, not a stored aggregate. This keeps scoring reproducible and leaves the data model unchanged
beyond the bitemporal supersede adopted in §6.

---

## 4 · Reproducibility & immutability

- **No new persisted cross-run state** — the boundary state is reconstructed by lead-in re-integration.
- **Basal frozen per row** + a **forward-only causal window** ⇒ past-day re-sims are deterministic
  under forward CGM growth.
- A **backfill before a day's start** changes that day's anchor → §6 **bitemporal supersede**
  (`time_deleted` on the old sim/score row, insert a new one); the audit trail is preserved.
- **No change to the absolute scorer** — basal remains the *predictor's* anchor, never a scoring term.

---

## 5 · Phasing

| Phase | Change | Surface | Risk | Verify |
|-------|--------|---------|------|--------|
| **1** | **Causal rolling basal** | Platform basal derivation only; activates an existing evaluator method | **Lowest** — no Julia, no schema | Second seeded day + CGMacros cohort: basal tracks slow drift, does **not** lurch with meals |
| **2** | **Relevance-windowed meal sequence + warm-start** | Additive Julia args (`t_start`, `u0_override`), negative-clock meals, relaxed horizon guard | Medium — changes the predicted curve | A 22:00 meal measurably shifts **01:00** predicted glucose vs the current cold-start; carry unit test |
| **3** *(optional)* | **Derive τ_carry / basal window from the patient's fitted EDES kinetics** | Estimator → accumulate wiring | Higher — couples fit to window | Sensitivity analysis vs fixed-constant window |

Ship **Phase 1 first** — it is the higher-value, lower-risk half, activates existing code, and is
independently a strict improvement (better anchor) even before Phase 2 lands. Do **not** claim
"continuity across midnight" until Phase 2 is in.

---

## 6 · Open decisions (owner: Stef — physiology / data-model)

- **Relevance-horizon definition:** fixed constant vs last-fasting-anchor vs **derived from the fitted
  EDES kinetics** (recommended — the horizon should come from the model you already fit).
- **Basal window length** (e.g. 24h vs 72h) and the responsiveness-vs-smoothness trade.
- **Patient-local time vs UTC** for "day" / "midnight" / fast detection (DST). Dawn phenomenon,
  overnight fast, and meal timing are **local-clock** phenomena — storing a per-patient offset is a
  data-model authorization that is yours.
- **Interstitial–plasma lag:** accept the ~5–15 min CGM lag as modelled error, or let the comparator
  tolerate a small time-alignment (changes what "accuracy" means).
- **Grazing fallback bound** and the semantics of the "no clean anchor" day flag.

---

## 7 · Verify gates (way-of-working)

The cumulative predictor feeds **user-facing** curves and advice → Stef owns the physiological
decision. Verify **end-to-end via the runtime** (`feed_cgm` synthetic day **and** the real CGMacros
`user-002..006` cohort), the API / browser, **and** tests — never tests alone.

---

## 8 · Non-goals

- Does **not** touch the VVUQ **scoring** window (stays day-bounded; §6).
- Does **not** change the immutable prediction model beyond the bitemporal supersede adopted in §6.
- Does **not** add carb-input uncertainty modelling — a larger, separate **first-order** concern for
  the real (CGMacros, naive carbs = glucose 1:1) profiles, tracked elsewhere.
