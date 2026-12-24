"""
Tests for executable_runners/sbml_utils.py — the sbml executable format's runner.

The compile/bind/integrate path runs against a real (minimal) SBML document
through real libroadrunner; only the parts with no model in them (parameter
resolution, the expression sandbox) are tested in isolation. Anything that needs
roadrunner is skipped where the library is absent, which is exactly the situation
a runner image built without it is in.
"""
import os
import pytest

from executable_runners import sbml_utils
from executable_runners.sbml_utils import (
    ExpressionError, TimeCourse, clear_cache, declared_selections, document_checksum,
    evaluate_expression, resolve_derived, resolve_parameters, run_sbml,
    selections_in_expression,
)
from tests.sbml_fixtures import MINI_SBML_DOCUMENT, VARIANT_SBML_DOCUMENT, mini_sbml_spec

roadrunner = pytest.importorskip("roadrunner", reason="libroadrunner not installed")

# The large third-party reference model (König's ICG body model) is not part of the
# repository — it is cloned next to it for the format survey. Point
# HDT_SBML_REFERENCE_MODEL at a document to run the heavier end-to-end check.
_REFERENCE_MODEL = os.environ.get("HDT_SBML_REFERENCE_MODEL", "")


@pytest.fixture(autouse=True)
def _cold_cache():
    """Every test starts with an empty compiled-model cache, so cache_hit assertions
    mean what they say regardless of test order."""
    clear_cache()
    yield
    clear_cache()


# ── Parameter resolution ──────────────────────────────────────────────────────

def test_resolve_parameters_from_input_key():
    params = resolve_parameters([{"input": "body_weight", "target": "BW"}],
                                {"body_weight": 82.5})
    assert params == {"BW": 82.5}


def test_resolve_parameters_from_ontology_term_code():
    # In a real run the inputs arrive keyed by ontology term code; that is just a
    # flat key here, dots and all.
    params = resolve_parameters([{"input": "29463-7", "target": "BW"}], {"29463-7": 70})
    assert params == {"BW": 70.0}


def test_resolve_parameters_from_dotted_path():
    params = resolve_parameters(
        [{"input": "profile.body_weight", "target": "BW"}],
        {"profile": {"body_weight": 64}},
    )
    assert params == {"BW": 64.0}


def test_resolve_parameters_flat_key_wins_over_dotted_walk():
    """A term code may contain dots, so the flat key must be tried first."""
    params = resolve_parameters(
        [{"input": "113076002.29463-7", "target": "BW"}],
        {"113076002.29463-7": 91, "113076002": {"29463-7": 50}},
    )
    assert params == {"BW": 91.0}


def test_resolve_parameters_const():
    params = resolve_parameters([{"const": 37.5, "target": "IVDOSE"}], {})
    assert params == {"IVDOSE": 37.5}


def test_resolve_parameters_default_when_input_absent():
    params = resolve_parameters([{"input": "icg_dose", "target": "IVDOSE", "default": 37.5}], {})
    assert params == {"IVDOSE": 37.5}


def test_resolve_parameters_missing_input_without_default_raises():
    with pytest.raises(ValueError, match="absent and has no default"):
        resolve_parameters([{"input": "icg_dose", "target": "IVDOSE"}], {})


def test_resolve_parameters_rejects_out_of_range():
    """A declared domain is enforced, not clamped — a clamped value answers a
    different question than the one asked."""
    with pytest.raises(ValueError, match="above the declared maximum"):
        resolve_parameters([{"input": "bw", "target": "BW", "min": 40, "max": 150}], {"bw": 400})
    with pytest.raises(ValueError, match="below the declared minimum"):
        resolve_parameters([{"input": "bw", "target": "BW", "min": 40, "max": 150}], {"bw": 3})


def test_resolve_parameters_rejects_structured_input():
    with pytest.raises(ValueError, match="dotted path"):
        resolve_parameters([{"input": "glucose", "target": "G"}],
                           {"glucose": {"value": 5.5, "unit": "mmol/l"}})


def test_resolve_parameters_rejects_boolean():
    with pytest.raises(ValueError, match="boolean"):
        resolve_parameters([{"input": "flag", "target": "F"}], {"flag": True})


def test_resolve_parameters_accepts_numeric_string():
    assert resolve_parameters([{"input": "bw", "target": "BW"}], {"bw": "70.5"}) == {"BW": 70.5}


def test_resolve_derived_uses_inputs_and_parameters():
    derived = resolve_derived(
        [{"target": "LI__f_cyp2c9", "formula": "(allele1 + allele2) / 2 / 100"}],
        {"allele1": 100, "allele2": 50},
        {},
    )
    assert derived == {"LI__f_cyp2c9": 0.75}


def test_resolve_derived_can_build_on_an_earlier_formula():
    derived = resolve_derived(
        [{"target": "f_base", "formula": "bw / 70"},
         {"target": "f_scaled", "formula": "f_base * 2"}],
        {"bw": 84},
        {},
    )
    assert derived["f_scaled"] == pytest.approx(2.4)


def test_resolve_derived_cannot_see_non_numeric_inputs():
    with pytest.raises(ExpressionError, match="unknown name 'sex'"):
        resolve_derived([{"target": "x", "formula": "sex"}], {"sex": "female"}, {})


# ── The expression sandbox ────────────────────────────────────────────────────

_ESCAPES = [
    "__import__('os').system('id')",
    "().__class__.__bases__[0].__subclasses__()",
    "open('/etc/passwd').read()",
    "value.__globals__",
    "[x for x in (1, 2)]",
    "(lambda: 1)()",
    "globals()",
    "eval('1+1')",
    "exec('x=1')",
    "getattr(value, 'x')",
    "value('[A]', 1) if True else 0",
    "{'a': 1}['a']",
    "f'{value}'",
    "1 if (x := 2) else 0",
    "9 ** 9 ** 9",
    "value('[A]', 0); 1",
]


@pytest.mark.parametrize("expr", _ESCAPES)
def test_expression_sandbox_rejects_escape_attempts(expr):
    """Nothing outside arithmetic over the declared helpers is reachable — not by
    attribute walk, not by comprehension, not by builtin name."""
    course = TimeCourse([0.0, 1.0], {"[A]": [10.0, 9.0]})
    with pytest.raises(ExpressionError):
        evaluate_expression(expr, {}, course.helpers())


def test_expression_sandbox_has_no_builtins_at_all():
    for name in ("print", "__import__", "__builtins__", "type", "dir", "object"):
        with pytest.raises(ExpressionError, match="unknown"):
            evaluate_expression(f"{name}", {}, {})


def test_expression_rejects_oversized_input():
    with pytest.raises(ExpressionError, match="characters"):
        evaluate_expression("1+" * 1500 + "1", {}, {})
    with pytest.raises(ExpressionError, match="nodes"):
        evaluate_expression("1+" * 300 + "1", {}, {})


def test_expression_rejects_non_numeric_result():
    with pytest.raises(ExpressionError, match="must evaluate to a number"):
        evaluate_expression("'a string'", {}, {})


def test_expression_arithmetic_failure_is_reported_as_an_expression_error():
    """An admissible expression can still fail on the data — a ratio against a
    concentration that is zero at t = 0 is the obvious one. It must surface as a
    named expression failure, not as a bare ZeroDivisionError traceback."""
    course = TimeCourse([0.0, 1.0], {"[A]": [0.0, 1.0]})
    with pytest.raises(ExpressionError, match="ZeroDivisionError"):
        evaluate_expression("100 * final('[A]') / initial('[A]')", {}, course.helpers())


def test_expression_arithmetic_and_helpers():
    course = TimeCourse([0.0, 5.0, 10.0], {"[A]": [10.0, 5.0, 2.0]})
    helpers = course.helpers()
    assert evaluate_expression("initial('[A]')", {}, helpers) == 10.0
    assert evaluate_expression("final('[A]')", {}, helpers) == 2.0
    assert evaluate_expression("maximum('[A]')", {}, helpers) == 10.0
    assert evaluate_expression("minimum('[A]')", {}, helpers) == 2.0
    assert evaluate_expression("t_of_max('[A]')", {}, helpers) == 0.0
    assert evaluate_expression("value('[A]', 2.5)", {}, helpers) == pytest.approx(7.5)
    # trapezoid: (10+5)/2*5 + (5+2)/2*5
    assert evaluate_expression("auc('[A]')", {}, helpers) == pytest.approx(55.0)
    assert evaluate_expression("round(100 * value('[A]', 5) / initial('[A]'))", {}, helpers) == 50
    assert evaluate_expression("abs(-min(1, 2))", {}, helpers) == 1


def test_expression_value_clamps_outside_the_window():
    course = TimeCourse([0.0, 10.0], {"[A]": [10.0, 1.0]})
    helpers = course.helpers()
    assert evaluate_expression("value('[A]', -5)", {}, helpers) == 10.0
    assert evaluate_expression("value('[A]', 99)", {}, helpers) == 1.0


def test_expression_unknown_selection_names_the_declared_ones():
    course = TimeCourse([0.0], {"[A]": [1.0]})
    with pytest.raises(ExpressionError, match=r"was not read in this run"):
        evaluate_expression("final('[B]')", {}, course.helpers())


def test_selections_in_expression_requires_a_literal():
    assert selections_in_expression("value('[A]', 1) + final('[B]')") == ["[A]", "[B]"]
    with pytest.raises(ExpressionError, match="string literal"):
        selections_in_expression("final('[A]' + '')")


def test_declared_selections_dedupes_across_outputs():
    outputs = [
        {"name": "a", "selection": "[A]", "kind": "series"},
        {"name": "ratio", "expr": "final('[A]') / initial('[B]')", "kind": "scalar"},
    ]
    assert declared_selections(outputs) == ["[A]", "[B]"]


# ── Compiled-model cache ──────────────────────────────────────────────────────

def test_cache_miss_then_hit_reports_compile_and_cache_hit():
    spec = mini_sbml_spec()
    _, cold = run_sbml(spec, {}, executable_id="mini")
    _, warm = run_sbml(spec, {}, executable_id="mini")

    assert cold["cache_hit"] == 0
    assert cold["compile_ms"] >= 0          # the JIT pass, tens of ms on this model
    assert warm["cache_hit"] == 1
    assert warm["compile_ms"] == 0
    assert len(sbml_utils.cache_keys()) == 1


def test_cache_is_keyed_by_document_checksum():
    """A re-uploaded document is a different model and must not be answered from
    the cache of the old one."""
    run_sbml(mini_sbml_spec(), {}, executable_id="mini")
    _, stages = run_sbml(mini_sbml_spec(document=VARIANT_SBML_DOCUMENT), {},
                         executable_id="mini")
    assert stages["cache_hit"] == 0
    assert len(sbml_utils.cache_keys()) == 2


def test_cache_evicts_least_recently_used(monkeypatch):
    monkeypatch.setenv("SBML_CACHE_SIZE", "1")
    run_sbml(mini_sbml_spec(), {}, executable_id="mini")
    run_sbml(mini_sbml_spec(document=VARIANT_SBML_DOCUMENT), {}, executable_id="mini")
    assert len(sbml_utils.cache_keys()) == 1
    # The first document was evicted, so it compiles again.
    _, stages = run_sbml(mini_sbml_spec(), {}, executable_id="mini")
    assert stages["cache_hit"] == 0


def test_cache_separates_executables_sharing_a_document():
    run_sbml(mini_sbml_spec(), {}, executable_id="mini-a")
    _, stages = run_sbml(mini_sbml_spec(), {}, executable_id="mini-b")
    assert stages["cache_hit"] == 0
    assert len(sbml_utils.cache_keys()) == 2


def test_checksum_from_the_spec_is_used_when_present():
    spec = mini_sbml_spec(checksum=document_checksum(MINI_SBML_DOCUMENT))
    run_sbml(spec, {}, executable_id="mini")
    assert sbml_utils.cache_keys() == [("mini", document_checksum(MINI_SBML_DOCUMENT))]


# ── End-to-end runs against the real model ────────────────────────────────────

def test_run_sbml_series_shape_and_time_scale():
    spec = mini_sbml_spec()
    spec["simulation"]["time_scale"] = 60.0   # model time is hours → minutes
    outputs, stages = run_sbml(spec, {"decay_rate": 0.1}, executable_id="mini")

    series = outputs["a_course"]
    assert set(series) == {"timestamps_min", "values"}
    assert len(series["timestamps_min"]) == 11          # steps + 1 points
    assert series["timestamps_min"][0] == 0.0
    assert series["timestamps_min"][-1] == 600.0        # 10 model-time units × 60
    assert series["values"][0] == pytest.approx(10.0)
    # first-order decay from 10 at k = 0.1 over 10 units → 10·e⁻¹
    assert series["values"][-1] == pytest.approx(3.6788, rel=1e-3)
    assert stages["format"] == "sbml"


def test_run_sbml_applies_the_resolved_parameter():
    """A different input must actually change the trajectory — the regression this
    guards is a parameter silently not being written."""
    slow, _ = run_sbml(mini_sbml_spec(), {"decay_rate": 0.1}, executable_id="mini")
    fast, _ = run_sbml(mini_sbml_spec(), {"decay_rate": 0.5}, executable_id="mini")
    assert fast["a_course"]["values"][-1] < slow["a_course"]["values"][-1] / 10


def test_run_sbml_resets_between_runs():
    """resetAll() before binding means a warm instance starts where a cold one does."""
    first, _ = run_sbml(mini_sbml_spec(), {"decay_rate": 0.5}, executable_id="mini")
    second, stages = run_sbml(mini_sbml_spec(), {"decay_rate": 0.5}, executable_id="mini")
    assert stages["cache_hit"] == 1
    assert second["a_course"]["values"] == pytest.approx(first["a_course"]["values"])


def test_run_sbml_scalar_expr_output():
    spec = mini_sbml_spec(outputs=[
        {"name": "a_course", "selection": "[A]", "kind": "series"},
        {"name": "remaining_pct", "kind": "scalar", "unit": "%",
         "expr": "100 * value('[A]', 10) / initial('[A]')"},
        {"name": "b_final", "selection": "[B]", "kind": "scalar"},
    ])
    outputs, _ = run_sbml(spec, {"decay_rate": 0.1}, executable_id="mini")
    assert outputs["remaining_pct"] == pytest.approx(36.788, rel=1e-3)
    assert outputs["b_final"] == pytest.approx(6.3212, rel=1e-3)


def test_run_sbml_scale_is_applied_to_series_and_scalars():
    spec = mini_sbml_spec(outputs=[
        {"name": "a_umol", "selection": "[A]", "kind": "series", "scale": 1000.0},
        {"name": "a_final_umol", "selection": "[A]", "kind": "scalar", "scale": 1000.0},
    ])
    outputs, _ = run_sbml(spec, {}, executable_id="mini")
    assert outputs["a_umol"]["values"][0] == pytest.approx(10000.0)
    assert outputs["a_final_umol"] == pytest.approx(3678.8, rel=1e-3)


def test_run_sbml_steady_state():
    spec = mini_sbml_spec(
        simulation={"start": 0, "end": 10, "steps": 10, "steady_state": True},
        outputs=[{"name": "b_ss", "selection": "[B]", "kind": "scalar"},
                 {"name": "a_ss", "selection": "[A]", "kind": "scalar"}],
    )
    outputs, stages = run_sbml(spec, {}, executable_id="mini")
    # Everything decays into B, so the steady state is A = 0, B = 10.
    assert outputs["a_ss"] == pytest.approx(0.0, abs=1e-6)
    assert outputs["b_ss"] == pytest.approx(10.0, rel=1e-6)
    assert stages["exec_ms"] >= 0


def test_run_sbml_rejects_an_assignment_rule_target():
    """k_eff is computed by an assignment rule. roadrunner refuses to set it, and
    that refusal must reach the caller naming the target — a silently ignored
    parameter is a wrong answer that looks right."""
    spec = mini_sbml_spec(parameters=[{"const": 1.0, "target": "k_eff"}])
    with pytest.raises(RuntimeError, match="cannot set 'k_eff'"):
        run_sbml(spec, {}, executable_id="mini")


def test_run_sbml_rejects_an_unknown_target():
    spec = mini_sbml_spec(parameters=[{"const": 1.0, "target": "not_in_the_model"}])
    with pytest.raises(RuntimeError, match="not_in_the_model"):
        run_sbml(spec, {}, executable_id="mini")


def test_run_sbml_rejects_an_unknown_selection():
    spec = mini_sbml_spec(outputs=[{"name": "x", "selection": "[Nope]", "kind": "series"}])
    with pytest.raises(Exception, match="Nope"):
        run_sbml(spec, {}, executable_id="mini")


def test_run_sbml_without_a_document_fails_clearly():
    spec = mini_sbml_spec()
    spec.pop("document")
    with pytest.raises(RuntimeError, match="no document"):
        run_sbml(spec, {}, executable_id="mini")


def test_run_sbml_enforces_the_wall_clock_budget():
    spec = mini_sbml_spec()
    spec["simulation"]["max_wall_ms"] = 0.001   # anything real exceeds this
    with pytest.raises(RuntimeError, match="max_wall_ms"):
        run_sbml(spec, {}, executable_id="mini")


def test_run_sbml_stage_timings_cover_the_documented_keys():
    _, stages = run_sbml(mini_sbml_spec(), {}, executable_id="mini", artifact_fetch_ms=7)
    assert set(stages) == {
        "image_check_ms", "image_pull_ms", "artifact_fetch_ms", "compile_ms",
        "create_ms", "start_ms", "io_put_ms", "exec_ms", "io_get_ms",
        "cache_hit", "format",
    }
    assert stages["artifact_fetch_ms"] == 7
    assert stages["image_check_ms"] == stages["image_pull_ms"] == 0
    assert stages["create_ms"] == stages["start_ms"] == 0


@pytest.mark.skipif(not _REFERENCE_MODEL or not os.path.exists(_REFERENCE_MODEL),
                    reason="set HDT_SBML_REFERENCE_MODEL to a real SBML document")
def test_run_sbml_against_the_reference_model():
    """The heavier end-to-end check against a published whole-body model (König's
    ICG model): compile once, run twice, and confirm the warm run skips the JIT."""
    with open(_REFERENCE_MODEL, "r", encoding="utf-8") as fh:
        document = fh.read()
    spec = {
        "document": document,
        "simulation": {"start": 0, "end": 60, "steps": 60, "time_scale": 1.0},
        "parameters": [{"input": "body_weight", "target": "BW", "unit": "kg",
                        "default": 75, "min": 40, "max": 150}],
        "outputs": [
            {"name": "icg_plasma", "selection": "[Cve_icg]", "unit": "mmol/l",
             "kind": "series"},
            {"name": "icg_auc", "kind": "scalar", "expr": "auc('[Cve_icg]')"},
        ],
        "provenance": {"license": "CC-BY-SA-4.0", "attribution": "Köller A., König M. et al."},
    }
    outputs, cold = run_sbml(spec, {"body_weight": 85}, executable_id="icg")
    assert len(outputs["icg_plasma"]["timestamps_min"]) == 61
    assert cold["cache_hit"] == 0 and cold["compile_ms"] > 0

    _, warm = run_sbml(spec, {"body_weight": 85}, executable_id="icg")
    assert warm["cache_hit"] == 1 and warm["compile_ms"] == 0
    assert warm["exec_ms"] <= cold["compile_ms"]   # the whole point of the format
