#!/usr/bin/env python3
"""Give the EDES containers and their SBML versions the same input, and compare the answers.

    cargo build --release -p hdt-sbml --example run_manifest      (in code/rust)
    python services/edes_service/sbml/tools/compare_with_container.py \\
        --runner "code/rust/target/release/examples/run_manifest" --registry localhost:5000

A container searches from random starting points, so it answers a little differently every time:
each fit runs --repeats times, and the SBML fit is set against the best of them and their spread.
Needs the container images (build_and_push.sh). The images' own equations are not used blindly:
this checkout's src/ is mounted over theirs.
"""
import argparse
import concurrent.futures
import json
import math
import pathlib
import re
import shlex
import subprocess
import tempfile
import time

SBML = pathlib.Path(__file__).resolve().parents[1]
SERVICE = SBML.parent
OGTT = {"113076002": {
    "14749-6": {"timestamps_min": [0, 30, 60, 120], "values": [5.4, 8.6, 8.5, 6.6]},
    "20448-7": {"timestamps_min": [0, 30, 60, 120], "values": [7.9, 64.8, 79.6, 68.7]}}}
OGTT_DENSE = {"113076002": {
    "14749-6": {"timestamps_min": [0, 15, 30, 45, 60, 90, 120],
                "values": [5.4, 7.1, 8.6, 8.9, 8.5, 7.6, 6.6]},
    "20448-7": {"timestamps_min": [0, 15, 30, 45, 60, 90, 120],
                "values": [7.9, 36.7, 64.8, 75.6, 79.6, 80.5, 68.7]}}}
OGTT_HIGH = {"113076002": {
    "14749-6": {"timestamps_min": [0, 30, 60, 90, 120], "values": [6.9, 11.2, 13.1, 12.4, 10.8]},
    "20448-7": {"timestamps_min": [0, 30, 60, 90, 120], "values": [14.0, 38.0, 61.0, 74.0, 70.0]}}}
CGM = {"14749-6": {"timestamps_min": [0, 30, 60, 90, 120, 150, 180],
                   "values": [5.4, 7.2, 8.1, 7.6, 6.8, 6.0, 5.6]}}
CGM_DENSE = {"14749-6": {"timestamps_min": list(range(0, 126, 5)), "values": [
    6.1, 6.2, 6.4, 6.7, 7.1, 7.6, 8.1, 8.5, 8.9, 9.2, 9.4, 9.5, 9.6,
    9.6, 9.5, 9.4, 9.3, 9.2, 9.0, 8.9, 8.8, 8.6, 8.5, 8.3, 8.2, 7.9]}}
FITS = {"cgm": {"demo panel": CGM, "every 5 minutes": CGM_DENSE},
        "ogtt3": {"demo panel": OGTT, "7 points": OGTT_DENSE, "high glucose": OGTT_HIGH},
        "ogtt4": {"demo panel": OGTT, "7 points": OGTT_DENSE, "high glucose": OGTT_HIGH}}
PARAMS = {"cgm": {"k1": 0.0088, "k5": 0.0096, "k6": 5.0, "sigma_g": 0.02, "sigma_i": 25.0},
          "ogtt3": {"k1": 0.01527, "k5": 0.05092, "k6": 1.553, "sigma_g": 0.01, "sigma_i": 0.2},
          "ogtt4": {"k1": 0.01452, "k5": 0.05189, "k6": 1.531, "k8": 5.53, "sigma_g": 0.01, "sigma_i": 0.17}}


def meals(*items):
    return [{"clock_min": t, "dose": d} for t, d in items]


DAYS = {
    "one meal": {"meals": meals((0, 75))},
    "three meals, resting levels": {
        "meals": meals((0, 60), (270.5, 45), (640, 90)), "now_min": 880,
        "basal": {"14749-6": 5.1, "20448-7": 6.2}},
    "ten meals": {"meals": meals(*((i * 47.3, 15 + 7 * (i % 4)) for i in range(10))), "now_min": 665.7},
}


def container(args, scenario, kind, given):
    """The container's answer and its log."""
    with tempfile.TemporaryDirectory() as folder:
        (pathlib.Path(folder) / "input.json").write_text(json.dumps(given))
        done = subprocess.run(
            ["docker", "run", "--rm", "-v", f"{folder}:/data", "-v", f"{SERVICE / 'src'}:/app/src:ro",
             "-v", f"{SERVICE / 'edes_universal_runner.jl'}:/app/edes_universal_runner.jl:ro",
             f"{args.registry}/edes-{scenario}-{kind}:1.0.0"],
            capture_output=True, text=True, encoding="utf-8")
        if done.returncode:
            raise SystemExit(f"edes-{scenario}-{kind}: {done.stderr[-800:]}")
        return json.loads((pathlib.Path(folder) / "output.json").read_text(encoding="utf-8")), done.stdout


def sbml(args, scenario, kind, given):
    with tempfile.TemporaryDirectory(dir=args.work) as folder:
        path = pathlib.Path(folder) / "input.json"
        path.write_text(json.dumps(given))
        shown = [str(SBML / f"edes-{scenario}-{kind}-sbml/manifest.json"), str(path)]
        for host, inside in (m.split("=", 1) for m in args.map):
            shown = [s.replace("\\", "/").replace(host, inside) for s in shown]
        done = subprocess.run([*shlex.split(args.runner), *shown], capture_output=True, text=True,
                              encoding="utf-8")
        if done.returncode:
            raise SystemExit(f"edes-{scenario}-{kind}-sbml: {done.stderr[-800:]}")
        return json.loads(done.stdout), json.loads(done.stderr.strip().splitlines()[-1])


def at(series, t):
    times, values = series["timestamps_min"], series["values"]
    for i in range(1, len(times)):
        if times[i] >= t:
            share = (t - times[i - 1]) / (times[i] - times[i - 1])
            return values[i - 1] + share * (values[i] - values[i - 1])
    return values[-1]


def furthest(reference, other):
    """The largest difference at the reference's own time points."""
    return max(abs(v - at(other, t)) for t, v in zip(reference["timestamps_min"], reference["values"]))


def loss(given, answer):
    """The negative log-likelihood of ../../src/loss.jl, from an answer's own curves."""
    panel = given.get("113076002", given)
    total = 0.0
    for code, curve, noise in (("14749-6", "plasma_glucose_sim", "sigma_g"),
                               ("20448-7", "plasma_insulin_sim", "sigma_i")):
        if code in panel:
            sigma, seen = answer["fitted_parameters"][noise], panel[code]
            squares = sum((at(answer[curve], t) - v) ** 2
                          for t, v in zip(seen["timestamps_min"], seen["values"]))
            total += len(seen["values"]) * math.log(sigma) + squares / (2 * sigma ** 2)
    return total


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--runner", required=True, help="how to start run_manifest")
    parser.add_argument("--registry", default="localhost:5000")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--workers", type=int, default=4, help="containers at a time")
    parser.add_argument("--only", choices=("days", "fits"))
    parser.add_argument("--work", help="folder for the input files the runner reads")
    parser.add_argument("--map", action="append", default=[], metavar="HOST=INSIDE",
                        help="rewrite a path, for a runner that itself runs in a container")
    args = parser.parse_args()
    pool = concurrent.futures.ThreadPoolExecutor(args.workers)

    if args.only != "fits":
        print("| Day curve | Meals | Largest difference, glucose (mmol/L) | insulin (mU/L) |")
        print("|---|---|---|---|")
        cases = [(s, n, {"HDT-EDES-PARAMS": PARAMS[s], "HDT-EDES-MEAL-SEQUENCE": d})
                 for s in PARAMS for n, d in DAYS.items()]
        theirs = pool.map(lambda c: container(args, c[0], "cumulative", c[2])[0], cases)
        for (scenario, name, given), old in zip(cases, theirs):
            new, _ = sbml(args, scenario, "cumulative", given)
            assert len(old["cumulative_glucose_sim"]["values"]) == len(new["cumulative_glucose_sim"]["values"])
            print(f"| {scenario} | {name} | {furthest(old['cumulative_glucose_sim'], new['cumulative_glucose_sim']):.4f}"
                  f" | {furthest(old['cumulative_insulin_sim'], new['cumulative_insulin_sim']):.3f} |", flush=True)

    if args.only != "days":
        cases = [(s, n, g) for s, by_name in FITS.items() for n, g in by_name.items()]
        ours = {}
        for scenario, name, given in cases:    # before the containers claim the processors
            ours[scenario, name] = sbml(args, scenario, "estimator", given)
        runs = {c[:2]: [] for c in cases}

        def timed(case):
            started = time.time()
            return *container(args, case[0], "estimator", case[2]), time.time() - started

        repeated = [c for c in cases for _ in range(args.repeats)]
        for case, result in zip(repeated, pool.map(timed, repeated)):
            runs[case[:2]].append(result)
        print("\n| Fit | Measurements | Loss, container (best to worst) | Loss, SBML | Glucose curve,"
              " largest difference (mmol/L) | Containers among themselves | Findings that differ |"
              " Container (s) | SBML (s) |")
        print("|---|---|---|---|---|---|---|---|---|")
        for scenario, name, given in cases:
            new, stages = ours[scenario, name]
            tries = sorted(runs[scenario, name],
                           key=lambda r: float(re.search(r"Best objective=(\S+)", r[1]).group(1)))
            losses = [float(re.search(r"Best objective=(\S+)", r[1]).group(1)) for r in tries]
            best = tries[0][0]
            curve = "plasma_glucose_sim"
            among = max((furthest(t[0][curve], best[curve]) for t in tries[1:]), default=0.0)
            differ = [k for k in best if k.startswith(("dx_", "adv_"))
                      and any(best[k][f] != new[k][f] for f in ("present", "name", "ontology_term_code"))]
            print(f"| {scenario} | {name} | {losses[0]:.4f} to {losses[-1]:.4f} | {loss(given, new):.4f}"
                  f" | {furthest(best[curve], new[curve]):.3f} | {among:.3f} | {', '.join(differ) or 'none'}"
                  f" | {sum(t[2] for t in tries) / len(tries):.0f} | {stages['exec_ms'] / 1000:.1f} |")
            for who, answer in (("container", best), ("SBML", new)):
                print(f"<!-- {who} {scenario} {name}: "
                      + ", ".join(f"{k}={v:.5g}" for k, v in sorted(answer['fitted_parameters'].items())) + " -->")


if __name__ == "__main__":
    main()
