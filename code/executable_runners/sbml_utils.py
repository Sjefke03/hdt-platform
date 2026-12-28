"""The `sbml` executable format's runner.

An sbml executable is a *document*, not an image: the SBML model plus a
declarative binding (simulation window, parameter sources, output selections).
Running one therefore costs an integration instead of a container lifecycle —
provided the compiled model is kept. libroadrunner compiles SBML through an LLVM
JIT pass, which is 80 ms – 1 s; the integration that follows is 1–5 ms. So the
compiled instance is cached per process, keyed by the document's checksum, and a
warm run is reset → set the initial-value parameters → re-initialise → set the
current-value parameters → integrate → read selections.

The one expensive step left in a warm run is "set the initial-value parameters".
`setValue("init(X)", v)` is a full `regenerateModel()` in libroadrunner 2.12 — the
document is re-read and the whole model re-JITted through LLVM, for every write,
whatever is written — which is 2 s per write on a 2.7 MB PBPK document. Two
things keep that off the per-run path: a write whose value the model already
holds is **skipped** (the read costs ~5 µs), and a document may keep more than one
compiled instance, each pinned to a resolved initial-parameter vector
(`SBML_INIT_VARIANTS`), so a workload alternating between patients finds a model
already in the right initial state. See `_bind` and `_choose_instance`.

Three things in here are load-bearing for correctness rather than speed:

* **The cache key is the document's sha256**, never the executable id alone. A
  re-uploaded model is a different document and must never be answered from a
  stale compiled instance.
* **`expr` evaluation is sandboxed by construction.** It is not `eval` with a
  stripped `__builtins__` (which is escapable through attribute walks); it is an
  AST walk that admits arithmetic, literals, and calls to a fixed helper table,
  and rejects every other node kind outright. The helper set is the spec in
  documentation/v4/executable-formats.md §3.4.

* **The binding order honours `apply`.** A target the document's
  `InitialAssignment`s read (body weight, a Child-Pugh severity, a renal
  function factor) must be written as an *initial* value before the model
  re-initialises; written as a current value it changes nothing at all and the
  run answers for the model's default patient while reporting success. See
  `_bind`, and `audit_parameter_application` for the check that catches a
  manifest which declares the wrong one.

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

from shared.schemas import refuse_rust_only

# ── Compiled-model cache ──────────────────────────────────────────────────────
#
# A RoadRunner instance owns JIT-compiled code and mutable model state, and is
# not thread-safe. The cache hands the *same* instance to every caller, so a run
# holds _RUN_LOCK across acquire → bind → integrate → read. The runner consumes one
# request at a time, so this costs nothing in practice; what it buys is that a
# heartbeat thread, a test, or a future concurrent consumer cannot interleave two
# runs inside one model and silently mix their parameter sets.

class _Instance:
    """A cached compiled model plus the bookkeeping a warm run needs.

    `init_baseline` remembers the document's own initial value of every target
    this process has ever written through `init(...)`. It is needed because
    `resetAll()` resets the current state to the *stored initial* state, and
    writing `init(target)` changes that stored initial state permanently: a
    target written on one run and not on the next would otherwise keep the first
    run's value forever. Every `apply: "initial"` entry of a spec is *resolved*
    on every run (a parameter always resolves to a value or raises) even when the
    write itself is skipped as a no-op, so the baseline only has to cover the
    case where the *spec* changed under an unchanged document — a re-declared
    manifest, same checksum, same cache entry.
    """

    __slots__ = ("model", "init_baseline")

    def __init__(self, model: Any):
        self.model = model
        self.init_baseline: Dict[str, float] = {}


class _Entry:
    """The compiled instances of one document, least-recently-used first.

    One document can be held as **several** compiled instances, each pinned to a
    different resolved `apply: "initial"` vector, because writing `init(X)` in
    libroadrunner 2.12 is a full model regeneration (an LLVM re-JIT of the whole
    document — see `_bind`). An instance that already holds the vector a run asks
    for serves it with no write at all, which is the whole point: a workload that
    alternates between a handful of patients pays the regenerations once per
    patient instead of once per run. How many instances a document may keep is
    `SBML_INIT_VARIANTS`; each one costs a compile and permanent RSS, so the
    default is deliberately small.
    """

    __slots__ = ("instances",)

    def __init__(self, instance: _Instance):
        self.instances: List[_Instance] = [instance]

    def touch(self, instance: _Instance) -> None:
        """Move `instance` to the most-recently-used end."""
        self.instances.remove(instance)
        self.instances.append(instance)


_CACHE: "OrderedDict[Tuple[str, str], _Entry]" = OrderedDict()
_CACHE_LOCK = threading.Lock()
_RUN_LOCK = threading.RLock()

_DEFAULT_CACHE_SIZE = 8
_DEFAULT_INIT_VARIANTS = 2


def _env_int(name: str, default: int) -> int:
    """A positive integer setting, read per call so a deployment can tune it
    without a rebuild (and so a test can shrink it)."""
    try:
        value = int(os.environ.get(name, default))
    except ValueError:
        value = default
    return max(1, value)


def _cache_size() -> int:
    """LRU capacity in *documents*, from SBML_CACHE_SIZE."""
    return _env_int("SBML_CACHE_SIZE", _DEFAULT_CACHE_SIZE)


def _init_variants() -> int:
    """How many compiled instances one document may keep, one per resolved
    initial-parameter vector, from SBML_INIT_VARIANTS. 1 restores the single
    instance per document of the format's first implementation."""
    return _env_int("SBML_INIT_VARIANTS", _DEFAULT_INIT_VARIANTS)


def clear_cache() -> None:
    """Drop every compiled instance. Used when a runner is asked to free memory,
    and by the tests that assert cold/warm behaviour."""
    with _CACHE_LOCK:
        _CACHE.clear()


def cache_keys() -> List[Tuple[str, str]]:
    """The cache's current keys, least-recently-used first."""
    with _CACHE_LOCK:
        return list(_CACHE.keys())


def cache_instance_counts() -> Dict[Tuple[str, str], int]:
    """How many compiled instances each cached document currently holds — one
    per distinct initial-parameter vector it has been asked for, up to
    `SBML_INIT_VARIANTS`."""
    with _CACHE_LOCK:
        return {key: len(entry.instances) for key, entry in _CACHE.items()}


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


def _read_init(model, target: str) -> float:
    """The model's current *initial* value of `target`.

    Cheap — a read of the model's init vector, ~5 µs even on the 2.7 MB
    glimepiride document, against ~2 s for the corresponding write. That
    asymmetry is what makes `_bind`'s skip and the variant match worth doing.
    """
    try:
        return float(model.getValue(f"init({target})"))
    except Exception as exc:   # noqa: BLE001 — roadrunner raises bare RuntimeError
        raise RuntimeError(
            f"cannot read the initial value of '{target}' on this model "
            f"({exc}) — a parameter declared `apply: \"initial\"` must name a "
            "target with an initial value (a parameter, species or compartment)"
        ) from exc


def _pending_init_writes(instance: _Instance,
                         initial: Dict[str, float]) -> Dict[str, float]:
    """The `init(...)` targets this instance would have to be *written* to serve
    `initial`, i.e. those whose initial value is not already what is asked for,
    plus the stale ones a previous spec wrote and this one does not name.

    Exact float comparison, deliberately. libroadrunner stores an initial value
    as the double it was handed and returns that double unchanged, across
    `resetAll()` included (verified on all five packaged models), so "equal"
    here means "this write would be a no-op" and nothing weaker. An epsilon
    would make a run silently answer for a neighbouring patient.
    """
    model = instance.model
    pending = {target: value for target, value in initial.items()
               if _read_init(model, target) != value}
    for target, document_value in instance.init_baseline.items():
        if target not in initial and _read_init(model, target) != document_value:
            pending[target] = document_value
    return pending


def _pending_count(instance: _Instance, initial: Dict[str, float]):
    """`len(_pending_init_writes(...))`, or None when the instance cannot answer
    the question — an `initial` target with no initial value at all. The caller
    then stops choosing and lets `_bind` raise the named error."""
    try:
        return len(_pending_init_writes(instance, initial))
    except RuntimeError:
        return None


def _choose_instance(entry: _Entry, document: str,
                     initial: Dict[str, float]) -> Tuple[_Instance, int]:
    """Pick (or compile) the instance of `entry` that serves `initial` cheapest.

    An instance already holding this run's initial vector needs no `init(...)`
    write and is therefore free; it wins outright. Otherwise, while the document
    is allowed more instances (`SBML_INIT_VARIANTS`), a **new** one is compiled
    rather than overwriting a resident vector — the compile is paid once and the
    vector it displaces would have cost one regeneration per target on every
    future run that wants it back. Past that budget the least-recently-used
    instance is rebound, which is exactly the single-instance behaviour.
    """
    if initial is None:
        return entry.instances[-1], 0

    best, best_pending = entry.instances[-1], None
    for instance in reversed(entry.instances):      # most-recently-used first
        pending = _pending_count(instance, initial)
        if pending is None:
            return entry.instances[-1], 0           # let _bind name the error
        if pending == 0:
            return instance, 0
        if best_pending is None or pending < best_pending:
            best, best_pending = instance, pending

    if best_pending and len(entry.instances) < _init_variants():
        t0 = time.perf_counter()
        fresh = _Instance(_compile(document))
        compile_ms = int((time.perf_counter() - t0) * 1000)
        with _CACHE_LOCK:
            entry.instances.append(fresh)
        return fresh, compile_ms
    return best, 0


def _acquire_model(executable_id: str, document: str, checksum: str,
                   initial: Dict[str, float] = None) -> Tuple[_Instance, int, bool]:
    """Return (instance, compile_ms, cache_hit) for this (executable, document).

    `initial` is the run's resolved `apply: "initial"` vector. When it is given,
    the instance returned is the one of this document that serves that vector
    with the fewest `init(...)` writes (see `_choose_instance`); `compile_ms` is
    then non-zero on a cache *hit* if a new variant instance was compiled.
    Omitting it keeps the original behaviour — the most recently used instance —
    which is what the benchmark harness and the audit path want.
    """
    key = (executable_id, checksum)
    with _CACHE_LOCK:
        entry = _CACHE.get(key)
        if entry is not None:
            _CACHE.move_to_end(key)
    if entry is not None:
        instance, compile_ms = _choose_instance(entry, document, initial)
        with _CACHE_LOCK:
            entry.touch(instance)
        return instance, compile_ms, True

    t0 = time.perf_counter()
    instance = _Instance(_compile(document))
    compile_ms = int((time.perf_counter() - t0) * 1000)

    with _CACHE_LOCK:
        _CACHE[key] = _Entry(instance)
        _CACHE.move_to_end(key)
        while len(_CACHE) > _cache_size():
            _CACHE.popitem(last=False)   # evict least-recently-used
    return instance, compile_ms, False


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


def _unwrap_scalar(value: Any) -> Any:
    """`{"value": x}` → `x`: how the platform hands over a stored scalar observation
    (`user_data_manager` on a trigger, the frontends' input registry on a request),
    already in the model's unit. Exactly that shape — an object that also names a unit
    or a time is a structured value, and stays one."""
    if isinstance(value, dict) and value.keys() == {"value"}:
        return value["value"]
    return value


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
            raw = (_unwrap_scalar(_lookup_input(inputs, entry["input"]))
                   if entry.get("input") else None)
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


def partition_parameters(parameters: List[dict]) -> Tuple[List[dict], List[dict]]:
    """Split the declared parameters into (`apply: "initial"`, `apply: "direct"`),
    each in declaration order.

    The two groups are written at different moments of the binding sequence, for
    the reason in `_bind`: an `initial` target is read by the document's
    `InitialAssignment`s and has to be in place *before* the model initialises.
    """
    initial, direct = [], []
    for entry in parameters:
        mode = entry.get("apply") or "direct"
        if mode == "initial":
            initial.append(entry)
        elif mode == "direct":
            direct.append(entry)
        else:
            raise ValueError(
                f"sbml parameter '{entry.get('target', '?')}': unknown apply {mode!r} "
                "(expected 'direct' or 'initial')"
            )
    return initial, direct


def _numeric_inputs(inputs: dict) -> Dict[str, float]:
    """The numeric top-level inputs, usable as names in a `derived` formula: a plain
    number, or the platform's `{"value": x}` around one. Non-numeric and nested inputs
    are left out rather than coerced."""
    names: Dict[str, float] = {}
    for key, value in (inputs or {}).items():
        if not isinstance(key, str) or not key.isidentifier():
            continue
        value = _unwrap_scalar(value)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            continue
        if math.isfinite(float(value)):
            names[key] = float(value)
    return names


def defaulted_input_values(parameters: List[dict], inputs: dict) -> Dict[str, float]:
    """The values an absent input took from a parameter's `default`, keyed by the
    *input* name.

    A `derived` formula names request inputs (`0.5 * body_weight`). When the
    request omits an optional input, the manifest has already said what to assume
    — the `default` of the parameter that binds it — and a formula must see that
    same number rather than fail the run over an input the manifest declared a
    default for. Only identifier-like input names are exposed, like
    `_numeric_inputs`; a dotted path or a term code with dots is not a formula
    name in the first place.
    """
    names: Dict[str, float] = {}
    for entry in parameters:
        key = entry.get("input")
        if not key or not isinstance(key, str) or not key.isidentifier():
            continue
        if _unwrap_scalar(_lookup_input(inputs, key)) is not None:
            continue                    # the request carries it; it wins
        if entry.get("default") is None:
            continue
        names[key] = _as_number(entry["default"], f"sbml parameter default for '{key}'")
    return names


def resolve_derived(derived: List[dict], inputs: dict,
                    parameters: Dict[str, float],
                    parameter_entries: List[dict] = ()) -> Dict[str, float]:
    """Evaluate the covariate → parameter formulas.

    A formula sees the numeric request inputs, the values absent inputs took from
    a parameter `default`, and the already-resolved parameter targets — and
    nothing else. It is evaluated in the same sandbox as an output `expr`, minus
    the time-course helpers (there is no course yet) and plus the scalar ones
    (`log`, `log10`), which need no course.
    """
    names = {**defaulted_input_values(list(parameter_entries), inputs),
             **_numeric_inputs(inputs), **parameters}
    out: Dict[str, float] = {}
    for entry in derived:
        target = entry.get("target")
        formula = entry.get("formula")
        if not target or not formula:
            raise ValueError("sbml derived entry needs both `target` and `formula`")
        out[target] = evaluate_expression(formula, names, dict(SCALAR_HELPERS))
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

    def _loglinear_fit(self, selection: str, t0: float, t1: float) -> Tuple[float, float]:
        """Least-squares fit of ln(value) against time over the sampled points in
        [t0, t1]; returns (slope, intercept).

        The fit is over the points the integrator actually produced — no
        resampling, no interpolation — so the window has to contain at least two
        of them, and a looser `steps` gives a coarser fit rather than a wrong one.
        A terminal log-linear phase is the whole point of this helper (PDR, a
        half-life), and a non-positive value in the window means the window is not
        in that phase: that is reported, never quietly dropped or floored.
        """
        col = self.column(selection)
        lo, hi = float(t0), float(t1)
        if hi < lo:
            raise ExpressionError(
                f"log-linear window [{lo}, {hi}] on {selection!r} ends before it starts"
            )
        points = [(t, v) for t, v in zip(self.times, col) if lo <= t <= hi]
        if len(points) < 2:
            raise ExpressionError(
                f"log-linear fit of {selection!r} over [{lo}, {hi}] needs at least two "
                f"sampled points, found {len(points)} — widen the window or raise "
                "`simulation.steps`"
            )
        bad = [(t, v) for t, v in points if v <= 0.0]
        if bad:
            raise ExpressionError(
                f"log-linear fit of {selection!r} over [{lo}, {hi}] met a non-positive "
                f"value ({bad[0][1]} at t = {bad[0][0]}): ln is undefined there, so this "
                "window is not a log-linear phase of the course"
            )
        n = float(len(points))
        ts = [t for t, _ in points]
        ys = [math.log(v) for _, v in points]
        mean_t = sum(ts) / n
        mean_y = sum(ys) / n
        sxx = sum((t - mean_t) ** 2 for t in ts)
        if sxx == 0.0:
            raise ExpressionError(
                f"log-linear fit of {selection!r} over [{lo}, {hi}] has no spread in time"
            )
        slope = sum((t - mean_t) * (y - mean_y) for t, y in zip(ts, ys)) / sxx
        return slope, mean_y - slope * mean_t

    def loglinear_slope(self, selection: str, t0: float, t1: float) -> float:
        return self._loglinear_fit(selection, t0, t1)[0]

    def loglinear_intercept(self, selection: str, t0: float, t1: float) -> float:
        return self._loglinear_fit(selection, t0, t1)[1]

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
            "loglinear_slope": self.loglinear_slope,
            "loglinear_intercept": self.loglinear_intercept,
            "abs": abs,
            "min": min,
            "max": max,
            "round": round,
            "len": len,
            **SCALAR_HELPERS,
        }


def _log(value: float, base: str = "e") -> float:
    """`log(x)` / `log10(x)` with the domain error named.

    A PK readout reaches for a logarithm on a concentration, and a concentration
    is zero at t = 0 and can be driven to zero by a long window. Returning -inf
    there would travel into an output as a number; this says what happened.
    """
    x = float(value)
    if x <= 0.0:
        raise ExpressionError(
            f"log{'' if base == 'e' else base}({x}) is undefined — the argument of a "
            "logarithm must be strictly positive (a concentration is zero at t = 0 and "
            "may be zero at the end of a long window)"
        )
    return math.log(x) if base == "e" else math.log10(x)


# Helpers that need no time course: usable in an output `expr` and in a `derived`
# formula alike.
SCALAR_HELPERS: Dict[str, Any] = {
    "log": lambda x: _log(x, "e"),
    "log10": lambda x: _log(x, "10"),
}


# Helpers whose first argument is a selection string. Their literal arguments are
# what tells the runner which columns to ask the integrator for, so they must be
# string literals — a computed selection could not be known before the run.
_SELECTION_HELPERS = ("value", "maximum", "minimum", "t_of_max", "final", "initial", "auc",
                      "loglinear_slope", "loglinear_intercept")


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

def _set_value(model, target: str, value: float) -> None:
    """Write one target, naming it if roadrunner refuses.

    Writing a target the document computes from an *assignment rule* is an error
    in the manifest, not a warning: roadrunner refuses it, and that refusal is
    surfaced with the target named rather than swallowed, because a
    silently-ignored parameter is a wrong result that looks right.
    """
    try:
        model.setValue(target, value)
    except Exception as exc:   # noqa: BLE001 — roadrunner raises bare RuntimeError
        raise RuntimeError(f"cannot set '{target}' = {value} on this model: {exc}") from exc


def _bind(instance: _Instance, initial: Dict[str, float],
          direct: Dict[str, float], derived: Dict[str, float]) -> Dict[str, int]:
    """Put the model in this run's state. The order is load-bearing:

    1. `resetAll()` — species, parameters and compartments back to the stored
       initial state, so a warm instance behaves like a freshly compiled one.
    2. every `apply: "initial"` target **whose initial value is not already what
       this run asks for**, written as `init(<target>)`. roadrunner 2.12
       recomputes the document's `InitialAssignment`s against the new initial
       value on that write, so body weight reaches body surface area, the organ
       volumes and the blood flows that are computed from it. Written as a plain
       current value (step 4) such a target changes *nothing*: the assignments
       already ran, and the run would answer for the model's default patient
       while reporting success.

       That write is not cheap and it is not conditional inside roadrunner: it
       is a full `regenerateModel(forceRegenerate=True)` — the document is
       re-read and the whole model re-JITted through LLVM — whatever value is
       written, the current one included. Measured per write on this host:
       0.06 s (pravastatin, 248 kB), 0.2 s (simvastatin, 370 kB), 2.0–2.8 s
       (glimepiride, 2.7 MB), i.e. at or above the cost of the document's
       initial compile. Reading the initial value back first costs ~5 µs, so a
       write that would change nothing is skipped: a per-patient twin re-running
       the same body weight pays it once, not once per run. The comparison is
       exact (see `_pending_init_writes`) — a skipped write leaves the model in
       byte-for-byte the state a performed one would, because the value is
       already that value.
    3. `reset()` — re-initialise the species from the (now recomputed) initial
       concentrations and compartment sizes. Writing `init(...)` fixes the
       initial values; this is what makes the integrator start from them.
    4. the `direct` targets and the `derived` formulas, as current values. They
       come *after* the reset, which would otherwise discard them.

    Steps 2 and 3 also restore any target a previous run of a *different* spec
    wrote through `init(...)` and this one does not, since `resetAll()` resets to
    the stored initial state rather than to the document (see `_Instance`).

    Returns `{"written": n, "skipped": m}` over the `init(...)` targets, for the
    run's `stage_timings`.
    """
    model = instance.model
    model.resetAll()

    # Record the document's own initial value of every target this spec binds,
    # before anything is written — including the targets about to be skipped,
    # whose current value *is* the document's precisely because nothing has
    # written them. That is what step 2 of a later, differently-declared run
    # restores them to.
    for target in initial:
        if target not in instance.init_baseline:
            instance.init_baseline[target] = _read_init(model, target)

    pending: Dict[str, float] = {}
    for target, value in initial.items():
        if _read_init(model, target) != value:
            pending[target] = value

    stale = [t for t in instance.init_baseline if t not in initial]
    for target in stale:
        document_value = instance.init_baseline.pop(target)
        if _read_init(model, target) != document_value:
            pending[target] = document_value

    for target, value in pending.items():
        _set_value(model, f"init({target})", value)

    if initial or stale:
        model.reset()

    for target, value in list(direct.items()) + list(derived.items()):
        _set_value(model, target, value)

    return {"written": len(pending),
            "skipped": sum(1 for target in initial if target not in pending)}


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
    # The Rust services may have stored it, in a database these services now use.
    refuse_rust_only(spec)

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

    initial_entries, direct_entries = partition_parameters(spec.get("parameters") or [])

    # The parameters are resolved *before* a model is acquired: which cached
    # instance serves this run cheapest is a question about the resolved
    # `apply: "initial"` vector (see `_choose_instance`), and resolution touches
    # no model at all.
    t_resolve = time.perf_counter()
    initial = resolve_parameters(initial_entries, inputs)
    direct = resolve_parameters(direct_entries, inputs)
    derived = resolve_derived(spec.get("derived") or [], inputs,
                              {**initial, **direct}, spec.get("parameters") or [])
    resolve_s = time.perf_counter() - t_resolve

    # _RUN_LOCK is held from the acquire, not merely from the bind: choosing
    # which cached instance serves this run *reads* each candidate's initial
    # values, and a RoadRunner instance another run is integrating must not be
    # read from under it.
    with _RUN_LOCK:
        instance, compile_ms, cache_hit = _acquire_model(executable_id, document,
                                                         checksum, initial)
        model = instance.model
        stages["compile_ms"] = compile_ms
        stages["cache_hit"] = 1 if cache_hit else 0

        t0 = time.perf_counter()
        bound = _bind(instance, initial, direct, derived)
        _configure_integrator(model, simulation)
        stages["io_put_ms"] = int((resolve_s + time.perf_counter() - t0) * 1000)
        stages["init_writes"] = bound["written"]
        stages["init_writes_skipped"] = bound["skipped"]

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


# ── Packaging-time audit of `apply` ───────────────────────────────────────────
#
# A parameter declared `apply: "direct"` that the document only reads in its
# `InitialAssignment`s is the format's one silent failure mode: the run succeeds,
# the manifest looks right, and the answer is the model's default patient. The
# run path cannot afford to probe for it — that would double the integrations of
# every single run — so the probe lives here, for the packaging harness, the
# uploader and the tests to call once per manifest.

def _probe_value(resolved: float, entry: dict, perturbation: float):
    """A value inside the entry's declared domain that differs from `resolved`.

    Scaling the resolved value is the first choice — it keeps the probe in the
    physiological neighbourhood — but it does nothing to a zero and may leave the
    declared [min, max], so the fallbacks walk outwards and finally to the middle
    of the declared domain. `None` means the entry admits no other value.
    """
    low = float(entry["min"]) if entry.get("min") is not None else -math.inf
    high = float(entry["max"]) if entry.get("max") is not None else math.inf
    candidates = [resolved * perturbation, resolved / perturbation,
                  resolved + 1.0, resolved - 1.0]
    if math.isfinite(low) and math.isfinite(high):
        candidates.append((low + high) / 2.0)
        candidates += [high, low]
    for candidate in candidates:
        if candidate != resolved and low <= candidate <= high:
            return candidate
    return None


def audit_parameter_application(spec: dict, inputs: dict = None,
                                perturbation: float = 1.1) -> List[Dict[str, Any]]:
    """Report, per declared parameter, whether its declared `apply` actually bites.

    For each entry the model is run three times — at the resolved value, with the
    value perturbed and written the declared way, and with it perturbed and
    written the *other* way — and the finished courses are compared. The verdict
    is one of:

    * `"effective"` — the declared `apply` changes the result. Nothing to do.
    * `"initial_assignment_only"` — a `direct` target that changes nothing
      written directly and something written as an initial value. **The manifest
      is wrong**: it must declare `apply: "initial"`.
    * `"not_initial_assignment_only"` — the mirror case: an `initial` target that
      only bites as a current value.
    * `"no_effect"` — neither way changes anything the declared outputs read. The
      parameter is either irrelevant to these outputs or not reached at all;
      worth a look, but it may be legitimate (an output-independent covariate).
    * `"not_probed"` — the declared domain admits no value other than the resolved
      one (a pinned `const`), so there is nothing to compare.

    Costs 3 integrations and one compile per parameter, so it is a packaging-time
    check, never part of a run. Returns the report; raising is left to the caller.
    """
    document = spec.get("document")
    if not document:
        raise RuntimeError("sbml executable carries no document")
    simulation = spec.get("simulation") or {}
    selections = declared_selections(spec.get("outputs") or [])
    entries = spec.get("parameters") or []
    inputs = inputs or {}

    model = _compile(document)
    instance = _Instance(model)

    def digest(entry_overrides: Dict[str, dict]) -> Tuple[float, ...]:
        """Integrate with some parameter entries replaced, and summarise."""
        patched = [dict(e, **entry_overrides.get(e.get("target", ""), {})) for e in entries]
        initial_entries, direct_entries = partition_parameters(patched)
        initial = resolve_parameters(initial_entries, inputs)
        direct = resolve_parameters(direct_entries, inputs)
        derived = resolve_derived(spec.get("derived") or [], inputs,
                                  {**initial, **direct}, patched)
        _bind(instance, initial, direct, derived)
        _configure_integrator(model, simulation)
        course = _integrate(model, simulation, selections)
        return tuple(math.fsum(course.column(sel)) for sel in selections)

    def differs(a: Tuple[float, ...], b: Tuple[float, ...]) -> bool:
        """Did the probe move the course *beyond integrator noise*?

        Two integrations of the same system are not bit-identical (CVODE restarts
        from a different internal state), so an exact comparison would call every
        parameter effective. A relative difference of 1e-6 is four orders of
        magnitude above the noise seen on these models and far below any effect
        worth declaring a parameter for.
        """
        return any(abs(x - y) > 1e-6 * max(abs(x), abs(y), 1e-30) for x, y in zip(a, b))

    baseline = digest({})
    report: List[Dict[str, Any]] = []
    for entry in entries:
        target = entry.get("target")
        declared = entry.get("apply") or "direct"
        resolved = resolve_parameters([entry], inputs)[target]
        probe = _probe_value(resolved, entry, float(perturbation))
        if probe is None:
            # Nothing inside the declared domain differs from the resolved value:
            # the parameter is pinned, and there is nothing to probe.
            report.append({
                "target": target, "input": entry.get("input"),
                "declared_apply": declared, "probe_value": None,
                "baseline_value": resolved, "verdict": "not_probed",
                "recommended_apply": declared,
            })
            continue

        override = {"const": probe, "input": None, "default": None}
        as_declared = digest({target: dict(override, apply=declared)})
        other = "initial" if declared == "direct" else "direct"
        try:
            as_other = digest({target: dict(override, apply=other)})
        except RuntimeError:
            # roadrunner refuses init(<target>) for a target with no initial value
            # (a target driven by an assignment rule, say). That is an answer too.
            as_other = as_declared

        declared_bites = differs(as_declared, baseline)
        other_bites = differs(as_other, baseline)
        if declared_bites:
            verdict = "effective"
        elif other_bites:
            verdict = ("initial_assignment_only" if declared == "direct"
                       else "not_initial_assignment_only")
        else:
            verdict = "no_effect"
        report.append({
            "target": target,
            "input": entry.get("input"),
            "declared_apply": declared,
            "probe_value": probe,
            "baseline_value": resolved,
            "effective_as_declared": declared_bites,
            "effective_as_" + other: other_bites,
            "verdict": verdict,
            "recommended_apply": (other if verdict in ("initial_assignment_only",
                                                       "not_initial_assignment_only")
                                  else declared),
        })
    return report
