# Executable formats — the `docker` format and the `sbml` format

**Status:** specification + implemented in `code/executable_runners` (Python).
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
expressed as SBML (the EDES Julia estimator with its optimiser, anything with a fit loop, any
non-ODE code) stays a Docker executable. The two formats coexist behind one contract.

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

Values are **numbers**. A series-valued input is not a parameter; a model that needs a driving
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
2. every `apply: "initial"` target, written as the *initial* value
   (`setValue("init(BW)", …)` in libroadrunner 2.12, which recomputes the dependent initial
   assignments on the write);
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
  attribute access.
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

1. **Cache lookup** on `(executable_id, artifact_checksum)` in a per-process LRU
   (`SBML_CACHE_SIZE`, default 8). A hit skips compilation entirely.
2. **Compile** on a miss: `RoadRunner(document)` — the LLVM JIT pass, 80 ms – 1 s.
3. **Bind**: `resetAll()` → the `apply: "initial"` targets as initial values → re-initialise →
   the `direct` targets and the `derived` formulas as current values (§3.3, the order matters).
4. **Integrate** over `[start, end]` with `steps + 1` points, under `max_wall_ms`.
5. **Read** the declared selections; build series and evaluate scalar `expr`s.

A compiled model is **not** shared between threads; the cache is per process and guarded, and
each runner replica keeps its own.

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
| `cache_hit` | — | `1` warm, `0` cold |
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
   writing an initial value changes the state a later `resetAll()` returns to.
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

## 7. Deliberately out of scope (for now)

* **Series-valued driving inputs** (feeding a CGM trace into a model as a time-varying
  assignment). The hepatic glucose model wants exactly this; it needs an `assignments` block
  and events, and it is the obvious next increment.
* **Parameter estimation.** SBML executables *simulate*; fitting stays with the Docker
  estimators. A fitted parameter bundle is an ordinary input.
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
