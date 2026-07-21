#!/usr/bin/env python3
"""run_scale_matrix.py — the HDT system-performance test, end to end.

Drives the WHOLE scale matrix as one run: for each cell (a replica count x offered load),
it brings the platform up at that replica count, drives workflow-firing load, samples the
metrics (reusing collect_perf.collect_cell), and writes the complete results matrix.

Per cell the sequence is:
  1. Rewrite code/.env's RUNNER_REPLICAS / ORCH_REPLICAS to the cell (start_demo.sh sources
     .env with `set -a`, which OVERRIDES shell env — so the file is the only reliable knob).
  2. `./start_demo.sh --clean` at that replica count (first cell builds; later cells reuse
     images with --no-build). This purges + re-seeds the shared Postgres + RabbitMQ.
  3. Settle, then launch feed_cgm.py (--users N --concurrency K) as the offered load. The
     default synthetic profile enrolls + calibrates + streams meals PER virtual user, which
     fires the CONTAINER workflows the runner tier processes (calibration estimators + the
     per-meal accumulate predictors) — NOT the --no-seed fire-hose, which scores in-process
     and never touches the tier that --scale grows.
  4. Sample the window with collect_cell (resources via docker stats, throughput/backlog/
     latency via /system-performance, per-op timing via the platform timing tables) WHILE the load runs.
  5. Parse feed_cgm's reported send rate as the offered rate, record the cell.

At the end it writes, under results/<run_id>/:
  * matrix.json      — every cell's FULL result (incl. per-operation + per-stage breakdowns)
                       + the run manifest (cells, args, host).
  * matrix.csv       — the flat headline table (one row per cell): replicas, offered vs
                       achieved throughput, error rate, latency p50/p95/p99, queue wait,
                       CPU-seconds, GB-seconds.
  * matrix_perop.csv — long format: one row per (cell, operation type) with execution_ms
                       p50/p95, queue-wait p95, and the average per-stage deployment overhead.
  * <label>.json     — the per-cell result.

GATED: every cell runs `start_demo.sh --clean`, which wipes the shared stack. Run it only in a
quiet window. Use --dry-run first to review the plan, or --skip-demo to test one cell against a
stack that is already up.

Pure stdlib; imports collect_perf (same directory) for the metric logic.

Examples
--------
  # scalability sweep: fix load at 20 users, vary runners, orchestrators fixed at 3
  python benchmarks/run_scale_matrix.py --runners 1,2,3,6,8 --orchestrators 3 --users 20

  # saturation sweep: fix replicas, ramp the offered load
  python benchmarks/run_scale_matrix.py --runners 3 --orchestrators 3 --users 1,5,20,50

  # review the plan without touching anything
  python benchmarks/run_scale_matrix.py --runners 1,3,6 --orchestrators 3 --users 20 --dry-run
"""
from __future__ import annotations

import argparse
import csv
import itertools
import json
import math
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import collect_perf as cp  # noqa: E402  (same-directory sibling)
import closed_loop_load as cl  # noqa: E402


def cell_label(c: dict, mode: str) -> str:
    if mode == "feed":
        return f"R{c['runners']}_O{c['orchestrators']}_U{c['users']}"
    return f"R{c['runners']}_O{c['orchestrators']}_CL"

ENV_PATH = os.path.join(REPO, "code", ".env")
FEED_PATH = os.path.join(REPO, "feed_cgm.py")
DEMO_PATH = os.path.join(REPO, "start_demo.sh")
RESULTS_ROOT = os.path.join(HERE, "results")


# ── .env replica knob (start_demo sources .env, so this file is the real control) ──

def read_env() -> str:
    with open(ENV_PATH, "r", encoding="utf-8") as f:
        return f.read()


def set_env_replicas(runners: int, orchestrators: int) -> None:
    """Rewrite (or append) RUNNER_REPLICAS / ORCH_REPLICAS in code/.env."""
    text = read_env()
    for key, val in (("RUNNER_REPLICAS", runners), ("ORCH_REPLICAS", orchestrators)):
        pat = re.compile(rf"^{key}=.*$", re.MULTILINE)
        if pat.search(text):
            text = pat.sub(f"{key}={val}", text)
        else:
            text = text.rstrip("\n") + f"\n{key}={val}\n"
    with open(ENV_PATH, "w", encoding="utf-8") as f:
        f.write(text)


def restore_env(original: str) -> None:
    with open(ENV_PATH, "w", encoding="utf-8") as f:
        f.write(original)


# ── stack bring-up + load ──────────────────────────────────────────────────────

def default_bash() -> str:
    """Resolve a bash that can run start_demo.sh. On Windows a bare `bash` often resolves to
    the WSL launcher (System32\\bash.exe), which here fails with `execvpe(/bin/bash)`. Prefer the
    Git Bash executable so the subprocess uses the same shell that runs the script interactively."""
    for p in (r"C:\Program Files\Git\bin\bash.exe", r"C:\Program Files\Git\usr\bin\bash.exe",
              r"C:\Program Files (x86)\Git\bin\bash.exe"):
        if os.path.exists(p):
            return p
    return "bash"


def run_start_demo(bash: str, no_build: bool, log_path: str) -> int:
    # start_demo.sh is relative to REPO (the cwd); avoids Windows path-format issues under bash.
    cmd = [bash, "start_demo.sh", "--clean"] + (["--no-build"] if no_build else [])
    print(f"[matrix] start_demo: {cmd} (log -> {log_path})", flush=True)
    with open(log_path, "w", encoding="utf-8", errors="replace") as log:
        proc = subprocess.run(cmd, cwd=REPO, stdout=log, stderr=subprocess.STDOUT, text=True)
    return proc.returncode


def wait_ready(mgmt_api: str, timeout_s: float = 180.0) -> bool:
    """Poll /system-performance until it answers (stack up)."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if cp.fetch_system_performance(mgmt_api):
            return True
        time.sleep(3)
    return False


def launch_feed(python: str, user_api: str, users: int, concurrency: int,
                profile: str, cohort: str, extra: list, log_path: str) -> subprocess.Popen:
    cmd = [python, FEED_PATH, "--base-url", user_api,
           "--users", str(users), "--concurrency", str(concurrency)]
    if profile:
        cmd += ["--profile", profile]
    if cohort:
        cmd += ["--cohort", cohort]
    cmd += extra
    print(f"[matrix] feed_cgm: {' '.join(cmd)} (log -> {log_path})", flush=True)
    log = open(log_path, "w", encoding="utf-8", errors="replace")
    return subprocess.Popen(cmd, cwd=REPO, stdout=log, stderr=subprocess.STDOUT, text=True)


_RATE_RE = re.compile(r"send rate\s*:\s*([0-9.]+)\s*req/s")


def parse_send_rate(log_path: str):
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            m = _RATE_RE.search(f.read())
        return float(m.group(1)) if m else None
    except OSError:
        return None


# ── matrix output ────────────────────────────────────────────────────────────────

def write_matrix(out_dir: str, manifest: dict, results: list) -> None:
    os.makedirs(out_dir, exist_ok=True)

    with open(os.path.join(out_dir, "matrix.json"), "w", encoding="utf-8") as f:
        json.dump({"manifest": manifest, "cells": results}, f, indent=2)

    with open(os.path.join(out_dir, "matrix.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["runners_req", "orchestrators_req", "users", "concurrency"] + cp.CSV_COLUMNS)
        for r in results:
            c = r.get("cell") or {}
            w.writerow([c.get("runners"), c.get("orchestrators"), c.get("users"),
                        c.get("concurrency")] + cp.result_to_row(r))

    # per-operation long table: one row per (cell, step_id).
    with open(os.path.join(out_dir, "matrix_perop.csv"), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["label", "runners_req", "step_id", "n", "exec_p50_ms", "exec_p95_ms",
                    "queue_wait_p95_ms", "stage_image_pull_ms", "stage_create_ms",
                    "stage_start_ms", "stage_exec_ms"])
        for r in results:
            c = r.get("cell") or {}
            per_op = ((r.get("db") or {}).get("per_operation")) or {}
            for step_id, m in per_op.items():
                ex = m.get("execution_ms") or {}
                qw = m.get("queue_wait_ms") or {}
                st = m.get("stage_ms_avg") or {}
                w.writerow([r.get("label"), c.get("runners"), step_id, ex.get("n"),
                            ex.get("p50"), ex.get("p95"), qw.get("p95"),
                            st.get("image_pull_ms"), st.get("create_ms"),
                            st.get("start_ms"), st.get("exec_ms")])


# ── orchestration ────────────────────────────────────────────────────────────────

def _int_list(s: str) -> list:
    return [int(x) for x in str(s).split(",") if str(x).strip()]


def main() -> int:
    ap = argparse.ArgumentParser(description="HDT scale-matrix system-performance test (whole run)")
    ap.add_argument("--runners", default="1,2,3,6", help="comma list of RUNNER_REPLICAS to sweep")
    ap.add_argument("--orchestrators", default="3", help="comma list of ORCH_REPLICAS to sweep")
    ap.add_argument("--users", default="20", help="comma list of feed_cgm --users (offered load)")
    ap.add_argument("--concurrency", type=int, default=0, help="feed_cgm --concurrency (0 = = users)")
    ap.add_argument("--user-api", default="http://localhost:18000", help="user_api base URL (feed target)")
    ap.add_argument("--mgmt-api", default="http://localhost:18001", help="management API base URL (metrics)")
    ap.add_argument("--profile", default=None, help="feed_cgm --profile (default: built-in synthetic)")
    ap.add_argument("--cohort", default=None, help="feed_cgm --cohort dir")
    ap.add_argument("--load-mode", choices=["closed-loop", "feed"], default="closed-loop",
                    help="closed-loop (default): deterministic bounded load that finds the max cap; "
                         "feed: the open-loop feed_cgm replay (realistic, but piles a backlog)")
    ap.add_argument("--load-args", default="", help="feed mode only: extra args passed verbatim to "
                    "feed_cgm (e.g. '--no-await-calibration')")
    # closed-loop knobs (see closed_loop_load.py)
    ap.add_argument("--per-runner-cap", type=int, default=2,
                    help="closed-loop: target in-flight per runner — don't over-cap a single runner")
    ap.add_argument("--overshoot", type=float, default=1.25,
                    help="closed-loop: push this factor above per_runner_cap*runners to reach saturation")
    ap.add_argument("--hold", type=float, default=30.0,
                    help="closed-loop: sustained-saturation hold before recording the cap (s)")
    ap.add_argument("--max-duration", type=float, default=180.0, help="closed-loop: hard stop per cell (s)")
    ap.add_argument("--service", default=cl.DEFAULT_SERVICE, help="closed-loop: service_id fired per workflow")
    ap.add_argument("--run-inputs", default=json.dumps(cl.DEFAULT_INPUTS),
                    help="closed-loop: JSON inputs for /executable/run")
    ap.add_argument("--params-user", default=cl.DEFAULT_PARAMS_USER,
                    help="closed-loop: fetch this calibrated user's params for the predictor ('' to skip)")
    ap.add_argument("--user", default=cl.DEFAULT_USER, help="closed-loop: user_id the runs are fired for")
    ap.add_argument("--allow-single-user", action="store_true",
                    help="feed mode: permit --users 1 (which reuses the seeded 'user-001' — a collision)")
    ap.add_argument("--duration", type=float, default=90.0, help="metric sampling window per cell (s)")
    ap.add_argument("--interval", type=float, default=2.0, help="sampling / poll cadence (s)")
    ap.add_argument("--settle", type=float, default=8.0, help="seconds to wait after stack-ready before load")
    ap.add_argument("--feed-headstart", type=float, default=3.0, help="seconds of load before sampling starts")
    ap.add_argument("--feed-timeout", type=float, default=600.0, help="max seconds to wait for feed_cgm to finish")
    ap.add_argument("--no-db", action="store_true", help="skip the DB per-operation metrics")
    ap.add_argument("--db-container", default="hdt_db", help="postgres container name (docker exec fallback)")
    ap.add_argument("--always-build", action="store_true", help="build on EVERY cell (default: only the first)")
    ap.add_argument("--skip-demo", action="store_true",
                    help="do NOT run start_demo (stack already up at the current replicas) — single-cell testing")
    ap.add_argument("--bash", default=default_bash(),
                    help="bash executable to run start_demo.sh (default: Git Bash; a bare 'bash' may "
                         "resolve to WSL on Windows and fail)")
    ap.add_argument("--python", default=sys.executable, help="python interpreter for feed_cgm")
    ap.add_argument("--out", default=RESULTS_ROOT, help="results root directory")
    ap.add_argument("--run-id", default=None, help="run id (default: matrix_<UTC timestamp>)")
    ap.add_argument("--paired", action="store_true",
                    help="pair runners[i] with orchestrators[i] instead of the full cross product "
                         "(e.g. --runners 1,3,6 --orchestrators 1,3,6 --paired -> R1O1, R3O3, R6O6 "
                         "only, not all nine combinations). Requires equal-length lists.")
    ap.add_argument("--dry-run", action="store_true", help="print the plan; touch nothing")
    args = ap.parse_args()

    runners = _int_list(args.runners)
    orchestrators = _int_list(args.orchestrators)
    users_list = _int_list(args.users)

    if args.paired and len(runners) != len(orchestrators):
        print(f"[matrix] --paired requires --runners and --orchestrators to have the same length "
              f"(got {len(runners)} vs {len(orchestrators)})", file=sys.stderr)
        return 2
    ro_pairs = list(zip(runners, orchestrators)) if args.paired else list(itertools.product(runners, orchestrators))

    if args.load_mode == "feed":
        if 1 in users_list and not args.allow_single_user:
            print("[matrix] REFUSING feed mode with --users 1: virtual user id would be the bare "
                  "'user-001', which COLLIDES with the user start_demo already seeds. Use --users 2+ "
                  "(distinct ids user-001-0000..), a different --user, or --allow-single-user to override.",
                  file=sys.stderr)
            return 2
        cells = [{"runners": r, "orchestrators": o, "users": u, "concurrency": args.concurrency or u}
                 for (r, o), u in itertools.product(ro_pairs, users_list)]
    else:  # closed-loop: the in-flight target is derived from the runner count, so users is not a knob
        cells = [{"runners": r, "orchestrators": o, "users": None, "concurrency": None}
                 for r, o in ro_pairs]

    run_id = args.run_id or ("matrix_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    out_dir = os.path.join(args.out, run_id)
    extra = args.load_args.split()

    print(f"[matrix] run_id={run_id}  mode={args.load_mode}  cells={len(cells)}  out={out_dir}", flush=True)
    for i, c in enumerate(cells, 1):
        label = cell_label(c, args.load_mode)
        no_build = not args.always_build and i > 1
        if args.load_mode == "closed-loop":
            tgt = max(1, math.ceil(args.per_runner_cap * c["runners"] * args.overshoot))
            load_desc = (f"closed-loop target_inflight={tgt} "
                         f"({args.per_runner_cap}/runner x{args.overshoot}), service={args.service}")
        else:
            load_desc = f"feed users={c['users']} conc={c['concurrency']}"
        print(f"  cell {i}/{len(cells)}: {label}  runners={c['runners']} orch={c['orchestrators']}  {load_desc}"
              f"{'  (start_demo --clean --no-build)' if no_build else '  (start_demo --clean)'}"
              f"{'  [SKIP-DEMO]' if args.skip_demo else ''}", flush=True)
    if args.dry_run:
        print("[matrix] --dry-run: nothing executed. Remove --dry-run to run the (gated) matrix.", flush=True)
        return 0

    dsn_env = cp.default_dsn_env(args.db_container)
    os.makedirs(out_dir, exist_ok=True)
    original_env = read_env()
    results: list = []
    started_at = datetime.now(timezone.utc).isoformat()

    try:
        for i, c in enumerate(cells, 1):
            label = cell_label(c, args.load_mode)
            no_build = not args.always_build and i > 1
            print(f"\n[matrix] === cell {i}/{len(cells)}: {label} ===", flush=True)

            if not args.skip_demo:
                set_env_replicas(c["runners"], c["orchestrators"])
                rc = run_start_demo(args.bash, no_build, os.path.join(out_dir, f"{label}.start_demo.log"))
                if rc != 0:
                    print(f"[matrix] start_demo FAILED for {label} (rc={rc}); recording a stub and continuing",
                          flush=True)
                    results.append({"label": label, "cell": c, "error": f"start_demo rc={rc}"})
                    continue

            if not wait_ready(args.mgmt_api):
                print(f"[matrix] stack not ready for {label}; recording a stub and continuing", flush=True)
                results.append({"label": label, "cell": c, "error": "stack not ready"})
                continue
            time.sleep(args.settle)

            if args.load_mode == "closed-loop":
                # Deterministic bounded load: keep in-flight ~ per_runner_cap*runners*overshoot,
                # hold at saturation, measure the max sustained cap. Manages its own timing.
                result = cl.run_closed_loop_cell(
                    label, c["runners"], mgmt_api=args.mgmt_api, user_api=args.user_api,
                    service_id=args.service, user_id=args.user, run_inputs=json.loads(args.run_inputs),
                    per_runner_cap=args.per_runner_cap, overshoot=args.overshoot, interval=args.interval,
                    hold_s=args.hold, max_duration=args.max_duration, no_db=args.no_db, dsn_env=dsn_env,
                    params_user=(args.params_user or None))
            else:
                # feed mode: open-loop feed_cgm replay, sampled during the load window.
                feed_log = os.path.join(out_dir, f"{label}.feed_cgm.log")
                proc = launch_feed(args.python, args.user_api, c["users"], c["concurrency"],
                                   args.profile, args.cohort, extra, feed_log)
                time.sleep(args.feed_headstart)  # let load flow before sampling
                result = cp.collect_cell(label, api=args.mgmt_api, duration=args.duration,
                                         interval=args.interval, no_db=args.no_db, dsn_env=dsn_env)
                try:
                    proc.wait(timeout=args.feed_timeout)
                except subprocess.TimeoutExpired:
                    print(f"[matrix] feed_cgm still running after {args.feed_timeout}s — terminating", flush=True)
                    proc.terminate()
                offered = parse_send_rate(feed_log)
                result["offered_rps"] = offered
                ach0 = result.get("achieved_completed_per_s")
                result["achieved_vs_offered"] = round(ach0 / offered, 3) if (ach0 and offered) else None

            result["cell"] = c
            with open(os.path.join(out_dir, f"{label}.json"), "w", encoding="utf-8") as f:
                json.dump(result, f, indent=2)
            results.append(result)
            wfr = result.get("workflows") or {}
            print(f"[matrix] {label}: achieved {result.get('achieved_completed_per_s')}/s"
                  f"{' · CAP ' + str(result.get('cap_throughput_per_s')) + '/s' if result.get('cap_throughput_per_s') is not None else ''}"
                  f"{' (saturated)' if result.get('saturated') else (' (NOT saturated)' if args.load_mode == 'closed-loop' else '')} · "
                  f"completed={wfr.get('completed')} failed={wfr.get('failed')} err_rate={result.get('error_rate')} · "
                  f"lat p95={(wfr.get('latency_ms') or {}).get('p95')}ms · "
                  f"cpu_s={(result.get('resources') or {}).get('cpu_seconds_total')}", flush=True)
    finally:
        if not args.skip_demo:
            restore_env(original_env)
            print("[matrix] restored code/.env replica settings", flush=True)

    manifest = {
        "run_id": run_id, "started_at": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(),
        "args": vars(args), "cells": cells, "load_mode": args.load_mode,
        "load": ("closed-loop bounded: in-flight held ~ per_runner_cap*runners*overshoot, saturated hold "
                 "measures the max cap (deterministic)" if args.load_mode == "closed-loop"
                 else "feed_cgm open-loop replay (enroll+calibrate+meals; workflow-firing, NOT --no-seed)"),
    }
    write_matrix(out_dir, manifest, results)
    print(f"\n[matrix] wrote {os.path.join(out_dir, 'matrix.json')}, matrix.csv, matrix_perop.csv "
          f"({len(results)} cells)", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
