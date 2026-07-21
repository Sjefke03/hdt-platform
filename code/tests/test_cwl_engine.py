"""
Tests for CWLWorkflowEngine pure functions.
No mocking needed — all pure Python logic.
"""
import pytest
from orchestrator.service import CWLWorkflowEngine


# ── _iter_sources ─────────────────────────────────────────────────────────────

def test_iter_sources_string():
    assert CWLWorkflowEngine._iter_sources("patient_weight") == ["patient_weight"]


def test_iter_sources_source_dict():
    assert CWLWorkflowEngine._iter_sources({"source": "step1/o2"}) == ["step1/o2"]


def test_iter_sources_coalesce():
    assert CWLWorkflowEngine._iter_sources({"coalesce": ["a", "b"]}) == ["a", "b"]


def test_iter_sources_empty_dict():
    assert CWLWorkflowEngine._iter_sources({}) == [""]


def test_iter_sources_non_string_type():
    assert CWLWorkflowEngine._iter_sources(42) == []


def test_iter_sources_coalesce_filters_non_strings():
    assert CWLWorkflowEngine._iter_sources({"coalesce": ["a", None, 42, "b"]}) == ["a", "b"]


# ── _build_graph ──────────────────────────────────────────────────────────────

def _engine(cwl):
    return CWLWorkflowEngine(cwl)


def test_build_graph_single_step_no_deps():
    cwl = {"steps": {"step1": {"in": {}, "out": []}}, "inputs": {}, "outputs": {}}
    engine = _engine(cwl)
    assert engine._graph == {"step1": set()}


def test_build_graph_two_steps_dependency():
    cwl = {
        "steps": {
            "step1": {"in": {"x": "patient_weight"}, "out": ["o2"]},
            "step2": {"in": {"x": "step1/o2"}, "out": ["result"]},
        },
        "inputs": {"patient_weight": {}},
        "outputs": {},
    }
    engine = _engine(cwl)
    assert engine._graph == {"step1": set(), "step2": {"step1"}}


def test_build_graph_cross_ref_to_nonexistent_step():
    cwl = {
        "steps": {
            "step1": {"in": {"x": "ghost_step/output"}, "out": []},
        },
        "inputs": {},
        "outputs": {},
    }
    engine = _engine(cwl)
    assert engine._graph == {"step1": set()}


def test_build_graph_coalesce_dep():
    cwl = {
        "steps": {
            "step1": {"in": {}, "out": ["o"]},
            "step2": {"in": {"x": {"coalesce": ["step1/o", "fallback"]}}, "out": []},
        },
        "inputs": {"fallback": {}},
        "outputs": {},
    }
    engine = _engine(cwl)
    assert "step1" in engine._graph["step2"]


# ── get_ready_steps ───────────────────────────────────────────────────────────

def test_get_ready_steps_no_completed():
    cwl = {
        "steps": {
            "step1": {"in": {}, "out": []},
            "step2": {"in": {"x": "step1/o"}, "out": []},
        },
        "inputs": {},
        "outputs": {},
    }
    engine = _engine(cwl)
    ready = engine.get_ready_steps(completed=set())
    assert "step1" in ready
    assert "step2" not in ready


def test_get_ready_steps_after_step1():
    cwl = {
        "steps": {
            "step1": {"in": {}, "out": ["o"]},
            "step2": {"in": {"x": "step1/o"}, "out": []},
        },
        "inputs": {},
        "outputs": {},
    }
    engine = _engine(cwl)
    ready = engine.get_ready_steps(completed={"step1"})
    assert ready == ["step2"]


def test_get_ready_steps_all_completed():
    cwl = {
        "steps": {
            "step1": {"in": {}, "out": []},
            "step2": {"in": {"x": "step1/o"}, "out": []},
        },
        "inputs": {},
        "outputs": {},
    }
    engine = _engine(cwl)
    ready = engine.get_ready_steps(completed={"step1", "step2"})
    assert ready == []


# ── eval_condition ────────────────────────────────────────────────────────────

def test_eval_condition_empty_string():
    assert CWLWorkflowEngine.eval_condition("", {}, {}) is True


def test_eval_condition_none():
    assert CWLWorkflowEngine.eval_condition(None, {}, {}) is True


def test_eval_condition_weight_above_threshold():
    assert CWLWorkflowEngine.eval_condition("inputs.weight > 70", {"weight": 80}, {}) is True


def test_eval_condition_weight_below_threshold():
    assert CWLWorkflowEngine.eval_condition("inputs.weight > 70", {"weight": 60}, {}) is False


def test_eval_condition_step_output():
    result = CWLWorkflowEngine.eval_condition(
        "steps.lung_model.o2 < 95",
        {},
        {"lung_model": {"o2": 90}},
    )
    assert result is True


def test_eval_condition_null_keyword():
    assert CWLWorkflowEngine.eval_condition("inputs.x == null", {}, {}) is True


def test_eval_condition_missing_attribute_returns_none():
    result = CWLWorkflowEngine.eval_condition("inputs.missing_attr == null", {}, {})
    assert result is True


def test_eval_condition_safe_builtins():
    assert CWLWorkflowEngine.eval_condition("abs(inputs.x) > 5", {"x": -10}, {}) is True


# ── resolve_step_inputs ───────────────────────────────────────────────────────

def test_resolve_step_inputs_from_workflow():
    cwl = {
        "steps": {
            "lung": {"in": {"weight": "patient_weight"}, "out": []},
        },
        "inputs": {"patient_weight": {}},
        "outputs": {},
    }
    engine = _engine(cwl)
    result = engine.resolve_step_inputs("lung", {"patient_weight": 75}, {})
    assert result == {"weight": 75}


def test_resolve_step_inputs_from_step_output():
    cwl = {
        "steps": {
            "step1": {"in": {}, "out": ["o2"]},
            "step2": {"in": {"o2_in": "step1/o2"}, "out": []},
        },
        "inputs": {},
        "outputs": {},
    }
    engine = _engine(cwl)
    result = engine.resolve_step_inputs("step2", {}, {"step1": {"o2": 97.5}})
    assert result == {"o2_in": 97.5}


def test_resolve_step_inputs_coalesce_first_non_none():
    cwl = {
        "steps": {
            "step1": {"in": {}, "out": ["o"]},
            "step2": {
                "in": {"x": {"coalesce": ["step1/missing", "step1/o"]}},
                "out": [],
            },
        },
        "inputs": {},
        "outputs": {},
    }
    engine = _engine(cwl)
    result = engine.resolve_step_inputs("step2", {}, {"step1": {"o": 42}})
    assert result == {"x": 42}


# ── resolve_workflow_outputs ──────────────────────────────────────────────────

def test_resolve_workflow_outputs_simple():
    cwl = {
        "steps": {"step1": {"in": {}, "out": ["o2"]}},
        "inputs": {},
        "outputs": {"final_o2": "step1/o2"},
    }
    engine = _engine(cwl)
    result = engine.resolve_workflow_outputs({"step1": {"o2": 97.5}})
    assert result["final_o2"] == 97.5


def test_resolve_workflow_outputs_ontology_term_code_as_key():
    cwl = {
        "steps": {"step1": {"in": {}, "out": ["o2"]}},
        "inputs": {},
        "outputs": {
            "output_o2": {
                "outputSource": "step1/o2",
                "ontologyTermCode": "8867-4",
            }
        },
    }
    engine = _engine(cwl)
    result = engine.resolve_workflow_outputs({"step1": {"o2": 97.5}})
    assert "8867-4" in result
    assert result["8867-4"] == 97.5


def test_resolve_workflow_outputs_merges_all_step_outputs():
    cwl = {
        "steps": {
            "step1": {"in": {}, "out": ["a"]},
            "step2": {"in": {}, "out": ["b"]},
        },
        "inputs": {},
        "outputs": {},
    }
    engine = _engine(cwl)
    result = engine.resolve_workflow_outputs({"step1": {"a": 1}, "step2": {"b": 2}})
    assert result.get("a") == 1
    assert result.get("b") == 2


# ── all_steps ─────────────────────────────────────────────────────────────────

def test_all_steps():
    cwl = {
        "steps": {"step1": {}, "step2": {}},
        "inputs": {},
        "outputs": {},
    }
    engine = _engine(cwl)
    assert engine.all_steps() == {"step1", "step2"}
