"""The matched-pair Docker executable's entrypoint.

Reads /data/input.json, runs the bundled SBML document through the platform's own
sbml_utils.run_sbml, writes /data/output.json. One process per run, so the
compiled model is discarded when the container exits — which is the whole point:
this is the SAME model and the SAME integration as the sbml-format executable,
deployed the way a docker-format executable is deployed.

It also reports its own in-container stage breakdown on stderr as a JSON line
prefixed `__STAGES__`, so the benchmark can separate "what the container spent on
the science" (interpreter boot excluded, roadrunner import, compile, integrate)
from "what the Docker format spent on deployment".
"""
import json
import os
import sys
import time

_T_ENTRY = time.perf_counter()

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import sbml_utils  # noqa: E402

_T_IMPORT = time.perf_counter()


def main() -> int:
    with open("/app/spec.json") as fh:
        spec = json.load(fh)
    with open("/app/model.xml") as fh:
        spec["document"] = fh.read()

    # /data/input.json is how the platform's docker runner injects a step's
    # inputs, and the normal path. HDT_BENCH_INPUT_JSON is a benchmark-only
    # fallback, used when format_compare.py needs this container's stderr (which
    # _run_container discards with the container) and therefore starts it with
    # plain `containers.run` instead of through put_archive.
    try:
        with open("/data/input.json") as fh:
            inputs = json.load(fh)
    except FileNotFoundError:
        inputs = json.loads(os.environ.get("HDT_BENCH_INPUT_JSON") or "{}")
    if isinstance(inputs, dict) and "inputs" in inputs:
        inputs = inputs["inputs"]

    t0 = time.perf_counter()
    outputs, stages = sbml_utils.run_sbml(spec, inputs, executable_id="icg-liver-function")
    run_s = time.perf_counter() - t0

    os.makedirs("/data", exist_ok=True)
    with open("/data/output.json", "w") as fh:
        json.dump(outputs, fh)

    print("__STAGES__" + json.dumps({
        "in_container_import_ms": round((_T_IMPORT - _T_ENTRY) * 1000, 3),
        "in_container_run_sbml_ms": round(run_s * 1000, 3),
        "in_container_compile_ms": stages.get("compile_ms"),
        "in_container_cache_hit": stages.get("cache_hit"),
    }), file=sys.stderr, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
