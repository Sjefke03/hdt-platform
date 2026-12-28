# Executable formats — the `docker` format and the `sbml` format

**Status:** specification + implemented in `code/executable_runners` (Python) and
`code/rust/crates/sbml` (Rust). §3.5 runs on the Rust services only.
**Audience:** the platform itself, the Rust re-implementation, and anyone packaging a model.
**Companion docs:** [`static-architecture.md`](static-architecture.md) (what an executable *is*),
[`dynamic-architecture.md`](dynamic-architecture.md) (how a run flows).

---

## 1. Why a second format

An HDT **executable** is an uploaded model implementation with an ontology-coded I/O contract.
Until now there was exactly one way to *run* one: build a Docker image, push it to the
executable registry, and have `executable_runners` create a fresh container per step, inject
`/data/input.json`, run it, and read `/data/output.json` back out.

That is the right default — it takes any language, any dependency tree, any solver — but it
pays a fixed price on **every single run**:

| Cost | Docker format |
|---|---|
| container create + start + remove | ~200–600 ms on a warm host |
| interpreter / runtime boot inside the image (Julia, Python, R) | 0.3 s – several s |
| model (re)load and solver setup inside the image | repeated every run, never cached |
| IO | two tar round-trips over the Docker socket |

For a per-patient ODE model that integrates in **1–5 ms**, the platform spends 99 % of the
wall clock on deployment, not on science. That is exactly the regime the digital twin lives
in: the same handful of models, re-run constantly with different parameters.

The **`sbml` format** removes that price. An SBML executable is not an image; it is a
**document** — an [SBML](https://sbml.org) model plus a declarative simulation + parameter +
output binding. The runner compiles it **once per process**, keeps the compiled instance in an
in-process cache, and a run becomes: set parameters → reset → integrate → read selections.
No container, no boot, no reload.

The Docker format is **not** deprecated and nothing about it changes. A model that cannot be
expressed as SBML (any non-ODE code) stays a Docker executable. The two formats coexist behind one contract.

---

## 2. What is unchanged (the contract boundary)

Everything above the runner is format-blind:

* **Ontology-coded I/O.** `definitions` (INPUT/OUTPUT ontology term codes) are unchanged and
  mean the same thing. The ontology stays the runtime contract.
* **Workflows.** HDT-CWL steps still say `run: "<executable_id>:<version>"`. A workflow may mix
  formats freely, step by step.
* **Queue protocol.** `executable.runner.request` / `.results` / `.status` are byte-identical.
  The request still carries only `run_id`, `executable_id`, `inputs`.
* **Output shape.** A step's outputs are a JSON object keyed by the manifest's native output
  names — the same keys the service manifest maps to ontology terms.
* **Orchestrator, VVUQ, dashboards, user data.** Untouched.

A model's *format* is therefore an implementation detail of the executable, visible only to
`executable_manager` (which stores it) and `executable_runners` (which dispatches on it).

---

## 3. Manifest

`executable.format` selects the format. It defaults to `"docker"`, so **every existing
manifest stays valid, unchanged.**

### 3.1 `docker` (unchanged)

```jsonc
{
  "executable_id": "edes-cgm-estimator",
  "name": "EDES CGM estimator",
  "version": "1.0.0",
  "ontology_version_tag": "HDT-EDES-1.0.0",
  "executable": {
    "format": "docker",                       // optional; this is the default
    "image_uri": "executable_registry:5000/edes-cgm-estimator:1.0.0",
    "execution_command": [],
    "env_vars": null
  },
  "definitions": [ /* ontology-coded INPUT/OUTPUT entries */ ]
}
```

### 3.2 `sbml`

```jsonc
{
  "executable_id": "icg-liver-function",
  "name": "ICG liver function test (König 2021)",
  "version": "1.0.0",
  "ontology_version_tag": "HDT-SBML-1.0.0",
  "executable": {
    "format": "sbml",
    "sbml": {
      // ── the model document: exactly one of these three ──────────────────
      "document": "<?xml version=\"1.0\" ...>",   // inline SBML text
      "document_base64": "PD94bWwgdmVy…",         // or base64 (same bytes)
      "document_path": "models/icg_body_flat.xml", // or a path, resolved by the uploader
      "checksum": "sha256:9f2c…",                 // optional, verified when present

      // ── how to simulate ─────────────────────────────────────────────────
      "simulation": {
        "start": 0,                  // in the model's own time unit
        "end": 1440,
        "steps": 289,                // output points - 1
        "integrator": "cvode",       // cvode (default) | gillespie — informational for now
        "absolute_tolerance": 1e-8,
        "relative_tolerance": 1e-8,
        "steady_state": false,       // true → solve to steady state instead of a time course
        "time_scale": 1.0,           // multiply model time by this to get MINUTES
        "max_wall_ms": 10000         // per-run integration budget
      },

      // ── patient / request inputs → model targets ────────────────────────
      "parameters": [
        { "input": "body_weight", "target": "BW",            "unit": "kg",     "default": 75,  "min": 40, "max": 150,
          "apply": "initial" },                     // ← read by the InitialAssignments, see §3.3
        { "input": "icg_dose",    "target": "IVDOSE_icg",    "unit": "mg",     "default": 37.5 },
        { "input": "cirrhosis",   "target": "f_cirrhosis",   "unit": "1",      "default": 0.0, "min": 0, "max": 0.9 }
      ],

      // ── covariate → parameter formulas (evaluated before the run) ───────
      "derived": [
        { "target": "LI__f_cyp2c9", "formula": "(allele1 + allele2) / 2 / 100" }
      ],

      // ── what to read back out ───────────────────────────────────────────
      "outputs": [
        { "name": "icg_plasma",  "selection": "[Cve_icg]", "unit": "mmol/l", "scale": 1.0, "kind": "series" },
        { "name": "icg_r15",     "expr": "100 * value('[Cve_icg]', 15) / value('[Cve_icg]', 0)",
                                 "unit": "%", "kind": "scalar" }
      ],

      // ── validated input domain (credibility guardrails) ─────────────────
      "input_ranges": [
        { "input": "body_weight", "min": 60, "max": 130, "context": "describe" }
      ],

      // ── provenance, required for third-party models ─────────────────────
      "provenance": {
        "source_repository": "https://github.com/matthiaskoenig/icg-model",
        "source_commit": "9c68605d…",
        "source_path": "models/icg_body_flat.xml",
        "license": "CC-BY-SA-4.0",
        "attribution": "Köller A., König M. et al.",
        "doi": "10.3389/fphys.2021.730418"
      }
    }
  },
  "definitions": [ /* ontology-coded INPUT/OUTPUT entries, exactly as for docker */ ]
}
```

`image_uri` is **required** for `format: "docker"` and **must be absent** for `format: "sbml"`;
`sbml` is required for `format: "sbml"` and must be absent otherwise. The manifest validator
enforces both directions.

### 3.3 How `inputs` reach `parameters`

The runner receives the step's resolved `inputs` — a dict keyed by **ontology term code** (what
the workflow's `in:` mapping produced). A `parameters` entry binds a model target to one of:

1. `"input": "<name>"` where `<name>` matches an input key, an ontology term code, or a
   dotted path into a nested input object (`"113076002.29463-7"`, `"profile.body_weight"`);
2 `"const": <number>` — a fixed value;
3. nothing but a `default` — used when the input is absent.

Values are **numbers**, plain or in the platform's own wrapper for a stored scalar observation,
`{ "value": 75000 }` (what a trigger and the frontends send). An object with anything else in it
is a structured value and needs a dotted path. A series-valued input is not a parameter; a model that needs a driving
trace takes it through `assignments` (see §7, not yet implemented) or is left to the Docker
format.

A `derived` formula (§3.2) sees the numeric request inputs, the already-resolved parameter
targets, and — for an input the request omits — the `default` of the parameter that binds it.
The manifest has already said what to assume for an absent optional input, so a formula over
it (`"0.5 * body_weight"`, the ICG bolus) uses that same number instead of failing the run.
An input nothing declares is still an error.

#### `apply` — *when* a parameter is written

```jsonc
{ "input": "body_weight", "target": "BW", "apply": "initial" }   // "direct" (default) | "initial"
```

Half of what a PBPK model does with body weight happens **once, at initialisation**: the body
surface area, the fat-free mass, every organ volume, every blood flow and the glomerular
filtration rate are SBML `InitialAssignment`s over `BW`. By the time a run writes a *current*
value, those assignments have already run. A target that the document reads **only** in its
initial assignments therefore changes nothing when it is written directly — the integration
proceeds, the outputs are finite, the run reports success, and the answer is the model's own
default patient (73 kg, healthy organs). That is the one silent failure mode of this format,
and `apply` is how a manifest avoids it:

* `"direct"` (the default) — write the current value. Correct for a dose, a rate constant, an
  enzyme-activity or transporter factor: everything the kinetics read at every time step.
* `"initial"` — write the model's **initial** value and re-initialise, so the initial
  assignments are recomputed against it. Correct for body weight, a Child-Pugh severity, a
  renal-function factor — anything the document's initial assignments read.

The binding order is **load-bearing** and is part of the format, not an implementation detail:

1. `resetAll()` — back to the stored initial state;
2. every `apply: "initial"` target **whose initial value is not already the one this run
   resolves to**, written as the *initial* value (`setValue("init(BW)", …)` in libroadrunner
   2.12, which recomputes the dependent initial assignments on the write);
3. re-initialise (`reset()`), so the integrator starts from the recomputed initial state;
4. the `direct` targets and the `derived` formulas, as current values — *after* the reset,
   which would otherwise discard them;
5. integrate.

Steps 2–3 must also restore any target a previous run wrote through the initial value and this
one does not: `resetAll()` resets to the *stored* initial state, and writing an initial value
changes that stored state for the life of the compiled instance. A warm run must be
indistinguishable from a cold one — `sbml_utils` keeps the document's own initial value of
every target it has ever written for exactly this reason, and the suite asserts that run *N*
at 60 kg equals a freshly compiled run at 60 kg after a run *N-1* at 120 kg.

#### What an initial-value write costs, and the two things an implementation must do about it

`setValue("init(X)", v)` is **not a write**. In libroadrunner 2.12 it is a full
`regenerateModel(forceRegenerate=True)`: the document is re-read and the entire model is
re-JITted through LLVM, once per target, **whatever value is written** — writing the value the
model already holds costs exactly as much as writing a new one. Measured per write on the
packaged models (the debug log says `Regenerating model… / Compiling model with LLJit` on every
one of them):

| document | per `init(…)` write | the integration the run is for |
|---|---|---|
| `pravastatin-pbpk`, 248 kB | 0.06 s | 3.6 ms |
| `simvastatin-pbpk`, 370 kB | 0.2 s | 5.5 ms |
| `glimepiride-pbpk`, 2.7 MB | 2.0–2.8 s | 5.7 ms |

That is at or above the cost of the document's *first* compile, so a manifest with three
`apply: "initial"` targets on a large document had chosen a 7-second model. Reading the initial
value back, by contrast, costs ~5 µs. Two consequences are part of the format, not
optimisations an implementation may skip:

* **A write that would change nothing must be skipped.** Read `init(<target>)` first and write
  only on a difference. The comparison is **exact**: libroadrunner returns the double it was
  handed, across `resetAll()` included, so "equal" means "this write is a no-op" and nothing
  weaker. An epsilon would let a run answer for a neighbouring patient, which is the same
  silent failure `apply` exists to prevent. A skipped write must leave the model in the state a
  performed one would — it does, trivially, because the value is already that value — and the
  suite asserts it over whole result matrices, after a `resetAll()` and after a rotation
  through other patients.
* **A cached document may keep more than one compiled instance**, each pinned to a resolved
  initial-parameter vector, so a workload alternating between patients finds a model already in
  the right initial state instead of regenerating on every change. `SBML_INIT_VARIANTS` bounds
  how many (default 2; `1` is one instance per document, the format's first behaviour). An
  instance holding this run's vector needs no write and wins outright; otherwise, while the
  budget allows, a *new* instance is compiled rather than overwriting a resident vector, and
  past the budget the least-recently-used instance is rebound. The budget is spent only where
  `init(…)` writes are, so a spec with no `apply: "initial"` parameter never grows a second
  instance, and a workload with more patients than variants degrades to the single-instance
  cost — never to a compile per run.

What this buys, warm, median of 20 on the benchmark host:

| model | repeated patient, before → after | two alternating patients, before → after | RSS for the 2nd instance |
|---|---|---|---|
| `pravastatin-pbpk` | 143 → **5.1 ms** | 76 → **5.8 ms** | +9 MB |
| `simvastatin-pbpk` | 205 → **5.0 ms** | 4.5 → 6.5 ms (both patients share one `BW`) | 0 (none needed) |
| `glimepiride-pbpk` | 5982 → **8.0 ms** | 4769 → **5.7 ms** | +43 MB |

No cheaper mechanism exists to reach for in roadrunner 2.12, and this was probed rather than
assumed: `setValues` loops `setValue`; `setInitValue` documents the regeneration; the
index-based `ExecutableModel` init setters take a raw pointer SWIG does not expose from Python;
and `MUTABLE_INITIAL_CONDITIONS`, `VALIDATION_IN_REGENERATION = False`,
`LLJIT_OPTIMIZATION_LEVEL`, `LLJIT_NUM_THREADS`, the MCJIT backend and disabling the LLVM symbol
cache were each measured against the real glimepiride document and none of them avoids the pass
or materially shrinks it (MCJIT is 6× worse). There is in particular **no way to batch**: N
targets cost N regenerations even though only the last one's state matters, which is why
avoiding the write entirely is the whole lever.

Declaring the wrong `apply` is silent by nature, so the format ships a packaging-time check
rather than only a rule: `sbml_utils.audit_parameter_application(spec, inputs)` perturbs each
declared parameter, writes it both ways, and reports a verdict per target — `effective`,
`initial_assignment_only` (declared `direct`, only bites as `initial`: **the manifest is
wrong**), `not_initial_assignment_only` (the mirror case), `no_effect` (nothing the declared
outputs read changes either way — not necessarily a bug, but visible) or `not_probed` (a pinned
value with no admissible probe). It costs a compile and three integrations per parameter, so it
belongs in the uploader and the packaging harness, **never in the run path**: the running
format must not pay for a manifest check on every patient.

### 3.4 Output binding

* `kind: "series"` → `{ "timestamps_min": [...], "values": [...] }`, the shape every other HDT
  model already emits, with timestamps converted to minutes via `simulation.time_scale`.
* `kind: "scalar"` → a plain number.
* `selection` is an SBML/roadrunner selection string: `S` for an amount, `[S]` for a
  concentration, `p` for a parameter. **Use the bracketed form for concentrations** — the two
  are different selections and silently differ in value.
* `expr` computes a scalar from the finished time course. It is evaluated in a restricted
  environment with no builtins and exactly these helpers:
  `value(selection, t)` (linear interpolation), `maximum(selection)`, `minimum(selection)`,
  `t_of_max(selection)`, `final(selection)`, `initial(selection)`, `auc(selection)`,
  `loglinear_slope(selection, t0, t1)`, `loglinear_intercept(selection, t0, t1)`,
  `log(x)`, `log10(x)`, `abs/min/max/round/len`. Nothing else is reachable — no imports, no
  attribute access. The Rust runner also reads the resolved parameter targets by name, and has
  the comparisons `<`, `<=`, `>`, `>=` with `and` and `or` (1 when true, 0 when not).
* The **log-linear pair** fits `ln(value)` against time by least squares over the *sampled*
  points in `[t0, t1]` — the points the integrator produced, with no resampling — and returns
  the slope and the intercept of that line. A first-order elimination phase is a straight line
  there, which is what the standard log-linear PK readouts are:

  | readout | expression |
  |---|---|
  | ICG plasma disappearance rate (%/min) | `-100 * loglinear_slope('[Cve_icg]', 2, 15)` |
  | elimination half-life | `log(2) / -loglinear_slope('[Cve_gli]', 600, 1440)` |
  | back-extrapolated C₀ | `log` of nothing — `loglinear_intercept(...)` is `ln(C₀)` |

  `log`/`log10` of a non-positive argument, a window holding fewer than two sampled points, and
  a non-positive value inside the window are each a named error, not a silent `-inf`: a
  concentration is zero at *t* = 0 and may be zero at the end of a long window, and a window
  that contains such a point is simply not a log-linear phase of the course.

### 3.5 A schedule, a fit and findings (Rust services only)

Three additions let a whole EDES service run without a container. The Python services refuse a
manifest that uses one, both on upload and when it runs, because ignoring it would answer a
different question.

**`schedule`: a list input spread over numbered slots.** An SBML document has a fixed set of
symbols, so it declares a time and an amount for as many items as it has room for, and the manifest
says how a list fills them:

```jsonc
"schedule": { "input": "HDT-EDES-MEAL-SEQUENCE.meals",   // a list of objects
              "time": "clock_min", "amount": "dose",     // the members to read
              "scale": 1000,                             // amount × scale (grams → mg)
              "slots": 100,                              // a longer list is an error
              "time_target": "meal_time_{i}", "amount_target": "meal_dose_{i}" }
```

Items ascend in time and have an amount above 0. Slots left over keep the document's own values,
which have to mean "nothing happens". The integration starts afresh at every item's time, so an
adaptive step cannot run past one.

A run can also follow its input in length: with `simulation.interval`, the outputs are read every
`interval` until the number at `simulation.end_input`, or, without one, until `end_after_schedule`
past the last item.

**`fit`: parameters estimated from measurements before the run.**

```jsonc
"fit": {
  "parameters": [ { "name": "k1", "target": "k1", "min": 0.001, "max": 0.1 },
                  { "name": "sigma_g", "min": 0.01, "max": 2.0 } ],        // no target: a noise level
  "observations": [ { "input": "14749-6", "selection": "[Gpl]", "noise": "sigma_g" } ],
  "starts": 300, "seed": 1, "max_iterations": 1000, "tolerance": 1e-8,
  "absolute_tolerance": 1e-8, "relative_tolerance": 1e-6
}
```

Each observation is a `{timestamps_min, values}` series of at least three points. The fit minimises
the negative log-likelihood of normal errors, `n·ln σ + Σ r² / 2σ²` summed over the observations,
with Nelder-Mead from `starts` points of a Latin hypercube over the bounds. `seed` fixes those
points: the same measurements always give the same parameters. The starts are spread over the
available processors, and `simulation.max_wall_ms` bounds the whole search. A fit uses an explicit
solver, so it is meant for small models that are not stiff. The declared outputs are then read
from a run with the fitted values, at the simulation's own tolerances.

A `fit` cannot be combined with a `schedule` or with `derived` values: they would not be applied to
the candidates.

**Two more output kinds.** `"fitted"` is the object of fitted parameters by name. `"finding"` says
whether something holds, with the numbers behind it:

```jsonc
{ "name": "dx_igt", "kind": "finding", "ontology_term_code": "9414007",
  "label": "Impaired Glucose Tolerance",
  "present": "maximum('[Gpl]') >= 7.8 and maximum('[Gpl]') < 11.1",
  "evidence": "peak_glucose={maximum('[Gpl]'):2} mmol/L" }       // {expression:decimals}
```

It becomes `{ontology_term_code, name, present, evidence}`. With `message` in place of `evidence`,
the text is empty when the finding does not hold.

**Inputs.** A number in a dotted path names a list item, counted from 0 (`"14749-6.values.0"`), and
`fallback_inputs` lists other places to look when `input` is absent.

---

## 4. Storage

`executable_version` gains four columns (migration `V2__executable_formats.sql`):

| column | type | meaning |
|---|---|---|
| `format` | `varchar(32) NOT NULL DEFAULT 'docker'` | `docker` \| `sbml` |
| `artifact` | `jsonb` | the format-specific spec minus the document (simulation, parameters, outputs, provenance…) |
| `artifact_document` | `text` | the SBML XML itself |
| `artifact_checksum` | `varchar(128)` | `sha256:…` of `artifact_document`, computed on upload |

`image_uri` becomes **nullable**, with a check constraint that keeps the two formats honest:

```sql
CHECK ( (format = 'docker' AND image_uri IS NOT NULL)
     OR (format <> 'docker' AND artifact_document IS NOT NULL) )
```

The document lives in the database rather than in a registry on purpose: it is small
(10 kB – 2 MB), it must be versioned exactly like the rest of the executable version, and it
has to be reachable by every runner replica without a shared volume. The checksum is the
runner's cache key, so a changed document can never be served from a stale cache.

`executable_manager.get_executable` answers with the document inlined:

```jsonc
{
  "executable_id": "icg-liver-function",
  "executable": {
    "format": "sbml",
    "image_uri": null,
    "execution_command": [],
    "env_vars": null,
    "sbml": { "document": "<?xml …", "checksum": "sha256:…", "simulation": {…},
              "parameters": [...], "outputs": [...], "provenance": {…} }
  },
  "definitions": [...]
}
```

Docker executables keep answering exactly as before, with `"format": "docker"` added.

---

## 5. Execution

`executable_runners` dispatches on `executable.format`:

```
handle_model_runner_request
  ├─ format == "docker" → docker_utils._run_container(image_uri, cmd, env, inputs)
  └─ format == "sbml"   → sbml_utils.run_sbml(spec, inputs)
```

`run_sbml`:

1. **Resolve** the parameters and the `derived` formulas. This touches no model and comes
   first, because *which* cached instance serves the run cheapest is a question about the
   resolved `apply: "initial"` vector.
2. **Cache lookup** on `(executable_id, artifact_checksum)` in a per-process LRU
   (`SBML_CACHE_SIZE`, default 8 **documents**). A hit skips compilation entirely. Each cached
   document holds up to `SBML_INIT_VARIANTS` compiled instances (default 2), one per resolved
   initial vector it has been asked for; the instance already in this run's initial state is
   chosen, so the run performs no `init(…)` write at all (§3.3). The upper bound on compiled
   instances per replica is therefore `SBML_CACHE_SIZE × SBML_INIT_VARIANTS`, and only
   documents with `apply: "initial"` parameters ever exceed one.
3. **Compile** on a miss: `RoadRunner(document)` — the LLVM JIT pass, 80 ms – 1 s.
4. **Bind**: `resetAll()` → the `apply: "initial"` targets whose initial value differs, as
   initial values → re-initialise → the `direct` targets and the `derived` formulas as current
   values (§3.3, the order matters, and so does the skip).
5. **Integrate** over `[start, end]` with `steps + 1` points, under `max_wall_ms`.
6. **Read** the declared selections; build series and evaluate scalar `expr`s.

A compiled model is **not** shared between threads; the cache is per process and guarded, and
each runner replica keeps its own. The run lock is held from step 2, not from step 4: choosing
an instance *reads* each candidate's initial values, and an instance another run is integrating
must not be read from under it.

### 5.1 `stage_timings`

Both formats report the same de-lumping of `execution_ms`, so the benchmark harness can put
them side by side. For `sbml`, the "deployment" stages are the document fetch and the compile:

| key | docker | sbml |
|---|---|---|
| `image_check_ms` | local image lookup | — (0) |
| `image_pull_ms` | registry pull | — (0) |
| `artifact_fetch_ms` | — | document fetched from `executable_manager` (part of the RPC) |
| `compile_ms` | — | RoadRunner JIT compile; **0 on a cache hit** |
| `create_ms` | container create | 0 |
| `start_ms` | container start | 0 |
| `io_put_ms` | tar in | parameter binding |
| `exec_ms` | container wall time | integration only |
| `io_get_ms` | tar out | selection read + scalar evaluation |
| `cache_hit` | — | `1` the document was cached, `0` cold. `compile_ms` can be non-zero with `cache_hit: 1`: a cached document that is asked for an initial vector none of its instances holds compiles a new variant instance (§3.3) |
| `init_writes` | — | `init(…)` writes this run performed — each one an LLVM re-JIT, so this is the number to look at when a warm run is slow |
| `init_writes_skipped` | — | declared `apply: "initial"` targets the model already held |
| `format` | `"docker"` | `"sbml"` |

---

## 6. The interface the Rust re-implementation must honour

The Rust port (thread *Rewrite microservices in Rust*) owns the services; this document owns
the format. The contract between them is deliberately narrow:

1. **Dispatch point.** One function per format, selected by `executable.format`, behind one
   signature: `(spec, inputs) -> (outputs: Map<String, Json>, stage_timings: Map<String, i64>)`.
   Adding a third format must not touch the queue, the orchestrator, or the DB schema again.
2. **The document is data, not code.** It is fetched over the existing `executable.manager.request`
   RPC and keyed by `artifact_checksum`. A Rust runner needs no registry, no volume, no filesystem.
3. **A compiled-model cache is part of the format, not an optimisation.** Any implementation
   must cache by `(executable_id, artifact_checksum)` and report `cache_hit` + `compile_ms`.
3b. **Initial-value binding is the format's expensive step, and the port's main design
   decision.** This is the finding the benchmark produced, and it is worth stating in the terms
   the port needs rather than as a timing: in libroadrunner 2.12,
   `setValue("init(X)", v)` is **one full model regeneration — a libSBML re-read plus an LLVM
   re-JIT of the whole document — per write, whatever value is written**. It is not a store
   into a vector; it is a recompile, and the debug log says so. At 2 s per write on a 2.7 MB
   PBPK document against a 5.7 ms integration, a manifest's `apply: "initial"` count is its
   dominant cost. Three things follow for the port:
   * **Whatever simulator the port uses, initial values must be *data*, not compile-time
     constants.** If the port links libroadrunner through its C API it inherits the
     regeneration and must inherit the Python runner's two defences with it — skip a write the
     model already satisfies (exact comparison), and keep one compiled instance per resolved
     initial vector (`SBML_INIT_VARIANTS`). If the port implements SBML → ODE natively, the
     lesson is to **not** repeat roadrunner's choice: generate `evaluateInitialConditions` over
     an initial-value array the caller can overwrite, and re-evaluating the initial assignments
     then costs an arithmetic pass over the assignment graph (microseconds here: 328 initial
     assignments on glimepiride) rather than a re-JIT. A native port that gets this right makes
     this whole section moot and turns every packaged model into a 1–6 ms run.
   * **Batching does not exist and must not be assumed.** N targets cost N regenerations even
     though only the last one's resulting state matters. There is no deferred-regeneration flag
     in 2.12's Python or C API for an initial-value write; `MUTABLE_INITIAL_CONDITIONS`,
     `VALIDATION_IN_REGENERATION`, the JIT optimisation level, JIT threads, the MCJIT backend
     and the LLVM symbol cache were all measured and none of them helps.
   * **Report `init_writes`.** A warm sbml run that is slow is a run that wrote an initial
     value, and the stage key says so without a profiler.
4. **Expression evaluation is sandboxed by construction** — a fixed helper set over the result
   matrix, no general evaluation. In Rust this is a small expression parser, not a scripting
   engine; the helper names and semantics above are the spec, `loglinear_slope` /
   `loglinear_intercept` / `log` / `log10` included. The first argument of a selection helper
   must be a string literal in any implementation: it is what tells the runner which columns to
   ask the integrator for, before it integrates.
4b. **The binding order of §3.3 is part of the contract.** `resetAll()` → `apply: "initial"`
   targets as initial values → re-initialise → `direct` and `derived` as current values →
   integrate. An implementation that writes an initial-assignment target as a current value
   produces finite, plausible, *wrong* numbers for every PBPK model in
   `hdt-test-models/sbml_models/` — body weight stops doing anything at all — and the reference
   fixtures will catch it, because they were generated with the order above. An implementation
   that keeps compiled instances must also make a warm run indistinguishable from a cold one:
   writing an initial value changes the state a later `resetAll()` returns to. The *skip* of
   §3.3 is equally part of the contract and equally testable: a run whose declared initial
   vector the instance already holds must perform no write, and must return exactly — not
   approximately — what the run that wrote it returned.
5. **Rust-side simulator.** `libroadrunner` is a C++ library with a Python wrapper; from Rust,
   either link it through its C API, or implement the SBML → ODE path natively (parse with a
   Rust SBML parser, integrate with CVODE bindings). Either is acceptable **as long as the
   outputs for the reference models in `hdt-test-models/sbml_models/` match the Python runner
   within the tolerances in that repo's `reference/` fixtures** — those fixtures exist to make
   the port verifiable rather than argued about. The Python runner is held to them by
   `code/tests/test_sbml_reference_fixtures.py`, skipped unless `HDT_SBML_MODELS` points at a
   checkout of `hdt-test-models/sbml_models`; the Rust port wants the same test over the same
   files. The two implementations currently agree on all 34 cases of the five models to within
   ~2 · 10⁻¹⁶ relative — machine precision, four to twelve orders inside the fixtures' own
   tolerances.
6. **Formats are not mutually exclusive in a workflow.** The Rust runner must be able to run a
   Docker step and an SBML step in the same service, in the same process lifetime.

---

### 6.1 What the Rust port did with it

Implemented in `code/rust/crates/sbml` (and dispatched from `executable_runners/src/sbml.rs`) as a
**native SBML → ODE engine**, not a binding to libroadrunner: the PyPI wheel ships no headers and
the project's release archives are not reachable from the build environment, so linking the C API
was not an option here. The document is parsed with `roxmltree`, compiled into a flat value vector
with a dependency-ordered plan over it, and integrated with `diffsol`'s BDF solver over a sparse
Jacobian.

What that says about this specification, now that it has a second implementation:

* **§3b is confirmed, and taking its advice is what the port is worth.** Initial values are data
  here: writing one and re-evaluating the initial assignments is an arithmetic pass, microseconds
  on all five documents, against 59 ms – 2 s for one `init(…)` write through roadrunner. So the
  port needs neither `SBML_INIT_VARIANTS` nor one instance per patient — one compiled document per
  `(executable_id, artifact_checksum)` is enough, and `init_writes` stops being the number that
  explains a slow warm run. Compiling is 20–50× cheaper too (1,461 ms → 29 ms on glimepiride).
* **The binding order and the skip are exactly as load-bearing as §4b says.** Both were caught by
  the fixtures during the port: writing a patient constant before re-initialising silently answered
  for the document's default patient, and an engine that re-evaluates the rules only on `reset`
  loses a direct write that follows it.
* **Integration is the one place the native path loses**, by two to three times on the stiff PBPK
  models (7 ms → 15–22 ms), because the Jacobian is approximated by finite differences. An
  analytic Jacobian over the compiled expression graph is the obvious next step.
* **The fixtures did their job, and one of them had to move.** `pravastatin-pbpk`'s outputs span
  six orders of magnitude; at the `1e-10` absolute tolerance it declared, the *reference values
  themselves* at the last output points carried more error than the fixtures' 1e-4 relative band
  allows there, so no second implementation could have matched them. The model now declares
  `1e-12`/`1e-10` and its fixture was regenerated (`hdt-test-models`, branch
  `claude/project-thread-oegmdn`). Both runners match it. A packaged model wants its
  `absolute_tolerance` set from the smallest value its outputs reach, not the largest.

---

## 7. Deliberately out of scope (for now)

* **Series-valued driving inputs** (feeding a CGM trace into a model as a time-varying
  assignment). The hepatic glucose model wants exactly this; it needs an `assignments` block
  and events, and it is the obvious next increment.
* **Parameter estimation on the Python services.** The Rust runner fits (§3.5); on Python that
  stays with the Docker estimators. A fitted parameter bundle is an ordinary input either way.
* **SED-ML / COMBINE archives.** The `simulation` block is a deliberate minimal subset. An
  `.omex` importer could generate this manifest.
* **Stochastic simulation.** `integrator: "gillespie"` is accepted and recorded but the Python
  runner currently always integrates deterministically.
* **Monte-Carlo over the models' shipped `distrib` uncertainties.** Cheap on a warm cache
  (tens of ms per patient) and the natural home of real uncertainty quantification in VVUQ.

---

## 8. Licensing of model documents

An SBML executable *contains* its model, so the licence of the document travels with the
platform. Every third-party SBML manifest **must** carry `provenance` with `license`,
`attribution` and the source commit, and the uploader rejects a `format: "sbml"` manifest whose
provenance lacks a licence.

The König model family is **CC BY-SA 4.0** for the model files (MIT for his code). ShareAlike is
copyleft on the artefact: the document keeps its `<notes>` block, attribution is preserved in
`provenance`, and any re-encoding of a model (into JSON, or into generated Rust) is a derivative
that inherits CC BY-SA 4.0. The platform's own engine code is unaffected because models stay
separate artefacts — which is another reason the document is stored as a document and never
compiled into a binary.
