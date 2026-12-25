#!/usr/bin/env python3
"""format_compare.py — what the `sbml` executable format costs, against `docker`.

The platform can now run a model two ways (documentation/v4/executable-formats.md):
as a **docker** executable (an image, a fresh container per run) or as an **sbml**
executable (a document, compiled once per process and kept in an in-process LRU).
This measures the difference, for the *same science*, and de-lumps it into the
`stage_timings` keys of §5.1 so the answer is attributable rather than one ratio.

The honest comparison needs a **matched pair**: one model runnable both ways.
`benchmarks/format_compare_image/` builds exactly that — a thin Docker executable
that carries the ICG document, the same `code/executable_runners/sbml_utils.py`,
and the *same libroadrunner build* (the venv is copied in, not pip-installed), so
the only thing that differs between the two arms is the deployment shape. Its
outputs are checked against `hdt-test-models/sbml_models/reference/` to the
fixtures' own tolerance before any timing is believed; comparing an SBML model
against an unrelated Julia model would measure the models, not the formats.

Phases (each selectable with --phases, all of them by default):

  equivalence   every model through the sbml path vs its reference fixture, and
                the matched pair's docker arm vs its sbml arm. Timings from a run
                whose numbers are wrong are not worth reporting, so this gates.
  sbml          per model: cold (compile, in a fresh process per sample) and warm
                (cache hit) per-run cost, de-lumped.
  docker        the matched pair end to end through docker_utils._run_container,
                de-lumped into the same keys, plus the stage breakdown the
                container reports about itself.
  floor         the container-lifecycle floor: a trivial image through the same
                _run_container, i.e. the format-independent part of the docker
                cost (create + IO + start + wait + remove).
  concurrency   both formats with 1..N runs in flight on this host.
  memory        RSS per cached compiled model, measured in a child process, and
                what the default cache of 8 therefore costs a runner replica.

Every reported number carries its sample count and spread (median + p95 + min/max);
nothing here is a mean of three, and nothing here is estimated.

Usage
-----
  # everything, default sample counts (~6 min on a 4-core host)
  python benchmarks/format_compare.py

  # rebuild the matched-pair image first (needed once, or after sbml_utils changes)
  python benchmarks/format_compare.py --build-image

  # just the two per-run costs, more samples
  python benchmarks/format_compare.py --phases sbml,docker --warm-runs 200 --docker-runs 60

  # skip everything that needs a Docker daemon
  python benchmarks/format_compare.py --phases equivalence,sbml,memory

Needs: a Python with libroadrunner and the docker SDK (here: /tmp/sbmlvenv/bin/python),
a reachable Docker daemon for the docker/floor/concurrency phases, and the packaged
models under --models-root.

Writes results/format_compare/<run_id>/{results.json,summary.csv} plus a
`latest` -> <run_id> convenience symlink. Pure stdlib apart from libroadrunner
(imported by sbml_utils) and the docker SDK (imported by docker_utils).
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import statistics
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
RUNNERS = os.path.join(REPO, "code", "executable_runners")
RESULTS_ROOT = os.path.join(HERE, "results", "format_compare")
IMAGE_CONTEXT = os.path.join(HERE, "format_compare_image")

DEFAULT_MODELS_ROOT = "/home/claude/hdt-test-models/sbml_models"
MATCHED_IMAGE = "hdt-bench/icg-sbml-docker:1.0.0"
MATCHED_MODEL = "icg-liver-function"
FLOOR_IMAGE = "alpine:3.19"

MODELS = [
    "icg-liver-function",
    "dextromethorphan-cyp2d6",
    "pravastatin-pbpk",
    "simvastatin-pbpk",
    "glimepiride-pbpk",
]

ALL_PHASES = ["equivalence", "sbml", "bind", "docker", "floor", "concurrency", "memory"]

sys.path.insert(0, RUNNERS)
import sbml_utils  # noqa: E402  — the real runner, not a copy of it


# ── statistics ────────────────────────────────────────────────────────────────

def stats(samples: List[float], unit: str = "ms") -> Dict[str, Any]:
    """Median + p95 + min/max + n for a sample list.

    p95 is the nearest-rank order statistic, not an interpolation: with n=25 the
    95th percentile is simply the 24th-smallest sample, and saying so is more
    honest than inventing a value between two measurements. n < 20 reports p95 as
    the maximum and says so in `p95_is_max`, because a 95th percentile of twelve
    samples is the maximum wearing a percentile's name.
    """
    if not samples:
        return {"n": 0, "unit": unit}
    ordered = sorted(samples)
    n = len(ordered)
    rank = max(0, min(n - 1, int(-(-n * 95 // 100)) - 1))
    return {
        "n": n,
        "unit": unit,
        "median": round(statistics.median(ordered), 3),
        "p95": round(ordered[rank], 3),
        "min": round(ordered[0], 3),
        "max": round(ordered[-1], 3),
        "mean": round(statistics.fmean(ordered), 3),
        "stdev": round(statistics.stdev(ordered), 3) if n > 1 else 0.0,
        "p95_is_max": n < 20,
    }


def log(msg: str) -> None:
    print(f"[format_compare] {msg}", flush=True)


# ── the packaged models ───────────────────────────────────────────────────────

def load_model(models_root: str, model_id: str) -> Dict[str, Any]:
    """Manifest + document + reference fixture for one packaged sbml executable."""
    mdir = os.path.join(models_root, model_id)
    with open(os.path.join(mdir, "manifest.json")) as fh:
        manifest = json.load(fh)
    spec = dict(manifest["executable"]["sbml"])
    doc_path = spec.pop("document_path", None) or "model.xml"
    with open(os.path.join(mdir, doc_path)) as fh:
        spec["document"] = fh.read()
    ref_path = os.path.join(models_root, "reference", f"{model_id}.json")
    with open(ref_path) as fh:
        reference = json.load(fh)
    return {
        "model_id": model_id,
        "spec": spec,
        "document_bytes": len(spec["document"].encode("utf-8")),
        "reference": reference,
        "cases": reference["cases"],
    }


def case_inputs(model: Dict[str, Any], i: int) -> Dict[str, Any]:
    """Cycle the fixture's runnable cases, so a warm-run sweep is not the same
    arithmetic over and over — every sample binds a different patient and
    re-integrates."""
    cases = model["runnable_cases"]
    return dict(cases[i % len(cases)]["inputs"])


def probe_cases(model: Dict[str, Any]) -> None:
    """Try every fixture case once and split them into runnable and not.

    A case the runner cannot execute at all must not silently become a timing
    sample — nor silently abort the benchmark. The ICG fixture's `defaults_only`
    case is exactly this: it supplies only `sex`, and this working tree's
    `resolve_derived` evaluates `0.5 * body_weight` against the request inputs,
    where a *defaulted* parameter's input is absent. Whether that is a fixture
    that outran the runner or a runner bug is not the benchmark's to decide; the
    benchmark's job is to say which cases it timed and which it could not, and
    carry on with the rest.
    """
    runnable, refused = [], []
    for case in model["cases"]:
        try:
            sbml_utils.run_sbml(model["spec"], dict(case["inputs"]),
                                executable_id=model["model_id"])
            runnable.append(case)
        except Exception as exc:  # noqa: BLE001
            refused.append({"name": case.get("name", "?"),
                            "error": f"{type(exc).__name__}: {exc}"})
    model["runnable_cases"] = runnable
    model["refused_cases"] = refused
    if refused:
        log(f"{model['model_id']}: {len(refused)} fixture case(s) the runner refused: "
            f"{[r['name'] for r in refused]}")
    if not runnable:
        raise RuntimeError(
            f"{model['model_id']}: the runner refused every fixture case — "
            f"first error: {refused[0]['error']}"
        )


# ── the sbml path, timed finely ───────────────────────────────────────────────
#
# sbml_utils.run_sbml reports its stage_timings as whole milliseconds, which is
# the right resolution for a queue message and the wrong one for a 1-4 ms run: a
# warm ICG run de-lumps to {io_put: 0, exec: 0, io_get: 0} and the comparison
# loses the thing it is for.
#
# So the de-lumping is taken by timing the real run: each primitive run_sbml
# calls is wrapped in a float-resolution timer and `run_sbml` itself is then
# invoked unchanged. This is NOT a reimplementation of the run path — it IS the
# run path, so there is nothing to keep in step as sbml_utils changes, and the
# wrappers take *args/**kwargs so a changed signature cannot silently break the
# measurement. The stage keys are mapped onto §5.1's:
#
#   compile_ms  = _acquire_model              (0 on a cache hit)
#   io_put_ms   = resolve_parameters + resolve_derived + _bind + _configure_integrator
#   exec_ms     = _integrate
#   io_get_ms   = _emit_outputs
#
# The residue — total_ms minus the sum of those — is run_sbml's own framing:
# checksum, selection resolution, parameter partitioning, dict building.

_STAGE_OF_PRIMITIVE = {
    "_acquire_model": "compile_ms",
    "partition_parameters": "io_put_ms",
    "resolve_parameters": "io_put_ms",
    "resolve_derived": "io_put_ms",
    "_bind": "io_put_ms",
    "_configure_integrator": "io_put_ms",
    "_integrate": "exec_ms",
    "_emit_outputs": "io_get_ms",
}


class _Instrumented:
    """Times sbml_utils' primitives around one real run_sbml call.

    Used as a context manager so the module is always put back, including when a
    run raises — a benchmark that leaves the platform's runner monkeypatched
    would be a worse bug than any number it produced.
    """

    def __init__(self) -> None:
        self.totals: Dict[str, float] = {}
        self._saved: Dict[str, Any] = {}

    def __enter__(self) -> "_Instrumented":
        for name, stage in _STAGE_OF_PRIMITIVE.items():
            original = getattr(sbml_utils, name, None)
            if original is None:
                # A primitive this version of sbml_utils does not have. Recorded
                # rather than ignored, so a missing stage reads as "the runner
                # changed shape", not as "this stage is free".
                self.totals.setdefault("_absent", 0.0)
                self._saved[name] = None
                continue
            self._saved[name] = original

            def wrapper(*args, _orig=original, _stage=stage, **kwargs):
                t0 = time.perf_counter()
                try:
                    return _orig(*args, **kwargs)
                finally:
                    self.totals[_stage] = self.totals.get(_stage, 0.0) + \
                        (time.perf_counter() - t0) * 1000.0

            setattr(sbml_utils, name, wrapper)
        return self

    def __exit__(self, *exc) -> None:
        for name, original in self._saved.items():
            if original is not None:
                setattr(sbml_utils, name, original)

    def missing_primitives(self) -> List[str]:
        return [n for n, v in self._saved.items() if v is None]


def run_sbml_timed(spec: dict, inputs: dict, executable_id: str) -> tuple:
    """One real run_sbml, with float-resolution stage timings."""
    with _Instrumented() as inst:
        t0 = time.perf_counter()
        outputs, stages = sbml_utils.run_sbml(spec, inputs, executable_id=executable_id)
        total_ms = (time.perf_counter() - t0) * 1000.0
    fine = {k: round(v, 4) for k, v in inst.totals.items()}
    if stages.get("cache_hit"):
        fine["compile_ms"] = 0.0          # the cache lookup is not a compile
    fine["total_ms"] = total_ms
    fine["residue_ms"] = total_ms - sum(
        fine.get(k, 0.0) for k in ("compile_ms", "io_put_ms", "exec_ms", "io_get_ms")
    )
    fine["cache_hit"] = stages.get("cache_hit")
    fine["format"] = stages.get("format")
    fine["coarse_stage_timings"] = stages
    fine["missing_primitives"] = inst.missing_primitives()
    return outputs, fine


# ── phase: equivalence ────────────────────────────────────────────────────────

def _compare_scalars(ref_scalars: dict, got: dict, tol: dict) -> List[str]:
    rel = float(tol.get("scalar_relative", 1e-4))
    absolute = float(tol.get("scalar_absolute", 1e-12))
    bad = []
    for key, expected in ref_scalars.items():
        if key not in got:
            bad.append(f"{key}: missing")
            continue
        actual = got[key]
        if abs(expected - actual) > absolute + rel * abs(expected):
            bad.append(f"{key}: ref={expected!r} got={actual!r}")
    return bad


def _compare_series(ref_series: dict, got: dict, tol: dict) -> List[str]:
    """Compare an emitted series against the fixture's digest of it.

    The fixtures do not store 361 raw points per output; they store a digest —
    point_count, t_first/t_last, value_min/max/sum, and a handful of indexed
    samples. That is enough to catch a wrong model, a wrong parameter binding, a
    wrong time grid or a wrong unit scale, which is what this gate is for, and
    it is checked here against the same digest rather than against a value list
    the fixture never promised.
    """
    rel = float(tol.get("series_relative", 1e-4))
    absolute = float(tol.get("series_absolute", 1e-12))
    bad = []

    def off(expected: float, actual: Any, what: str) -> None:
        if not isinstance(actual, (int, float)):
            bad.append(f"{what}: not a number ({actual!r})")
        elif abs(expected - actual) > absolute + rel * abs(expected):
            bad.append(f"{what}: ref={expected!r} got={actual!r}")

    for key, expected in ref_series.items():
        actual = got.get(key)
        if not isinstance(actual, dict):
            bad.append(f"{key}: missing or not a series")
            continue
        times, values = actual.get("timestamps_min", []), actual.get("values", [])
        if len(times) != len(values):
            bad.append(f"{key}: {len(times)} timestamps vs {len(values)} values")
            continue
        if expected.get("point_count") != len(values):
            bad.append(f"{key}: {expected.get('point_count')} ref points vs {len(values)}")
            continue
        if not values:
            continue
        off(expected["t_first"], times[0], f"{key}.t_first")
        off(expected["t_last"], times[-1], f"{key}.t_last")
        off(expected["value_min"], min(values), f"{key}.value_min")
        off(expected["value_max"], max(values), f"{key}.value_max")
        off(expected["value_sum"], sum(values), f"{key}.value_sum")
        for sample in expected.get("samples", []):
            i = sample["index"]
            if i >= len(values):
                bad.append(f"{key}.sample[{i}]: index past the emitted series")
                continue
            off(sample["value"], values[i], f"{key}.sample[{i}].value")
            off(sample["t_min"], times[i], f"{key}.sample[{i}].t_min")
    return bad


def phase_equivalence(models: List[dict], args) -> Dict[str, Any]:
    """Both arms against the shipped reference fixtures, before any timing.

    This is the gate the whole comparison rests on: if the docker arm and the
    sbml arm do not produce the same numbers, a speed ratio between them is
    measuring two different models and means nothing.
    """
    out: Dict[str, Any] = {"models": {}, "matched_pair": None}
    for model in models:
        mid = model["model_id"]
        tol = model["reference"].get("tolerance", {})
        problems: List[str] = []
        sbml_utils.clear_cache()
        for case in model["runnable_cases"]:
            got, _ = sbml_utils.run_sbml(model["spec"], dict(case["inputs"]), executable_id=mid)
            where = case.get("name", "?")
            problems += [f"{where}/{p}" for p in _compare_scalars(case.get("scalars", {}), got, tol)]
            problems += [f"{where}/{p}" for p in _compare_series(case.get("series", {}), got, tol)]

        out["models"][mid] = {
            "cases_in_fixture": len(model["cases"]),
            "cases_compared": len(model["runnable_cases"]),
            "cases_refused_by_runner": model["refused_cases"],
            "tolerance": tol,
            "problems": problems,
            "ok": not problems,
        }
        log(f"equivalence {mid}: {'OK' if not problems else problems[:3]}")

    if args.with_docker:
        model = next(m for m in models if m["model_id"] == MATCHED_MODEL)
        pair_problems: List[str] = []
        sbml_utils.clear_cache()
        for case in model["runnable_cases"]:
            inputs = dict(case["inputs"])
            got_sbml, _ = sbml_utils.run_sbml(model["spec"], inputs, executable_id=MATCHED_MODEL)
            got_docker, _, _ = run_docker_once(inputs)
            where = case.get("name", "?")
            for key, value in got_sbml.items():
                other = got_docker.get(key)
                if isinstance(value, dict):
                    if other is None or value["values"] != other.get("values"):
                        pair_problems.append(f"{where}/{key}: series differs between arms")
                elif other != value:
                    pair_problems.append(f"{where}/{key}: {value} (sbml) vs {other} (docker)")
        out["matched_pair"] = {
            "model_id": MATCHED_MODEL,
            "image": MATCHED_IMAGE,
            "cases_compared": len(model["runnable_cases"]),
            "problems": pair_problems,
            "identical": not pair_problems,
            "note": "the two arms are compared for exact equality, not to the fixture "
                    "tolerance: same document, same libroadrunner build, same run path, "
                    "so anything but bit-identical output would mean the pair is not matched",
        }
        log(f"equivalence matched pair: {'bit-identical' if not pair_problems else pair_problems[:3]}")
    return out


# ── phase: sbml cold/warm ─────────────────────────────────────────────────────

_COLD_CHILD = r"""
import json, os, sys, time
sys.path.insert(0, %(runners)r)
import sbml_utils
spec = json.load(open(sys.argv[1]))
spec["document"] = open(sys.argv[2]).read()
inputs = json.load(open(sys.argv[3]))
t0 = time.perf_counter()
import roadrunner  # the import itself is part of a cold process's cost
t_import = (time.perf_counter() - t0) * 1000.0
t0 = time.perf_counter()
outputs, stages = sbml_utils.run_sbml(spec, inputs, executable_id=sys.argv[4])
total = (time.perf_counter() - t0) * 1000.0
print("__RESULT__" + json.dumps({
    "roadrunner_import_ms": t_import,
    "first_run_total_ms": total,
    "compile_ms": stages["compile_ms"],
    "cache_hit": stages["cache_hit"],
}))
"""


def phase_sbml(models: List[dict], args) -> Dict[str, Any]:
    """Cold compile (fresh process per sample) and warm per-run cost."""
    out: Dict[str, Any] = {}
    for model in models:
        mid = model["model_id"]
        spec_path = os.path.join(args.tmp, f"{mid}.spec.json")
        doc_path = os.path.join(args.tmp, f"{mid}.model.xml")
        in_path = os.path.join(args.tmp, f"{mid}.input.json")
        spec_no_doc = {k: v for k, v in model["spec"].items() if k != "document"}
        with open(spec_path, "w") as fh:
            json.dump(spec_no_doc, fh)
        with open(doc_path, "w") as fh:
            fh.write(model["spec"]["document"])
        with open(in_path, "w") as fh:
            json.dump(case_inputs(model, 0), fh)

        # ── cold: a brand-new process each time, so nothing is cached in-process.
        # Measured in a child rather than by clearing the cache in this one,
        # because a second compile in a warm process still reuses the loaded
        # libroadrunner, its LLVM, and a hot page cache for the document — which
        # is not what a fresh runner replica pays.
        cold: Dict[str, List[float]] = {"compile_ms": [], "first_run_total_ms": [],
                                        "roadrunner_import_ms": []}
        script = _COLD_CHILD % {"runners": RUNNERS}
        script_path = os.path.join(args.tmp, "cold_child.py")
        with open(script_path, "w") as fh:
            fh.write(script)
        for _ in range(args.cold_runs):
            proc = subprocess.run(
                [sys.executable, script_path, spec_path, doc_path, in_path, mid],
                capture_output=True, text=True, timeout=300,
            )
            if proc.returncode != 0:
                raise RuntimeError(f"cold child for {mid} failed: {proc.stderr[-2000:]}")
            line = next(ln for ln in proc.stdout.splitlines() if ln.startswith("__RESULT__"))
            payload = json.loads(line[len("__RESULT__"):])
            for key in cold:
                cold[key].append(float(payload[key]))

        # ── warm: the cache hit path, cycling the fixture's patients.
        sbml_utils.clear_cache()
        warm_stage_samples: Dict[str, List[float]] = {}
        warm_total: List[float] = []
        # the first call compiles; it is excluded from the warm sample and is
        # what the cold numbers above already measure
        run_sbml_timed(model["spec"], case_inputs(model, 0), mid)
        missing: List[str] = []
        for i in range(args.warm_runs):
            _, stages = run_sbml_timed(model["spec"], case_inputs(model, i + 1), mid)
            assert stages["cache_hit"] == 1, "warm sweep hit a cold cache"
            missing = stages["missing_primitives"]
            warm_total.append(stages["total_ms"])
            for key in ("io_put_ms", "exec_ms", "io_get_ms", "residue_ms"):
                warm_stage_samples.setdefault(key, []).append(stages.get(key, 0.0))

        out[mid] = {
            "document_bytes": model["document_bytes"],
            "simulation": model["spec"]["simulation"],
            "n_outputs": len(model["spec"]["outputs"]),
            "cold": {k: stats(v) for k, v in cold.items()},
            "warm": {
                "total_ms": stats(warm_total),
                "stages": {k: stats(v) for k, v in warm_stage_samples.items()},
                "missing_primitives": missing,
            },
            "fixture_timings_reference": model["reference"].get("timings_reference"),
        }
        log(f"sbml {mid}: compile(cold) median {out[mid]['cold']['compile_ms']['median']} ms, "
            f"warm median {out[mid]['warm']['total_ms']['median']} ms")
    return out


# ── the docker path ───────────────────────────────────────────────────────────

def _docker_utils():
    """Imported lazily: the docker SDK is only needed by the docker phases, and
    a run restricted to --phases sbml,memory must not require a daemon."""
    import docker_utils  # noqa: PLC0415
    return docker_utils


def run_docker_once(inputs: dict, image: str = MATCHED_IMAGE) -> tuple:
    """One matched-pair run through the platform's real _run_container.

    Returns (outputs, stages, total_ms). `stages` is docker_utils' own
    de-lumping — the same `stage_timings` keys §5.1 defines — with the total
    measured around the whole call, so the difference between the total and the
    sum of the stages is the SDK/socket overhead the stages do not name.
    """
    du = _docker_utils()
    t0 = time.perf_counter()
    outputs, stages = du._run_container(image, [], {}, inputs)
    total_ms = (time.perf_counter() - t0) * 1000.0
    return outputs, stages, total_ms


def phase_docker(models: List[dict], args) -> Dict[str, Any]:
    """The matched pair, end to end, through the real docker runner path."""
    model = next(m for m in models if m["model_id"] == MATCHED_MODEL)
    stage_samples: Dict[str, List[float]] = {}
    totals: List[float] = []
    in_container: Dict[str, List[float]] = {}

    du = _docker_utils()
    import docker as docker_sdk  # noqa: PLC0415
    client = docker_sdk.from_env()

    for i in range(args.docker_runs):
        inputs = case_inputs(model, i)
        _, stages, total_ms = run_docker_once(inputs)
        totals.append(total_ms)
        for key, value in stages.items():
            if isinstance(value, (int, float)):
                stage_samples.setdefault(key, []).append(float(value))

    # The container's own view of where its time went, collected separately: the
    # entrypoint prints it on stderr, and _run_container removes the container
    # before the caller could read its logs, so these samples come from plain
    # `containers.run` instead. They are the SAME work in the SAME image, but
    # they are NOT the same container invocations as the stage samples above —
    # kept apart in the output for exactly that reason.
    for i in range(min(args.docker_runs, 20)):
        logs = client.containers.run(
            MATCHED_IMAGE, remove=True, stderr=True, stdout=False,
            environment={"HDT_BENCH_INPUT_JSON": json.dumps(case_inputs(model, i))},
        ).decode(errors="replace")
        line = next((ln for ln in logs.splitlines() if ln.startswith("__STAGES__")), None)
        if line:
            for key, value in json.loads(line[len("__STAGES__"):]).items():
                if isinstance(value, (int, float)):
                    in_container.setdefault(key, []).append(float(value))

    out = {
        "model_id": MATCHED_MODEL,
        "image": MATCHED_IMAGE,
        "image_size_bytes": client.images.get(MATCHED_IMAGE).attrs.get("Size"),
        "total_ms": stats(totals),
        "stages": {k: stats(v) for k, v in stage_samples.items()},
        "in_container": {k: stats(v) for k, v in in_container.items()},
        "in_container_note": "a separate set of invocations of the same image, not the "
                             "same containers the stage samples came from",
    }
    log(f"docker matched pair: total median {out['total_ms']['median']} ms "
        f"(n={out['total_ms']['n']})")
    return out


def phase_bind(models: List[dict], args) -> Dict[str, Any]:
    """Where the warm cost of an `apply: "initial"` model actually goes.

    The sbml phase's de-lumping puts the whole warm cost of the two statin PBPK
    models in `io_put_ms` — the bind, not the integration. This phase takes that
    apart one roadrunner call at a time, on an already-compiled instance, to say
    which call it is.

    It is a **component micro-benchmark**, not a run through `run_sbml`: it
    issues the same calls `_bind` issues, in the same order, directly. The
    numbers are therefore attributable to a roadrunner operation rather than to
    a stage of the platform's run, and the two should be read together, not
    added.
    """
    out: Dict[str, Any] = {}
    for model in models:
        mid = model["model_id"]
        initial_entries, direct_entries = sbml_utils.partition_parameters(
            model["spec"].get("parameters") or []
        )
        sbml_utils.clear_cache()
        instance, _, _ = sbml_utils._acquire_model(
            mid, model["spec"]["document"],
            model["spec"].get("checksum")
            or sbml_utils.document_checksum(model["spec"]["document"]),
        )
        rr = instance.model
        inputs = case_inputs(model, 0)
        initial = sbml_utils.resolve_parameters(initial_entries, inputs)
        direct = sbml_utils.resolve_parameters(direct_entries, inputs)

        samples: Dict[str, List[float]] = {}

        def timed(key: str, fn) -> None:
            t0 = time.perf_counter()
            fn()
            samples.setdefault(key, []).append((time.perf_counter() - t0) * 1000.0)

        for _ in range(args.bind_runs):
            timed("resetAll_ms", rr.resetAll)
            for target, value in initial.items():
                timed("init_write_ms", lambda t=target, v=value: rr.setValue(f"init({t})", v))
            timed("reset_ms", rr.reset)
            for target, value in direct.items():
                timed("direct_write_ms", lambda t=target, v=value: rr.setValue(t, v))

        out[mid] = {
            "initial_targets": sorted(initial),
            "direct_targets": sorted(direct),
            "per_call_ms": {k: stats(v) for k, v in samples.items()},
            "per_run_totals_ms": {
                k: round(stats(v)["median"] * (len(v) / args.bind_runs), 4)
                for k, v in samples.items()
            },
            "note": "per_call_ms is one roadrunner call; per_run_totals_ms multiplies it "
                    "by how many such calls one bind makes for this model",
        }
        log(f"bind {mid}: " + ", ".join(
            f"{k}={v}" for k, v in out[mid]["per_run_totals_ms"].items()))
    return out


def phase_floor(args) -> Dict[str, Any]:
    """The container-lifecycle floor: the format-independent part of a docker run.

    A trivial image that does nothing but write an empty `/data/output.json`,
    driven through the *same* `_run_container`. Whatever this costs, every
    docker-format executable pays before its own code starts, in any language.
    """
    du = _docker_utils()
    stage_samples: Dict[str, List[float]] = {}
    totals: List[float] = []
    cmd = ["sh", "-c", "echo {} > /data/output.json"]
    for _ in range(args.floor_runs):
        t0 = time.perf_counter()
        _, stages = du._run_container(FLOOR_IMAGE, cmd, {}, {"warm": 1})
        totals.append((time.perf_counter() - t0) * 1000.0)
        for key, value in stages.items():
            if isinstance(value, (int, float)):
                stage_samples.setdefault(key, []).append(float(value))
    out = {
        "image": FLOOR_IMAGE,
        "command": cmd,
        "total_ms": stats(totals),
        "stages": {k: stats(v) for k, v in stage_samples.items()},
    }
    log(f"lifecycle floor: total median {out['total_ms']['median']} ms "
        f"(n={out['total_ms']['n']})")
    return out


# ── phase: concurrency ────────────────────────────────────────────────────────

def _throughput(fn, workers: int, runs: int) -> Dict[str, Any]:
    latencies: List[float] = []
    lock = threading.Lock()

    def task(i: int) -> None:
        t0 = time.perf_counter()
        fn(i)
        with lock:
            latencies.append((time.perf_counter() - t0) * 1000.0)

    t_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(task, range(runs)))
    wall_s = time.perf_counter() - t_start
    return {
        "workers": workers,
        "runs": runs,
        "wall_s": round(wall_s, 3),
        "throughput_per_s": round(runs / wall_s, 3) if wall_s else None,
        "latency_ms": stats(latencies),
    }


_PROC_STATE: Dict[str, Any] = {}


def _proc_init(spec_path: str, doc_path: str, model_id: str) -> None:
    sys.path.insert(0, RUNNERS)
    import sbml_utils as su  # noqa: PLC0415
    with open(spec_path) as fh:
        spec = json.load(fh)
    with open(doc_path) as fh:
        spec["document"] = fh.read()
    _PROC_STATE["spec"] = spec
    _PROC_STATE["su"] = su
    _PROC_STATE["mid"] = model_id
    _PROC_STATE["inputs"] = spec.pop("_bench_inputs")
    su.run_sbml(spec, _PROC_STATE["inputs"], executable_id=model_id)  # warm this worker


def _proc_run(_i: int) -> float:
    su, spec = _PROC_STATE["su"], _PROC_STATE["spec"]
    t0 = time.perf_counter()
    _, stages = su.run_sbml(spec, _PROC_STATE["inputs"], executable_id=_PROC_STATE["mid"])
    assert stages["cache_hit"] == 1
    return (time.perf_counter() - t0) * 1000.0


def phase_concurrency(models: List[dict], args) -> Dict[str, Any]:
    """Several runs in flight, each format against its own ceiling."""
    from concurrent.futures import ProcessPoolExecutor  # noqa: PLC0415

    model = next(m for m in models if m["model_id"] == MATCHED_MODEL)
    out: Dict[str, Any] = {"model_id": MATCHED_MODEL, "cpus": os.cpu_count()}

    # ── sbml, threads sharing one process's cache. sbml_utils holds _RUN_LOCK
    # across bind → integrate → read, so this is expected to serialise; measuring
    # it says by how much, and the GIL would bound it even without the lock.
    sbml_utils.clear_cache()
    sbml_utils.run_sbml(model["spec"], case_inputs(model, 0), executable_id=MATCHED_MODEL)

    def sbml_task(i: int) -> None:
        _, stages = sbml_utils.run_sbml(
            model["spec"], case_inputs(model, i), executable_id=MATCHED_MODEL
        )
        assert stages["cache_hit"] == 1

    out["sbml_threads"] = [
        _throughput(sbml_task, w, args.conc_runs) for w in args.concurrency_levels
    ]
    for row in out["sbml_threads"]:
        log(f"sbml threads={row['workers']}: {row['throughput_per_s']}/s")

    # ── sbml, separate processes, each with its own compiled instance. This is
    # how a runner tier actually scales the format (one cache per replica), and
    # it is the measurement that separates "the GIL and the run lock" from "the
    # CPU".
    spec_path = os.path.join(args.tmp, "conc.spec.json")
    doc_path = os.path.join(args.tmp, "conc.model.xml")
    spec_no_doc = {k: v for k, v in model["spec"].items() if k != "document"}
    spec_no_doc["_bench_inputs"] = case_inputs(model, 0)
    with open(spec_path, "w") as fh:
        json.dump(spec_no_doc, fh)
    with open(doc_path, "w") as fh:
        fh.write(model["spec"]["document"])

    proc_rows = []
    for workers in args.concurrency_levels:
        with ProcessPoolExecutor(
            max_workers=workers, initializer=_proc_init,
            initargs=(spec_path, doc_path, MATCHED_MODEL),
        ) as pool:
            t0 = time.perf_counter()
            lat = list(pool.map(_proc_run, range(args.conc_runs), chunksize=8))
            wall_s = time.perf_counter() - t0
        proc_rows.append({
            "workers": workers, "runs": args.conc_runs, "wall_s": round(wall_s, 3),
            "throughput_per_s": round(args.conc_runs / wall_s, 3) if wall_s else None,
            "latency_ms": stats(lat),
            "note": "worker pool warmed in the initializer; wall excludes neither the "
                    "pool's own dispatch nor its result transport",
        })
        log(f"sbml processes={workers}: {proc_rows[-1]['throughput_per_s']}/s")
    out["sbml_processes"] = proc_rows

    # ── docker, several containers in flight against one daemon.
    if args.with_docker:
        def docker_task(i: int) -> None:
            run_docker_once(case_inputs(model, i))

        out["docker_threads"] = [
            _throughput(docker_task, w, args.conc_docker_runs)
            for w in args.concurrency_levels
        ]
        for row in out["docker_threads"]:
            log(f"docker in-flight={row['workers']}: {row['throughput_per_s']}/s")
    return out


# ── phase: memory ─────────────────────────────────────────────────────────────

_MEM_CHILD = r"""
import json, os, resource, sys
sys.path.insert(0, %(runners)r)
import sbml_utils

def rss_kb():
    with open("/proc/self/status") as fh:
        for line in fh:
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    return -1

plan = json.load(open(sys.argv[1]))
os.environ["SBML_CACHE_SIZE"] = "64"
import roadrunner
baseline = rss_kb()
steps = []
for entry in plan:
    doc = open(entry["doc"]).read()
    before = rss_kb()
    sbml_utils._acquire_model(entry["model_id"], doc, entry["checksum"])
    after = rss_kb()
    steps.append({
        "model_id": entry["model_id"],
        "document_bytes": len(doc.encode("utf-8")),
        "rss_before_kb": before,
        "rss_after_kb": after,
        "delta_kb": after - before,
    })
print("__RESULT__" + json.dumps({
    "rss_after_roadrunner_import_kb": baseline,
    "peak_rss_kb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    "final_rss_kb": rss_kb(),
    "steps": steps,
    "cached": len(sbml_utils.cache_keys()),
}))
"""


def phase_memory(models: List[dict], args) -> Dict[str, Any]:
    """RSS per cached compiled model, in a child process.

    Two measurements, both needed. **Isolated**: one model per child, so the
    delta is that model's own footprint with no interaction. **Cumulative**: all
    five compiled into one child's cache in sequence, which is what a runner
    replica actually holds — and the cumulative total is what matters, because
    allocator reuse means the deltas do not simply add.
    """
    script_path = os.path.join(args.tmp, "mem_child.py")
    with open(script_path, "w") as fh:
        fh.write(_MEM_CHILD % {"runners": RUNNERS})

    def run_child(plan: List[dict]) -> dict:
        plan_path = os.path.join(args.tmp, "mem_plan.json")
        with open(plan_path, "w") as pf:
            json.dump(plan, pf)
        proc = subprocess.run(
            [sys.executable, script_path, plan_path],
            capture_output=True, text=True, timeout=600,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"memory child failed: {proc.stderr[-2000:]}")
        line = next(ln for ln in proc.stdout.splitlines() if ln.startswith("__RESULT__"))
        return json.loads(line[len("__RESULT__"):])

    entries = []
    for model in models:
        doc_path = os.path.join(args.tmp, f"{model['model_id']}.mem.xml")
        with open(doc_path, "w") as fh:
            fh.write(model["spec"]["document"])
        entries.append({
            "model_id": model["model_id"],
            "doc": doc_path,
            "checksum": model["spec"].get("checksum")
            or sbml_utils.document_checksum(model["spec"]["document"]),
        })

    isolated: Dict[str, List[float]] = {}
    baselines: List[float] = []
    for entry in entries:
        for _ in range(args.mem_repeats):
            res = run_child([entry])
            isolated.setdefault(entry["model_id"], []).append(res["steps"][0]["delta_kb"])
            baselines.append(res["rss_after_roadrunner_import_kb"])

    cumulative = [run_child(entries) for _ in range(args.mem_repeats)]

    out = {
        "baseline_rss_after_roadrunner_import_kb": stats(baselines, unit="kB"),
        "isolated_delta_kb": {k: stats(v, unit="kB") for k, v in isolated.items()},
        "cumulative": {
            "models_cached": len(entries),
            "final_rss_kb": stats([c["final_rss_kb"] for c in cumulative], unit="kB"),
            "peak_rss_kb": stats([c["peak_rss_kb"] for c in cumulative], unit="kB"),
            "per_model_delta_kb": {
                entry["model_id"]: stats(
                    [c["steps"][i]["delta_kb"] for c in cumulative], unit="kB"
                )
                for i, entry in enumerate(entries)
            },
            "cached_keys": cumulative[0]["cached"],
        },
        "cache_size_default": 8,
        "cache_size_note": "only 5 distinct documents are packaged, so a cache of 8 could "
                           "not be filled with 8 different models here; the measured figure "
                           "is a full cache of these 5",
    }
    log(f"memory: baseline {out['baseline_rss_after_roadrunner_import_kb']['median']} kB, "
        f"{len(entries)} cached -> {out['cumulative']['final_rss_kb']['median']} kB")
    return out


# ── break-even ────────────────────────────────────────────────────────────────

def break_even(sbml_phase: Dict[str, Any], docker_phase: Optional[Dict[str, Any]],
               floor_phase: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """How many runs of one model, in one process, before sbml has paid off.

    n runs of a model cost `compile + n * warm` as an sbml executable. As a
    docker executable they cost `n * docker`, because a fresh container gets a
    fresh process and therefore recompiles every time. The first n at which sbml
    is cheaper is `ceil(compile / (docker - warm))` — and since the compile is
    paid once per process per document, that n is per *runner replica lifetime*,
    not per workflow.

    Three docker arms, and the difference between them is the whole reason this
    is reported as a table and not a number:

    * `vs_measured_matched_pair` — **end-to-end measured**, and only for the one
      model that was packaged both ways. This is the real answer; the other two
      exist because packaging five models as five images was out of scope.
    * `vs_composed_same_model_as_docker` — **composed** from four measured parts:
      the container-lifecycle floor + this model's roadrunner import + its cold
      compile + its warm run. That is what the same model would cost as a docker
      executable, assembled from measurements of its pieces rather than measured
      as a whole. For ICG it can be checked against the measured arm, which is
      the only reason to trust it for the other four.
    * `vs_lifecycle_floor_only` — **composed**, and deliberately unfair to sbml:
      a docker executable whose own code is free. It answers "would the format
      still win if the container were the only cost?", which for a model whose
      own per-run bind exceeds a container lifecycle is: no.
    """
    import math
    docker_total = (docker_phase or {}).get("total_ms", {}).get("median")
    docker_model = (docker_phase or {}).get("model_id")
    floor_total = (floor_phase or {}).get("total_ms", {}).get("median")

    out: Dict[str, Any] = {}
    for mid, data in sbml_phase.items():
        warm = data["warm"]["total_ms"]["median"]
        compile_ms = data["cold"]["compile_ms"]["median"]
        rr_import = data["cold"]["roadrunner_import_ms"]["median"]
        row: Dict[str, Any] = {
            "warm_ms": warm, "compile_ms": compile_ms, "roadrunner_import_ms": rr_import,
        }

        arms: List[tuple] = []
        if docker_total is not None and mid == docker_model:
            arms.append(("vs_measured_matched_pair", docker_total, "end_to_end", None))
        if floor_total is not None:
            composed = floor_total + rr_import + compile_ms + warm
            arms.append((
                "vs_composed_same_model_as_docker", composed, "composed",
                {"lifecycle_floor_ms": floor_total, "roadrunner_import_ms": rr_import,
                 "compile_ms": compile_ms, "warm_run_ms": warm},
            ))
            arms.append(("vs_lifecycle_floor_only", floor_total, "composed", None))

        for label, docker_ms, kind, parts in arms:
            gain = docker_ms - warm
            row[label] = {
                "docker_per_run_ms": round(docker_ms, 3),
                "kind": kind,
                "saving_per_run_ms": round(gain, 3),
                "break_even_runs": math.ceil(compile_ms / gain) if gain > 0 else None,
                "break_even_note": None if gain > 0 else
                    "sbml never wins against this arm: one warm sbml run already costs "
                    "more than one whole docker run of it",
                "speedup_steady_state": round(docker_ms / warm, 2) if warm else None,
            }
            if parts:
                row[label]["composed_of_ms"] = parts
        out[mid] = row
    return out


# ── output ────────────────────────────────────────────────────────────────────

def write_results(results: Dict[str, Any], run_dir: str) -> None:
    os.makedirs(run_dir, exist_ok=True)
    with open(os.path.join(run_dir, "results.json"), "w") as fh:
        json.dump(results, fh, indent=2)

    sbml_phase = results.get("phases", {}).get("sbml") or {}
    bind_phase = results.get("phases", {}).get("bind") or {}
    be = results.get("break_even") or {}
    rows = []
    for mid, data in sbml_phase.items():
        row_be = be.get(mid) or {}
        floor = row_be.get("vs_lifecycle_floor_only") or {}
        composed = row_be.get("vs_composed_same_model_as_docker") or {}
        pair = row_be.get("vs_measured_matched_pair") or {}
        bind = (bind_phase.get(mid) or {})
        warm_stages = data["warm"]["stages"]
        rows.append({
            "model_id": mid,
            "document_bytes": data["document_bytes"],
            "compile_ms_median": data["cold"]["compile_ms"]["median"],
            "compile_ms_p95": data["cold"]["compile_ms"]["p95"],
            "compile_n": data["cold"]["compile_ms"]["n"],
            "warm_ms_median": data["warm"]["total_ms"]["median"],
            "warm_ms_p95": data["warm"]["total_ms"]["p95"],
            "warm_n": data["warm"]["total_ms"]["n"],
            "warm_bind_ms_median": warm_stages.get("io_put_ms", {}).get("median"),
            "warm_integrate_ms_median": warm_stages.get("exec_ms", {}).get("median"),
            "initial_apply_targets": len(bind.get("initial_targets") or []),
            "docker_ms_measured": pair.get("docker_per_run_ms"),
            "docker_ms_composed": composed.get("docker_per_run_ms"),
            "speedup_vs_composed": composed.get("speedup_steady_state"),
            "break_even_runs_vs_composed": composed.get("break_even_runs"),
            "break_even_runs_vs_floor_only": floor.get("break_even_runs"),
            "break_even_runs_vs_matched_pair": pair.get("break_even_runs"),
        })
    if rows:
        with open(os.path.join(run_dir, "summary.csv"), "w", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

    link = os.path.join(os.path.dirname(run_dir), "latest")
    try:
        if os.path.islink(link) or os.path.exists(link):
            os.remove(link)
        os.symlink(os.path.basename(run_dir), link)
    except OSError:
        pass


def host_facts() -> Dict[str, Any]:
    facts: Dict[str, Any] = {
        "platform": platform.platform(),
        "machine": platform.machine(),
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
        "cpu_count": os.cpu_count(),
    }
    try:
        with open("/proc/meminfo") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    facts["mem_total_kb"] = int(line.split()[1])
                    break
    except OSError:
        pass
    # The runner source is hashed into the result. Both arms run
    # code/executable_runners/sbml_utils.py — the sbml arm by import, the docker
    # arm through a copy staged into the image — so a result is only meaningful
    # against one version of that file, and the hash is what says which.
    import hashlib  # noqa: PLC0415
    for name in ("sbml_utils.py", "docker_utils.py"):
        try:
            with open(os.path.join(RUNNERS, name), "rb") as fh:
                facts.setdefault("runner_sources", {})[name] = {
                    "sha256": hashlib.sha256(fh.read()).hexdigest(),
                    "mtime_utc": datetime.fromtimestamp(
                        os.path.getmtime(os.path.join(RUNNERS, name)), timezone.utc
                    ).isoformat(),
                }
        except OSError as exc:
            facts.setdefault("runner_sources", {})[name] = f"unavailable: {exc}"
    try:
        import roadrunner  # noqa: PLC0415
        facts["libroadrunner"] = roadrunner.__version__
    except Exception as exc:  # noqa: BLE001
        facts["libroadrunner"] = f"unavailable: {exc}"
    try:
        import docker as docker_sdk  # noqa: PLC0415
        client = docker_sdk.from_env()
        info = client.info()
        facts["docker"] = {
            "server_version": info.get("ServerVersion"),
            "storage_driver": info.get("Driver"),
            "ncpu": info.get("NCPU"),
            "mem_total": info.get("MemTotal"),
            "sdk": docker_sdk.__version__,
        }
    except Exception as exc:  # noqa: BLE001
        facts["docker"] = f"unavailable: {exc}"
    return facts


def build_image(args) -> Dict[str, Any]:
    """(Re)build the matched-pair image from benchmarks/format_compare_image/.

    Four things are **staged** into the context rather than vendored into the
    repository, and all four for the same reason — a committed copy would drift:

    * `venv/` — the interpreter libroadrunner lives in (~212 MB), so the docker
      arm and the sbml arm run bit-identical solver binaries;
    * `sbml_utils.py` — the platform's own runner, so the image cannot execute a
      different run path from the one being compared against;
    * `model.xml` and `spec.json` — the model document and its binding, taken from
      --models-root. The document also stays out of the repository for the reason
      §8 of the format spec gives: a König model is CC BY-SA 4.0 and travels as a
      separate artefact with its provenance, not as a file baked into a benchmark.

    All four are in the context's .gitignore. `--build-image` recreates them.
    """
    venv_root = os.path.dirname(os.path.dirname(os.path.abspath(args.python)))
    staged_venv = os.path.join(IMAGE_CONTEXT, "venv")
    if not os.path.isdir(staged_venv):
        log(f"staging {venv_root} into the build context")
        subprocess.run(["cp", "-a", venv_root, staged_venv], check=True)
        subprocess.run(
            ["rm", "-rf", os.path.join(staged_venv, "lib", "python3.13",
                                       "site-packages", "roadrunner", "tests")],
            check=False,
        )
    subprocess.run(["cp", os.path.join(RUNNERS, "sbml_utils.py"),
                    os.path.join(IMAGE_CONTEXT, "sbml_utils.py")], check=True)

    model_dir = os.path.join(args.models_root, MATCHED_MODEL)
    with open(os.path.join(model_dir, "manifest.json")) as fh:
        manifest = json.load(fh)
    spec = dict(manifest["executable"]["sbml"])
    doc_name = spec.pop("document_path", None) or "model.xml"
    subprocess.run(["cp", os.path.join(model_dir, doc_name),
                    os.path.join(IMAGE_CONTEXT, "model.xml")], check=True)
    with open(os.path.join(IMAGE_CONTEXT, "spec.json"), "w") as fh:
        json.dump(spec, fh, indent=1)

    t0 = time.perf_counter()
    proc = subprocess.run(
        ["docker", "build", "-t", MATCHED_IMAGE, "."],
        cwd=IMAGE_CONTEXT, capture_output=True, text=True, timeout=3600,
    )
    build_s = time.perf_counter() - t0
    if proc.returncode != 0:
        raise RuntimeError(f"image build failed:\n{proc.stderr[-4000:]}")
    log(f"built {MATCHED_IMAGE} in {build_s:.1f} s")
    return {"image": MATCHED_IMAGE, "build_s": round(build_s, 1)}


def main() -> int:
    ap = argparse.ArgumentParser(
        description="sbml vs docker executable-format comparison",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("--phases", default=",".join(ALL_PHASES),
                    help=f"comma list from {ALL_PHASES}")
    ap.add_argument("--models", default=",".join(MODELS),
                    help="comma list of packaged sbml model ids")
    ap.add_argument("--models-root", default=DEFAULT_MODELS_ROOT,
                    help="hdt-test-models/sbml_models")
    ap.add_argument("--cold-runs", type=int, default=12,
                    help="cold samples per model (each is a fresh process)")
    ap.add_argument("--warm-runs", type=int, default=100,
                    help="warm (cache-hit) samples per model")
    ap.add_argument("--bind-runs", type=int, default=30,
                    help="bind-decomposition samples per model")
    ap.add_argument("--docker-runs", type=int, default=40,
                    help="matched-pair container runs")
    ap.add_argument("--floor-runs", type=int, default=40,
                    help="trivial-image container runs (the lifecycle floor)")
    ap.add_argument("--conc-runs", type=int, default=200,
                    help="sbml runs per concurrency level")
    ap.add_argument("--conc-docker-runs", type=int, default=24,
                    help="container runs per concurrency level")
    ap.add_argument("--concurrency-levels", default="1,2,4,8",
                    help="in-flight counts to measure")
    ap.add_argument("--mem-repeats", type=int, default=3,
                    help="repeats of each RSS measurement")
    ap.add_argument("--build-image", action="store_true",
                    help="(re)build the matched-pair image before measuring")
    ap.add_argument("--python", default=sys.executable,
                    help="interpreter with libroadrunner (staged into the image)")
    ap.add_argument("--out", default=RESULTS_ROOT, help="results root")
    ap.add_argument("--run-id", default=None,
                    help="run id (default: fc_<UTC timestamp>)")
    ap.add_argument("--tmp", default="/tmp/format_compare", help="scratch directory")
    ap.add_argument("--merge-into", default=None, metavar="RUN_ID",
                    help="add this run's phases to an existing results.json instead of "
                         "starting a new one, and recompute the derived sections. For "
                         "adding a phase to a finished run without repeating the hours "
                         "of sweeping that produced the rest of it.")
    args = ap.parse_args()

    phases = [p.strip() for p in args.phases.split(",") if p.strip()]
    bad = [p for p in phases if p not in ALL_PHASES]
    if bad:
        print(f"unknown phase(s): {bad}; known: {ALL_PHASES}", file=sys.stderr)
        return 2
    args.concurrency_levels = [int(x) for x in args.concurrency_levels.split(",") if x.strip()]
    args.with_docker = any(p in phases for p in ("docker", "floor", "equivalence", "concurrency"))
    os.makedirs(args.tmp, exist_ok=True)

    run_id = args.merge_into or args.run_id or \
        "fc_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = os.path.join(args.out, run_id)

    results: Dict[str, Any] = {
        "run_id": run_id,
        "started_utc": datetime.now(timezone.utc).isoformat(),
        "argv": sys.argv,
        "args": {k: v for k, v in vars(args).items()},
        "host": host_facts(),
        "phases_requested": phases,
        "phases": {},
    }

    if args.merge_into:
        # Every phase of a merged run keeps its own argv/host record, so a number
        # can always be traced to the invocation and the runner source hash it
        # came from — a merged file is a record of several runs, not a pretence
        # of one.
        with open(os.path.join(run_dir, "results.json")) as fh:
            previous = json.load(fh)
        merged = dict(previous)
        merged.setdefault("merges", []).append({
            "merged_utc": results["started_utc"],
            "argv": sys.argv,
            "phases": phases,
            "host": results["host"],
        })
        merged["phases"] = dict(previous.get("phases") or {})
        results = merged
        log(f"merging phases {phases} into {run_id}")

    if args.build_image:
        results["image_build"] = build_image(args)

    model_ids = [m.strip() for m in args.models.split(",") if m.strip()]
    models = [load_model(args.models_root, mid) for mid in model_ids]
    log(f"loaded {len(models)} models from {args.models_root}")
    for model in models:
        probe_cases(model)
    results["fixture_cases"] = {
        m["model_id"]: {
            "in_fixture": len(m["cases"]),
            "runnable": len(m["runnable_cases"]),
            "refused_by_runner": m["refused_cases"],
        }
        for m in models
    }

    # A docker-daemon check up front: a phase that needs one should fail here,
    # with a reason, rather than half way through a 40-sample sweep.
    if any(p in phases for p in ("docker", "floor", "concurrency")):
        try:
            import docker as docker_sdk  # noqa: PLC0415
            docker_sdk.from_env().ping()
        except Exception as exc:  # noqa: BLE001
            log(f"no reachable Docker daemon ({exc}); dropping the docker arms")
            args.with_docker = False
            phases = [p for p in phases if p not in ("docker", "floor")]
            results["docker_unavailable"] = str(exc)

    if "equivalence" in phases:
        results["phases"]["equivalence"] = phase_equivalence(models, args)
        eq = results["phases"]["equivalence"]
        failed = [m for m, d in eq["models"].items() if not d["ok"]]
        if eq.get("matched_pair") and not eq["matched_pair"]["identical"]:
            failed.append("matched_pair")
        if failed:
            log(f"EQUIVALENCE FAILED for {failed} — timings below describe code that "
                f"does not reproduce the reference outputs")
            results["equivalence_failed"] = failed

    if "sbml" in phases:
        results["phases"]["sbml"] = phase_sbml(models, args)
    if "bind" in phases:
        results["phases"]["bind"] = phase_bind(models, args)
    if "docker" in phases:
        results["phases"]["docker"] = phase_docker(models, args)
    if "floor" in phases:
        results["phases"]["floor"] = phase_floor(args)
    if "concurrency" in phases:
        results["phases"]["concurrency"] = phase_concurrency(models, args)
    if "memory" in phases:
        results["phases"]["memory"] = phase_memory(models, args)

    if results["phases"].get("sbml"):
        results["break_even"] = break_even(
            results["phases"]["sbml"],
            results["phases"].get("docker"),
            results["phases"].get("floor"),
        )

    results["finished_utc"] = datetime.now(timezone.utc).isoformat()
    write_results(results, run_dir)
    log(f"wrote {os.path.join(run_dir, 'results.json')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
