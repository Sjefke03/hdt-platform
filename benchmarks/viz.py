#!/usr/bin/env python3
"""viz.py — plotting engine for the HDT scale-test + VVUQ results.

The visualization notebook (`visualize_results.ipynb`) is a thin narrative that imports these
functions; keeping the logic here means it is directly executable/verifiable outside Jupyter
(`python benchmarks/viz.py` renders every figure headlessly to <run>/plots/).

Data sources:
  * a scale-matrix run dir  (results/<run_id>/matrix.json + per-cell JSONs, written by
    run_scale_matrix.py / closed_loop_load.py) — the performance figures;
  * the live user_api        (prediction-terms / -tournament / -vs-measured) — the VVUQ figures.

Every figure degrades gracefully: missing cells, a single-cell run, or an offline platform each
produce a labelled placeholder rather than an exception, so the notebook always runs top to bottom.

Pure stdlib + matplotlib (+ numpy). pandas is used only for the summary table if present.
"""
from __future__ import annotations

import glob
import json
import os
import re
import urllib.parse
import urllib.request
from typing import Optional

import matplotlib.pyplot as plt

HERE = os.path.dirname(os.path.abspath(__file__))
RESULTS_ROOT = os.path.join(HERE, "results")

# VVUQ figures target the REAL CGMacros cohort. user-001 is the SYNTHETIC seed (a perfect model on
# perfect self-generated data — its baseline/ogtt methods are artificially good), so it is EXCLUDED;
# the real T2D cohort is user-002..006. On real CGM-only patients the glucose tournament is
# edes-cgm vs baseline vs flat-baseline (ogtt3/ogtt4 never calibrate — no OGTT). The tournament is
# reported as a COHORT MEAN over the cohort; any per-patient figure (the overlay) uses DEFAULT_USER.
SYNTHETIC_USER = "user-001"
DEFAULT_USER = "user-004"
COHORT = ["user-002", "user-003", "user-004", "user-005", "user-006"]

# One deployment budget vs the model's own compute — the "overhead of deployment" split.
_COMPUTE_STAGE = "exec_ms"
_DEPLOY_STAGES = ["image_check_ms", "image_pull_ms", "create_ms", "io_put_ms", "start_ms", "io_get_ms"]


# ── loading ─────────────────────────────────────────────────────────────────────

def find_latest_run(results_root: str = RESULTS_ROOT) -> Optional[str]:
    """Newest results dir that contains a matrix.json (else None)."""
    cands = [d for d in glob.glob(os.path.join(results_root, "*")) if os.path.isdir(d)]
    cands = [d for d in cands if os.path.exists(os.path.join(d, "matrix.json"))]
    if not cands:
        return None
    return max(cands, key=os.path.getmtime)


def load_matrix(run_dir: str) -> dict:
    """Load {manifest, cells} from a run dir. Prefers matrix.json; falls back to scanning per-cell
    JSONs. Cells are sorted by requested runner count. Error-stub cells are dropped from `cells`
    (kept in `errors`)."""
    manifest, raw = {}, []
    mj = os.path.join(run_dir, "matrix.json")
    if os.path.exists(mj):
        with open(mj, encoding="utf-8") as f:
            d = json.load(f)
        manifest, raw = d.get("manifest", {}), d.get("cells", [])
    else:
        for p in glob.glob(os.path.join(run_dir, "*.json")):
            try:
                with open(p, encoding="utf-8") as f:
                    c = json.load(f)
                if isinstance(c, dict) and "label" in c and ("workflows" in c or "cell" in c):
                    raw.append(c)
            except (ValueError, OSError):
                continue
    good = [c for c in raw if "error" not in c and c.get("workflows")]
    errors = [c for c in raw if "error" in c]

    def _runners(c):
        return (c.get("cell") or {}).get("runners") or (c.get("replicas") or {}).get("runners_active") or 0
    good.sort(key=_runners)
    return {"manifest": manifest, "cells": good, "errors": errors, "run_dir": run_dir}


def _runners_of(c: dict) -> int:
    return (c.get("cell") or {}).get("runners") or (c.get("replicas") or {}).get("runners_active") or 0


_CELL_LABEL_RE = re.compile(r"R(\d+)_O(\d+)")


def _pretty_cell_label(label) -> str:
    """'R6_O3_CL' -> 'R6 O3' — one consistent "R<n> O<m>" style used across every figure title
    that names a cell, instead of some titles showing the raw '_CL'-suffixed label and others
    hand-building 'R{r}, O{o}' with a comma."""
    m = _CELL_LABEL_RE.match(label or "")
    return f"R{m.group(1)} O{m.group(2)}" if m else (label or "")


def summary_table(mx: dict):
    """A per-cell summary. Returns a pandas DataFrame if pandas is present, else a list of dicts."""
    rows = []
    for c in mx["cells"]:
        wf = c.get("workflows") or {}
        lat = wf.get("latency_ms") or {}
        res = c.get("resources") or {}
        rows.append({
            "label": c.get("label"), "runners": _runners_of(c),
            "orch": (c.get("cell") or {}).get("orchestrators") or (c.get("replicas") or {}).get("orchestrators_active"),
            "target_inflight": c.get("target_inflight"), "saturated": c.get("saturated"),
            "submitted": c.get("submitted_workflows"), "fired": c.get("workflows_fired_in_window"),
            "cap/s": c.get("cap_throughput_per_s"), "achieved/s": c.get("achieved_completed_per_s"),
            "err_rate": c.get("error_rate"),
            "lat_p50": lat.get("p50"), "lat_p95": lat.get("p95"), "lat_p99": lat.get("p99"),
            "cpu_s": res.get("cpu_seconds_total"), "gb_s": res.get("gb_seconds_total"),
        })
    try:
        import pandas as pd  # noqa
        return pd.DataFrame(rows)
    except ImportError:
        return rows


# ── helpers ─────────────────────────────────────────────────────────────────────

def _save(fig, save_dir, name):
    if save_dir:
        os.makedirs(save_dir, exist_ok=True)
        fig.savefig(os.path.join(save_dir, name), dpi=130, bbox_inches="tight")
    return fig


def _placeholder(msg, save_dir=None, name="placeholder.png"):
    fig, ax = plt.subplots(figsize=(7, 2))
    ax.axis("off")
    ax.text(0.5, 0.5, msg, ha="center", va="center", wrap=True, fontsize=11)
    return _save(fig, save_dir, name)


def api_get(base: str, path: str, unwrap: Optional[str] = None, timeout: float = 15.0, **params):
    """GET base+path?params → JSON; unwrap the given wrapper key if present ('stats'/'result'/
    'tournament'/'terms'). Returns {} on any error (offline-safe)."""
    url = base.rstrip("/") + path
    if params:
        url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            d = json.loads(resp.read().decode())
    except Exception:  # noqa: BLE001
        return {}
    if unwrap and isinstance(d, dict) and unwrap in d:
        return d[unwrap]
    return d


# ── performance figures ──────────────────────────────────────────────────────────

def plot_scaling(mx: dict, save_dir=None):
    """Headline: max sustained throughput (cap) vs runner replicas, with an ideal-linear
    reference anchored at the smallest measured point."""
    cells = mx["cells"]
    pts = [(_runners_of(c), c.get("cap_throughput_per_s") or c.get("achieved_completed_per_s"))
           for c in cells]
    pts = [(r, y) for r, y in pts if r and y is not None]
    if not pts:
        return _placeholder("No throughput data yet — run the matrix.", save_dir, "scaling.png")
    pts.sort()
    xs = [r for r, _ in pts]
    ys = [y for _, y in pts]
    fig, ax = plt.subplots(figsize=(7, 4.5))
    ax.plot(xs, ys, "-o", color="#c8102e", lw=2, ms=8, label="measured cap (completed wf/s)")
    if len(xs) >= 2:
        ideal = [ys[0] * (r / xs[0]) for r in xs]
        ax.plot(xs, ideal, "--", color="#888", lw=1.5, label=f"ideal-linear (from R={xs[0]})")
    ax.set_xlabel("executable_runner replicas (R)")
    ax.set_ylabel("throughput — completed workflows / s")
    ax.set_title("Horizontal scalability: max sustained throughput vs runners")
    ax.grid(alpha=0.3)
    ax.legend()
    if len(xs) == 1:
        ax.text(0.02, 0.02, "single cell — run --runners 1,2,3,6,8 for the curve",
                transform=ax.transAxes, fontsize=8, color="#a00")
    return _save(fig, save_dir, "scaling.png")


def plot_scaling_comparison(run_dir_a: str, run_dir_b: str, label_a: str = "O3-fixed",
                            label_b: str = "paired R=O", save_dir=None,
                            out_name: str = "scaling_comparison.png"):
    """Two scaling sweeps of the SAME workload, stacked onto one throughput-vs-runners plot (e.g.
    orchestrators held at 3 vs orchestrators scaled in lockstep with runners) — one measured-cap
    curve per run, each with its own ideal-linear reference anchored at its own smallest point, so
    the two orchestrator-scaling strategies read directly against each other."""
    mx_a, mx_b = load_matrix(run_dir_a), load_matrix(run_dir_b)
    fig, ax = plt.subplots(figsize=(7.5, 4.8))
    colors = {"a": "#c8102e", "b": "#2b8cbe"}
    any_pts = False
    for key, mx, label in (("a", mx_a, label_a), ("b", mx_b, label_b)):
        pts = [(_runners_of(c), c.get("cap_throughput_per_s") or c.get("achieved_completed_per_s"))
               for c in mx["cells"]]
        pts = [(r, y) for r, y in pts if r and y is not None]
        if not pts:
            continue
        any_pts = True
        pts.sort()
        xs = [r for r, _ in pts]
        ys = [y for _, y in pts]
        ax.plot(xs, ys, "-o", color=colors[key], lw=2, ms=8, label=f"{label} — measured cap (wf/s)")
        if len(xs) >= 2:
            ideal = [ys[0] * (r / xs[0]) for r in xs]
            ax.plot(xs, ideal, "--", color=colors[key], lw=1.2, alpha=0.5,
                    label=f"{label} — ideal-linear (from R={xs[0]})")
    if not any_pts:
        return _placeholder("No throughput data yet in either run.", save_dir, out_name)
    ax.set_xlabel("runner replicas (R)")
    ax.set_ylabel("throughput — completed workflows / s")
    ax.set_title(f"Horizontal scalability: {label_a} vs {label_b}")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
    return _save(fig, save_dir, out_name)


def plot_latency(mx: dict, save_dir=None):
    """End-to-end workflow latency percentiles per cell."""
    cells = [c for c in mx["cells"] if (c.get("workflows") or {}).get("latency_ms")]
    if not cells:
        return _placeholder("No latency data yet.", save_dir, "latency.png")
    labels = [f"R{_runners_of(c)}" for c in cells]
    x = range(len(cells))
    p50 = [(c["workflows"]["latency_ms"] or {}).get("p50") or 0 for c in cells]
    p95 = [(c["workflows"]["latency_ms"] or {}).get("p95") or 0 for c in cells]
    p99 = [(c["workflows"]["latency_ms"] or {}).get("p99") or 0 for c in cells]
    w = 0.26
    fig, ax = plt.subplots(figsize=(7, 4.5))
    ax.bar([i - w for i in x], [v / 1000 for v in p50], w, label="p50", color="#2b8cbe")
    ax.bar(list(x), [v / 1000 for v in p95], w, label="p95", color="#f0a202")
    ax.bar([i + w for i in x], [v / 1000 for v in p99], w, label="p99", color="#c8102e")
    ax.set_xticks(list(x))
    ax.set_xticklabels(labels)
    ax.set_ylabel("end-to-end latency (s)")
    ax.set_xlabel("cell (runner replicas)")
    ax.set_title("Workflow latency percentiles (created → finished)")
    ax.grid(alpha=0.3, axis="y")
    ax.legend()
    return _save(fig, save_dir, "latency.png")


def _perop_of(cell: dict) -> dict:
    return ((cell.get("db") or {}).get("per_operation")) or {}


def plot_perop_decomposition(mx: dict, label=None, save_dir=None):
    """Per operation type: model compute (exec) vs deployment overhead (image + container
    create/start + IO) — the de-lumping of execution_ms. Uses the chosen cell (default the
    largest-R cell that has per-op data)."""
    cells = [c for c in mx["cells"] if _perop_of(c)]
    if not cells:
        return _placeholder("No per-operation timing (DB metrics) available.", save_dir, "perop_decomp.png")
    cell = next((c for c in cells if c.get("label") == label), None) or max(cells, key=_runners_of)
    po = _perop_of(cell)
    steps = sorted(po.keys(), key=lambda s: -(po[s].get("stage_ms_avg", {}).get(_COMPUTE_STAGE, 0) or 0))
    compute = [(po[s].get("stage_ms_avg", {}) or {}).get(_COMPUTE_STAGE, 0) or 0 for s in steps]
    deploy = [sum((po[s].get("stage_ms_avg", {}) or {}).get(k, 0) or 0 for k in _DEPLOY_STAGES) for s in steps]
    y = range(len(steps))
    fig, ax = plt.subplots(figsize=(8, 0.6 * len(steps) + 1.6))
    ax.barh(list(y), [v / 1000 for v in compute], color="#2b8cbe", label="model compute (exec)")
    ax.barh(list(y), [v / 1000 for v in deploy], left=[v / 1000 for v in compute],
            color="#f0a202", label="deployment overhead (pull+create+start+IO)")
    for i, s in enumerate(steps):
        tot = (compute[i] + deploy[i]) / 1000
        n = (po[s].get("execution_ms") or {}).get("n")
        ax.text(tot, i, f"  {tot:.1f}s  (deploy {deploy[i] / 1000:.2f}s, n={n})", va="center", fontsize=8)
    ax.set_yticks(list(y))
    ax.set_yticklabels(steps)
    ax.set_xlabel("mean per-run time (s)")
    ax.set_title(f"Deployment vs compute per operation — {_pretty_cell_label(cell.get('label'))}")
    ax.margins(x=0.30)  # room for the per-bar annotations so the longest bar's text isn't clipped
    ax.legend(loc="upper right")
    ax.grid(alpha=0.3, axis="x")
    return _save(fig, save_dir, "perop_decomp.png")


def plot_perop_decomposition_comparison(run_dir_a: str, run_dir_b: str, label_a: str = "EDES",
                                        label_b: str = "cardio", cell_label: str = "R6_O3_CL",
                                        min_n: int = 10, save_dir=None,
                                        out_name: str = "perop_decomp_comparison.png"):
    """Deployment vs compute per operation, MERGED across two workload runs into one chart (e.g. the
    heavy EDES sweep's `predict` next to the light cardio sweep's three steps) — the single-run
    version only ever shows one workload's own operations, so a "the split holds across step sizes"
    claim needs both.

    `min_n` drops operations with too few samples to trust (bootstrap residual — e.g. Phase-9's
    one-off seed calibration bleeding into a cell's window, see the 2026-07-08 collect_perf fix):
    a real load-tested step's sample count tracks the submitted/completed count for that cell, while
    a residual is a handful of leftover executions. Silently keeping those would put a misleading
    high-cost bar back into the "what does this workload actually cost" picture — the same failure
    mode the min_n filter exists to catch, just resolved by omission this time instead of an n=
    annotation (there is no honest way to compare a 3-sample mean's uncertainty against a 122-sample
    one on the same bar)."""
    mx_a, mx_b = load_matrix(run_dir_a), load_matrix(run_dir_b)

    def _cell(mx):
        return next((c for c in mx["cells"] if c.get("label") == cell_label), None)

    cell_a, cell_b = _cell(mx_a), _cell(mx_b)
    if not cell_a or not cell_b:
        missing = [n for n, c in ((run_dir_a, cell_a), (run_dir_b, cell_b)) if not c]
        return _placeholder(f"No {cell_label} per-op data in: {', '.join(missing)}", save_dir, out_name)

    rows = []  # (label, origin, compute_ms, deploy_ms, n)
    for origin, cell in ((label_a, cell_a), (label_b, cell_b)):
        po = _perop_of(cell)
        for step, m in po.items():
            n = (m.get("execution_ms") or {}).get("n") or 0
            if n < min_n:
                continue
            stg = m.get("stage_ms_avg") or {}
            rows.append((step, origin, stg.get(_COMPUTE_STAGE, 0) or 0,
                        sum(stg.get(k, 0) or 0 for k in _DEPLOY_STAGES), n))
    if not rows:
        return _placeholder(f"No operation had >= {min_n} samples in either run.", save_dir, out_name)

    rows.sort(key=lambda r: -r[2])
    labels = [f"{s} ({o})" for s, o, _, _, _ in rows]
    y = range(len(rows))
    fig, ax = plt.subplots(figsize=(8.5, 0.6 * len(rows) + 1.6))
    ax.barh(list(y), [r[2] / 1000 for r in rows], color="#2b8cbe", label="model compute (exec)")
    ax.barh(list(y), [r[3] / 1000 for r in rows], left=[r[2] / 1000 for r in rows],
            color="#f0a202", label="deployment overhead (pull+create+start+IO)")
    for i, (_, _, compute, deploy, n) in enumerate(rows):
        tot = (compute + deploy) / 1000
        ax.text(tot, i, f"  {tot:.1f}s  (deploy {deploy / 1000:.2f}s, n={n})", va="center", fontsize=8)
    ax.set_yticks(list(y))
    ax.set_yticklabels(labels)
    ax.set_xlabel("mean per-run time (s)")
    ax.set_title(f"Deployment vs compute per operation — {label_a} vs {label_b} at "
                f"{_pretty_cell_label(cell_label)}")
    ax.margins(x=0.30)  # room for the per-bar annotations so the longest bar's text isn't clipped
    ax.legend(loc="upper right")
    ax.grid(alpha=0.3, axis="x")
    return _save(fig, save_dir, out_name)


def plot_perop_cost(mx: dict, label=None, save_dir=None):
    """Per-operation execution_ms p50/p95 (the cost classes: calibrate ≫ predict/accumulate ≫ steps)."""
    cells = [c for c in mx["cells"] if _perop_of(c)]
    if not cells:
        return _placeholder("No per-operation timing available.", save_dir, "perop_cost.png")
    cell = next((c for c in cells if c.get("label") == label), None) or max(cells, key=_runners_of)
    po = _perop_of(cell)
    steps = sorted(po.keys(), key=lambda s: -((po[s].get("execution_ms") or {}).get("p50") or 0))
    p50 = [((po[s].get("execution_ms") or {}).get("p50") or 0) / 1000 for s in steps]
    p95 = [((po[s].get("execution_ms") or {}).get("p95") or 0) / 1000 for s in steps]
    ns = [(po[s].get("execution_ms") or {}).get("n") for s in steps]
    x = range(len(steps))
    w = 0.4
    fig, ax = plt.subplots(figsize=(8, 4.5))
    ax.bar([i - w / 2 for i in x], p50, w, label="p50", color="#2b8cbe")
    ax.bar([i + w / 2 for i in x], p95, w, label="p95", color="#c8102e")
    ax.set_xticks(list(x))
    ax.set_xticklabels([f"{s}\n(n={n})" for s, n in zip(steps, ns)], rotation=30, ha="right")
    ax.set_ylabel("execution_ms (s)")
    ax.set_title(f"Per-operation cost — cell {cell.get('label')}")
    ax.grid(alpha=0.3, axis="y")
    ax.legend()
    return _save(fig, save_dir, "perop_cost.png")


def _prep_timeline(cell: dict) -> list:
    """The cell's timeline, padded to a properly EMPTY system where a clean drain warrants it.

    The collector stops sampling once in-flight falls to ~1, so a clean cool-down tail can end at 1
    rather than 0. When the tail is genuinely emptying (the backlog is already gone — queued == 0 —
    and only the last runs are finishing, in-flight ≤ the runner count), append one terminal
    timepoint at zero (in-flight series → 0; cumulative counts carried flat) so the figure visibly
    returns to empty. A run that already sampled down to 0, or a truncated/still-saturated capture
    (standing queue, in-flight ≫ runners), is left untouched — we complete a real drain, we don't
    fabricate one."""
    tl = list(cell["timeline"])
    r = _runners_of(cell) or 1
    lastif = (tl[-1].get("in_flight") or 0) if tl else 0
    if tl and 0 < lastif <= r and (tl[-1].get("queued") or 0) == 0:
        last = tl[-1]
        dt = 2.0
        if len(tl) >= 2 and last.get("t") is not None and tl[-2].get("t") is not None:
            dt = max(0.5, round(last["t"] - tl[-2]["t"], 1))
        tl.append({"t": round((last.get("t") or 0) + dt, 1),
                   "in_flight": 0, "executing": 0, "queued": 0, "running_services": 0,
                   "runners_active": last.get("runners_active"),
                   "completed": last.get("completed"), "submitted": last.get("submitted")})
    return tl


def _draw_timeline(ax, cell: dict, tl: list):
    """Draw one cell's closed-loop control trace onto `ax` (+ a twin `ax2` for the cumulative
    right-axis series). Titles/legends are left to the caller so single-cell and side-by-side
    comparison figures can lay them out differently.

      LEFT axis (`ax`) — requests / executable runs in flight (for the default single-step EDES
      predictor one service == one executable run, so these coincide; for a multi-step service
      they count the individual STEPS):
        * in-flight = dispatched but not finished (the quantity the loop bounds to `max-requests-in-flight`);
        * executing = currently on a runner (pins at the runner count under saturation);
        * queued    = waiting for a free runner;
        * services in flight = whole workflows running (overlaps in-flight when 1 service = 1 executable).
      RIGHT axis (`ax2`) — CUMULATIVE counts from run start (both rebased to 0): requests SUBMITTED
      vs services FINISHED. Their vertical gap is the outstanding backlog."""
    t = [s.get("t") for s in tl]
    ax.plot(t, [s.get("in_flight") for s in tl], "-o", ms=3, color="#c8102e",
            label="in-flight (dispatched, not finished)")
    ax.plot(t, [s.get("executing") for s in tl], "-", color="#2b8cbe", label="executing")
    ax.plot(t, [s.get("queued") for s in tl], "-", color="#f0a202", label="queued")
    if any(s.get("running_services") is not None for s in tl):
        ax.plot(t, [s.get("running_services") for s in tl], "-", color="#555555", lw=1, alpha=0.6,
                label="services in flight (whole workflows)")
    tgt = cell.get("target_inflight")
    if tgt:
        ax.axhline(tgt, ls="--", color="#333", lw=1, label=f"max requests in-flight = {tgt}")
    r = _runners_of(cell)
    if r:
        ax.axhline(r, ls=":", color="#2b8cbe", lw=1, label=f"executable_runner replicas = {r}")
    ax.set_xlabel("time (s)")
    ax.set_ylim(bottom=0)
    ax.grid(alpha=0.3)

    ax2 = ax.twinx()
    sub = [s.get("submitted") for s in tl]
    sbase = next((v for v in sub if v is not None), 0) or 0
    ax2.plot(t, [(v - sbase) if v is not None else None for v in sub], "--", color="#6a3d9a", lw=1.6,
             label="requests submitted (cumulative)")
    comp = [s.get("completed") for s in tl]
    cbase = next((v for v in comp if v is not None), 0) or 0   # rebase cumulative to 0 at run start
    ax2.plot(t, [(v - cbase) if v is not None else None for v in comp], "-", color="#2e8b57", lw=1.8,
             label="services finished (cumulative)")
    ax2.set_ylim(bottom=0)
    return ax2


def plot_timeline(mx: dict, label=None, save_dir=None):
    """Closed-loop control timeline for one cell. See `_draw_timeline` for the series legend.

    The trace runs measurement (admit up to the target) THEN a cool-down (no new load) so the backlog
    trickles back to ~0 rather than ending at peak."""
    cells = [c for c in mx["cells"] if c.get("timeline")]
    if not cells:
        return _placeholder("No timeline (closed-loop) data — feed mode has none.", save_dir, "timeline.png")
    cell = next((c for c in cells if c.get("label") == label), None) or max(cells, key=_runners_of)
    tl = _prep_timeline(cell)
    fig, ax = plt.subplots(figsize=(9.5, 5.2))
    ax2 = _draw_timeline(ax, cell, tl)
    ax.set_ylabel("requests in flight (executable runs; 1:1 for single-step EDES)")
    ax2.set_ylabel("cumulative from run start — requests submitted / services finished", color="#2e8b57")
    ax.set_title(f"Service stress test ({_pretty_cell_label(cell.get('label'))})")
    lines, labs = ax.get_legend_handles_labels()
    l2, la2 = ax2.get_legend_handles_labels()
    ax.legend(lines + l2, labs + la2, loc="upper left", fontsize=7)
    return _save(fig, save_dir, "timeline.png")


def plot_r6_stress_comparison(run_dir_a: str, run_dir_b: str, label_a: str = "EDES (heavy)",
                              label_b: str = "Cardiorespiratory (light)", cell_label: str = "R6_O3_CL",
                              save_dir=None, out_name: str = "stress_test_r6_comparison.png"):
    """Side-by-side R6/O3 stress-test timelines from two different runs (e.g. the heavy EDES sweep
    vs the light cardiorespiratory sweep), sharing ONE legend placed in a middle column between the
    two plots — the two panels use an identical series set, so a legend per panel would just be
    repeated clutter."""
    mx_a, mx_b = load_matrix(run_dir_a), load_matrix(run_dir_b)

    def _find(mx):
        return next((c for c in mx["cells"] if c.get("label") == cell_label and c.get("timeline")), None)

    cell_a, cell_b = _find(mx_a), _find(mx_b)
    if not cell_a or not cell_b:
        missing = [n for n, c in ((run_dir_a, cell_a), (run_dir_b, cell_b)) if not c]
        return _placeholder(f"No {cell_label} timeline in: {', '.join(missing)}", save_dir, out_name)

    fig = plt.figure(figsize=(14, 5.4))
    gs = fig.add_gridspec(1, 3, width_ratios=[5, 1.4, 5])
    ax_a = fig.add_subplot(gs[0, 0])
    ax_legend = fig.add_subplot(gs[0, 1])
    ax_b = fig.add_subplot(gs[0, 2])

    tl_a, tl_b = _prep_timeline(cell_a), _prep_timeline(cell_b)
    ax2_a = _draw_timeline(ax_a, cell_a, tl_a)
    ax2_b = _draw_timeline(ax_b, cell_b, tl_b)

    ax_a.set_ylabel("requests in flight (executable runs)")
    ax2_b.set_ylabel("cumulative from run start — submitted / finished", color="#2e8b57")
    ax_b.set_ylabel("")

    ax_a.set_title(f"{label_a} — {_pretty_cell_label(cell_a.get('label'))}")
    ax_b.set_title(f"{label_b} — {_pretty_cell_label(cell_b.get('label'))}")

    lines, labs = ax_a.get_legend_handles_labels()
    l2, la2 = ax2_a.get_legend_handles_labels()
    ax_legend.axis("off")
    ax_legend.legend(lines + l2, labs + la2, loc="center", fontsize=8, frameon=False)

    fig.suptitle(f"Service stress test — {_pretty_cell_label(cell_label)}, heavy vs light workload")
    fig.tight_layout(rect=[0, 0, 1, 0.94])
    return _save(fig, save_dir, out_name)


def plot_resources(mx: dict, save_dir=None):
    """CPU-seconds and GB-seconds per role, per cell."""
    cells = [c for c in mx["cells"] if (c.get("resources") or {}).get("cpu_seconds")]
    if not cells:
        return _placeholder("No resource samples (docker stats) available.", save_dir, "resources.png")
    labels = [f"R{_runners_of(c)}" for c in cells]
    x = range(len(cells))
    runners_cpu = [(c["resources"]["cpu_seconds"] or {}).get("executable_runners", 0) for c in cells]
    orch_cpu = [(c["resources"]["cpu_seconds"] or {}).get("orchestrator", 0) for c in cells]
    gb = [(c["resources"].get("gb_seconds_total")) for c in cells]
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(11, 4.2))
    a1.bar(list(x), runners_cpu, 0.6, label="executable_runners", color="#2b8cbe")
    a1.bar(list(x), orch_cpu, 0.6, bottom=runners_cpu, label="orchestrator", color="#f0a202")
    a1.set_xticks(list(x)); a1.set_xticklabels(labels); a1.set_ylabel("CPU-seconds")
    a1.set_title("CPU-seconds per role"); a1.grid(alpha=0.3, axis="y"); a1.legend()
    a2.bar(list(x), gb, 0.6, color="#4a7")
    a2.set_xticks(list(x)); a2.set_xticklabels(labels); a2.set_ylabel("GB-seconds (total)")
    a2.set_title("Memory-time (GB-seconds)"); a2.grid(alpha=0.3, axis="y")
    fig.suptitle("Marginal compute cost per cell")
    fig.tight_layout(rect=[0, 0, 1, 0.92])
    return _save(fig, save_dir, "resources.png")


# ── VVUQ figures (live API) ────────────────────────────────────────────────────

# Display-name overrides for method codes — the API returns the platform's internal method id
# ("cgm"), but the EDES-specific CGM predictor reads clearer alongside "ogtt3"/"ogtt4"/"baseline"
# as "edes-cgm" (matching the edes-cgm-prediction service name used everywhere else).
_METHOD_DISPLAY = {"cgm": "edes-cgm"}


def _tournament_agg(base: str, users: list) -> dict:
    """Fetch + aggregate the cohort tournament into predicted_term_code -> {display, unit,
    rmse:{method:[per-user]}, moe:{method:[per-user]}}."""
    agg: dict = {}
    for u in users:
        terms = api_get(base, "/user/prediction-terms", unwrap="terms", user_id=u) or []
        for term in terms:
            code = term["predicted_term"]
            tour = api_get(base, "/user/prediction-tournament", unwrap="tournament",
                           user_id=u, term=code)
            st = [s for s in (tour.get("standings") or [])
                  if s.get("metrics") and (s["metrics"].get("predicted_term_code") == code)]
            if not st:
                continue
            slot = agg.setdefault(code, {"display": term.get("display", code),
                                         "unit": term.get("unit", ""), "rmse": {}, "moe": {}})
            for s in st:
                rmse = (s.get("metrics") or {}).get("rmse")
                if rmse is None:
                    continue
                m = s["method"]
                slot["rmse"].setdefault(m, []).append(rmse)
                moe = s.get("margin_of_error") or (s.get("metrics") or {}).get("margin_of_error")
                if moe is not None:
                    slot["moe"].setdefault(m, []).append(moe)
    return agg


def _render_tournament(agg: dict, users: list, save_dir=None, out_name: str = "tournament.png"):
    """The actual plotting, split out from the API fetch so it's testable with a synthetic `agg`
    (no live platform needed) — see `plot_tournament` for the fetch + the field semantics."""
    if not agg:
        return _placeholder("No verifiable prediction terms across the cohort "
                            "(platform offline or no scored data).", save_dir, out_name)
    codes = list(agg.keys())
    fig, axes = plt.subplots(1, len(codes), figsize=(6.5 * len(codes), 4.0), squeeze=False)
    for ax, code in zip(axes[0], codes):
        slot = agg[code]
        methods = sorted(slot["rmse"], key=lambda m: sum(slot["rmse"][m]) / len(slot["rmse"][m]))
        means, errs = [], []
        for m in methods:
            vals = slot["rmse"][m]
            mean = sum(vals) / len(vals)
            if len(vals) >= 2:                       # ±SD across patients
                err = (sum((v - mean) ** 2 for v in vals) / (len(vals) - 1)) ** 0.5
            else:                                    # single patient — fall back to its margin of error
                err = (slot["moe"].get(m) or [0.0])[0]
            means.append(mean); errs.append(err)
        colors = ["#c8102e" if "flat" in m else "#2b8cbe" for m in methods]
        ax.bar(range(len(methods)), means, yerr=errs, capsize=4, color=colors)
        ax.set_xticks(range(len(methods)))
        ax.set_xticklabels([_METHOD_DISPLAY.get(m, m) for m in methods], rotation=25, ha="right")
        ax.set_ylabel(f"RMSE ({slot['unit']})")
        ax.set_title(slot["display"])  # the shared "(cohort mean ± SD...)" note lives in the suptitle
        ax.grid(alpha=0.3, axis="y")
    # One shared note (not repeated per panel — every panel is the same cohort/stat definition).
    fig.suptitle(f"VVUQ tournament — cohort mean $\\pm$ SD over n={len(users)} real patients "
                f"(lower = better; in-sample)", y=0.98)
    # subplots_adjust (not tight_layout) — tight_layout reserves a much bigger gap than the
    # suptitle actually needs whenever a figure-level suptitle is present alongside per-axes
    # titles; a fixed top fraction gives a tight, predictable gap instead.
    fig.subplots_adjust(top=0.82, bottom=0.22, wspace=0.35)
    return _save(fig, save_dir, out_name)


def plot_tournament(base: str, user_id: str = DEFAULT_USER, save_dir=None, cohort=None):
    """VVUQ tournament as a COHORT MEAN. Per verifiable term, each method's RMSE is averaged across
    the real T2D cohort (`cohort`, default COHORT; the synthetic user-001 is excluded), the bar is
    the cohort mean and the error bar is ±SD across patients (n annotated per bar; a single-patient
    term falls back to that patient's margin of error). The flat-baseline no-skill floor is red — a
    mechanistic method has skill only if its cohort-mean bar beats it. Aggregating over patients
    (not one patient) is the honest population read; per-patient curves live in plot_overlay.
    `user_id` is accepted for call-site compatibility but the tournament is cohort-level."""
    users = cohort or COHORT
    agg = _tournament_agg(base, users)
    return _render_tournament(agg, users, save_dir, "tournament.png")


def plot_overlay(base: str, user_id: str = DEFAULT_USER,
                 term: str = "HDT-EDES-CUMULATIVE-GLUCOSE", save_dir=None):
    """Predicted glucose curve per method overlaid on the measured CGM, for one term/day."""
    terms = api_get(base, "/user/prediction-terms", unwrap="terms", user_id=user_id) or []
    tinfo = next((t for t in terms if t["predicted_term"] == term), None)
    if not tinfo:
        return _placeholder("No overlay data (platform offline or term absent).", save_dir, "overlay.png")
    fig, ax = plt.subplots(figsize=(9, 5))
    measured_drawn = False
    cmap = plt.get_cmap("tab10")
    for i, method in enumerate(tinfo.get("methods", [])):
        ov = api_get(base, "/user/prediction-vs-measured", unwrap="result",
                     user_id=user_id, term=term, method=method)
        if ov.get("status") != "ok":
            continue
        if not measured_drawn:
            m = ov["measured"]
            ax.plot(m["timestamps_min"], m["values"], ".", color="#333", ms=4, label="measured CGM")
            measured_drawn = True
        p = ov["predicted"]
        rmse = (ov.get("score") or {}).get("rmse")
        lbl = f"{method}" + (f" (RMSE {rmse:.2f})" if rmse is not None else "")
        ax.plot(p["timestamps_min"], p["values"], "-", color=cmap(i % 10), lw=1.6,
                label=lbl + (" — flat floor" if "flat" in method else ""))
    if not measured_drawn:
        return _placeholder("No scored predictions to overlay yet (seed a day + scoring).",
                            save_dir, "overlay.png")
    ax.set_xlabel("time (min from day start)")
    ax.set_ylabel(f"glucose ({tinfo.get('unit', 'mmol/L')})")
    ax.set_title(f"{tinfo.get('display', term)} — predicted vs measured (user {user_id})")
    ax.grid(alpha=0.3)
    ax.legend(fontsize=8)
    return _save(fig, save_dir, "overlay.png")


# ── headless entry point ──────────────────────────────────────────────────────────

def main(run_dir: Optional[str] = None, base: str = "http://localhost:18000",
         user_id: str = DEFAULT_USER) -> int:
    plt.switch_backend("Agg")  # headless
    run_dir = run_dir or find_latest_run()
    if not run_dir:
        print("[viz] no matrix run found under", RESULTS_ROOT)
        return 1
    mx = load_matrix(run_dir)
    out = os.path.join(run_dir, "plots")
    print(f"[viz] run_dir={run_dir}  cells={len(mx['cells'])}  errors={len(mx['errors'])}  -> {out}")
    plot_scaling(mx, out)
    plot_latency(mx, out)
    plot_perop_decomposition(mx, save_dir=out)
    plot_perop_cost(mx, save_dir=out)
    plot_timeline(mx, save_dir=out)
    plot_resources(mx, out)
    plot_tournament(base, user_id, out)
    plot_overlay(base, user_id, save_dir=out)
    made = sorted(os.path.basename(p) for p in glob.glob(os.path.join(out, "*.png")))
    print(f"[viz] wrote {len(made)} figures: {made}")
    return 0


def main_compare(run_dir_a: Optional[str] = None, run_dir_b: Optional[str] = None) -> int:
    """Render the shared-legend R6/O3 heavy-vs-light stress-test comparison to
    results/stress_test_r6_comparison.png. Defaults to the two canonical folders documented in
    RESULTS_GUIDE.md (sweep_edes = heavy EDES, sweep2_r1r3r6 = light cardiorespiratory)."""
    plt.switch_backend("Agg")
    run_dir_a = run_dir_a or os.path.join(RESULTS_ROOT, "sweep_edes")
    run_dir_b = run_dir_b or os.path.join(RESULTS_ROOT, "sweep2_r1r3r6")
    for d in (run_dir_a, run_dir_b):
        if not os.path.isdir(d):
            print(f"[viz] --compare: missing run dir {d}")
            return 1
    plot_r6_stress_comparison(run_dir_a, run_dir_b, save_dir=RESULTS_ROOT)
    print(f"[viz] wrote {os.path.join(RESULTS_ROOT, 'stress_test_r6_comparison.png')}")
    plot_perop_decomposition_comparison(run_dir_a, run_dir_b, save_dir=RESULTS_ROOT)
    print(f"[viz] wrote {os.path.join(RESULTS_ROOT, 'perop_decomp_comparison.png')}")
    return 0


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "--compare":
        raise SystemExit(main_compare(*sys.argv[2:4]))
    raise SystemExit(main(run_dir=(sys.argv[1] if len(sys.argv) > 1 else None)))
