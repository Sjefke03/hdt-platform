#!/usr/bin/env python3
"""closed_loop_load.py — a deterministic, bounded, closed-loop load for the scale test.

The open-loop fire-hose (feed_cgm) just dumps a backlog: past saturation, adding more requests
only makes the queue (and every latency) grow without revealing anything new. This driver instead
holds a CONTROLLED number of workflows in flight and measures the plateau — the platform's max
sustained throughput at a given replica count.

Design (matches the observed platform behaviour):
  * Unit of load = one POST /executable/run of a FIXED service with FIXED inputs (default the
    cardiorespiratory-assessment 4-step workflow) — deterministic, no calibration needed, fire-
    and-forget. One POST == one workflow, so the offered load is exactly the submitted count.
  * A single executable_runner processes ~1 container at a time and stalls if piled much beyond ~2
    concurrent, so we size the in-flight TARGET to `per_runner_cap (=2) * runners`, and push a
    little ABOVE it (`* overshoot`, default 1.25) so a shallow queue forms and every runner stays
    busy — enough to reach saturation, not enough to over-cap any single runner.
  * Closed loop: each tick we read /system-performance and admit only up to `target - in_flight`
    new runs. In-flight never runs away; "logical piling", not a flood.
  * We hold at the target until all runners are busy with a standing queue (saturated) for
    `hold_s`, then stop — the sustained completed/sec over that window IS the max cap.

Deterministic by construction: fixed service+inputs, target = f(runners), fixed
interval/hold/overshoot/per_runner_cap. Same replica count → same offered-load profile.

Imports collect_perf (same directory) for the metric helpers. Pure stdlib otherwise.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys
import threading
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import collect_perf as cp  # noqa: E402

# Default workload = the real EDES model (thesis-relevant), a single predict step, so 1 service ==
# 1 executable run (no 4-step pipeline). Version 1.1.0 of this service runs SBML inside the runner;
# the recorded results are of 1.0.0, a Julia container per step. Fired self-contained via /executable/run: the CGM
# params bundle is a direct workflow input (fetched at runtime from a calibrated user), plus a fixed
# meal dose + body weight — no stored calibration state needed.
DEFAULT_SERVICE = "edes-cgm-prediction"
DEFAULT_INPUTS = {"meal_dose": 50.0, "body_weight": 82.0}   # pretrained_params injected at runtime
DEFAULT_USER = "user-001"
DEFAULT_PARAMS_USER = "user-001"     # whose stored edes-cgm params drive the predictor (any calibrated user)
DEFAULT_PARAMS_MODEL = "edes-cgm"
_ROLES = ("executable_runners", "orchestrator")


def fetch_cgm_params(user_api: str, user_id: str, executable_id: str = DEFAULT_PARAMS_MODEL,
                     timeout: float = 15.0):
    """Fetch a stored fitted-parameter bundle (e.g. edes-cgm's {k1,k5,k6,sigma_g,sigma_i}) for a
    calibrated user, to inject as the predictor's `pretrained_params`. Returns the dict or None."""
    url = user_api.rstrip("/") + "/user/params?" + urllib.parse.urlencode(
        {"user_id": user_id, "executable_id": executable_id})
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            d = json.loads(resp.read().decode())
    except Exception:  # noqa: BLE001
        return None
    for cand in (d.get("params"), (d.get("result") or {}).get("params"), d.get("result"), d):
        if isinstance(cand, dict) and cand and "status" not in cand and "correlation_id" not in cand:
            return cand
    return None


def _post_model_run(user_api: str, service_id: str, user_id: str, inputs: dict) -> bool:
    """Fire ONE workflow (fire-and-forget; returns 200 {queued, run_id})."""
    body = json.dumps({"executable_id": service_id, "user_id": user_id,
                       "run_type": "simulation", "inputs": inputs}).encode()
    req = urllib.request.Request(user_api.rstrip("/") + "/executable/run", data=body,
                                 headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return 200 <= resp.status < 300
    except Exception:  # noqa: BLE001
        return False


def run_closed_loop_cell(label: str, runners: int, *, mgmt_api: str = "http://localhost:18001",
                         user_api: str = "http://localhost:18000", service_id: str = DEFAULT_SERVICE,
                         user_id: str = DEFAULT_USER, run_inputs: dict = None,
                         per_runner_cap: int = 2, overshoot: float = 1.25, interval: float = 1.0,
                         hold_s: float = 30.0, max_duration: float = 180.0,
                         max_submit: int = 100000, no_db: bool = False,
                         dsn_env: dict = None, sample_resources: bool = True,
                         resource_interval: float = 5.0, cooldown_max: float = 90.0,
                         drain_first: bool = True, drain_timeout: float = 180.0,
                         params_user: Optional[str] = None,
                         params_model: str = DEFAULT_PARAMS_MODEL) -> dict:
    """Drive a bounded closed-loop load for ONE cell and return the result dict (matrix-compatible
    keys + closed-loop extras). `runners` sizes the max-requests-in-flight target; it should match
    the replica count the stack is actually running. If `params_user` is set, the predictor's
    `pretrained_params` is fetched from that calibrated user and injected into run_inputs."""
    run_inputs = run_inputs if run_inputs is not None else dict(DEFAULT_INPUTS)
    if params_user and "pretrained_params" not in run_inputs:
        params = fetch_cgm_params(user_api, params_user, params_model)
        if params:
            run_inputs = {**run_inputs, "pretrained_params": params}
            print(f"[closed-loop] {label}: injected {params_model} params from {params_user} "
                  f"({len(params)} fields)", flush=True)
        else:
            print(f"[closed-loop] {label}: WARNING no {params_model} params for {params_user} — "
                  f"the predictor will fail (is that user calibrated?)", flush=True)
    dsn_env = dsn_env or cp.default_dsn_env()
    target = max(1, math.ceil(per_runner_cap * runners * overshoot))

    # Drain any pre-existing backlog (e.g. the start_demo Phase-9 seed's EDES workflows) BEFORE
    # measuring, so the closed-loop controls its own load rather than timing a leftover queue —
    # otherwise, when the seed backlog already exceeds the (small) target, admission is blocked
    # (submitted stays 0) and the cap reflects the seed drain, not this workload.
    #
    # Waits for a FULLY EMPTY queue (in_flight_runs == 0), not just "under the runner count" —
    # tolerating up to `runners` leftover in-flight used to let a few Phase-9 seed workflows survive
    # into the measurement window uncounted by `submitted` (a local, this-driver-only counter), while
    # they still incremented the platform's GLOBAL completed counter that seeds this cell's t=0
    # baseline. That produced a small but real overshoot — completed-since-t=0 exceeding
    # submitted-since-t=0 by exactly the leftover count — visible as the "finished" line in
    # `timeline.png` finishing ABOVE the "submitted" line instead of meeting it. Two consecutive
    # zero readings (not just one) guard against a single stale/lagging heartbeat read.
    if drain_first:
        ddl = time.time() + drain_timeout
        zero_streak = 0
        while time.time() < ddl:
            spd = cp.fetch_system_performance(mgmt_api)
            q = spd.get("queue") or {}
            if (q.get("in_flight_runs") or 0) == 0 and (q.get("queued") or 0) == 0:
                zero_streak += 1
                if zero_streak >= 2:
                    break
            else:
                zero_streak = 0
            time.sleep(interval)

    timeline = []
    submitted = 0
    max_inflight = 0
    sat_start = None            # wall-clock when the CURRENT saturated stretch began
    cap_completed_start = None  # completed count at the start of the sustained saturated window
    cap_t_start = None
    saturated_ever = False

    sp0 = cp.fetch_system_performance(mgmt_api)
    completed0 = ((sp0.get("workflows") or {}).get("completed")) or 0
    total0 = ((sp0.get("workflows") or {}).get("total")) or 0
    last_sp = sp0
    t_start = time.time()
    # Scope the end-of-cell DB per-op query to THIS cell's own window (after drain_first above has
    # already flushed the start_demo Phase-9 seed backlog) — otherwise collect_db_metrics's
    # unscoped "latest 5000 rows" pulls in that seed's EDES calibrate/predict/accumulate regardless
    # of which service this cell is actually load-testing (see collect_perf._sql_per_op).
    window_start_iso = cp._now_iso()

    # Resource sampling runs in a BACKGROUND thread at its own (slower) cadence, because
    # `docker stats` takes ~3-4s per call — polling it inside the control tick would stretch the
    # tick to ~5s and make the timeline coarse (a handful of points). The control loop below ticks
    # at `interval` for a fine timeline; CPU-s/GB-s are integrated from these samples afterwards.
    res_samples = []  # (t_elapsed, {role: cpu_frac_sum}, {role: mem_gb_sum}, {role: count})
    _stop_res = threading.Event()

    def _res_loop():
        while not _stop_res.is_set():
            t = time.time() - t_start
            by_cpu = {r: 0.0 for r in _ROLES}
            by_mem = {r: 0.0 for r in _ROLES}
            ct = {r: 0 for r in _ROLES}
            for c in cp._docker_stats_snapshot():
                rr = cp._role(c["name"])
                if rr in _ROLES:
                    by_cpu[rr] += c["cpu_frac"]
                    by_mem[rr] += c["mem_gb"]
                    ct[rr] += 1
            res_samples.append((t, by_cpu, by_mem, ct))
            _stop_res.wait(resource_interval)

    if sample_resources:
        threading.Thread(target=_res_loop, name="cl-res-sampler", daemon=True).start()

    print(f"[closed-loop] {label}: runners={runners} target_inflight={target} "
          f"(per_runner_cap={per_runner_cap} x overshoot={overshoot}) hold={hold_s}s "
          f"max_duration={max_duration}s", flush=True)

    while True:
        now = time.time()
        elapsed = now - t_start
        sp = cp.fetch_system_performance(mgmt_api)
        if sp:
            last_sp = sp
        q = (sp.get("queue") or {})
        inst = (sp.get("instances") or {})
        wf = (sp.get("workflows") or {})
        in_flight = q.get("in_flight_runs") or 0          # executable runs (workflow steps) dispatched, not finished
        executing = q.get("executing") or 0               # executable runs currently on a runner
        queued = q.get("queued") or 0                     # executable runs waiting for a free runner
        running_services = q.get("running_workflows") or 0  # whole services (workflows) in flight
        runners_active = (inst.get("runners") or {}).get("active") or 0
        completed = wf.get("completed") or 0              # services (whole workflows) finished, cumulative
        max_inflight = max(max_inflight, in_flight)

        timeline.append({"t": round(elapsed, 1), "in_flight": in_flight, "executing": executing,
                         "queued": queued, "running_services": running_services,
                         "runners_active": runners_active,
                         "completed": completed, "submitted": submitted})

        # Saturated = every runner busy AND a standing queue (servers-full + backlog forming).
        # Robust to busy/free heartbeat lag: uses the executing/queued split from the queue block.
        saturated_now = (executing >= runners and queued > 0) or (runners_active >= runners and queued > 0)
        if saturated_now:
            saturated_ever = True
            if sat_start is None:
                sat_start = now
                cap_completed_start = completed
                cap_t_start = now
            if now - sat_start >= hold_s:
                print(f"[closed-loop] {label}: saturated + held {hold_s}s -> cap observed", flush=True)
                break
        else:
            sat_start = None  # saturation dropped; restart the hold clock

        # Admit only up to the target — never pile beyond it (the "logical piling" rule).
        room = target - in_flight
        while room > 0 and submitted < max_submit:
            if _post_model_run(user_api, service_id, user_id, run_inputs):
                submitted += 1
            room -= 1

        if elapsed >= max_duration or submitted >= max_submit:
            print(f"[closed-loop] {label}: stop (elapsed={elapsed:.0f}s submitted={submitted} "
                  f"saturated={saturated_ever})", flush=True)
            break
        time.sleep(interval)

    # The MEASUREMENT window ended here (hold satisfied / max reached). The cap + cost are scoped
    # to this window; the cool-down below only extends the timeline.
    measure_end_completed = completed
    measure_end_t = now
    measure_end_elapsed = measure_end_t - t_start

    # Cool-down: STOP admitting, keep sampling so the timeline shows the backlog trickling back to
    # normal (in-flight → 0) instead of ending at peak. Bounded by cooldown_max.
    print(f"[closed-loop] {label}: cool-down (no new load) until backlog drains "
          f"(<= {cooldown_max}s)", flush=True)
    cd_deadline = time.time() + cooldown_max
    while time.time() < cd_deadline:
        now = time.time()
        elapsed = now - t_start
        sp = cp.fetch_system_performance(mgmt_api)
        if sp:
            last_sp = sp
        q = (sp.get("queue") or {})
        inst = (sp.get("instances") or {})
        wf = (sp.get("workflows") or {})
        in_flight = q.get("in_flight_runs") or 0
        timeline.append({"t": round(elapsed, 1), "in_flight": in_flight,
                         "executing": q.get("executing") or 0, "queued": q.get("queued") or 0,
                         "running_services": q.get("running_workflows") or 0,
                         "runners_active": (inst.get("runners") or {}).get("active") or 0,
                         "completed": wf.get("completed") or 0, "submitted": submitted})
        if in_flight <= 0:            # drain until the system is properly empty (record the 0 point)
            break
        time.sleep(interval)

    _stop_res.set()
    # Integrate CPU-seconds / GB-seconds trapezoidally over the MEASUREMENT window only (steady-state
    # cost; the cool-down drain is excluded), from the background resource samples.
    cpu_s = {r: 0.0 for r in _ROLES}
    gb_s = {r: 0.0 for r in _ROLES}
    peak_ct = {r: 0 for r in _ROLES}
    for (ta, ca, ma, _), (tb, cb, mb, _) in zip(res_samples, res_samples[1:]):
        if ta > measure_end_elapsed:
            break
        dt = tb - ta
        for r in _ROLES:
            cpu_s[r] += (ca[r] + cb[r]) / 2.0 * dt
            gb_s[r] += (ma[r] + mb[r]) / 2.0 * dt
    for (t_s, _, _, ct) in res_samples:
        if t_s > measure_end_elapsed:
            break
        for r in _ROLES:
            peak_ct[r] = max(peak_ct[r], ct[r])

    sp_end = cp.fetch_system_performance(mgmt_api) or last_sp
    t_end = time.time()
    wall = round(t_end - t_start, 1)          # total observed wall (incl. cool-down)
    wf = (sp_end.get("workflows") or {})
    q = (sp_end.get("queue") or {})
    inst = (sp_end.get("instances") or {})
    completed_end = wf.get("completed") or 0
    fired = (wf.get("total") or 0) - total0
    # Throughput is scoped to the MEASUREMENT window (before cool-down), not the whole observed wall.
    measure_wall = max(measure_end_t - t_start, 1e-9)
    overall_thru = round((measure_end_completed - completed0) / measure_wall, 3)
    cap_thru = None
    if saturated_ever and cap_t_start is not None and (measure_end_t - cap_t_start) > 0:
        cap_thru = round((measure_end_completed - cap_completed_start) / (measure_end_t - cap_t_start), 3)
    admit_rps = round(submitted / measure_wall, 3)
    completed_c, failed_c = wf.get("completed"), wf.get("failed")
    err_rate = (round(failed_c / (completed_c + failed_c), 4)
                if (completed_c is not None and failed_c) else (0.0 if completed_c else None))
    db = None if no_db else cp.collect_db_metrics(dsn_env, window_start_iso=window_start_iso)

    return {
        "label": label, "collected_at": cp._now_iso(), "wall_s": round(wall, 1),
        "load_mode": "closed-loop",
        "target_inflight": target, "per_runner_cap": per_runner_cap, "overshoot": overshoot,
        "saturated": saturated_ever,
        "time_to_saturation_s": (round(cap_t_start - t_start, 1) if cap_t_start else None),
        "max_inflight_observed": max_inflight,
        "submitted_workflows": submitted,
        "workflows_fired_in_window": fired,
        "offered_rps": admit_rps,                       # achieved admission rate (closed-loop)
        "achieved_completed_per_s": overall_thru,
        "cap_throughput_per_s": cap_thru,               # sustained completed/sec at saturation = max cap
        "achieved_vs_offered": (round(overall_thru / admit_rps, 3) if (overall_thru and admit_rps) else None),
        "error_rate": err_rate,
        "replicas": {"orchestrators_active": (inst.get("orchestrators") or {}).get("active"),
                     "runners_active": (inst.get("runners") or {}).get("active")},
        "workflows": {"completed": completed_c, "failed": failed_c, "in_flight": wf.get("in_flight"),
                      "latency_ms": wf.get("latency_ms")},
        "queue": {"in_flight_runs": q.get("in_flight_runs"), "executing": q.get("executing"),
                  "queued": q.get("queued"), "queue_wait_ms": q.get("queue_wait_ms")},
        "resources": ({"cpu_seconds": {r: round(cpu_s[r], 2) for r in _ROLES},
                       "gb_seconds": {r: round(gb_s[r], 2) for r in _ROLES},
                       "cpu_seconds_total": round(sum(cpu_s.values()), 2),
                       "gb_seconds_total": round(sum(gb_s.values()), 2),
                       "peak_container_count": peak_ct, "n_samples": len(res_samples),
                       "interval_s": resource_interval} if sample_resources else None),
        "timeline": timeline,
        "db": db,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Closed-loop bounded load for ONE scale-test cell")
    ap.add_argument("--label", required=True, help="cell label, e.g. R6_O3_CL")
    ap.add_argument("--runners", type=int, required=True, help="runner replica count (sizes the in-flight target)")
    ap.add_argument("--mgmt-api", default="http://localhost:18001")
    ap.add_argument("--user-api", default="http://localhost:18000")
    ap.add_argument("--service", default=DEFAULT_SERVICE, help="service_id to fire per workflow")
    ap.add_argument("--user", default=DEFAULT_USER)
    ap.add_argument("--run-inputs", default=json.dumps(DEFAULT_INPUTS), help="JSON inputs for /executable/run")
    ap.add_argument("--params-user", default=DEFAULT_PARAMS_USER,
                    help="fetch this calibrated user's params as the predictor's pretrained_params ('' to skip)")
    ap.add_argument("--params-model", default=DEFAULT_PARAMS_MODEL, help="executable_id whose stored params to fetch")
    ap.add_argument("--per-runner-cap", type=int, default=2, help="target in-flight per runner (don't over-cap)")
    ap.add_argument("--overshoot", type=float, default=1.25, help="push this factor above the per-runner cap")
    ap.add_argument("--interval", type=float, default=1.0, help="control tick / timeline sample cadence (s)")
    ap.add_argument("--resource-interval", type=float, default=5.0,
                    help="background docker-stats sampling cadence (s) — decoupled from the control tick")
    ap.add_argument("--hold", type=float, default=30.0, help="sustained-saturation hold before stopping (s)")
    ap.add_argument("--cooldown", type=float, default=90.0,
                    help="after the hold, keep sampling (no new load) until the backlog drains (<= this many s)")
    ap.add_argument("--max-duration", type=float, default=180.0, help="hard stop of the measurement phase (s)")
    ap.add_argument("--max-submit", type=int, default=100000, help="hard cap on total submitted workflows")
    ap.add_argument("--no-db", action="store_true")
    ap.add_argument("--db-container", default="hdt_db")
    ap.add_argument("--out", default=os.path.join(HERE, "results"))
    args = ap.parse_args()

    result = run_closed_loop_cell(
        args.label, args.runners, mgmt_api=args.mgmt_api, user_api=args.user_api,
        service_id=args.service, user_id=args.user, run_inputs=json.loads(args.run_inputs),
        per_runner_cap=args.per_runner_cap, overshoot=args.overshoot, interval=args.interval,
        resource_interval=args.resource_interval, cooldown_max=args.cooldown,
        hold_s=args.hold, max_duration=args.max_duration, max_submit=args.max_submit,
        no_db=args.no_db, dsn_env=cp.default_dsn_env(args.db_container),
        params_user=(args.params_user or None), params_model=args.params_model)
    cp.write_cell(result, args.out)
    print(f"[closed-loop] {args.label}: cap_throughput={result['cap_throughput_per_s']}/s "
          f"saturated={result['saturated']} submitted={result['submitted_workflows']} "
          f"max_inflight={result['max_inflight_observed']} target={result['target_inflight']}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
