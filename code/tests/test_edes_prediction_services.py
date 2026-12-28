"""The EDES prediction services run the SBML predictors.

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
