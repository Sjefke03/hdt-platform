"""The `sbml` executable format's runner.

An sbml executable is a *document*, not an image: the SBML model plus a
declarative binding (simulation window, parameter sources, output selections).
Running one therefore costs an integration instead of a container lifecycle —
provided the compiled model is kept. libroadrunner compiles SBML through an LLVM
JIT pass, which is 80 ms – 1 s; the integration that follows is 1–5 ms. So the
compiled instance is cached per process, keyed by the document's checksum, and a
warm run is set parameters → reset → integrate → read selections.

Two things in here are load-bearing for correctness rather than speed:

* **The cache key is the document's sha256**, never the executable id alone. A
  re-uploaded model is a different document and must never be answered from a
  stale compiled instance.
* **`expr` evaluation is sandboxed by construction.** It is not `eval` with a
  stripped `__builtins__` (which is escapable through attribute walks); it is an
  AST walk that admits arithmetic, literals, and calls to a fixed helper table,
  and rejects every other node kind outright. The helper set is the spec in
  documentation/v4/executable-formats.md §3.4.

roadrunner is imported lazily so a runner image built without it still serves
docker executables; only an sbml run fails, and with a message that says why.
"""

import ast
import hashlib
import math
import os
import threading
import time
from collections import OrderedDict
from typing import Any, Dict, List, Tuple

# ── Compiled-model cache ──────────────────────────────────────────────────────
#
# A RoadRunner instance owns JIT-compiled code and mutable model state, and is
# not thread-safe. The cache hands the *same* instance to every caller, so a run
# holds _RUN_LOCK across bind → integrate → read. The runner consumes one
# request at a time, so this costs nothing in practice; what it buys is that a
# heartbeat thread, a test, or a future concurrent consumer cannot interleave two
# runs inside one model and silently mix their parameter sets.

_CACHE: "OrderedDict[Tuple[str, str], Any]" = OrderedDict()
_CACHE_LOCK = threading.Lock()
_RUN_LOCK = threading.RLock()

_DEFAULT_CACHE_SIZE = 8


def _cache_size() -> int:
    """LRU capacity, from SBML_CACHE_SIZE. Read per call so a deployment can tune
    it without a rebuild (and so a test can shrink it)."""
    try:
        size = int(os.environ.get("SBML_CACHE_SIZE", _DEFAULT_CACHE_SIZE))
    except ValueError:
        size = _DEFAULT_CACHE_SIZE
    return max(1, size)


def clear_cache() -> None:
    """Drop every compiled instance. Used when a runner is asked to free memory,
    and by the tests that assert cold/warm behaviour."""
    with _CACHE_LOCK:
        _CACHE.clear()


def cache_keys() -> List[Tuple[str, str]]:
    """The cache's current keys, least-recently-used first."""
    with _CACHE_LOCK:
        return list(_CACHE.keys())


def _import_roadrunner():
    try:
        import roadrunner  # noqa: PLC0415 — deliberately lazy, see module docstring
    except ImportError as exc:
        raise RuntimeError(
            "this runner cannot execute 'sbml' executables: libroadrunner is not "
            f"installed in the image ({exc}). Rebuild executable_runners with "
            "libroadrunner, or route this executable to a runner that has it."
        ) from exc
    return roadrunner


def document_checksum(document: str) -> str:
    """`sha256:<hex>` of the document — the same value executable_manager stores,
    recomputed here when a manifest/spec carries none."""
    return "sha256:" + hashlib.sha256(document.encode("utf-8")).hexdigest()


def _compile(document: str):
    rr = _import_roadrunner()
    return rr.RoadRunner(document)


def _acquire_model(executable_id: str, document: str, checksum: str) -> Tuple[Any, int, bool]:
    """Return (model, compile_ms, cache_hit) for this (executable, document)."""
    key = (executable_id, checksum)
    with _CACHE_LOCK:
        model = _CACHE.get(key)
        if model is not None:
            _CACHE.move_to_end(key)
    if model is not None:
        return model, 0, True

    t0 = time.perf_counter()
    model = _compile(document)
    compile_ms = int((time.perf_counter() - t0) * 1000)

    with _CACHE_LOCK:
        _CACHE[key] = model
        _CACHE.move_to_end(key)
        while len(_CACHE) > _cache_size():
            _CACHE.popitem(last=False)   # evict least-recently-used
    return model, compile_ms, False


# ── Input → parameter resolution ──────────────────────────────────────────────

def _lookup_input(inputs: dict, name: str):
    """Find `name` among the step's resolved inputs.

    The runner receives inputs keyed by whatever the workflow's `in:` mapping
    produced — an input name or an ontology term code, both plain keys here — and
    a grouped observation arrives as a nested object, which a dotted path reaches
    (`profile.body_weight`, `113076002.29463-7`). A term code can itself contain
    dots, so the flat key is tried first and the dotted walk only after it fails.
    """
    if isinstance(inputs, dict) and name in inputs:
        return inputs[name]
    if "." not in name:
        return None
    node: Any = inputs
    for part in name.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def _as_number(value: Any, what: str) -> float:
    """Parameters are numbers. A structured value (an observation object, a
    series) is not silently reduced to one — the manifest says which member it
    means with a dotted path."""
    if isinstance(value, bool):
        raise ValueError(f"{what}: expected a number, got a boolean")
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            raise ValueError(f"{what}: expected a finite number, got {value}")
        return float(value)
    if isinstance(value, str):
        try:
            return _as_number(float(value), what)
        except (TypeError, ValueError):
            raise ValueError(f"{what}: expected a number, got the string {value!r}")
    raise ValueError(
        f"{what}: expected a number, got {type(value).__name__} — point `input` at a "
        f"numeric member with a dotted path if the input is a structured value"
    )


def resolve_parameters(parameters: List[dict], inputs: dict) -> Dict[str, float]:
    """Resolve every declared parameter to a number, in declaration order.

    A parameter takes its value from `input` (an input key, an ontology term code
    or a dotted path), from a fixed `const`, or from `default` when the input is
    absent. A declared [min, max] is the model's validated domain and is
    *enforced*, not clamped: quietly pulling an out-of-range request back into
    range would hand the caller a number that answers a different question.
    """
    resolved: Dict[str, float] = {}
    for entry in parameters:
        target = entry.get("target")
        if not target:
            raise ValueError("sbml parameter entry has no `target`")
        what = f"sbml parameter '{target}'"

        if entry.get("const") is not None:
            value = _as_number(entry["const"], f"{what} const")
        else:
            raw = _lookup_input(inputs, entry["input"]) if entry.get("input") else None
            if raw is None:
                if entry.get("default") is None:
                    source = f" (input '{entry['input']}')" if entry.get("input") else ""
                    raise ValueError(f"{what}{source} is absent and has no default")
                value = _as_number(entry["default"], f"{what} default")
            else:
                value = _as_number(raw, f"{what} input '{entry['input']}'")

        low, high = entry.get("min"), entry.get("max")
        if low is not None and value < float(low):
            raise ValueError(f"{what} = {value} is below the declared minimum {low}")
        if high is not None and value > float(high):
            raise ValueError(f"{what} = {value} is above the declared maximum {high}")

        resolved[target] = value
    return resolved


def _numeric_inputs(inputs: dict) -> Dict[str, float]:
    """The plainly-numeric top-level inputs, usable as names in a `derived`
    formula. Non-numeric and nested inputs are left out rather than coerced."""
    names: Dict[str, float] = {}
    for key, value in (inputs or {}).items():
        if not isinstance(key, str) or not key.isidentifier():
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if math.isfinite(float(value)):
            names[key] = float(value)
    return names


def resolve_derived(derived: List[dict], inputs: dict,
                    parameters: Dict[str, float]) -> Dict[str, float]:
    """Evaluate the covariate → parameter formulas.

    A formula sees the numeric request inputs and the already-resolved parameter
    targets, and nothing else; it is evaluated in the same sandbox as an output
    `expr`, minus the time-course helpers (there is no course yet).
    """
    names = {**_numeric_inputs(inputs), **parameters}
    out: Dict[str, float] = {}
    for entry in derived:
        target = entry.get("target")
        formula = entry.get("formula")
        if not target or not formula:
            raise ValueError("sbml derived entry needs both `target` and `formula`")
        out[target] = evaluate_expression(formula, names, {})
        names[target] = out[target]     # a later formula may build on an earlier one
    return out


# ── The expression sandbox ────────────────────────────────────────────────────
#
# Admitted: numeric and string literals, names bound by the caller, unary +/-,
# the binary arithmetic operators, and calls to the caller's helper table with
# positional arguments. Everything else — attribute access, subscripting,
# comprehensions, lambdas, assignments/walrus, imports, f-strings, starred args,
# keyword args — is rejected at walk time, so there is no object graph to walk
# towards `__class__`, `__globals__` or `__builtins__` in the first place.

_MAX_EXPR_CHARS = 2000
_MAX_EXPR_NODES = 400
_MAX_POW_EXPONENT = 64          # 2**64 is plenty of headroom; 9**9**9 is a DoS

_BIN_OPS = {
    ast.Add: lambda a, b: a + b,
    ast.Sub: lambda a, b: a - b,
    ast.Mult: lambda a, b: a * b,
    ast.Div: lambda a, b: a / b,
    ast.FloorDiv: lambda a, b: a // b,
    ast.Mod: lambda a, b: a % b,
}


class ExpressionError(ValueError):
    """A declared expression is not admissible, or failed to evaluate."""


def _pow(base: float, exponent: float) -> float:
    if abs(exponent) > _MAX_POW_EXPONENT:
        raise ExpressionError(
            f"exponent {exponent} exceeds the allowed magnitude {_MAX_POW_EXPONENT}"
        )
    return base ** exponent


def _eval_node(node: ast.AST, names: Dict[str, Any], funcs: Dict[str, Any]) -> Any:
    if isinstance(node, ast.Expression):
        return _eval_node(node.body, names, funcs)

    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float, str)):
            raise ExpressionError(f"literal of type {type(node.value).__name__} is not allowed")
        return node.value

    if isinstance(node, ast.Name):
        if node.id not in names:
            raise ExpressionError(
                f"unknown name '{node.id}' (available: {', '.join(sorted(names)) or 'none'})"
            )
        return names[node.id]

    if isinstance(node, ast.UnaryOp):
        operand = _eval_node(node.operand, names, funcs)
        if isinstance(node.op, ast.UAdd):
            return +operand
        if isinstance(node.op, ast.USub):
            return -operand
        raise ExpressionError(f"unary operator {type(node.op).__name__} is not allowed")

    if isinstance(node, ast.BinOp):
        left = _eval_node(node.left, names, funcs)
        right = _eval_node(node.right, names, funcs)
        if isinstance(node.op, ast.Pow):
            return _pow(left, right)
        op = _BIN_OPS.get(type(node.op))
        if op is None:
            raise ExpressionError(f"operator {type(node.op).__name__} is not allowed")
        return op(left, right)

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ExpressionError("only direct calls to the declared helpers are allowed")
        if node.keywords:
            raise ExpressionError(f"keyword arguments are not allowed in '{node.func.id}'")
        helper = funcs.get(node.func.id)
        if helper is None:
            raise ExpressionError(
                f"unknown helper '{node.func.id}' "
                f"(available: {', '.join(sorted(funcs)) or 'none'})"
            )
        args = []
        for arg in node.args:
            if isinstance(arg, ast.Starred):
                raise ExpressionError("argument unpacking is not allowed")
            args.append(_eval_node(arg, names, funcs))
        return helper(*args)

    raise ExpressionError(f"{type(node).__name__} is not allowed in an expression")


def evaluate_expression(expr: str, names: Dict[str, Any], funcs: Dict[str, Any]) -> float:
    """Evaluate a scalar expression over `names` and `funcs` and nothing else."""
    if not isinstance(expr, str) or not expr.strip():
        raise ExpressionError("expression is empty")
    if len(expr) > _MAX_EXPR_CHARS:
        raise ExpressionError(f"expression exceeds {_MAX_EXPR_CHARS} characters")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise ExpressionError(f"expression does not parse: {exc}") from exc
    if sum(1 for _ in ast.walk(tree)) > _MAX_EXPR_NODES:
        raise ExpressionError(f"expression exceeds {_MAX_EXPR_NODES} nodes")

    try:
        value = _eval_node(tree, names, funcs)
    except ExpressionError:
        raise
    except (ArithmeticError, TypeError, ValueError, IndexError) as exc:
        # An admissible expression can still fail on the data — dividing by a
        # concentration that is zero at t = 0, for instance. Report it as what it
        # is (a bad expression for this run) rather than as an opaque traceback.
        raise ExpressionError(
            f"expression {expr!r} failed on this run's results: "
            f"{type(exc).__name__}: {exc}"
        ) from exc
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ExpressionError(
            f"expression must evaluate to a number, got {type(value).__name__}"
        )
    return float(value)


# ── The finished time course, and the helpers over it ─────────────────────────

class TimeCourse:
    """The integrated result: model-time points and one column per selection.

    Times are in the model's own unit — the same unit `simulation.start/end` and
    an `expr`'s `value(selection, t)` are written in. The conversion to minutes
    happens only when a series is emitted.
    """

    def __init__(self, times: List[float], columns: Dict[str, List[float]]):
        self.times = times
        self.columns = columns

    def column(self, selection: str) -> List[float]:
        if selection not in self.columns:
            raise ExpressionError(
                f"selection {selection!r} was not read in this run "
                f"(declared: {', '.join(sorted(self.columns)) or 'none'})"
            )
        return self.columns[selection]

    def value_at(self, selection: str, t: float) -> float:
        """Linear interpolation, clamped at both ends of the window."""
        col = self.column(selection)
        times = self.times
        t = float(t)
        if not times:
            raise ExpressionError("the time course is empty")
        if t <= times[0]:
            return col[0]
        if t >= times[-1]:
            return col[-1]
        for i in range(1, len(times)):
            if times[i] >= t:
                t0, t1 = times[i - 1], times[i]
                v0, v1 = col[i - 1], col[i]
                if t1 == t0:
                    return v1
                return v0 + (v1 - v0) * (t - t0) / (t1 - t0)
        return col[-1]

    def auc(self, selection: str) -> float:
        """Trapezoidal area under the selection over the whole window."""
        col = self.column(selection)
        return sum(
            0.5 * (col[i] + col[i - 1]) * (self.times[i] - self.times[i - 1])
            for i in range(1, len(self.times))
        )

    def t_of_max(self, selection: str) -> float:
        col = self.column(selection)
        return self.times[col.index(max(col))]

    def helpers(self) -> Dict[str, Any]:
        """Exactly the helper set of §3.4 — no more, and no builtins."""
        return {
            "value": self.value_at,
            "maximum": lambda sel: max(self.column(sel)),
            "minimum": lambda sel: min(self.column(sel)),
            "t_of_max": self.t_of_max,
            "final": lambda sel: self.column(sel)[-1],
            "initial": lambda sel: self.column(sel)[0],
            "auc": self.auc,
            "abs": abs,
            "min": min,
            "max": max,
            "round": round,
            "len": len,
        }


# Helpers whose first argument is a selection string. Their literal arguments are
# what tells the runner which columns to ask the integrator for, so they must be
# string literals — a computed selection could not be known before the run.
_SELECTION_HELPERS = ("value", "maximum", "minimum", "t_of_max", "final", "initial", "auc")


def selections_in_expression(expr: str) -> List[str]:
    """The selections an `expr` reads, so they can be requested before the run."""
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise ExpressionError(f"expression does not parse: {exc}") from exc
    found: List[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name):
            continue
        if node.func.id not in _SELECTION_HELPERS:
            continue
        if not node.args:
            raise ExpressionError(f"'{node.func.id}' needs a selection argument")
        first = node.args[0]
        if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
            raise ExpressionError(
                f"the selection argument of '{node.func.id}' must be a string literal — "
                "the runner has to know which columns to read before it integrates"
            )
        if first.value not in found:
            found.append(first.value)
    return found


def declared_selections(outputs: List[dict]) -> List[str]:
    """Every column this spec's outputs need, deduplicated, in declaration order."""
    selections: List[str] = []
    for out in outputs:
        if out.get("selection"):
            if out["selection"] not in selections:
                selections.append(out["selection"])
        elif out.get("expr"):
            for sel in selections_in_expression(out["expr"]):
                if sel not in selections:
                    selections.append(sel)
        else:
            raise ValueError(
                f"sbml output '{out.get('name', '?')}' declares neither selection nor expr"
            )
    return selections


# ── The run ───────────────────────────────────────────────────────────────────

def _bind(model, parameters: Dict[str, float], derived: Dict[str, float]) -> None:
    """resetAll(), then write every resolved target.

    resetAll() comes first and resets *everything* — species and parameters — to
    the document's initial state, so a warm instance behaves exactly like a freshly
    compiled one. Writing a target that the document computes from an assignment
    rule is an error in the manifest, not a warning: roadrunner refuses it, and
    that refusal is surfaced with the target named rather than swallowed, because
    a silently-ignored parameter is a wrong result that looks right.
    """
    model.resetAll()
    for target, value in list(parameters.items()) + list(derived.items()):
        try:
            model.setValue(target, value)
        except Exception as exc:   # noqa: BLE001 — roadrunner raises bare RuntimeError
            raise RuntimeError(
                f"cannot set '{target}' = {value} on this model: {exc}"
            ) from exc


def _configure_integrator(model, simulation: dict) -> None:
    integrator = model.integrator
    for key in ("absolute_tolerance", "relative_tolerance"):
        if simulation.get(key) is not None:
            integrator.setValue(key, float(simulation[key]))


def _integrate(model, simulation: dict, selections: List[str]) -> TimeCourse:
    start = float(simulation.get("start", 0.0))
    end = float(simulation.get("end", 1.0))
    steps = int(simulation.get("steps", 100))
    if end < start:
        raise ValueError(f"simulation end ({end}) precedes start ({start})")
    if steps < 1:
        raise ValueError(f"simulation needs at least one step, got {steps}")

    if simulation.get("steady_state"):
        # A steady state has no time course. It is reported as a single point at
        # the end of the window, so a `series` output and an `expr` over it keep
        # working unchanged (and `final`/`initial` agree).
        model.steadyStateSelections = list(selections)
        model.steadyState()
        columns = {sel: [float(model.getValue(sel))] for sel in selections}
        return TimeCourse([end], columns)

    model.timeCourseSelections = ["time"] + list(selections)
    result = model.simulate(start, end, steps + 1)
    colnames = list(result.colnames)
    rows = [[float(v) for v in row] for row in result]
    times = [row[colnames.index("time")] for row in rows]
    columns = {sel: [row[colnames.index(sel)] for row in rows] for sel in selections}
    return TimeCourse(times, columns)


def _emit_outputs(outputs: List[dict], course: TimeCourse, time_scale: float) -> Dict[str, Any]:
    emitted: Dict[str, Any] = {}
    for out in outputs:
        name = out.get("name")
        if not name:
            raise ValueError("sbml output entry has no `name`")
        scale = float(out.get("scale", 1.0) or 1.0)
        kind = out.get("kind", "series")

        if out.get("expr"):
            emitted[name] = evaluate_expression(out["expr"], {}, course.helpers()) * scale
            continue

        column = course.column(out["selection"])
        if kind == "scalar":
            # A scalar read of a selection is its value at the end of the window —
            # the steady state, the final concentration, the cumulative total.
            emitted[name] = column[-1] * scale
        else:
            emitted[name] = {
                "timestamps_min": [t * time_scale for t in course.times],
                "values": [v * scale for v in column],
            }
    return emitted


def run_sbml(spec: dict, inputs: dict, executable_id: str = "",
             artifact_fetch_ms: int = 0) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """Run one sbml executable.

    `spec` is the stored `executable.sbml` object with the document inlined, and
    `inputs` the step's resolved inputs. Returns `(outputs, stage_timings)` — the
    same pair the docker path returns, so the dispatch above is format-blind and
    the benchmark harness can put the two side by side.
    """
    document = spec.get("document")
    if not document:
        raise RuntimeError("sbml executable carries no document")

    simulation = spec.get("simulation") or {}
    outputs_spec = spec.get("outputs") or []
    if not outputs_spec:
        raise RuntimeError("sbml executable declares no outputs")

    checksum = spec.get("checksum") or document_checksum(document)
    selections = declared_selections(outputs_spec)

    stages: Dict[str, Any] = {
        # No image is involved at all; the stages are kept (at zero) so a docker
        # run and an sbml run are directly comparable row by row.
        "image_check_ms": 0,
        "image_pull_ms": 0,
        "artifact_fetch_ms": int(artifact_fetch_ms),
        "create_ms": 0,
        "start_ms": 0,
        "format": "sbml",
    }

    model, compile_ms, cache_hit = _acquire_model(executable_id, document, checksum)
    stages["compile_ms"] = compile_ms
    stages["cache_hit"] = 1 if cache_hit else 0

    with _RUN_LOCK:
        t0 = time.perf_counter()
        parameters = resolve_parameters(spec.get("parameters") or [], inputs)
        derived = resolve_derived(spec.get("derived") or [], inputs, parameters)
        _bind(model, parameters, derived)
        _configure_integrator(model, simulation)
        stages["io_put_ms"] = int((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        course = _integrate(model, simulation, selections)
        exec_s = time.perf_counter() - t0
        stages["exec_ms"] = int(exec_s * 1000)

        t0 = time.perf_counter()
        emitted = _emit_outputs(outputs_spec, course, float(simulation.get("time_scale", 1.0) or 1.0))
        stages["io_get_ms"] = int((time.perf_counter() - t0) * 1000)

    budget_ms = simulation.get("max_wall_ms")
    if budget_ms and exec_s * 1000 > float(budget_ms):
        # The integrator is a blocking C call and cannot be interrupted from here,
        # so the budget is checked after the fact: the run is reported as a failure
        # rather than returning a result that blew through its declared envelope.
        raise RuntimeError(
            f"integration took {int(exec_s * 1000)} ms, over the declared "
            f"max_wall_ms of {int(budget_ms)}"
        )

    return emitted, stages
