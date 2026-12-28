#!/usr/bin/env python3
"""Measure a running stack. Needs `wrk`.

    python stack.py up python --stub-runner && python bench.py run python.json
    python stack.py up rust   --stub-runner && python bench.py run rust.json
    python bench.py compare python.json rust.json

With --stub-runner the models cost nothing, so this measures the platform itself. The load
generator, Postgres and RabbitMQ share the machine with the services, the same for both.
For whole runs with real model containers: `stack.py up python|rust --runners 2`, then
`bench.py containers out.json`.
"""
import json
import pathlib
import re
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone

import stack
from parity import settle, sql
from seed import MGMT, USER, call, seed

SECONDS = 5
DAYS = 30
UNITS = {"us": 1e-3, "ms": 1, "s": 1e3, "m": 6e4}
GOOD = {"patient_weight": 60.0, "breathing_rate": 15.0, "heart_rate": 72.0}


def wrk(url, clients, script=""):
    with tempfile.NamedTemporaryFile("w", suffix=".lua") as f:
        f.write(script)
        f.flush()
        out = subprocess.run(["wrk", "-t1", f"-c{clients}", f"-d{SECONDS}s", "--timeout", "10s", "--latency", "-s", f.name, url],
                             check=True, capture_output=True, text=True).stdout
    ms = lambda p: (lambda m: round(float(m[1]) * UNITS[m[2]], 3))(re.search(rf"{p}%\s+([\d.]+)(\w+)", out))
    bad = re.search(r"Non-2xx or 3xx responses: (\d+)", out)
    return {"rps": float(re.search(r"Requests/sec:\s+([\d.]+)", out)[1]), "p50": ms(50), "p99": ms(99),
            "errors": int(bad[1]) if bad else 0}


def processes():
    """Memory (MB, shared pages counted once) and CPU seconds of the services, without the stub runner."""
    mb = cpu = 0
    for pid, svc in stack.pids():
        if svc == "executable_runners":
            continue
        mb += int(re.search(r"Pss:\s+(\d+)", pathlib.Path(f"/proc/{pid}/smaps_rollup").read_text())[1]) / 1024
        fields = pathlib.Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        cpu += (int(fields[11]) + int(fields[12])) / 100
    return round(mb, 1), round(cpu, 2)


def history(u):
    """A month of glucose readings and meals, and a prediction for every meal."""
    call("POST", USER + "/user/enroll", {"user_id": u, "service_id": "flat-baseline"})
    first = datetime(2026, 5, 1, tzinfo=timezone.utc)
    at = lambda d, m: (first + timedelta(days=d, minutes=m)).isoformat()
    for d in range(DAYS):
        call("POST", USER + "/user/cgm-batch", {"user_id": u, "samples": [
            {"ts": at(d, m), "value": 5 + m % 90 / 30} for m in range(0, 1440, 15)]})
        for m in (450, 750, 1110):
            call("POST", USER + "/user/data", {"user_id": u, "loinc_code": "HDT-EDES-MEAL-DOSE",
                                               "entries": [{"value": 50, "recorded_at": at(d, m)}]})
    settle(3 * DAYS, 120)


STEPS = 3  # of the cardiorespiratory workflow


def workflows(user, service, inputs, n):
    """Start `n` runs at once; seconds from the first request to the last stored result."""
    for _ in range(n):
        call("POST", USER + "/api/request", {"message": "executable_run", "payload": {
            "user_id": user, "executable_id": service, "inputs": inputs, "run_id": "bench", "correlation_id": "bench"}})
    where = f"FROM service_request r JOIN app_user u ON u.id = r.user_id WHERE u.external_identity_id = '{user}'"
    steps = f"FROM executable_request e WHERE e.service_request_id IN (SELECT r.id {where})"
    deadline = time.time() + 300
    # A run is over when its steps can be read back too: they are stored apart from its result.
    while int(sql(f"SELECT count(*) {steps} AND e.completed_at IS NOT NULL")) < n * STEPS \
            or int(sql(f"SELECT count(*) {where} AND r.status <> 'RUNNING'")) < n:
        if time.time() > deadline:
            raise SystemExit("runs did not finish")
        time.sleep(0.1)
    assert sql(f"SELECT DISTINCT r.status {where}") == "COMPLETED"
    return float(sql(f"SELECT extract(epoch FROM greatest((SELECT max(e.completed_at) {steps}), max(r.completed_at))"
                     f" - min(r.requested_at)) {where}"))


def run(path):
    out = {}
    seed()
    out["memory after start, MB"] = processes()[0]
    t = time.time()
    history("hist")
    out["a month of data with 90 predictions, s"] = round(time.time() - t, 1)
    dashboard = next(s["id"] for s in call("GET", MGMT + "/services")[1]["services"] if s["name"] == "edes-cgm")
    gets = {"GET /users": USER + "/users",
            "GET /user/data": USER + "/user/data?user_id=hist",
            "GET /user/runs": USER + "/user/runs?user_id=hist",
            "GET /service/{id}/dashboards": USER + f"/service/{dashboard}/dashboards",
            "GET /user/prediction-tournament": USER + "/user/prediction-tournament?user_id=hist",
            "GET /ontology/graph (admin)": MGMT + "/ontology/graph"}
    post = '''local n = 0
        request = function() n = n + 1
          return wrk.format("POST", nil, {["Content-Type"]="application/json"},
            '{"user_id":"load-' .. (n % 50) .. '","loinc_code":"29463-7","entries":[{"value":80.5}]}') end'''
    _, cpu = processes()
    served = 0
    for name, url, script in [(k, v, "") for k, v in gets.items()] + [("POST /user/data", USER + "/user/data", post)]:
        for clients in (1, 32):
            r = wrk(url, clients, script)
            served += r["rps"] * SECONDS
            out[f"{name}, {clients} client{'s' * (clients > 1)}"] = r
            print(f"{name:34} {clients:3} {r}", flush=True)
    out["CPU per request, ms"] = round((processes()[1] - cpu) / served * 1000, 3)

    # Uploading readings rescores every prediction of that term.
    times = []
    for i in range(20):
        t = time.time()
        s, r = call("POST", USER + "/user/cgm-batch", {"user_id": "hist", "samples": [
            {"ts": f"2026-06-02T{i:02d}:{m:02d}:00Z", "value": 5.5} for m in range(0, 60, 15)]})
        times.append((time.time() - t) * 1000)
        assert s == 200 and r["scored"], r
    out["CGM upload with rescoring, median ms"] = round(statistics.median(times), 1)

    n = 300
    s = workflows("flow", "cardiorespiratory-assessment", GOOD, n)
    out[f"workflows/s ({STEPS} steps, models cost nothing)"] = round(n / s, 1)
    out["memory after the load, MB"] = processes()[0]
    json.dump(out, open(path, "w"), indent=1)
    print(json.dumps({k: v for k, v in out.items() if not isinstance(v, dict)}, indent=1))


def containers(path):
    """Whole runs with the repository's real model containers."""
    seed()
    out = {}
    workflows("warm", "cardiorespiratory-assessment", GOOD, 1)
    out["one workflow, s"] = round(statistics.median(
        workflows(f"one-{i}", "cardiorespiratory-assessment", GOOD, 1) for i in range(8)), 3)
    out["10 workflows at once, s"] = round(workflows("ten", "cardiorespiratory-assessment", GOOD, 10), 2)
    json.dump(out, open(path, "w"), indent=1)
    print(json.dumps(out, indent=1))


def compare(a, b):
    a, b = json.load(open(a)), json.load(open(b))
    print("| | Python | Rust | |\n|---|---:|---:|---:|")
    for k in a:
        x, y = a[k], b[k]
        if isinstance(x, dict):
            if "32" in k:
                print(f"| {k}, requests/s | {x['rps']:,.0f} | {y['rps']:,.0f} | {y['rps'] / x['rps']:.1f}× |")
            print(f"| {k}, p50 / p99 ms | {x['p50']:.1f} / {x['p99']:.1f} | {y['p50']:.1f} / {y['p99']:.1f} | {x['p50'] / y['p50']:.1f}× |")
            if x["errors"] or y["errors"]:
                print(f"| {k}, errors | {x['errors']} | {y['errors']} | |")
        else:
            gain = y / x if "workflows/s" in k else x / y
            print(f"| {k} | {x:,} | {y:,} | {gain:.1f}× |")


if __name__ == "__main__":
    {"run": run, "containers": containers, "compare": compare}[sys.argv[1]](*sys.argv[2:])
