#!/usr/bin/env python3
"""Run ONE implementation of the platform services natively, on a fresh database.

    python stack.py up python|rust [--runners N] [--orchestrators N] [--stub-runner]
    python stack.py down

Both implementations get the same Postgres, RabbitMQ and model images, so parity.py and
bench.py compare only the services. Expects the containers `hdt_db` (5432) and `rabbitmq`
(5672/15672) to be up. The Python side runs in the interpreter that runs this script
(install the services' requirements.txt), WITHOUT watchfiles: the dev live-reloader is not
part of what is being measured.

WARNING: `up` drops and recreates the `public` schema and deletes the platform queues.
"""
import argparse
import base64
import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import time
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
CODE = ROOT / "code"
RUN = pathlib.Path(os.environ.get("HDT_BENCH_DIR", "/tmp/hdt-bench"))
SERVICES = ["user_api", "management_api", "user_data_manager", "management_data_manager",
            "orchestrator", "executable_runners", "executable_manager", "ontology_manager",
            "nudger", "user_data_ingress"]
PORTS = {"user_api": "18000", "management_api": "18001"}


def rabbit(method, path):
    req = urllib.request.Request("http://localhost:15672/api" + path, method=method)
    req.add_header("Authorization", "Basic " + base64.b64encode(b"guest:guest").decode())
    with urllib.request.urlopen(req, timeout=10) as r:
        return r.read()


def queues():
    return json.loads(rabbit("GET", "/queues?disable_stats=true&enable_queue_totals=true"))


def reset():
    # Every migration in order: V1 is the baseline dump, V2 adds the executable formats.
    sql = "\n".join(p.read_text() for p in sorted((CODE / "database/migrations").glob("V*.sql")))
    psql = ["docker", "exec", "-i", "hdt_db", "psql", "-q", "-v", "ON_ERROR_STOP=1",
            "-U", "platform", "-d", "platform"]
    # The dump creates objects in an existing public schema.
    drop = "DROP SCHEMA public CASCADE; CREATE SCHEMA public;"
    subprocess.run(psql, input=drop, text=True, check=True, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)
    subprocess.run(psql, input=sql, text=True, check=True, stdout=subprocess.DEVNULL)
    for q in queues():
        if not q.get("exclusive"):
            rabbit("DELETE", "/queues/%2F/" + urllib.parse.quote(q["name"], safe=""))


def down():
    pidfile = RUN / "pids.json"
    if not pidfile.exists():
        return
    pids = json.loads(pidfile.read_text())
    for pid, _ in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    time.sleep(1)
    for pid, _ in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    pidfile.unlink()


def start(impl, svc, i=0, stub=False):
    """Start instance `i` of one service and return its pid."""
    env = {**os.environ, "PYTHONPATH": str(CODE), "PYTHONUNBUFFERED": "1",
           "HOSTNAME": f"{svc}-{i}", "HTTP_PORT": PORTS.get(svc, "0"),
           "EXECUTABLE_REGISTRY_HOST": "localhost:8005",
           "REGISTRY_URL": "http://localhost:8005"}
    if svc == "executable_runners" and stub:
        # Same stub for both sides: isolates the platform from container cost.
        cmd = [sys.executable, str(pathlib.Path(__file__).with_name("stub_runner.py"))]
    elif impl == "python":
        cmd = [sys.executable, "-m", f"{svc}.service"]
    else:
        cmd = [str(CODE / "rust/target/release" / svc)]
    with open(RUN / f"{svc}-{i}.log", "a") as log:
        return subprocess.Popen(cmd, cwd=CODE, env=env, stdout=log, stderr=log, start_new_session=True).pid


def pids():
    return json.loads((RUN / "pids.json").read_text())


def up(impl, runners, orchestrators, stub):
    down()
    reset()
    RUN.mkdir(parents=True, exist_ok=True)
    for old in RUN.glob("*.log"):
        old.unlink()
    pids = []
    for svc in SERVICES:
        n = {"executable_runners": runners, "orchestrator": orchestrators}.get(svc, 1)
        pids += [(start(impl, svc, i, stub), svc) for i in range(n)]
    (RUN / "pids.json").write_text(json.dumps(pids))
    deadline = time.time() + 40
    for port in PORTS.values():
        while True:
            try:
                urllib.request.urlopen(f"http://localhost:{port}/health", timeout=2).read()
                break
            except Exception:
                if time.time() > deadline:
                    sys.exit(f"port {port} never became healthy; logs in {RUN}")
                time.sleep(0.2)
    # Consumers subscribed? The registry says which queues must have one.
    want = set(re.findall(r"^  ([a-z.]+):$", (CODE / "shared/registry.yaml").read_text()
                          .split("services:")[0], re.M)) - {"executable.manager.response"}
    while time.time() < deadline:
        have = {q["name"] for q in queues()}
        if want <= have | {"user.ingress.stream"}:
            break
        time.sleep(0.2)
    print(f"{impl} stack up; logs in {RUN}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["up", "down"])
    ap.add_argument("impl", nargs="?", choices=["python", "rust"])
    ap.add_argument("--runners", type=int, default=1)
    ap.add_argument("--orchestrators", type=int, default=1)
    ap.add_argument("--stub-runner", action="store_true")
    a = ap.parse_args()
    down() if a.action == "down" else up(a.impl, a.runners, a.orchestrators, a.stub_runner)
