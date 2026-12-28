#!/usr/bin/env python3
"""Generate visualize_results.ipynb (a thin narrative over viz.py). Run: python benchmarks/_build_notebook.py
Kept in-repo so the notebook can be regenerated without nbformat installed."""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))

CELLS = [
    ("md", """# HDT — Scale-test & VVUQ visualization

Renders the thesis performance + credibility figures from a scale-matrix run
(`results/<run_id>/matrix.json`, written by `run_scale_matrix.py` / `closed_loop_load.py`) and the
live user API (VVUQ tournament + predicted-vs-measured).

**Honest reading of these plots.** Throughput/latency are measured on a **single host** (all runner
replicas share one Docker daemon) — the curve shows how far the *orchestrator+runner tier* scales here,
not a cloud ceiling; `user_data_manager` is a single un-scaled ingress. The VVUQ ranking is a **relative,
in-sample** goodness-of-fit on one patient's own data (not out-of-sample accuracy), and the ±band is a
within-day residual spread that *overstates* certainty (autocorrelated CGM). See
`Projects/Thesis/evaluation-experiment-catalog.md`.

The logic is in `viz.py`; regenerate all figures headlessly with `python benchmarks/viz.py <run_dir>`."""),

    ("code", """%matplotlib inline
import os, sys
# Make `viz` importable whether Jupyter launched in benchmarks/ or the repo root.
for cand in (os.getcwd(), os.path.join(os.getcwd(), "benchmarks"), os.path.dirname(os.getcwd())):
    if os.path.exists(os.path.join(cand, "viz.py")) and cand not in sys.path:
        sys.path.insert(0, cand)
import viz

# --- config: point at a run dir + the live API (edit as needed) -------------------
RUN_DIR  = viz.find_latest_run()          # newest results/<run_id>/ with a matrix.json
USER_API = "http://localhost:18000"       # live user_api for the VVUQ figures (optional)
# VVUQ targets a REAL CGMacros patient. user-001 is the SYNTHETIC seed (perfect model on perfect
# self-generated data) → EXCLUDED; use user-002..006. Edit to compare other real patients.
USER_ID  = "user-002"

mx = viz.load_matrix(RUN_DIR)
print("run_dir:", RUN_DIR, "| cells:", len(mx["cells"]), "| errors:", len(mx["errors"]),
      "| load_mode:", mx["manifest"].get("load_mode"))
viz.summary_table(mx)"""),

    ("md", """## 1 · Horizontal scalability — max sustained throughput vs runners
Each cell's closed-loop **cap** (sustained completed workflows/s at saturation) against the runner
replica count, with an ideal-linear reference. A single point means only one replica cell has been run —
sweep `--runners 1,2,3,6,8` for the curve."""),
    ("code", "viz.plot_scaling(mx)"),

    ("md", "## 2 · End-to-end latency percentiles\nWorkflow latency (created → finished) p50/p95/p99 per cell."),
    ("code", "viz.plot_latency(mx)"),

    ("md", """## 3 · Deployment vs compute (per operation)
The per-stage timers de-lump `execution_ms` into the model's own compute vs the platform's
deployment overhead (image resolve/pull + container create/start + IO injection/extraction). This is the
"overhead of deployment" answer: on a warm host it is well under a second, dwarfed by model compute."""),
    ("code", "viz.plot_perop_decomposition(mx)"),

    ("md", "## 4 · Per-operation cost classes\n`execution_ms` p50/p95 per operation type — calibrate ≫ predict/accumulate ≫ the light pipeline steps."),
    ("code", "viz.plot_perop_cost(mx)"),

    ("md", """## 5 · Closed-loop control timeline (bound requests → saturate → drain)
The default workload is the real **EDES CGM predictor** (`edes-cgm-prediction`) — one predict step (a Julia container before service version 1.1.0, SBML since) per
call, so **1 service = 1 executable run = 1 request** (the granularities coincide; for a multi-step service
the left-axis lines would count individual steps). Every series:
- **LEFT axis — requests in flight:**
  - `in-flight` = **dispatched but not finished** — the quantity the loop bounds to **max requests in-flight**;
  - `executing` = **on a runner** — pins at the runner count under saturation;
  - `queued` = **waiting** for a free runner;
  - `services in flight` = whole workflows running (overlaps `in-flight` here, since 1 service = 1 executable).
- **RIGHT axis — cumulative from run start (both rebased to 0):** `requests submitted` (what the client fired)
  vs `services finished`. Their **vertical gap is the outstanding backlog**.

`executing` pinned at the runner count with a standing `queued` = saturation; `in-flight` never exceeds
**max requests in-flight** (bounded — no runaway backlog). After the hold, a **cool-down** (no new load) lets
the backlog trickle back to ~0, so the tail shows recovery. Only closed-loop runs carry a timeline."""),
    ("code", "viz.plot_timeline(mx)"),

    ("md", "## 6 · Marginal compute cost (CPU-seconds / GB-seconds)\nIntegrated over the load window, per role. Currency-free primary cost unit."),
    ("code", "viz.plot_resources(mx)"),

    ("md", """## 7 · VVUQ tournament — per-individual method ranking
RMSE per method (lower = better), best first, with the ±margin-of-error band. The **flat-baseline**
no-skill floor is red: a mechanistic method only has skill if it beats the flat line. Live from the API.

**Reported on a REAL patient (`USER_ID = user-002` by default), not the synthetic user-001.** user-001 is
a perfect model on perfect self-generated data (its baseline/ogtt3/ogtt4 look artificially good), so it is
excluded. On a real CGM-only patient the glucose tournament is **edes-cgm vs baseline vs flat-baseline** —
ogtt3/ogtt4 never appear because there is no OGTT to calibrate them (just as they are excluded for user-001).
Change `USER_ID` to user-003..006 to compare other real patients. In-sample, small n — not population accuracy."""),
    ("code", "viz.plot_tournament(USER_API, USER_ID)"),

    ("md", "## 8 · Predicted vs measured (glucose)\nEach method's predicted day-glucose curve overlaid on the measured CGM ground truth (live from the API)."),
    ("code", "viz.plot_overlay(USER_API, USER_ID)"),

    ("md", """---
**Regenerate headlessly** (no Jupyter needed): `python benchmarks/viz.py <run_dir>` writes every PNG to
`<run_dir>/plots/`. **Run the full curve**: `python benchmarks/run_scale_matrix.py --runners 1,2,3,6,8
--orchestrators 3` (each cell `--clean`-restarts at its replica count), then set `RUN_DIR` above to that run."""),
]


def _cell(kind, src):
    lines = src.split("\n")
    source = [ln + "\n" for ln in lines[:-1]] + [lines[-1]]
    if kind == "md":
        return {"cell_type": "markdown", "metadata": {}, "source": source}
    return {"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [], "source": source}


nb = {
    "cells": [_cell(k, s) for k, s in CELLS],
    "metadata": {
        "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
        "language_info": {"name": "python", "pygments_lexer": "ipython3"},
    },
    "nbformat": 4,
    "nbformat_minor": 5,
}

out = os.path.join(HERE, "visualize_results.ipynb")
with open(out, "w", encoding="utf-8") as f:
    json.dump(nb, f, indent=1)
print("wrote", out, "with", len(nb["cells"]), "cells")
