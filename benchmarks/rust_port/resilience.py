#!/usr/bin/env python3
"""What happens when things go wrong. Runs against a stack started with --stub-runner.

    python stack.py up python|rust --stub-runner && python resilience.py python|rust

With `malformed` as a second argument it only does the check of malformed messages, which is
worth repeating on a stack with real runners.

Each check starts from a healthy stack: services that a check killed are started again after it,
as the containers' restart policy would, and queues are purged if a message keeps killing them.

The orchestrator's sweep may need a minute to pick up a stalled workflow, so the crash checks wait
that long.
"""
import json
import os
import signal
import subprocess
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import stack
from parity import sql
from seed import USER, call, seed

IMPL = sys.argv[1]
results = []


def alive(pid):
    try:
        return open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return False


def revive():
    """Start whatever died. Returns the names."""
    pids, dead = stack.pids(), []
    for n, (pid, svc) in enumerate(pids):
        if not alive(pid):
            dead.append(svc)
            pids[n] = (stack.start(IMPL, svc, 0, stub=sys.argv[2:] == []), svc)
    if dead:
        (stack.RUN / "pids.json").write_text(json.dumps(pids))
        time.sleep(4 if IMPL == "python" else 1)
    return dead


def kill(svc):
    pid = next(pid for pid, s in stack.pids() if s == svc)
    os.kill(pid, signal.SIGKILL)
    while alive(pid):
        time.sleep(0.01)


def check(name, ok, note=""):
    dead = revive()
    ok = bool(ok) and not dead
    for _ in range(3):
        if not dead or not revive():
            break
        for q in stack.queues():
            if not q.get("exclusive"):
                stack.rabbit("DELETE", f"/queues/%2F/{q['name']}/contents")
    results.append(ok)
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {note}{' died: ' + ', '.join(dead) if dead else ''}", flush=True)


def publish(queue, body):
    stack_body = json.dumps({"properties": {}, "routing_key": queue, "payload": body, "payload_encoding": "string"})
    subprocess.run(["curl", "-sf", "-u", "guest:guest", "-H", "content-type: application/json", "-d", stack_body,
                    "http://localhost:15672/api/exchanges/%2F/amq.default/publish"], check=True, stdout=subprocess.DEVNULL)


def data(user, code, value, **kw):
    return call("POST", USER + "/user/data", {"user_id": user, "loinc_code": code, "entries": [{"value": value, **kw}]})


def run(user, inputs, service="cardiorespiratory-assessment"):
    return call("POST", USER + "/executable/run", {"executable_id": service, "user_id": user, "inputs": inputs})


def statuses(user, want, timeout=15):
    """The statuses of a user's runs, once there are `want` finished ones."""
    end = time.time() + timeout
    while True:
        s = sql("SELECT r.status FROM service_request r JOIN app_user u ON u.id = r.user_id "
                f"WHERE u.external_identity_id = '{user}' ORDER BY r.requested_at").split()
        if len(s) >= want and "RUNNING" not in s or time.time() > end:
            return s
        time.sleep(0.2)


GOOD = {"patient_weight": 60.0, "breathing_rate": 15.0, "heart_rate": 72.0}


def malformed():
    for queue in sorted(q["name"] for q in stack.queues() if "." in q["name"] and not q["name"].startswith("amq")):
        for body in ("not json", "[]", '{"payload": {}}', '{"message": "x", "payload": {"user_id": 5, "inputs": 3}}'):
            publish(queue, body)
    time.sleep(3)
    check("malformed messages on every queue take nothing down", True)
    run("r2", GOOD)
    s = statuses("r2", 1)
    check("and the platform still runs workflows", s == ["COMPLETED"], s)


def main():
    seed()
    if sys.argv[2:] == ["malformed"]:
        return malformed()

    # The platform passes a stored weight on as {"value": 82}, which the workflow compares
    # with a number: `inputs.patient_weight >= 75`.
    call("POST", USER + "/user/enroll", {"user_id": "r1", "service_id": "cardiorespiratory-assessment"})
    for code, value in (("29463-7", 82), ("9279-1", 15), ("59408-5", 97), ("8867-4", 72)):
        data("r1", code, value)
    s = statuses("r1", 1)
    check("a condition that cannot be evaluated fails that workflow only", s == ["FAILED"], s)
    run("r1", GOOD)
    s = statuses("r1", 2)
    check("the next workflow runs", s[-1:] == ["COMPLETED"], s)

    malformed()

    for svc in ("orchestrator", "user_data_manager"):
        user = f"kill-{svc}"
        with ThreadPoolExecutor(4) as pool:
            runs = [pool.submit(run, user, GOOD) for _ in range(100)]
            for n in (20, 50, 80):
                runs[n].result()
                kill(svc)
                revive()
        s = statuses(user, 100, 75)
        # A data manager killed between storing a request and sending it handles the message again
        # on restart, as a new request. The first one is never run and stays RUNNING.
        spare = 3 if svc == "user_data_manager" else 0
        check(f"100 workflows survive three crashes of the {svc}",
              s.count("COMPLETED") >= 100 and len(s) <= 100 + spare,
              {x: s.count(x) for x in set(s)})

    with ThreadPoolExecutor(8) as pool:
        def submit(i):
            return data("outage", "29463-7", i)[0]
        first = [f for f in pool.map(submit, range(20))]
        subprocess.run(["docker", "restart", "-t", "1", "hdt_db"], check=True, stdout=subprocess.DEVNULL)
        during = [f for f in pool.map(submit, range(20, 60))]
    time.sleep(4)
    dead = revive()
    after = data("outage", "29463-7", 100)[0]
    stored = sql("SELECT count(*) - count(DISTINCT value->>'v') FROM observation o JOIN app_user u ON u.id = o.user_id "
                 "WHERE external_identity_id = 'outage'")
    check("a database restart is survived, and nothing is stored twice",
          set(first) == {200} and after == 200 and stored == "0" and not dead,
          f"during: {({c: during.count(c) for c in set(during)})}, duplicates: {stored}, died: {dead}")

    # One user's writes must be applied in the order they were sent, whatever runs in parallel.
    ok = True
    for i in range(20):
        a, b = ({"message": "submit_data", "payload": {"user_id": f"order-{i}", "loinc_code": "29463-7", "correlation_id": "x",
                 "entries": [{"value": v}]}} for v in (1, 2))
        for body in (a, {"message": "delete_data", "payload": {"user_id": f"order-{i}"}}, b):
            call("POST", USER + "/api/request", body)
        _, r = call("GET", USER + f"/user/data?user_id=order-{i}")
        ok &= [x["value"]["v"] for x in r.get("rows", [])] == [2.0]
    check("one user's requests are applied in order", ok)
    print(f"{sum(results)}/{len(results)} passed")


if __name__ == "__main__":
    main()
