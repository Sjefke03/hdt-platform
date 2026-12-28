"""The EDES services run the SBML executables.

A service names its executable in a string, and a step's inputs and outputs are matched to
the model by name at run time, so a typo in either only shows when a meal is logged.
"""
import json
import pathlib

import pytest

EDES = pathlib.Path(__file__).parents[2] / "services" / "edes_service"


def _json(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize("scenario", ["cgm", "ogtt3", "ogtt4"])
def test_prediction_service_runs_the_sbml_predictor(scenario):
    service = _json(EDES / "workflow" / f"service_manifest_{scenario}_prediction.json")
    model = _json(EDES / "sbml" / f"edes-{scenario}-predictor-sbml" / "manifest.json")
    step = service["workflow_definition"]["steps"]["predict"]
    sbml = model["executable"]["sbml"]

    assert model["executable"]["format"] == "sbml"
    assert step["run"] == f"{model['executable_id']}:{model['version']}"
    # `HDT-EDES-PARAMS.k1` reads a member of the step's `HDT-EDES-PARAMS`.
    needed = {p["input"].split(".")[0] for p in sbml["parameters"] if "input" in p}
    assert needed == set(step["in"])
    assert {o["name"] for o in sbml["outputs"]} == set(step["out"])


@pytest.mark.parametrize("scenario", ["cgm", "ogtt3", "ogtt4"])
@pytest.mark.parametrize("step, kind", [("calibrate", "estimator"), ("accumulate", "cumulative")])
def test_day_service_runs_the_sbml_executables(scenario, step, kind):
    service = _json(EDES / "workflow" / f"service_manifest_{scenario}_sbml.json")
    docker = _json(EDES / "workflow" / f"service_manifest_{scenario}.json")
    model = _json(EDES / "sbml" / f"edes-{scenario}-{kind}-sbml" / "manifest.json")
    sbml = model["executable"]["sbml"]
    wired = service["workflow_definition"]["steps"][step]

    assert (service["version"], docker["version"]) == ("1.1.0", "1.0.0")
    assert wired["run"] == f"{model['executable_id']}:{model['version']}"
    read = [p["input"] for p in sbml["parameters"] if "input" in p]
    read += [o["input"] for o in sbml.get("fit", {}).get("observations", [])]
    if "schedule" in sbml:
        read.append(sbml["schedule"]["input"])
    # A CGM session has no insulin of its own, so its service does not pass any.
    assert {name.split(".")[0] for name in read} - {"20448-7"} == set(wired["in"])
    assert set(wired["out"]) <= {o["name"] for o in sbml["outputs"]}

    # Only the executables move: the texts, terms and notifications are the ones of 1.0.0.
    workflow, before = service["workflow_definition"], docker["workflow_definition"]
    assert workflow["outputs"] == before["outputs"] and workflow["inputs"] == before["inputs"]
    old = before["steps"][step]
    assert {**wired, "run": None} == {**old, "run": None}


@pytest.mark.parametrize("kind", ["estimator", "cumulative"])
def test_the_python_services_refuse_what_they_cannot_run(kind):
    from pydantic import ValidationError
    from shared.schemas import ExecutableManifest

    manifest = _json(EDES / "sbml" / f"edes-cgm-{kind}-sbml" / "manifest.json")
    with pytest.raises(ValidationError, match="Rust services only"):
        ExecutableManifest(**manifest)

    # One the Rust services stored in the same database is refused when it runs.
    pytest.importorskip("roadrunner", reason="libroadrunner not installed")
    from executable_runners.sbml_utils import run_sbml
    with pytest.raises(ValueError, match="Rust services only"):
        run_sbml({**manifest["executable"]["sbml"], "document": "<sbml/>"}, {})


@pytest.mark.parametrize("patch", [
    {"simulation": {"interval": 5}},
    {"simulation": {"end_input": "horizon"}},
    {"parameters": [{"target": "k", "input": "a", "fallback_inputs": ["b"], "default": 1}]},
])
def test_no_rust_only_field_is_dropped_without_a_word(patch):
    from shared.schemas import refuse_rust_only

    with pytest.raises(ValueError, match="Rust services only"):
        refuse_rust_only(patch)
