import uuid
from dataclasses import dataclass, field
from typing import List, Set


class CWLWorkflowEngine:
    """
    Parses HDT-CWL-1.0/1.1 workflow documents and drives step execution.

    HDT-CWL-1.0/1.1 is a CWL-inspired dialect where the `run:` field references
    model slugs registered in executable.name (e.g. "lung-function-model:1.0.0")
    rather than .cwl file paths. The version suffix is informational; the
    orchestrator strips it before passing executable_id to executable_runners.

    Step input sources (CWL-1.0):
      - Workflow-level input:  "patient_weight"
      - Cross-step reference:  "lung_model/o2_saturation"

    Extensions in CWL-1.1:
      - when:     Python expression evaluated against inputs.* / steps.*
      - coalesce: [src1, src2, ...] — first non-None value wins
    """

    def __init__(self, cwl: dict):
        self.inputs: dict = cwl.get("inputs", {})
        self.outputs: dict = cwl.get("outputs", {})
        self.steps: dict = cwl.get("steps", {})
        self._graph: dict = self._build_graph()

    @staticmethod
    def _iter_sources(source) -> list:
        """Return all string source references from a step input definition."""
        if isinstance(source, str):
            return [source]
        if isinstance(source, dict):
            if "coalesce" in source:
                return [s for s in source["coalesce"] if isinstance(s, str)]
            return [source.get("source", "")]
        return []

    def _build_graph(self) -> dict:
        graph = {}
        for step_id, step in self.steps.items():
            deps: Set[str] = set()
            for source in step.get("in", {}).values():
                for src in self._iter_sources(source):
                    if "/" in src:
                        dep_step = src.split("/", 1)[0]
                        if dep_step in self.steps:
                            deps.add(dep_step)
            graph[step_id] = deps
        return graph

    def get_ready_steps(self, completed: Set[str]) -> list:
        """Return all steps whose dependencies are satisfied and that haven't run yet."""
        return [
            step_id for step_id, deps in self._graph.items()
            if step_id not in completed and deps.issubset(completed)
        ]

    @staticmethod
    def eval_condition(when_expr: str, wf_inputs: dict, step_outputs: dict) -> bool:
        """Evaluate a when expression; returns True when no expression is given."""
        from types import SimpleNamespace
        if not when_expr:
            return True

        class _NS(SimpleNamespace):
            """SimpleNamespace that returns None for missing attributes (optional inputs)."""
            def __getattr__(self, name):
                return None

        ns = {
            "null": None,  # CWL uses 'null' for absent optionals; map to Python None
            "inputs": _NS(**wf_inputs),
            "steps": SimpleNamespace(**{
                k: _NS(**(v or {})) for k, v in step_outputs.items()
            }),
        }
        safe_builtins = {"abs": abs, "min": min, "max": max, "len": len, "round": round}
        return bool(eval(when_expr, {"__builtins__": safe_builtins}, ns))

    def _resolve_source(self, source, wf_inputs: dict, step_outputs: dict):
        """Resolve a source reference (string, source-dict, or coalesce-dict) to a value."""
        if isinstance(source, dict) and "coalesce" in source:
            for src in source["coalesce"]:
                val = self._resolve_source(src, wf_inputs, step_outputs)
                if val is not None:
                    return val
            return None
        src = source if isinstance(source, str) else source.get("source", "")
        if "/" in src:
            dep_step, out_name = src.split("/", 1)
            return (step_outputs.get(dep_step) or {}).get(out_name)
        return wf_inputs.get(src)

    def resolve_step_inputs(self, step_id: str, wf_inputs: dict,
                            step_outputs: dict) -> dict:
        """Build the concrete input dict for a step by resolving all source references."""
        resolved = {}
        step = self.steps[step_id]
        for input_name, source in step.get("in", {}).items():
            resolved[input_name] = self._resolve_source(source, wf_inputs, step_outputs)
        return resolved

    def resolve_workflow_outputs(self, step_outputs: dict) -> dict:
        """Map outputSource declarations to final values; also merges all step outputs."""
        result = {}
        for out_name, out_def in self.outputs.items():
            source = (
                out_def if isinstance(out_def, str)
                else out_def.get("outputSource") or out_def.get("source", "")
            )
            # Store under ontologyTermCode when declared so the frontend can look
            # up by term code directly.  Fall back to the CWL output name.
            key = (out_def.get("ontologyTermCode") or out_name) if isinstance(out_def, dict) else out_name
            result[key] = self._resolve_source(source, {}, step_outputs)
        # Merge all step outputs so observations can be stored for every term
        for outputs in step_outputs.values():
            for key, val in (outputs or {}).items():
                if key not in result:
                    result[key] = val
        return result

    def all_steps(self) -> Set[str]:
        return set(self.steps.keys())


@dataclass
class WorkflowState:
    service_request_id: str
    user_id: str
    cwl: dict
    workflow_inputs: dict
    step_outputs: dict = field(default_factory=dict)    # {step_id: {out_name: value}}
    completed_steps: Set[str] = field(default_factory=set)
    run_to_step: dict = field(default_factory=dict)     # {run_id: step_id} — IN-FLIGHT runs only
    run_to_inputs: dict = field(default_factory=dict)   # {run_id: resolved step inputs}
    step_order_counter: int = 0


@dataclass
class StepFire:
    """One step to dispatch to executable_runners (a executable.runner.request)."""
    run_id: str
    step_id: str
    executable_id: str
    inputs: dict
    step_order: int


@dataclass
class PlanResult:
    fires: List[StepFire] = field(default_factory=list)
    completed_via_skips: bool = False
    final_outputs: dict = field(default_factory=dict)


def plan_ready_steps(state: WorkflowState) -> PlanResult:
    """Pure planner extracted from the old OrchestratorService._fire_ready_steps.

    Fires all currently-ready steps (honouring `when` skips), MUTATING `state`
    (step_outputs/completed_steps for skipped steps; run_to_step/run_to_inputs/
    step_order_counter for newly-fired steps) and RETURNING the fires to dispatch plus
    whether the workflow finished entirely via skips. Does NO publishing and NO
    persistence — the caller owns those (the handler publishes post-commit; the
    repository persists the mutated state inside the locked transaction).
    """
    engine = CWLWorkflowEngine(state.cwl)
    fires: List[StepFire] = []

    while True:
        in_flight = set(state.run_to_step.values())
        ready = [s for s in engine.get_ready_steps(state.completed_steps)
                 if s not in in_flight]
        if not ready:
            break

        any_skipped = False
        for step_id in list(ready):
            step = state.cwl["steps"][step_id]
            when_expr = step.get("when")
            if when_expr is not None and not engine.eval_condition(
                    when_expr, state.workflow_inputs, state.step_outputs):
                state.step_outputs[step_id] = {}
                state.completed_steps.add(step_id)
                any_skipped = True

        if any_skipped:
            if state.completed_steps == engine.all_steps():
                return PlanResult(
                    fires=[], completed_via_skips=True,
                    final_outputs=engine.resolve_workflow_outputs(state.step_outputs),
                )
            continue  # recompute ready after skips

        for step_id in ready:
            step = state.cwl["steps"][step_id]
            run_field = step.get("run", "")
            executable_id = run_field.rsplit(":", 1)[0] if ":" in run_field else run_field
            run_id = str(uuid.uuid4())
            inputs = {
                k: v for k, v in engine.resolve_step_inputs(
                    step_id, state.workflow_inputs, state.step_outputs
                ).items()
                if v is not None
            }
            state.run_to_step[run_id] = step_id
            state.run_to_inputs[run_id] = inputs
            fires.append(StepFire(run_id, step_id, executable_id, inputs, state.step_order_counter))
            state.step_order_counter += 1
        break

    return PlanResult(fires=fires, completed_via_skips=False, final_outputs={})
