# Benchmark results & plots — reading guide

This explains every figure produced by `viz.py` and every scenario folder under `results/`, so a
figure can be read without re-deriving what the run was.

**2026-07-08 fix — per-operation cross-contamination.** `collect_perf.py`'s DB queries
(`_sql_per_op`/`_sql_stages`/`_sql_e2e`) used to grab the latest 5000 finished rows **platform-wide**
with no time-window filter, so `perop_decomp.png`/`perop_cost.png` picked up whatever ran most
recently on the shared DB — chiefly `start_demo.sh`'s Phase-9 bootstrap, which always fires EDES
`calibrate`/`predict`/`accumulate` regardless of which service a cell is actually load-testing. The
light cardiorespiratory sweep's per-op figures showed a ~15-25s `calibrate` bar dominating a test that
never ran EDES. Fixed by scoping every query to the cell's own measurement window
(`window_start_iso`, captured after `closed_loop_load.py`'s existing seed-drain). Both sweeps below
were re-run against the fix; a tiny residual (`n=3`, a couple of Phase-9 workflows still finishing
right as the drain-check passed) can still leak in — the per-op figures now annotate `n=` on every
bar so that noise reads as noise instead of a real per-op cost.

**2026-07-09 fix — t=0 wasn't actually empty.** The `n=3` residual above traced back one level
further: `closed_loop_load.py`'s pre-measurement drain only waited for `in_flight_runs <= runners`,
not `== 0`, so up to a handful of Phase-9 seed workflows could still be in flight when the
measurement window's t=0 baseline was captured. Two symptoms: (1) the DB per-op residual above, and
(2) on `timeline.png`, the "services finished (cumulative)" line could finish ABOVE the "requests
submitted (cumulative)" line — `completed` is the platform's *global* counter (rebased at t=0), while
`submitted` is a *local*, this-driver-only counter, so leftover pre-existing in-flight requests that
finished mid-window inflated `completed` without ever being counted in `submitted`. Fixed by waiting
for a genuinely empty queue (`in_flight_runs == 0 and queued == 0`, confirmed on two consecutive
reads) before starting the window. All 12 cells across all 4 folders below were re-run against this
fix: every cell now has `in_flight`/`queued` == 0 at t=0, the per-op residual bar is gone entirely
(not just annotated), and `completed - completed(t=0)` exactly equals `submitted` at the end of every
cell's measurement window.

There are **two families of figure**, and this distinction matters:

- **Performance figures (1–6)** are computed from *that folder's* load run
  (`results/<run>/matrix.json` + per-cell JSONs, written by `run_scale_matrix.py` /
  `closed_loop_load.py`). They are folder-specific.
- **VVUQ figures (7–8)** are pulled from the **live `user_api` at the moment `viz.py` was run**, not
  from the folder's load data. So `tournament.png` / `overlay.png` reflect whatever scored
  predictions the platform held when the figures were rendered — they are effectively the same across
  folders rendered at the same time, and are a **placeholder** if the platform was offline. They do
  *not* describe the folder's load run.

Regenerate every figure for a folder headlessly (no Jupyter):

```bash
python benchmarks/viz.py results/<run>       # writes 8 PNGs to results/<run>/plots/
```

Or open `visualize_results.ipynb` (it imports `viz.py` and points at the newest run by default).

**Honest reading (applies to all runs).** Throughput/latency are measured on a **single host** — all
runner replicas share one Docker daemon, and `user_data_manager` is a single un-scaled ingress — so
the scaling curve shows how far the *orchestrator + runner tier* scales *here*, not a cloud ceiling.
The VVUQ ranking is a **relative, in-sample** goodness-of-fit, and its ±band understates uncertainty
(autocorrelated CGM). See `Projects/Thesis/evaluation-experiment-catalog.md` in the vault.

---

## The load model (how a run is driven)

Every load run is a **closed-loop** drive (`closed_loop_load.py`): it holds a bounded number of
workflows in flight and measures the plateau, rather than fire-hosing a backlog. The in-flight target
is `per_runner_cap (2) × runners × overshoot (1.25)` — just enough queue to keep every runner busy
without over-piling any one. It admits up to `target − in_flight` new runs each tick, holds at
saturation for `hold` seconds (that sustained completed/s **is** the cap), then stops admitting and
cools down while the backlog drains toward empty.

`R<n>_O<m>_CL` = a cell with **n** executable_runner replicas, **m** orchestrator replicas, **C**losed-**L**oop.

Two workloads appear across the folders, and they change how the figures read:

| Workload (`service`) | What it is | Steps per workflow |
|---|---|---|
| `edes-cgm-prediction` | The real EDES CGM predictor — one heavy Julia predict step | **1 step = 1 workflow** |
| `cardiorespiratory-assessment` | A light 4-step demo pipeline | **4 steps per workflow** |

> `edes-cgm-prediction` runs the predictor as SBML, inside the runner, since its version 1.1.0. The
> recorded results used version 1.0.0, which started a Julia container per step. Do not compare new
> measurements of this service with them.

For the EDES workload, 1 service = 1 executable run, so the timeline's in-flight lines and the
"services in flight" line coincide. For the cardio workload, the left-axis in-flight lines count
individual **steps**, so they run ~4× the whole-workflow count.

---

## The 8 figures

Each `plots/` folder holds the same eight PNGs.

### 1. `scaling.png` — horizontal scalability
Max sustained throughput (the saturation **cap**, completed workflows/s) versus executable_runner replica
count, with an ideal-linear reference anchored at the smallest measured point. **Read:** how close the
measured curve tracks ideal-linear; the gap above a few runners is the single-host ceiling.
**Caveat:** needs ≥2 cells (a sweep) for a curve — a single-cell run shows one point with a "run the
sweep" note. Both kept runs are R1/R3/R6 sweeps, so both draw a curve.

### 2. `latency.png` — end-to-end latency percentiles
Per cell, the workflow latency (created → finished) at p50/p95/p99, in seconds. **Read:** the p99/p50
spread is queue-wait growth under load; it should shrink as runners are added.

### 3. `perop_decomp.png` — deployment overhead vs model compute
Per operation type, mean time split into the model's own compute (`exec`) vs the platform's
**deployment overhead** (image resolve/pull + container create/start + IO injection/extraction) — the
de-lumping of `execution_ms`. **Read:** on a warm host the deployment slice is well under a
second, dwarfed by model compute — the "overhead of containerising each model" answer. Each bar is
annotated with its sample count (`n=`) — a step with a suspiciously low `n` relative to the others is
Phase-9 bootstrap residual, not a real cost of the workload under test (see the 2026-07-08 fix note
above).

### 4. `perop_cost.png` — per-operation cost classes
Per operation type, `execution_ms` at p50/p95, x-axis labels annotated with sample count (`n=`).
**Read:** the cost tiers — calibrate ≫ predict/accumulate ≫ the light pipeline steps; distrust any bar
whose `n` is an order of magnitude below the others (bootstrap residual, see the fix note above).

### 5. `timeline.png` — "Service stress test (R<n>, O<m>)"
The closed-loop control trace for the largest cell in the folder. **Left axis** (requests in flight):
`in-flight` = dispatched-but-not-finished (bounded to the max-in-flight target), `executing` = on a
runner (pins at the runner count under saturation), `queued` = waiting, `services in flight` = whole
workflows. **Right axis** (cumulative, rebased to 0): `submitted` vs `finished` — their vertical gap
is the outstanding backlog. **Read:** `executing` pinned at the runner count with a standing `queued`
= saturation; `in-flight` never exceeds the target = no runaway; the tail returns to 0 = the system
drains to empty after load stops.

### 6. `resources.png` — marginal compute cost
CPU-seconds and GB-seconds integrated over the load window, per role (executable_runners vs orchestrator),
per cell. **Read:** currency-free cost per unit of throughput; how cost scales with runners.

### 7. `tournament.png` — VVUQ tournament (live API, cohort mean)
Per verifiable term (glucose / insulin), each method's RMSE **averaged across the real CGMacros
cohort** (user-002..006; the synthetic user-001 is excluded), bar = cohort mean, error bar = ±SD
across patients. The **flat-baseline** no-skill floor is red — a mechanistic method has skill only if
its bar beats the flat line. **Not** from the folder's load data — see the note at the top.
**Placeholder** if the platform was offline at render time.

### 8. `overlay.png` — predicted vs measured glucose (live API, one patient)
Each method's predicted day-glucose curve overlaid on the measured CGM ground truth, for a single
patient (`USER_ID`, default **user-004**). The tournament (7) is the cohort mean; this is the
per-patient view behind it. Same live-API / placeholder caveat as (7).

### 9. `stress_test_r6_comparison.png` — heavy vs light, side by side (top-level, not per-folder)
Lives at `results/stress_test_r6_comparison.png` (not inside a `plots/` folder — it spans both
scenarios). The two folders' `R6_O3_CL` timelines side by side, sharing **one legend in a middle
column** between the panels rather than repeating it twice. Regenerate with
`python benchmarks/viz.py --compare` (defaults to `sweep_edes` vs `sweep2_r1r3r6`; pass two run dirs
to compare others). **Read:** same R6/O3 replica count, two different workload shapes — EDES drains
faster in wall-clock but at far lower throughput per second; cardio holds saturation longer at a
higher completed/s rate because each step is trivial (throughput-bound, not compute-bound).

---

## The result folders (scenarios)

Four R1/R3/R6 closed-loop sweeps, `--clean`-restarted per cell, all re-run 2026-07-09 against the
t=0-drain fix (see the fix note at the top) — every folder below superseded a prior run and was
replaced in place. Two orchestrator-scaling shapes are covered: **O3-fixed** (orchestrators held at 3
while runners scale — isolates the runner tier) and **paired R=O** (orchestrators scale in lockstep
with runners — the two tiers scale together).

| Folder | Workload | Orchestrators | Cells | Caps (R1/R3/R6, wf/s) | Role |
|---|---|---|---|---|---|
| `sweep_edes` | EDES CGM predictor (heavy) | fixed at 3 | R1,R3,R6 | 0.296 / 0.787 / 1.167 | **Canonical** — cite this |
| `sweep2_r1r3r6` | cardiorespiratory (light) | fixed at 3 | R1,R3,R6 | n/a\* / 1.214 / 1.816 | Light-workload comparison |
| `sweep_edes_paired` | EDES CGM predictor (heavy) | paired (O1,O3,O6) | R1,R3,R6 | 0.264 / 0.720 / 1.170 | Orchestrator-scaling comparison |
| `sweep2_paired` | cardiorespiratory (light) | paired (O1,O3,O6) | R1,R3,R6 | 0.738 / 1.343 / 1.749 | Orchestrator-scaling comparison |

\*`sweep2_r1r3r6`'s R1 cell never held a continuous saturated streak long enough to report a `cap`
(a light workload at a single runner drains its own queue between control ticks, so the strict
"executing≥runners AND queued>0" saturation check flickers rather than holding) — `scaling.png` falls
back to `achieved_completed_per_s` (0.558 wf/s) for that point, which is why it still draws a full
curve. Not new: a light-workload-at-R1 quirk in `closed_loop_load.py`'s saturation detection,
unrelated to the t=0-drain fix.

### `sweep_edes` — the canonical run (cite this one)
The R1/R3/R6 sweep of the **real EDES CGM predictor** (heavy Julia), `hold=30s`, `max=180s`, 3
orchestrators fixed. Caps **0.296 → 0.787 → 1.167 wf/s** at R1/R3/R6 — tracks ideal-linear closely
through R3 (88.6% efficiency) and bends by R6 (65.7% efficiency, the single-host ceiling). p50 latency
25.7 / 10.9 / 10.2 s; CPU-seconds 1.70 / 2.72 / 4.76. Its `timeline.png` is the clean R6 stress test
that drains to empty, with `completed - completed(t=0)` now exactly matching `submitted` (no more
leftover-workflow overshoot). Its per-op decomposition is the honest "deployment overhead is tiny next
to model compute" figure — `predict` (n=51) is now the ONLY operation in it; no more bootstrap
residual bleeding in.

### `sweep2_r1r3r6` — light-workload comparison
R1/R3/R6 of the **light cardiorespiratory** pipeline, `hold=15s`, `max=90s`, 3 orchestrators fixed.
Caps **(0.558 achieved) → 1.214 → 1.816 wf/s** — higher than EDES because each step is trivial
(throughput-bound, not compute-bound). The counterpoint that isolates *platform* overhead from *model*
compute. All three cells drain cleanly to empty. Its per-op figures show only the light steps
(`blood_model`/`input_validator`/`heavy_respiratory`, n=54-57 each) — no EDES contamination, no
bootstrap residual.

### `sweep_edes_paired` / `sweep2_paired` — orchestrator-scaling comparison
The same two workloads, but orchestrators scale **in lockstep** with runners (R1O1, R3O3, R6O6)
instead of staying fixed at 3 — added via `run_scale_matrix.py --paired` (zips `--runners`/
`--orchestrators` instead of taking their cross product). EDES caps **0.264 → 0.720 → 1.170 wf/s**;
light caps **0.738 → 1.343 → 1.749 wf/s**. Read against the O3-fixed sweeps: EDES lands at nearly the
same R6 cap either way (1.167 vs 1.170) — extra orchestrators neither help nor hurt a runner-bound
heavy workload much. The light workload tells a different story: it bends much harder under paired
scaling (R6 efficiency 39.5% vs 54.2%\*\* for the O3-fixed R6 point) — adding orchestrator replicas
on top of an already platform-bound (not model-bound) workload adds contention rather than headroom.
\*\*efficiency figures computed against each run's own R1 point as the ideal-linear anchor.

---

## Which folder for which claim

- **Scalability / throughput / latency / resources (thesis):** `sweep_edes` (real workload, full
  curve, O3-fixed — isolates the runner tier). `sweep2_r1r3r6` is the light-workload comparison.
- **Does the orchestrator tier matter as it scales?** `sweep_edes_paired` / `sweep2_paired` — compare
  their caps against the O3-fixed pair above.
- **Deployment-overhead-vs-compute:** `sweep_edes` (heavy compute makes the split honest).
- **Clean single-cell stress-test timeline:** any folder's R6 (all four drain to empty with a clean
  t=0 as of the 2026-07-09 re-run); side by side: `stress_test_r6_comparison.png`.
- **VVUQ ranking / predicted-vs-measured:** regenerate against a **live** platform — every folder's
  `tournament.png`/`overlay.png` is only as fresh as the last `viz.py` run against a running
  `user_api`, and the tournament additionally needs the real CGMacros cohort (user-002..006) fed via
  `feed_cgm.py --cohort` — a bare `start_demo.sh` only seeds the synthetic `user-001`, so these are
  placeholders unless the cohort has been fed first.
