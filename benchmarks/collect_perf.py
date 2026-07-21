#!/usr/bin/env python3
"""collect_perf.py — the HDT scale-test performance collector.

Gathers, for ONE scale-matrix cell (a fixed RUNNER_REPLICAS x ORCH_REPLICAS x offered
load), the empirical numbers the thesis performance chapter reports — from THREE sources,
correlated into one result row:

  1. Host resource   — samples `docker stats` for the executable_runners + orchestrator
                       containers over a window and integrates CPU% and memory into
                       CPU-seconds and GB-seconds (per role + total). Portable: uses the
                       docker CLI, so it works on Windows/Docker Desktop and Linux alike.
  2. API timing      — polls GET /system-performance (management_data_manager) for live
                       throughput (delta completed / wall), backlog (executing vs queued),
                       latency percentiles (p50/p90/p95/p99), and the
                       orchestrator/runner instance roster.
  3. DB truth        — reads the workflow_execution / workflow_run tables (psycopg2 if
                       available, else `docker exec hdt_db psql`) for per-operation
                       execution_ms + the per-stage breakdown (stage_timings) grouped by
                       CWL step_id, end-to-end latency, and the pickup->orchestrator ingress
                       gap — and computes offline p50/p95/p99 distributions per operation type.

It does NOT generate load — run feed_cgm.py (workflow-firing load: seed+calibrate then meals,
or panels; NOT the --no-seed fire-hose, which scores in-process and never touches the runner
tier) in one terminal, and this collector in another. Pass --offered-rps (feed_cgm's reported
send rate) so the collector records the achieved-vs-offered ratio — the discriminator that
tells a runner-scarcity knee apart from an ingress bottleneck.

This is pure stdlib (+ optional psycopg2). No platform code is imported.

Examples
--------
  # sample for 60s at 2s cadence while feed_cgm drives load, label the cell, record offered rate
  python benchmarks/collect_perf.py --label R6_O3_U20 --duration 60 --interval 2 --offered-rps 45

  # a single settled snapshot (no window integration of resources)
  python benchmarks/collect_perf.py --label baseline_1x1 --once
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from typing import Optional

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
RESULTS_DIR_DEFAULT = os.path.join(HERE, "results")

# ── small helpers ──────────────────────────────────────────────────────────────

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _percentiles(values, pcts=(50, 90, 95, 99)) -> dict:
    """Linear-interpolated percentiles over a numeric sample (None-safe)."""
    vals = sorted(v for v in values if v is not None)
    out = {f"p{p}": None for p in pcts}
    if not vals:
        return {"n": 0, "avg": None, "min": None, "max": None, **out}
    n = len(vals)

    def pct(p):
        if n == 1:
            return vals[0]
        k = (n - 1) * (p / 100.0)
        f = int(k)
        if f + 1 >= n:
            return vals[-1]
        return vals[f] + (vals[f + 1] - vals[f]) * (k - f)

    out = {f"p{p}": round(pct(p), 2) for p in pcts}
    return {"n": n, "avg": round(sum(vals) / n, 2), "min": vals[0], "max": vals[-1], **out}


# ── 1. host resource sampling (docker stats) ─────────────────────────────────────

def _parse_mem_to_gb(mem_field: str) -> float:
    """'123.4MiB / 7.5GiB' -> used GB. Handles B/KiB/MiB/GiB (docker's units)."""
    used = mem_field.split("/")[0].strip()
    num = "".join(c for c in used if (c.isdigit() or c == "."))
    unit = "".join(c for c in used if c.isalpha()).upper()
    try:
        val = float(num)
    except ValueError:
        return 0.0
    factor = {"B": 1e-9, "KIB": 1e-6, "MIB": 1e-3, "GIB": 1.0,
              "KB": 1e-6, "MB": 1e-3, "GB": 1.0}.get(unit, 1e-3)
    return val * factor


def _docker_stats_snapshot() -> list:
    """One `docker stats --no-stream` reading: [{name, cpu_frac, mem_gb}, ...]."""
    try:
        out = subprocess.run(
            ["docker", "stats", "--no-stream", "--format", "{{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}"],
            capture_output=True, text=True, timeout=30,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        print(f"[collect_perf] docker stats unavailable: {exc}", file=sys.stderr)
        return []
    rows = []
    for line in out.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        name, cpu, mem = parts
        try:
            cpu_frac = float(cpu.strip().rstrip("%")) / 100.0
        except ValueError:
            cpu_frac = 0.0
        rows.append({"name": name.strip(), "cpu_frac": cpu_frac, "mem_gb": _parse_mem_to_gb(mem)})
    return rows


def _role(name: str) -> str:
    n = name.lower()
    if "executable_runners" in n or "model-runners" in n:
        return "executable_runners"
    if "orchestrator" in n:
        return "orchestrator"
    return "other"


def sample_resources(duration_s: float, interval_s: float) -> dict:
    """Integrate CPU-seconds + GB-seconds per role over a sampling window.

    CPU-seconds ~= sum(cpu_frac_i * dt); GB-seconds ~= sum(mem_gb_i * dt). Reported per role
    (executable_runners / orchestrator) + total, plus the peak concurrent container count per role."""
    roles = ("executable_runners", "orchestrator")
    cpu_s = {r: 0.0 for r in roles}
    gb_s = {r: 0.0 for r in roles}
    peak_ct = {r: 0 for r in roles}
    n_samples = 0
    t_end = time.time() + max(duration_s, 0.0)
    while True:
        snap = _docker_stats_snapshot()
        by_role = {r: [] for r in roles}
        for c in snap:
            r = _role(c["name"])
            if r in by_role:
                by_role[r].append(c)
        for r in roles:
            peak_ct[r] = max(peak_ct[r], len(by_role[r]))
            cpu_s[r] += sum(c["cpu_frac"] for c in by_role[r]) * interval_s
            gb_s[r] += sum(c["mem_gb"] for c in by_role[r]) * interval_s
        n_samples += 1
        if time.time() >= t_end:
            break
        time.sleep(interval_s)
    return {
        "n_samples": n_samples, "interval_s": interval_s,
        "cpu_seconds": {r: round(cpu_s[r], 2) for r in roles},
        "gb_seconds": {r: round(gb_s[r], 2) for r in roles},
        "cpu_seconds_total": round(sum(cpu_s.values()), 2),
        "gb_seconds_total": round(sum(gb_s.values()), 2),
        "peak_container_count": peak_ct,
    }


# ── 2. API timing (GET /system-performance) ──────────────────────────────────────

def fetch_system_performance(api_base: str) -> dict:
    """GET /system-performance and return the metrics block. The management API wraps every
    response as {"correlation_id": ..., "stats": {instances, workflows, queue, ...}}, so we
    unwrap to the inner `stats` object (older/raw responses that are already flat pass through)."""
    url = api_base.rstrip("/") + "/system-performance"
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            d = json.loads(resp.read().decode())
    except Exception as exc:  # noqa: BLE001
        print(f"[collect_perf] GET {url} failed: {exc}", file=sys.stderr)
        return {}
    if isinstance(d, dict) and isinstance(d.get("stats"), dict):
        return d["stats"]
    return d if isinstance(d, dict) else {}


# ── 3. DB truth (platform timing tables, per-operation timing) ───────────────────────────────

# Per-operation cost + queue wait, grouped by CWL step_id (the operation type). stage_timings
# is the per-stage breakdown; we pull the raw rows and percentile them in Python.
#
# `window_start_iso`, when given, restricts every query to rows that finished at/after that
# instant — i.e. THIS cell's own measurement window. Without it, "ORDER BY finished_at DESC
# LIMIT 5000" silently pulls in whatever ran most recently on the shared DB: start_demo's Phase-9
# bootstrap (which always fires EDES calibrate/predict/accumulate, regardless of which service this
# cell is actually load-testing) or a PRIOR cell/sweep's leftover rows. That cross-contamination is
# what made e.g. the light cardiorespiratory sweep's per-op figures show EDES calibrate dominating
# the chart. window_start_iso is always code-generated (never user input), so it is safely inlined
# as a timestamptz literal rather than parameter-bound (the docker-exec-psql fallback has no
# parameter binding).


def _sql_per_op(window_start_iso: Optional[str] = None) -> str:
    where_window = f" AND finished_at >= '{window_start_iso}'::timestamptz" if window_start_iso else ""
    return (
        "SET search_path TO execution, public; "
        "SELECT step_id, execution_ms, step_queue_wait_ms, step_total_ms "
        f"FROM workflow_run WHERE finished_at IS NOT NULL{where_window} "
        "ORDER BY finished_at DESC LIMIT 5000;"
    )


def _sql_e2e(window_start_iso: Optional[str] = None) -> str:
    where_window = f" AND finished_at >= '{window_start_iso}'::timestamptz" if window_start_iso else ""
    return (
        "SET search_path TO execution, public; "
        "SELECT EXTRACT(EPOCH FROM (finished_at - created_at))*1000 AS e2e_ms, ingress_latency_ms "
        f"FROM workflow_execution WHERE status='COMPLETE' AND finished_at IS NOT NULL{where_window} "
        "ORDER BY finished_at DESC LIMIT 5000;"
    )


def _sql_stages(window_start_iso: Optional[str] = None) -> str:
    where_window = f" AND finished_at >= '{window_start_iso}'::timestamptz" if window_start_iso else ""
    return (
        "SET search_path TO execution, public; "
        f"SELECT step_id, stage_timings::text FROM workflow_run "
        f"WHERE stage_timings IS NOT NULL{where_window} ORDER BY finished_at DESC LIMIT 5000;"
    )


def _run_psql(sql: str, dsn_env: dict) -> list:
    """Run one SQL, return rows as lists of string fields. psycopg2 if importable, else
    `docker exec hdt_db psql` (portable, needs no host DB driver or published port)."""
    try:
        import psycopg2  # type: ignore
        conn = psycopg2.connect(
            host=dsn_env["host"], port=dsn_env["port"], dbname=dsn_env["name"],
            user=dsn_env["user"], password=dsn_env["password"], connect_timeout=10,
        )
        try:
            with conn.cursor() as cur:
                cur.execute(sql)
                return [[("" if v is None else str(v)) for v in row] for row in cur.fetchall()]
        finally:
            conn.close()
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001
        print(f"[collect_perf] psycopg2 query failed ({exc}); trying docker exec psql", file=sys.stderr)
    # Fallback: docker exec into the hdt_db container.
    try:
        out = subprocess.run(
            ["docker", "exec", "-i", dsn_env["container"], "psql", "-U", dsn_env["user"],
             "-d", dsn_env["name"], "-t", "-A", "-F", "\x1f", "-c", sql],
            capture_output=True, text=True, timeout=60,
            env={**os.environ, "PGPASSWORD": dsn_env["password"]},
        )
        rows = []
        for line in out.stdout.splitlines():
            line = line.strip()
            if line:
                rows.append(line.split("\x1f"))
        return rows
    except Exception as exc:  # noqa: BLE001
        print(f"[collect_perf] docker exec psql failed: {exc}", file=sys.stderr)
        return []


def collect_db_metrics(dsn_env: dict, window_start_iso: Optional[str] = None) -> dict:
    """Per-operation + end-to-end DB truth. Pass `window_start_iso` (UTC ISO timestamp) to scope
    every query to rows finished at/after that instant — the caller's own measurement window —
    instead of whatever finished most recently platform-wide (see the module-level note above)."""
    per_op_rows = _run_psql(_sql_per_op(window_start_iso), dsn_env)
    by_step_exec, by_step_wait = {}, {}
    for row in per_op_rows:
        if len(row) < 4:
            continue
        step, exec_ms, wait_ms, _total = row[0], row[1], row[2], row[3]
        by_step_exec.setdefault(step, []).append(_to_float(exec_ms))
        by_step_wait.setdefault(step, []).append(_to_float(wait_ms))

    stage_rows = _run_psql(_sql_stages(window_start_iso), dsn_env)
    by_step_stage = {}
    for row in stage_rows:
        if len(row) < 2:
            continue
        step = row[0]
        try:
            stages = json.loads(row[1])
        except (ValueError, TypeError):
            continue
        agg = by_step_stage.setdefault(step, {})
        for k, v in (stages or {}).items():
            agg.setdefault(k, []).append(v)

    e2e_rows = _run_psql(_sql_e2e(window_start_iso), dsn_env)
    e2e_ms = [_to_float(r[0]) for r in e2e_rows if r and r[0]]
    ingress_ms = [_to_float(r[1]) for r in e2e_rows if len(r) > 1 and r[1]]

    per_op = {}
    for step in sorted(set(by_step_exec) | set(by_step_stage)):
        per_op[step] = {
            "execution_ms": _percentiles(by_step_exec.get(step, [])),
            "queue_wait_ms": _percentiles(by_step_wait.get(step, [])),
            "stage_ms_avg": {k: round(sum(v) / len(v), 1)
                             for k, v in by_step_stage.get(step, {}).items() if v},
        }
    return {
        "per_operation": per_op,
        "end_to_end_ms": _percentiles(e2e_ms),
        "ingress_latency_ms": _percentiles(ingress_ms),
    }


def _to_float(x):
    try:
        return float(x)
    except (ValueError, TypeError):
        return None


# ── reusable cell collection (imported by run_scale_matrix.py) ──────────────────

def default_dsn_env(db_container: str = "hdt_db") -> dict:
    """DB connection params from the environment (falls back to the code/.env defaults)."""
    return {
        "host": os.environ.get("DB_HOST", "localhost"),
        "port": os.environ.get("DB_HOST_PORT", os.environ.get("DB_PORT", "5432")),
        "name": os.environ.get("DB_NAME", "platform"),
        "user": os.environ.get("DB_USER", "platform"),
        "password": os.environ.get("DB_PASS", "platformpass"),
        "container": db_container,
    }


def collect_cell(label: str, api: str = "http://localhost:18001", duration: float = 60.0,
                 interval: float = 2.0, once: bool = False, offered_rps=None,
                 no_db: bool = False, dsn_env: dict = None) -> dict:
    """Gather ONE cell's metrics and RETURN the result dict (writes nothing). Samples the
    resource window (during which load should be running), brackets it with two
    /system-performance snapshots for achieved throughput, and reads the per-op
    distributions. Reused by both the standalone collector and the matrix driver."""
    dsn_env = dsn_env or default_dsn_env()
    print(f"[collect_perf] cell={label} api={api} "
          f"{'single snapshot' if once else f'window={duration}s @ {interval}s'}", flush=True)

    sp_start = fetch_system_performance(api)
    t_start = time.time()
    window_start_iso = _now_iso()  # scope the DB per-op query to this window (see _sql_per_op)
    resources = None if once else sample_resources(duration, interval)
    sp_end = fetch_system_performance(api)
    t_wall = time.time() - t_start

    def _completed(sp):
        return ((sp.get("workflows") or {}).get("completed")) or 0

    def _total(sp):
        return ((sp.get("workflows") or {}).get("total")) or 0

    achieved = None
    fired = None
    if sp_start and sp_end and t_wall > 0:
        achieved = round((_completed(sp_end) - _completed(sp_start)) / t_wall, 3)
        fired = _total(sp_end) - _total(sp_start)

    db = None if no_db else collect_db_metrics(dsn_env, window_start_iso=window_start_iso)

    wf = (sp_end.get("workflows") or {})
    q = (sp_end.get("queue") or {})
    inst = (sp_end.get("instances") or {})
    completed, failed = wf.get("completed"), wf.get("failed")
    err_rate = (round(failed / (completed + failed), 4)
                if (completed is not None and failed) else (0.0 if completed else None))
    return {
        "label": label,
        "collected_at": _now_iso(),
        "wall_s": round(t_wall, 1),
        "offered_rps": offered_rps,
        "workflows_fired_in_window": fired,
        "achieved_completed_per_s": achieved,
        "achieved_vs_offered": (round(achieved / offered_rps, 3)
                                if achieved and offered_rps else None),
        "error_rate": err_rate,
        "replicas": {
            "orchestrators_active": (inst.get("orchestrators") or {}).get("active"),
            "runners_active": (inst.get("runners") or {}).get("active"),
        },
        "workflows": {
            "completed": completed, "failed": failed, "in_flight": wf.get("in_flight"),
            "latency_ms": wf.get("latency_ms"),   # carries p50/p90/p95/p99
        },
        "queue": {
            "in_flight_runs": q.get("in_flight_runs"), "executing": q.get("executing"),
            "queued": q.get("queued"), "queue_wait_ms": q.get("queue_wait_ms"),
        },
        "resources": resources,
        "db": db,
    }


# The flat headline columns shared by the standalone summary.csv and the matrix.csv.
CSV_COLUMNS = ["label", "collected_at", "runners_active", "orchestrators_active",
               "offered_rps", "workflows_fired_in_window", "achieved_completed_per_s",
               "achieved_vs_offered", "error_rate", "completed", "failed", "in_flight", "queued",
               "latency_p50_ms", "latency_p95_ms", "latency_p99_ms",
               "queue_wait_p95_ms", "cpu_seconds_total", "gb_seconds_total"]


def result_to_row(result: dict) -> list:
    """Flatten a cell result into the CSV_COLUMNS order."""
    wf = result.get("workflows") or {}
    lat = wf.get("latency_ms") or {}
    q = result.get("queue") or {}
    qw = q.get("queue_wait_ms") or {}
    res = result.get("resources") or {}
    rep = result.get("replicas") or {}
    return [
        result.get("label"), result.get("collected_at"),
        rep.get("runners_active"), rep.get("orchestrators_active"),
        result.get("offered_rps"), result.get("workflows_fired_in_window"),
        result.get("achieved_completed_per_s"), result.get("achieved_vs_offered"),
        result.get("error_rate"), wf.get("completed"), wf.get("failed"),
        wf.get("in_flight"), q.get("queued"),
        lat.get("p50"), lat.get("p95"), lat.get("p99"), qw.get("p95"),
        res.get("cpu_seconds_total"), res.get("gb_seconds_total"),
    ]


def write_cell(result: dict, out: str) -> str:
    """Write the per-cell JSON and append the flat row to summary.csv. Returns the JSON path."""
    os.makedirs(out, exist_ok=True)
    cell_path = os.path.join(out, f"{result['label']}.json")
    with open(cell_path, "w") as f:
        json.dump(result, f, indent=2)
    summary_path = os.path.join(out, "summary.csv")
    new_file = not os.path.exists(summary_path)
    with open(summary_path, "a", newline="") as f:
        w = csv.writer(f)
        if new_file:
            w.writerow(CSV_COLUMNS)
        w.writerow(result_to_row(result))
    return cell_path


# ── orchestration (standalone single-cell collector) ────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(description="HDT scale-test performance collector (one cell)")
    ap.add_argument("--label", required=True, help="cell label, e.g. R6_O3_U20")
    ap.add_argument("--api", default="http://localhost:18001", help="management API base URL")
    ap.add_argument("--out", default=RESULTS_DIR_DEFAULT, help="results directory")
    ap.add_argument("--duration", type=float, default=60.0, help="resource sampling window (s)")
    ap.add_argument("--interval", type=float, default=2.0, help="sampling / poll cadence (s)")
    ap.add_argument("--once", action="store_true",
                    help="single settled snapshot: skip the resource-integration window")
    ap.add_argument("--offered-rps", type=float, default=None,
                    help="feed_cgm's reported send rate (records achieved-vs-offered ratio)")
    ap.add_argument("--no-db", action="store_true", help="skip the DB per-operation metrics")
    ap.add_argument("--db-container", default="hdt_db", help="postgres container name (docker exec fallback)")
    args = ap.parse_args()

    result = collect_cell(args.label, api=args.api, duration=args.duration, interval=args.interval,
                          once=args.once, offered_rps=args.offered_rps, no_db=args.no_db,
                          dsn_env=default_dsn_env(args.db_container))
    cell_path = write_cell(result, args.out)
    print(f"[collect_perf] wrote {cell_path} and appended {os.path.join(args.out, 'summary.csv')}",
          flush=True)
    if result["achieved_completed_per_s"] is not None and args.offered_rps:
        print(f"[collect_perf] achieved {result['achieved_completed_per_s']}/s vs offered "
              f"{args.offered_rps}/s (ratio {result['achieved_vs_offered']}) — ratio << 1 with idle "
              f"runners => ingress-bound, not runner-bound", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
