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
    ExpressionError, TimeCourse, audit_parameter_application, clear_cache,
    declared_selections, document_checksum, evaluate_expression, partition_parameters,
    resolve_derived, resolve_parameters, run_sbml, selections_in_expression,
)
from tests.sbml_fixtures import (
    MINI_SBML_DOCUMENT, VARIANT_SBML_DOCUMENT, initial_assignment_spec, mini_sbml_spec,
)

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


def test_a_stored_scalar_arrives_wrapped_and_counts_as_its_number():
    """The platform sends a person's stored scalar as {"value": x}, to a parameter and to
    a formula alike."""
    entries = [{"input": "bw", "target": "BW", "default": 75}]
    wrapped = {"bw": {"value": 60}}
    resolved = resolve_parameters(entries, wrapped)
    assert resolved == {"BW": 60.0}
    assert resolve_derived([{"target": "DOSE", "formula": "0.5 * bw"}], wrapped,
                           resolved, entries) == {"DOSE": 30.0}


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


def test_resolve_derived_sees_a_parameter_default_for_an_absent_input():
    """An optional input the request omits: the manifest has already said what to
    assume (the `default` of the parameter that binds it), and a formula over that
    input must see the same number instead of failing the run. This is the ICG
    model's `0.5 * body_weight` bolus with body weight left out of the request."""
    derived = resolve_derived(
        [{"target": "IVDOSE_icg", "formula": "0.5 * body_weight"}],
        {"sex": 0.0},
        {"BW": 75.0},
        [{"input": "body_weight", "target": "BW", "default": 75.0}],
    )
    assert derived["IVDOSE_icg"] == pytest.approx(37.5)


def test_resolve_derived_prefers_the_request_input_over_the_default():
    derived = resolve_derived(
        [{"target": "IVDOSE_icg", "formula": "0.5 * body_weight"}],
        {"body_weight": 60.0},
        {"BW": 60.0},
        [{"input": "body_weight", "target": "BW", "default": 75.0}],
    )
    assert derived["IVDOSE_icg"] == pytest.approx(30.0)


def test_resolve_derived_still_rejects_an_input_nothing_declares():
    with pytest.raises(ExpressionError, match="unknown name 'body_weight'"):
        resolve_derived([{"target": "d", "formula": "body_weight"}], {}, {}, [])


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
        "cache_hit", "format", "init_writes", "init_writes_skipped",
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


# ── `apply`: initial-assignment targets ───────────────────────────────────────
#
# The document behind these tests computes A's initial concentration from BW
# through an `InitialAssignment` and reads BW nowhere else — the minimal form of
# what body weight does in a PBPK model, where it feeds the body surface area,
# the organ volumes and the blood flows, all computed once at initialisation.

def test_partition_parameters_splits_on_apply_and_keeps_order():
    initial, direct = partition_parameters([
        {"target": "a"},
        {"target": "b", "apply": "initial"},
        {"target": "c", "apply": "direct"},
        {"target": "d", "apply": "initial"},
    ])
    assert [e["target"] for e in initial] == ["b", "d"]
    assert [e["target"] for e in direct] == ["a", "c"]


def test_partition_parameters_rejects_an_unknown_apply():
    with pytest.raises(ValueError, match="unknown apply"):
        partition_parameters([{"target": "BW", "apply": "later"}])


def test_apply_direct_on_an_initial_assignment_target_changes_nothing():
    """The bug this exists to keep fixed: declared `direct`, the parameter is
    written as a current value *after* the initial assignments have already run,
    so the model answers for its own default patient — and reports success."""
    spec = initial_assignment_spec(apply="direct")
    light, _ = run_sbml(spec, {"body_weight": 50}, executable_id="ia")
    heavy, _ = run_sbml(spec, {"body_weight": 150}, executable_id="ia")

    assert light["a_initial"] == pytest.approx(7.0)      # the document's own BW = 70
    assert heavy["a_initial"] == pytest.approx(7.0)
    assert light["a_auc"] == pytest.approx(heavy["a_auc"])


def test_apply_initial_reaches_the_initial_assignments():
    spec = initial_assignment_spec(apply="initial")
    light, _ = run_sbml(spec, {"body_weight": 50}, executable_id="ia")
    heavy, _ = run_sbml(spec, {"body_weight": 150}, executable_id="ia")

    assert light["a_initial"] == pytest.approx(5.0)      # BW / 10
    assert heavy["a_initial"] == pytest.approx(15.0)
    assert heavy["a_auc"] == pytest.approx(3.0 * light["a_auc"], rel=1e-9)
    assert light["a_course"]["values"][0] == pytest.approx(5.0)


def test_apply_initial_does_not_leak_between_runs_on_a_warm_instance(monkeypatch):
    """`resetAll()` resets to the *stored* initial state, and writing `init(...)`
    changes that stored state — so a leak here would make run N depend on run
    N-1. The second run on the warm instance must equal a cold run at the same
    weight, value for value.

    Pinned to one instance per document, because that is the case with a leak to
    have: the second patient is *rebound* into the first one's model rather than
    given a variant instance of its own."""
    monkeypatch.setenv("SBML_INIT_VARIANTS", "1")
    spec = initial_assignment_spec(apply="initial")
    first, _ = run_sbml(spec, {"body_weight": 120}, executable_id="ia")
    second, warm = run_sbml(spec, {"body_weight": 60}, executable_id="ia")
    assert warm["cache_hit"] == 1

    clear_cache()
    cold, cold_stages = run_sbml(spec, {"body_weight": 60}, executable_id="ia")
    assert cold_stages["cache_hit"] == 0

    assert first["a_initial"] == pytest.approx(12.0)
    assert second["a_initial"] == cold["a_initial"] == pytest.approx(6.0)
    assert second["a_auc"] == cold["a_auc"]
    assert second["a_course"]["values"] == cold["a_course"]["values"]


def test_apply_initial_is_restored_when_a_later_spec_stops_writing_it(monkeypatch):
    """A re-declared manifest over an unchanged document keeps the same cache
    entry. A target the old spec wrote through `init(...)` and the new one does
    not must go back to the document's value, not keep the old run's. Pinned to
    one instance, so the restore is what is tested rather than a fresh variant
    that happens to carry the document's values already."""
    monkeypatch.setenv("SBML_INIT_VARIANTS", "1")
    heavy = initial_assignment_spec(apply="initial")
    run_sbml(heavy, {"body_weight": 150}, executable_id="ia")

    unbound = initial_assignment_spec(apply="initial", parameters=[])
    outputs, stages = run_sbml(unbound, {}, executable_id="ia")
    assert stages["cache_hit"] == 1
    assert outputs["a_initial"] == pytest.approx(7.0)     # the document's BW = 70


def test_apply_initial_on_a_target_without_an_initial_value_is_named():
    spec = initial_assignment_spec(
        apply="initial",
        parameters=[{"target": "no_such_parameter", "const": 1.0, "apply": "initial"}],
    )
    with pytest.raises(RuntimeError, match="no_such_parameter"):
        run_sbml(spec, {}, executable_id="ia")


# ── Skipping no-op `init(...)` writes, and the per-initial-vector instances ────
#
# `setValue("init(X)", v)` is a full model regeneration in libroadrunner 2.12 —
# an LLVM re-JIT of the whole document, 2 s on the 2.7 MB glimepiride model, paid
# whatever value is written. These tests pin the two things that keep it off the
# per-run path: the write is skipped when it would change nothing, and a document
# may hold one compiled instance per initial vector.

def test_an_unchanged_initial_value_is_not_written_again():
    """The second run of the same patient writes no `init(...)` at all, and its
    results are identical to the first's — not merely close."""
    spec = initial_assignment_spec(apply="initial")
    first, cold = run_sbml(spec, {"body_weight": 90}, executable_id="ia")
    second, warm = run_sbml(spec, {"body_weight": 90}, executable_id="ia")

    assert cold["init_writes"] == 1 and cold["init_writes_skipped"] == 0
    assert warm["cache_hit"] == 1
    assert warm["init_writes"] == 0 and warm["init_writes_skipped"] == 1
    assert second == first


def test_a_skipped_write_leaves_the_same_state_as_a_performed_one():
    """A skipped write must be indistinguishable from a performed one, including
    after the `resetAll()` every run starts with. Compared against a run that
    *did* write the value because it came from a different one, and against a
    cold instance, over the whole result matrix."""
    spec = initial_assignment_spec(apply="initial")

    run_sbml(spec, {"body_weight": 50}, executable_id="ia")
    written, stages_written = run_sbml(spec, {"body_weight": 90}, executable_id="ia")
    skipped, stages_skipped = run_sbml(spec, {"body_weight": 90}, executable_id="ia")
    assert stages_written["init_writes"] == 1
    assert stages_skipped["init_writes"] == 0

    clear_cache()
    cold, _ = run_sbml(spec, {"body_weight": 90}, executable_id="ia")

    assert skipped["a_course"]["values"] == written["a_course"]["values"] \
        == cold["a_course"]["values"]
    assert skipped["a_initial"] == written["a_initial"] == cold["a_initial"]
    assert skipped["a_auc"] == written["a_auc"] == cold["a_auc"]


def test_alternating_patients_each_keep_their_own_compiled_instance(monkeypatch):
    """Two patients alternating must not each pay the regeneration every run: the
    document keeps one instance per initial vector, so after the warm-up both are
    served with no write."""
    monkeypatch.setenv("SBML_INIT_VARIANTS", "2")
    spec = initial_assignment_spec(apply="initial")
    key = ("ia", document_checksum(spec["document"]))

    light, _ = run_sbml(spec, {"body_weight": 50}, executable_id="ia")
    heavy, _ = run_sbml(spec, {"body_weight": 150}, executable_id="ia")
    assert sbml_utils.cache_instance_counts()[key] == 2

    for _ in range(3):
        again_light, light_stages = run_sbml(spec, {"body_weight": 50}, executable_id="ia")
        again_heavy, heavy_stages = run_sbml(spec, {"body_weight": 150}, executable_id="ia")
        assert light_stages["init_writes"] == heavy_stages["init_writes"] == 0
        assert light_stages["compile_ms"] == heavy_stages["compile_ms"] == 0
        assert again_light == light
        assert again_heavy == heavy

    # And the answers are still the ones a cold instance gives.
    clear_cache()
    cold_light, _ = run_sbml(spec, {"body_weight": 50}, executable_id="ia")
    assert cold_light["a_course"]["values"] == light["a_course"]["values"]


def test_one_init_variant_keeps_a_single_instance_per_document(monkeypatch):
    """`SBML_INIT_VARIANTS=1` is the format's original behaviour: one instance per
    document, rebound on every change of patient."""
    monkeypatch.setenv("SBML_INIT_VARIANTS", "1")
    spec = initial_assignment_spec(apply="initial")
    key = ("ia", document_checksum(spec["document"]))

    run_sbml(spec, {"body_weight": 50}, executable_id="ia")
    _, stages = run_sbml(spec, {"body_weight": 150}, executable_id="ia")
    assert sbml_utils.cache_instance_counts()[key] == 1
    assert stages["init_writes"] == 1
    assert stages["compile_ms"] == 0


def test_more_patients_than_variants_degrades_without_recompiling(monkeypatch):
    """Past the variant budget a run rebinds the least-recently-used instance.
    That costs the writes it always cost — never a fresh compile per run."""
    monkeypatch.setenv("SBML_INIT_VARIANTS", "2")
    spec = initial_assignment_spec(apply="initial")
    key = ("ia", document_checksum(spec["document"]))

    expected = {}
    for weight in (50, 90, 150):
        expected[weight], _ = run_sbml(spec, {"body_weight": weight}, executable_id="ia")
    for weight in (50, 90, 150, 50):
        outputs, stages = run_sbml(spec, {"body_weight": weight}, executable_id="ia")
        assert stages["compile_ms"] == 0
        assert outputs == expected[weight]
    assert sbml_utils.cache_instance_counts()[key] == 2


def test_a_model_without_initial_parameters_never_grows_a_second_instance():
    """The variant budget is spent only where `init(...)` writes are, so a spec
    with no `apply: "initial"` parameter costs exactly one instance however many
    distinct patients it serves."""
    spec = mini_sbml_spec()
    key = ("mini", document_checksum(MINI_SBML_DOCUMENT))
    for rate in (0.1, 0.2, 0.3, 0.1):
        _, stages = run_sbml(spec, {"decay_rate": rate}, executable_id="mini")
        assert stages["init_writes"] == stages["init_writes_skipped"] == 0
    assert sbml_utils.cache_instance_counts()[key] == 1


# ── The packaging-time audit of `apply` ───────────────────────────────────────

def test_audit_reports_an_initial_assignment_only_target():
    report = audit_parameter_application(initial_assignment_spec(apply="direct"),
                                         {"body_weight": 80})
    assert len(report) == 1
    entry = report[0]
    assert entry["target"] == "BW"
    assert entry["verdict"] == "initial_assignment_only"
    assert entry["recommended_apply"] == "initial"
    assert entry["effective_as_declared"] is False


def test_audit_accepts_a_correctly_declared_initial_target():
    report = audit_parameter_application(initial_assignment_spec(apply="initial"),
                                         {"body_weight": 80})
    assert report[0]["verdict"] == "effective"
    assert report[0]["recommended_apply"] == "initial"


def test_audit_accepts_an_ordinary_direct_target():
    report = audit_parameter_application(mini_sbml_spec(), {"decay_rate": 0.1})
    assert [e["verdict"] for e in report] == ["effective"]


def test_audit_reports_a_parameter_no_output_can_see():
    """`k2` only feeds an assignment rule no declared output reads: neither way of
    writing it changes anything. Not necessarily a bug — but visible."""
    spec = mini_sbml_spec(parameters=[{"target": "k2", "const": 2.0, "min": 0, "max": 4}])
    report = audit_parameter_application(spec, {})
    assert report[0]["verdict"] == "no_effect"


def test_audit_does_not_probe_a_pinned_parameter():
    spec = mini_sbml_spec(parameters=[{"target": "k", "const": 0.1, "min": 0.1, "max": 0.1}])
    report = audit_parameter_application(spec, {})
    assert report[0]["verdict"] == "not_probed"
    assert report[0]["probe_value"] is None


# ── log and the log-linear fit helpers ────────────────────────────────────────

def test_log_helpers_over_a_course():
    course = TimeCourse([0.0, 1.0], {"[A]": [10.0, 1.0]})
    helpers = course.helpers()
    assert evaluate_expression("log(final('[A]'))", {}, helpers) == pytest.approx(0.0)
    assert evaluate_expression("log10(initial('[A]'))", {}, helpers) == pytest.approx(1.0)
    assert evaluate_expression("log(2.718281828459045)", {}, helpers) == pytest.approx(1.0)


@pytest.mark.parametrize("expr", ["log(0)", "log(-1)", "log10(0)", "log10(-2)"])
def test_log_rejects_a_non_positive_argument(expr):
    with pytest.raises(ExpressionError, match="strictly positive"):
        evaluate_expression(expr, {}, TimeCourse([0.0], {"[A]": [1.0]}).helpers())


def test_log_is_available_in_a_derived_formula():
    derived = resolve_derived([{"target": "f", "formula": "log(dose) / log(10)"}],
                              {"dose": 100.0}, {})
    assert derived["f"] == pytest.approx(2.0)


def test_loglinear_fit_recovers_an_analytic_exponential_decay():
    """The reason these helpers exist: ln(C) against t over a first-order decay is
    a straight line of slope -k, so the fit must return -k and ln(C0)."""
    k, c0 = 0.1, 10.0
    times = [i * 0.5 for i in range(41)]
    course = TimeCourse(times, {"[A]": [c0 * pow(2.718281828459045, -k * t) for t in times]})
    helpers = course.helpers()
    assert evaluate_expression("loglinear_slope('[A]', 0, 20)", {}, helpers) \
        == pytest.approx(-k, rel=1e-9)
    assert evaluate_expression("loglinear_intercept('[A]', 0, 20)", {}, helpers) \
        == pytest.approx(2.302585092994046, rel=1e-9)
    # the two readouts the helpers were added for
    assert evaluate_expression("-100 * loglinear_slope('[A]', 0, 20)", {}, helpers) \
        == pytest.approx(10.0)
    assert evaluate_expression("log(2) / -loglinear_slope('[A]', 0, 20)", {}, helpers) \
        == pytest.approx(6.931471805599453, rel=1e-9)


def test_loglinear_slope_on_the_integrated_decay_model():
    """The same fit over a course the integrator produced, not a formula: the
    minimal document decays at k = 0.1, so the slope must come back as -0.1."""
    spec = mini_sbml_spec(
        simulation={"start": 0, "end": 20, "steps": 40, "time_scale": 1.0,
                    "absolute_tolerance": 1e-10, "relative_tolerance": 1e-10},
        outputs=[
            {"name": "pdr", "kind": "scalar", "expr": "-100 * loglinear_slope('[A]', 0, 20)"},
            {"name": "half_life", "kind": "scalar",
             "expr": "log(2) / -loglinear_slope('[A]', 0, 20)"},
            {"name": "c0_fit", "kind": "scalar",
             "expr": "loglinear_intercept('[A]', 0, 20)"},
        ],
    )
    outputs, _ = run_sbml(spec, {"decay_rate": 0.1}, executable_id="mini")
    assert outputs["pdr"] == pytest.approx(10.0, rel=1e-5)
    assert outputs["half_life"] == pytest.approx(6.931471805599453, rel=1e-5)
    assert outputs["c0_fit"] == pytest.approx(2.302585092994046, rel=1e-5)


def test_loglinear_slope_needs_two_points_in_the_window():
    course = TimeCourse([0.0, 10.0], {"[A]": [10.0, 1.0]})
    with pytest.raises(ExpressionError, match="at least two"):
        evaluate_expression("loglinear_slope('[A]', 1, 2)", {}, course.helpers())


def test_loglinear_slope_reports_a_non_positive_value_in_the_window():
    course = TimeCourse([0.0, 1.0, 2.0], {"[A]": [0.0, 1.0, 2.0]})
    with pytest.raises(ExpressionError, match="non-positive"):
        evaluate_expression("loglinear_slope('[A]', 0, 2)", {}, course.helpers())


def test_loglinear_slope_rejects_an_inverted_window():
    course = TimeCourse([0.0, 1.0, 2.0], {"[A]": [3.0, 2.0, 1.0]})
    with pytest.raises(ExpressionError, match="ends before it starts"):
        evaluate_expression("loglinear_slope('[A]', 2, 0)", {}, course.helpers())


def test_loglinear_selection_must_be_a_literal():
    assert selections_in_expression("loglinear_slope('[A]', 0, 1)") == ["[A]"]
    with pytest.raises(ExpressionError, match="string literal"):
        selections_in_expression("loglinear_intercept('[A]' + '', 0, 1)")
