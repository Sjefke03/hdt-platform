#!/usr/bin/env python3
"""The `sbml` executable format end to end, on whichever stack is up.

    python sbml_e2e.py <path to hdt-test-models/sbml_models> [--runs 20] [--out file.json]
    python seed.py && python sbml_e2e.py ../../services/edes_service/sbml   # EDES, whose ontology the seed uploads

Uploads the packaged SBML models and their one-step services through `management_api`,
runs each model's reference cases as real workflow requests through the queue, checks the
answers against that model's reference fixture, and reports what each stage of a run cost
(`stage_timings`, executable-formats.md §5.1). Run it on the Python stack and on the Rust
stack and the two JSON files compare directly, because both arms upload the same documents
to the same database and are asked the same questions over the same queues.
"""
import argparse
import json
import pathlib
import statistics
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from seed import call, MGMT, USER  # noqa: E402

TOLERANCE_FLOOR = 1e-12


def sql(query):
    out = subprocess.run(["docker", "exec", "-i", "hdt_db", "psql", "-tAq", "-U", "platform",
                          "-d", "platform", "-c", query], capture_output=True, text=True, check=True)
    return out.stdout.strip()


def upload(models, slugs):
    """Ontology, the SBML executables with their documents inlined, and their services."""
    ontology = models / "ontology/sbml_ontology.json"
    if ontology.exists():
        status, body = call("POST", MGMT + "/ontology/upload", {"ontology": json.loads(ontology.read_text())})
        assert status < 300, (status, body)
    for slug in slugs:
        manifest = json.loads((models / slug / "manifest.json").read_text())
        # `document_path` is the packaging shorthand; the platform stores documents, not paths.
        path = manifest["executable"]["sbml"].pop("document_path", "model.xml")
        manifest["executable"]["sbml"]["document"] = (models / slug / path).read_text()
        status, body = call("POST", MGMT + "/executable/upload", {"manifest": manifest}, timeout=120)
        assert status < 300, (slug, status, body)
    for _ in range(200):
        _, listed = call("GET", MGMT + "/executable/list")
        if set(slugs) <= {e["executable_id"] for e in listed.get("executables") or []}:
            break
        time.sleep(0.2)
    else:
        raise SystemExit("the executables were not registered")
    services = []
    for slug in slugs:
        manifest = json.loads((models / slug / "service_manifest.json").read_text())
        status, body = call("POST", MGMT + "/service/upload", {"service_manifest": manifest})
        assert status < 300, (slug, status, body)
        services.append(manifest["service_id"])
    return services


def service_inputs(models, slug, inputs):
    """A fixture's inputs are the runner's; a request names the service's. The step's `in:`
    says which is which."""
    manifest = json.loads((models / slug / "service_manifest.json").read_text())
    (step,) = manifest["workflow_definition"]["steps"].values()
    return {source: inputs[key] for key, source in step["in"].items() if key in inputs}


def one_run(user, service, inputs, run_id):
    """One workflow request, start to stored result. Returns (outputs, stage_timings, ms)."""
    started = time.time()
    status, body = call("POST", USER + "/api/request", {"message": "executable_run", "payload": {
        "user_id": user, "executable_id": service, "inputs": inputs,
        "run_id": run_id, "correlation_id": run_id}})
    assert status < 300, (status, body)
    # One user per run, so a run's row is found without a correlation column.
    deadline = time.time() + 120
    while True:
        row = sql("SELECT we.status, wr.status, wr.stage_timings, we.step_outputs "
                  "FROM workflow_execution we LEFT JOIN workflow_run wr "
                  "ON wr.service_request_id = we.service_request_id "
                  f"WHERE we.user_id = '{user}' ORDER BY we.created_at DESC LIMIT 1")
        if row:
            status, step_status, stages, outputs = (row.split("|", 3) + ["", "", "", ""])[:4]
            if "FAIL" in status or "FAIL" in step_status:
                raise SystemExit(f"{service}/{run_id} failed: {status}/{step_status}")
            if status == "COMPLETE" and outputs:
                outputs = json.loads(outputs)
                step = outputs.get("run_model") or next(iter(outputs.values()))
                return step, json.loads(stages or "{}"), (time.time() - started) * 1e3
        if time.time() > deadline:
            raise SystemExit(f"{service}/{run_id} did not finish")
        time.sleep(0.02)


def compare(outputs, case, tolerance, where):
    """The run's answers against the model's reference fixture. Returns the worst ratio."""
    worst = 0.0
    problems = []
    def check(got, want, rel, abs_, what):
        nonlocal worst
        allowed = abs_ + rel * abs(want)
        worst = max(worst, abs(got - want) / max(allowed, TOLERANCE_FLOOR))
        if abs(got - want) > allowed:
            problems.append(f"{where} {what}: {got!r} but the fixture says {want!r}")
    for key, want in (case.get("scalars") or {}).items():
        check(float(outputs[key]), float(want), tolerance["scalar_relative"],
              tolerance["scalar_absolute"], key)
    for key, digest in (case.get("series") or {}).items():
        values = outputs[key]["values"]
        times = outputs[key]["timestamps_min"]
        rel, abs_ = tolerance["series_relative"], tolerance["series_absolute"]
        check(len(values), digest["point_count"], 0.0, 0.0, f"{key}.point_count")
        check(min(values), digest["value_min"], rel, abs_, f"{key}.value_min")
        check(max(values), digest["value_max"], rel, abs_, f"{key}.value_max")
        check(sum(values), digest["value_sum"], rel, abs_, f"{key}.value_sum")
        for sample in digest["samples"]:
            i = sample["index"]
            check(times[i], sample["t_min"], rel, abs_, f"{key}[{i}].t_min")
            check(values[i], sample["value"], rel, abs_, f"{key}[{i}]")
    if problems:
        raise SystemExit("\n".join(problems))
    return worst


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("models")
    ap.add_argument("--runs", type=int, default=20, help="repeats per model, after the cases")
    ap.add_argument("--out", default="/tmp/sbml_e2e.json")
    ap.add_argument("--no-upload", action="store_true", help="the models are already registered")
    args = ap.parse_args()
    models = pathlib.Path(args.models)
    # A model without a service of its own is not run here: the demo's own services cover it.
    slugs = sorted(p.parent.name for p in models.glob("*/service_manifest.json"))
    services = upload(models, slugs) if not args.no_upload else [
        json.loads((models / slug / "service_manifest.json").read_text())["service_id"] for slug in slugs]

    report = {}
    for slug, service in zip(slugs, services):
        fixture = json.loads((models / "reference" / f"{slug}.json").read_text())
        cases = fixture["cases"]
        worst = 0.0
        stages = []
        wall = []
        for i, case in enumerate(cases):
            outputs, stage, ms = one_run(f"{slug}-case-{i}", service, service_inputs(models, slug, case["inputs"]), f"{slug}-case-{i}")
            worst = max(worst, compare(outputs, case, fixture["tolerance"], f"{slug}/{case['name']}"))
            stages.append(stage)
            wall.append(ms)
        # Repeats of the first case: a warm cache, which is the steady state of a replica.
        first = service_inputs(models, slug, cases[0]["inputs"])
        for i in range(args.runs):
            _, stage, ms = one_run(f"{slug}-warm-{i}", service, first, f"{slug}-warm-{i}")
            stages.append(stage)
            wall.append(ms)
        median = lambda key: statistics.median([float(s.get(key) or 0) for s in stages[len(cases):]])
        report[slug] = {
            "cases": len(cases),
            "warm runs": args.runs,
            "worst difference from the fixture, of the allowed": round(worst, 3),
            "cold compile_ms": stages[0].get("compile_ms"),
            "warm run, median ms end to end": round(statistics.median(wall[len(cases):]), 1),
            "warm run, fastest ms end to end": round(min(wall), 1),
            "warm exec_ms (integration)": median("exec_ms"),
            "warm io_put_ms (binding)": median("io_put_ms"),
            "warm io_get_ms (reading)": median("io_get_ms"),
            "warm compile_ms": median("compile_ms"),
            "cache hits": sum(int(s.get("cache_hit") or 0) for s in stages),
            "init writes": sum(int(s.get("init_writes") or 0) for s in stages),
            "init writes skipped": sum(int(s.get("init_writes_skipped") or 0) for s in stages),
        }
        print(f"{slug:26} {json.dumps(report[slug])}", flush=True)
    json.dump(report, open(args.out, "w"), indent=1)
    print(f"\nwritten to {args.out}")


if __name__ == "__main__":
    main()
