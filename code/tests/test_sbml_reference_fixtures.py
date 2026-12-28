"""Cross-check the sbml runner against the independent reference fixtures.

`hdt-test-models/sbml_models/reference/*.json` carry the resolved targets, the
scalar outputs and a per-series digest for every input bundle of the five
packaged König models, produced by a *separate* implementation of
documentation/v4/executable-formats.md §3. Agreeing with them is the only
evidence that the spec says what both implementations think it says — and the
same evidence the Rust port will be held to (§6.5).

The EDES predictors (services/edes_service/sbml) are held to the same bar, against
the Julia model they were converted from, and always run: they are in this
repository and compile in milliseconds. The König models are a heavy test, five
real whole-body models, ~0.3–1 s of LLVM JIT each and one integration per case.
They are therefore **skipped unless** HDT_SBML_MODELS points at the `sbml_models`
directory of a checkout of hdt-test-models:

    HDT_SBML_MODELS=/path/to/hdt-test-models/sbml_models \\
        PYTHONPATH=code python -m pytest code/tests/test_sbml_reference_fixtures.py -v

Nothing here is loosened to make it pass: the tolerance is the fixture's own
(`tolerance.comparison_rule`), derived in that repository from each model's
measured sensitivity to the integrator tolerances.
"""
import json
import os

import pytest

from executable_runners.sbml_utils import clear_cache, run_sbml

pytest.importorskip("roadrunner", reason="libroadrunner not installed")

_EDES_DIR = os.path.join(os.path.dirname(__file__), "..", "..",
                         "services", "edes_service", "sbml")


def _models():
    """slug → the directory its model, manifest and reference live under."""
    found = {}
    for root in (_EDES_DIR, os.environ.get("HDT_SBML_MODELS", "")):
        reference = os.path.join(root, "reference")
        if root and os.path.isdir(reference):
            found.update({f[:-5]: root for f in os.listdir(reference) if f.endswith(".json")})
    return {slug: root for slug, root in found.items() if not _rust_only(root, slug)}


def _rust_only(root, slug):
    with open(os.path.join(root, slug, "manifest.json"), encoding="utf-8") as fh:
        return "schedule" in json.load(fh)["executable"]["sbml"]


_MODELS = _models()


def _slugs():
    return sorted(_MODELS)


def _load(slug):
    """The fixture and the runnable spec for one model, with the document inlined
    exactly as `executable_manager` inlines it for a runner."""
    root = _MODELS[slug]
    with open(os.path.join(root, "reference", slug + ".json"), encoding="utf-8") as fh:
        fixture = json.load(fh)
    base = os.path.join(root, slug)
    with open(os.path.join(base, "manifest.json"), encoding="utf-8") as fh:
        manifest = json.load(fh)
    spec = manifest["executable"]["sbml"]
    path = os.path.join(base, spec.pop("document_path", "model.xml"))
    with open(path, encoding="utf-8") as fh:
        spec["document"] = fh.read()
    return fixture, spec


def _close(ref, got, absolute, relative):
    return abs(ref - got) <= absolute + relative * abs(ref)


@pytest.mark.parametrize("slug", _slugs())
def test_runner_reproduces_the_reference_fixture(slug):
    fixture, spec = _load(slug)
    tol = fixture["tolerance"]
    mismatches = []

    clear_cache()
    first_pass = {}
    for case in fixture["cases"]:
        outputs, stages = run_sbml(spec, case["inputs"], executable_id=slug)
        first_pass[case["name"]] = outputs
        where = f"{slug}/{case['name']}"

        for name, ref in case["scalars"].items():
            got = outputs[name]
            if not _close(ref, got, tol["scalar_absolute"], tol["scalar_relative"]):
                mismatches.append(
                    f"{where}: scalar {name}: reference {ref!r} vs runner {got!r} "
                    f"(relative {abs(ref - got) / max(abs(ref), 1e-30):.3e})"
                )

        for name, digest in case["series"].items():
            series = outputs[name]
            values, times = series["values"], series["timestamps_min"]
            if len(values) != digest["point_count"]:
                mismatches.append(
                    f"{where}: series {name}: {digest['point_count']} reference points "
                    f"vs {len(values)} from the runner"
                )
                continue
            checks = [("t_first", digest["t_first"], times[0]),
                      ("t_last", digest["t_last"], times[-1]),
                      ("value_min", digest["value_min"], min(values)),
                      ("value_max", digest["value_max"], max(values)),
                      ("value_sum", digest["value_sum"], sum(values))]
            checks += [(f"t[{s['index']}]", s["t_min"], times[s["index"]])
                       for s in digest["samples"]]
            checks += [(f"value[{s['index']}]", s["value"], values[s["index"]])
                       for s in digest["samples"]]
            for what, ref, got in checks:
                if not _close(ref, got, tol["series_absolute"], tol["series_relative"]):
                    mismatches.append(
                        f"{where}: series {name}.{what}: reference {ref!r} vs runner "
                        f"{got!r} (relative {abs(ref - got) / max(abs(ref), 1e-30):.3e})"
                    )

        assert stages["format"] == "sbml"

    assert not mismatches, (
        f"{len(mismatches)} disagreement(s) with the reference fixture, "
        f"tolerance {tol['scalar_relative']:.0e} relative:\n  "
        + "\n  ".join(mismatches[:40])
    )

    # The first case again, after the whole rotation has moved the instances'
    # initial state around: a no-op `init(...)` write that was wrongly skipped,
    # or a rebound instance that kept a later patient's body weight, shows up
    # here as a run that no longer reproduces itself. Exact equality, not the
    # fixture's tolerance — the same patient on the same document is the same
    # arithmetic.
    first = fixture["cases"][0]
    again, _ = run_sbml(spec, first["inputs"], executable_id=slug)
    assert again == first_pass[first["name"]], (
        f"{slug}/{first['name']}: re-running the first case after the rotation "
        "gave a different answer — the warm instance is carrying state from "
        "another patient"
    )


@pytest.mark.parametrize("slug", _slugs())
def test_runner_resolves_the_same_targets_as_the_reference(slug):
    """The fixtures record every target the reference implementation resolved —
    including the ones a `derived` formula computed. A target that resolves to a
    different number is a binding bug even when the integration happens to agree.
    """
    from executable_runners.sbml_utils import (
        partition_parameters, resolve_derived, resolve_parameters,
    )

    fixture, spec = _load(slug)
    mismatches = []
    for case in fixture["cases"]:
        initial_entries, direct_entries = partition_parameters(spec.get("parameters") or [])
        initial = resolve_parameters(initial_entries, case["inputs"])
        direct = resolve_parameters(direct_entries, case["inputs"])
        resolved = {**initial, **direct}
        resolved.update(resolve_derived(spec.get("derived") or [], case["inputs"],
                                        resolved, spec.get("parameters") or []))
        for target, ref in case["resolved_targets"].items():
            if target not in resolved:
                # The reference also records an input name whose value came from a
                # default; those are not targets and are not compared.
                continue
            if abs(resolved[target] - ref) > 1e-12 * max(abs(ref), 1.0):
                mismatches.append(
                    f"{slug}/{case['name']}: target {target}: reference {ref!r} "
                    f"vs runner {resolved[target]!r}"
                )
    assert not mismatches, "\n  ".join(mismatches)


@pytest.mark.parametrize("slug", _slugs())
def test_declared_apply_actually_bites_on_every_parameter(slug):
    """Every parameter of every packaged model must have an `apply` that changes
    the model state — the check that would have caught the silently-ignored body
    weight before the models were packaged (see §3.3)."""
    from executable_runners.sbml_utils import audit_parameter_application

    fixture, spec = _load(slug)
    inputs = fixture["cases"][0]["inputs"]
    # A coarse grid is enough to tell "changes something" from "changes nothing",
    # and keeps this test to one integration per parameter.
    probe_spec = dict(spec, simulation=dict(spec["simulation"], steps=40))
    report = audit_parameter_application(probe_spec, inputs)

    wrong = [e for e in report if e["verdict"].endswith("_only")
             or e["verdict"] == "not_initial_assignment_only"]
    assert not wrong, "\n  ".join(
        f"{slug}: {e['target']} is declared apply={e['declared_apply']!r} but only bites "
        f"as {e['recommended_apply']!r}" for e in wrong
    )
