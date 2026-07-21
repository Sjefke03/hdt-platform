# EDES — Model & VVUQ Tournament (v4)

**EDES** (Eigenvalue Driven Estimation System) is the platform's Julia physiological engine for
personalised glucose/insulin modelling. This document is the **EDES-specific** instantiation of the
model-agnostic **VVUQ predictor tournament**. The tournament's **data model** — the immutable
`prediction` table, its two row flavours, and why it is kept separate from `observation` — lives in
[data-architecture.md](data-architecture.md) §6 (VVUQ); this document describes **how EDES drives it**:
the three flows and the scoring specifics. The engine code is in `services/edes_service/` (see also the
project `CLAUDE.md` §EDES service).

VVUQ is **ontology-driven and model-agnostic** — any predicted observable the ontology `ESTIMATES`-links
to a measured one becomes verifiable automatically. EDES/glucose is simply the first instance; nothing
below is hard-coded into the platform.

---

## The three flows

- **Calibrate.** An OGTT panel (SNOMED `113076002`) completing fires *both* OGTT services (shared
  trigger); the CGM panel fires `edes-cgm`. The estimator runs as **step 1** of the consolidated
  workflow and stores a `HDT-EDES-{scenario}-PARAMS` bundle (a `MODEL_BUNDLE` group). *Designed direction:
  the bundle DECOMPOSES like any panel ([data-architecture.md](data-architecture.md) §1) - each fitted
  parameter is an OBSERVABLE term (scalar + unit), `HDT-EDES-{scenario}-PARAMS` is a PANEL term, and the
  bundle is the derived group (produced atomically by this run, read atomically by the predictor).
  `MODEL_BUNDLE` then collapses into PANEL, since executable-produced-ness is carried by
  `executable_request_id`, not a group_type. The clinically-meaningful params (insulin sensitivity,
  beta-cell function) become first-class, queryable, unit-bearing terms.*
- **Accumulate** (the headline flow). Each verified `HDT-EDES-MEAL-DOSE` re-runs the day's
  cumulative predictor for every calibrated service over one continuous day solve → an **unscored
  sim** `prediction` row (`HDT-EDES-CUMULATIVE-GLUCOSE`, series frozen).
- **Score.** Each `/user/cgm-batch` triggers `ESTIMATES` discovery (glucose **and** insulin), the
  shared `evaluator.py` ranks the methods each day against that day's measured window then pools
  across days, and **scored** `prediction` rows are written (predicted + measured + verdict frozen).

> **Planned — the accumulate solve must not reset at midnight.** The day solve above currently
> cold-starts at a flat **per-day** basal and drops any late-evening meal's still-live absorption
> tail at the day boundary. The fix is a **rolling relevance window** on the meal sequence (carry
> pre-boundary meals, warm-start the state) + a **causal rolling basal** (a trailing low-percentile,
> per leaf term). It changes only how the curve is *generated*; the stored `prediction` row stays
> day-bounded and bitemporal ([data-architecture.md](data-architecture.md) §6). Design + phasing:
> [edes-simulation-continuity-plan.md](edes-simulation-continuity-plan.md).

```mermaid
flowchart TD
    classDef input fill:#e1bee7,stroke:#8e24aa,color:#000
    classDef proc  fill:#bbdefb,stroke:#1976d2,color:#000
    classDef state fill:#c8e6c9,stroke:#388e3c,color:#000
    classDef out   fill:#ffe082,stroke:#ffa000,color:#000

    OGTT(["OGTT: glucose + insulin curve"]):::input
    EST["calibrate: Nelder-Mead fit (edes-scenario-estimator)"]:::proc
    PARAMS[("HDT-EDES-scenario-PARAMS bundle, per scenario")]:::state

    MEALS(["Verified meals today (HDT-EDES-MEAL-DOSE, grams)"]):::input
    CGM(["CGM stream (14749-6 TELEMETRY)"]):::input
    BASAL["basal = per-day resting floor (p10), per term — Gb/Ib anchor"]:::proc

    ACC["accumulate: ONE continuous ODE solve over the day.<br/>gut term = sum of Weibull kernels, one per meal, anchored at its clock time.<br/>Gpl, Ipl, Irem integrated without reset, so meal i+1 rides on meals 1..i."]:::proc
    SERIES[("prediction sim row, per method+day, anchored on basal")]:::state
    GLU(["HDT-EDES-CUMULATIVE-GLUCOSE: the CGM-comparable signal"]):::out

    EVAL["evaluator: interpolate predicted onto measured,<br/>residual = pred − measured (ABSOLUTE), RMSE / margin / MARD; per-day pooled"]:::proc
    SCORE[("prediction scored rows, immutable, term-tagged, series frozen")]:::state
    TOUR(["Service tournament: which edes-scenario fits best + margin"]):::out

    OGTT --> EST --> PARAMS --> ACC
    MEALS --> ACC
    CGM --> BASAL --> ACC
    ACC --> GLU --> SERIES --> EVAL
    CGM --> EVAL --> SCORE --> TOUR
    MEALS -. each new verified meal re-runs the day .-> ACC
    CGM -. each batch advances now, re-scores .-> EVAL
```

- **Scoring is absolute; basal belongs to EDES, not the scorer.** All methods predict a day
  anchored to the *same* measured basal (`get_measured_basal` = `evaluator.resting_floor`, the p10 of
  *that day's* stream, **per term** — glucose → `Gb`, insulin → `Ib`), so there is no per-method offset
  to remove — `residual = pred − measured` in real units. Basal is not drawn on the chart.
- **Generic over the term.** Today this surfaces **two** tournaments: glucose
  (`HDT-EDES-CUMULATIVE-GLUCOSE` vs `14749-6`) and insulin (`HDT-EDES-CUMULATIVE-INSULIN` vs
  `20448-7`). Domain terms: `HDT-EDES-MEAL-SEQUENCE` (platform-derived, never user-uploaded) +
  `HDT-EDES-CUMULATIVE-{GLUCOSE,INSULIN,GUT,IREM}`.
- **Limitation — TIME_SERIES only.** Scoring interpolates the predicted curve onto the measured
  timestamps; scoring a discrete/categorical prediction (e.g. a diagnosis) needs a different
  comparator (future work).
- **UI & seeding.** The generic `/prediction-accuracy` screen (an observable browser + service
  tournament + predicted-vs-measured overlay) is a **screen-level** surface, not a dashboard widget
  ([data-architecture.md](data-architecture.md) §4). `feed_cgm.py` replays a patient-day to fill both
  tournaments end-to-end. Hypothetical previews never reach it — they are gated out as what-ifs
  ([data-architecture.md](data-architecture.md) §3d).

---

## Static view — the Julia engine modules

EDES is **one universal runner with per-scenario containers**: `edes_universal_runner.jl` parses
`-scenario` (cgm / ogtt3 / ogtt4) and `-mode` and drives the same `src/` modules; the nine images
(estimator / predictor / cumulative × 3 scenarios) differ only in their baked-in CLI arguments.
`mode` is `estimate` (Nelder-Mead fit), `predict` (single-meal ODE forward solve), or `cumulative`
(the *accumulate* step above — the multi-meal carry-over day replay). The estimator/predictor
modules predate the tournament and are unchanged by it; the cumulative mode added
`make_cumulative_rhs` / `run_ode_cumulative` to `model.jl`.

```mermaid
classDiagram
    class edes_universal_runner {
        +scenario
        +mode
    }
    class scenario {
        +build_scenario_data()
        +expected_param_names()
    }
    class model {
        +edesode!()
        +construct_parameters()
        +make_cumulative_rhs()
        +run_ode_cumulative()
        +cumulative_outputs()
    }
    class loss {
        +loss_universal()
    }
    class metrics {
        +compute_metrics()
    }
    class diagnoses {
        +compute_diagnoses()
        +compute_advices()
    }
    class data_io {
        +load_data_json()
        +parse_parameters_json()
        +parse_meal_sequence_json()
    }
    class cli {
        +parse_cli()
    }

    edes_universal_runner ..> scenario
    scenario ..> model
    edes_universal_runner ..> loss
    model ..> metrics
    metrics ..> diagnoses
    edes_universal_runner ..> data_io
    edes_universal_runner ..> cli
```

Arrows are UML dependencies (transient uses — a call, no held reference). The platform-side class
views — messaging core, service anatomy, CWL engine — are in
[static-architecture.md](static-architecture.md).

---

## Scoring — rationale & future work

### Why we scored it this way

- **Day-bounded, not a rolling multi-day window.** Each method is scored per day against that day's
  measured window, then pooled across days. A day is a clean, reproducible **alignment grain** (the
  predicted series is clocked from the day start, so the measured stream lines up without a search),
  and it keeps the headline metric **tunable-free** — no window width or decay constant silently
  deciding the winner. Recency is not ignored; it is expressed **bitemporally** (below), not by a
  sliding window.
- **"Accuracy updates over time" = bitemporal supersede, never mutation.** As a day's CGM accumulates
  or backfills, that day's row is superseded — the old row keeps its frozen predicted + measured +
  verdict snapshot, a new row is appended. The chain of versions is the audit trail of the evolving
  verdict, and each version recomputes identically forever. This is what lets us satisfy the
  "rolling update" intent without breaking the reproducibility guarantee that is the whole reason
  `prediction` is a separate table ([data-architecture.md](data-architecture.md) §6).
- **Absolute residual; basal belongs to the predictor.** `residual = pred − measured` in real units,
  no basal subtraction — all methods are anchored to the same measured basal, so there is no
  per-method offset to remove and the scorer stays free of a physiological term that belongs to EDES.
- **Leaf-grain via `ESTIMATES`; panels are triggers, not scoring atoms.** Scoring keys the leaf
  `(predicted_term, measured_term)` pair discovered through a leaf→leaf `ESTIMATES` relation, so any new
  predicted observable with a measured baseline becomes verifiable with **no code change**. Panels
  (OGTT, CGM panel) only *fire calibration* via `GROUP_COMPLETE`; they carry no value, unit, or
  time-axis and are never scored.
- **The all-history pool is the honest headline; recency is a readout, not the decider.** We
  deliberately did **not** make a rolling/decayed score the ranking metric: it would make the winner
  sensitive to an arbitrary window/decay choice, and — more importantly — the statistical gaps below
  are **not** fixed by windowing (a shorter window often *amplifies* them).

### Future work for scoring

- **Autocorrelation-aware uncertainty (highest priority for the V&V/UQ story).** The reported
  `±1.96·residual_SD` margin **overstates certainty**: CGM samples ~5 min apart are heavily
  autocorrelated, so the effective sample size is far below *N*. Replace the naïve band with an
  autocorrelation-aware interval (block-bootstrap or an effective-*N* correction). Any recency scheme
  shrinks *N* further, widening the true uncertainty — quantify it rather than narrow the band.
- **Interstitial–plasma lag.** Predicted **plasma** glucose is scored point-for-point against
  **interstitial** CGM, which lags ~5–15 min and is damped; this inflates residuals exactly at
  excursion edges (and a narrower window is more dominated by them). Add a lag-tolerant comparator
  (a bounded time-alignment search, or an explicit lag term) so a physically-better model is not
  penalised for the sensor's transport delay.
- **Carb-input uncertainty (first-order for real patients).** The CGMacros profiles use naive
  carbs = glucose 1:1 and no measured insulin, so meal-input error dominates prediction error —
  larger than the basal-anchor effects the simulation plan addresses. Propagate carb / GI /
  fat-protein-delay uncertainty into a predicted **band** and report input-conditioned error, so the
  tournament separates model error from input error.
- **A discrete / non-time-series comparator ("all types").** Scoring is **TIME_SERIES-only** today, so
  a diagnosis, a risk category, or an HbA1c snapshot can never become verifiable even with an `ESTIMATES`
  baseline — "granular checks for all types" is therefore aspirational. Add a comparator selected by
  the predicted term's `data_type` (e.g. Brier / calibration / confusion for classifications).
- **Cold-start / minimum-coverage policy.** A new patient's first day (or the single seeded demo day)
  has almost no measured history; a windowed or recency-weighted verdict on it is high-variance and can
  crown a random winner. Define a minimum-coverage gate before a verdict is emitted, and specify the
  warm-up behaviour.
- **Recency as a labelled secondary metric.** If a "current accuracy" readout is wanted, add an EWMA /
  time-decayed score **alongside** the pooled headline (never as the ranking decider), computed from
  the same append-only rows, with its window width / decay constant **frozen onto the scored row** so
  the number stays self-describing and reproducible.
- **Prediction-horizon stratification + error grids.** Report RMSE at fixed post-meal horizons
  (30 / 60 / 120 min) the way CGM-prediction studies do, and add Clarke/Parkes error-grid zones as a
  display-only clinical complement — both make the tournament more legible without changing the ranking.
- **Ranking stability & retention.** Every verified meal and every CGM batch re-scores, so under any
  recency scheme the displayed winner could flicker and superseded scored rows accumulate quickly.
  Add a debounce / aggregation cadence for re-scoring and a retention/compaction view over the
  superseded (`time_deleted IS NOT NULL`) rows.
- **Patient-local time anchoring.** "Day", "midnight", and fast-detection are **local-clock**
  phenomena, but the store is UTC with a naïve `day_iso`; a relevance window "back to the last fast" is
  meaningless without a per-patient offset (shared open decision with the simulation plan,
  [edes-simulation-continuity-plan.md](edes-simulation-continuity-plan.md) §6).
