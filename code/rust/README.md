# Platform services in Rust

All ten backend services, ported from the Python ones in the sibling directories. Queue names,
message shapes, the HTTP APIs and the database schema are the same, so the two UIs, the model
containers, the migrations and any remaining Python service work with them unchanged.

```bash
./start_demo.sh --rust --clean                    # the whole demo on these services
cd code && docker compose -f docker-compose.yml -f docker-compose.rust.yml --profile default up -d --build
```

Leave out `--rust` (or the second `-f`) to go back to Python. The data stays as it is.

## Layout

| Crate | |
|---|---|
| `shared` | RabbitMQ bus with the permissions of `../shared/registry.yaml`, Postgres pool, HTTP helpers, VVUQ scoring |
| the other ten | one binary each, named after the service |

`cargo test` and `cargo clippy --all-targets` need no database or broker.

`Runtimes` in `executable_runners/src/main.rs` picks how to run a model by the `format` of the executable:
a Docker image, or an SBML document run by the `sbml` crate (below). A third format is another field and
match arm there; the workflow engine only sees inputs and outputs.

## Speed

Measured by `benchmarks/rust_port/bench.py` on a 4-core machine that also ran the database, the broker and the
load generator, with one process per service.

| | Python | Rust | |
|---|---:|---:|---:|
| `GET /users`, 32 clients, requests/s | 352 | 5,004 | 14× |
| `GET /user/data` | 214 | 2,160 | 10× |
| `GET /user/runs` | 29 | 252 | 9× |
| `GET /service/{id}/dashboards` | 84 | 1,195 | 14× |
| `GET /user/prediction-tournament` | 124 | 3,879 | 31× |
| `GET /ontology/graph` | 54 | 426 | 8× |
| `POST /user/data` | 32 | 957 | 30× |
| the same calls from a single client, median | | | 3× to 8× |
| CGM upload that rescores the predictions, median | 636 ms | 65 ms | 10× |
| Workflows/s, 3 steps, when models take no time | 9.4 | 67.8 | 7× |
| Memory of all services after start | 427 MB | 50 MB | 8.5× |
| One cardiorespiratory workflow with its real containers | 1.29 s | 1.01 s | 1.3× |
| Ten of those at once, two runners | 7.5 s | 5.8 s | 1.3× |

The last two rows are mostly Docker starting and stopping model containers, which is the same work in either
language. Elsewhere the gain is not only the language: messages are handled concurrently, rows are written in
batches and slow queries were rewritten.

## SBML models

The second executable format ([`documentation/v4/executable-formats.md`](../../documentation/v4/executable-formats.md))
stores a model as an SBML document instead of an image, and runs it in the service's own process.
The `sbml` crate is that runner, and it does not call libroadrunner: it parses the document
(`parse.rs`), compiles the species, compartments, parameters, rules and reaction fluxes into one
flat value vector with a dependency-ordered plan over it (`model.rs`), and integrates with
[diffsol](https://crates.io/crates/diffsol)'s BDF solver over a sparse Jacobian (`instance.rs`).
`fit.rs` estimates parameters from measurements, with diffsol's explicit solver.
`run.rs` is the format's own contract — parameter resolution, the §3.3 binding order, the output
expressions — and `cache.rs` keeps compiled documents per process, keyed by
`(executable_id, artifact_checksum)`, `SBML_CACHE_SIZE` of them (default 8).

The point of the native path is the *initial-value* write, which the format's §3.3 calls its
expensive step: in libroadrunner each one is a full LLVM re-JIT (59 ms – 2 s on these documents),
which is why the Python runner has to keep an instance per patient. Here an initial value is data:
writing one and re-running the initial assignments is an arithmetic pass over the plan, so one
instance per document is enough and a patient change costs microseconds.

Verified against the same 34 reference cases of the five packaged models that the Python runner is
held to, through the whole stack — upload, workflow request, queue, runner, stored result:

```bash
HDT_SBML_MODELS=../hdt-test-models/sbml_models cargo test -p hdt-sbml -- --nocapture   # the engine alone
python benchmarks/rust_port/sbml_e2e.py ../hdt-test-models/sbml_models  # through the services
```

All 4,965 checks are inside the fixtures' tolerances, the worst at 0.56 of what a fixture allows.

| per run, warm cache | Python (libroadrunner) | Rust (this engine) |
|---|---:|---:|
| compile, `icg-liver-function` | 61 ms | 1 ms |
| compile, `glimepiride-pbpk` (2.7 MB, 328 initial assignments) | 1,461 ms | 29 ms |
| integration, `icg-liver-function` | 3 ms | 1 ms |
| integration, `pravastatin-pbpk` | 7 ms | 15 ms |
| integration, `glimepiride-pbpk` | 7 ms | 22 ms |
| an initial-value write | 59 ms – 2 s | µs |
| a whole workflow request, median | 183–246 ms | 103–116 ms |

The integration itself is **slower than CVODE on the stiff PBPK models** — two to three times —
because the Jacobian is approximated by finite differences rather than differentiated
symbolically; that is the next thing to do if these models become the bottleneck. It is bought
back by everything around it, so a cold run of the largest model is 1.5 s in Python and 50 ms
here, and the services' own overhead is what the end-to-end row shows.

Differences from the Python runner worth knowing:

- The document is parsed strictly. Function definitions, events, constraints, algebraic rules,
  local reaction parameters and `stoichiometryMath` are refused by name at compile time instead of
  being ignored, because a document that quietly loses a rule still integrates and still answers.
- `steady_state` integrates to the window's end and reports that state; roadrunner's steady-state
  solver is a separate Newton solve.
- The NaN handling inside the evaluator is deliberate: comparisons, `piecewise`, `min` and `max`
  propagate NaN, which is what lets the solver discover the Jacobian's sparsity by probing.

## Behaviour under failure

- **Database unreachable**: the message goes back to the queue until it is reachable.
- **Any other error**: one retry, then the message is logged and dropped. It cannot stop the service.
- **Broker connection lost**: the process exits and is started again (`restart: on-failure`).
- **Orchestrator crash**: the state is committed before anything is published. A redelivered message publishes the
  same decision again, and receivers ignore what they already have.
- **One user's messages** are applied in the order they were sent, different users' in parallel. `PREFETCH`
  (default 32) sets how many messages the orchestrator and `user_data_manager` handle at once.

Known gap, in Python too: if `user_data_manager` is killed between storing a request and sending it, the
request completes but an extra one stays `RUNNING`.

## Differences from the Python services

- `DELETE /user/data` with an unknown `loinc_code` deletes nothing. In Python it deletes **all** of the user's measurements.
- Submitting several entries stores all of them or none.
- A workflow condition that cannot be evaluated fails that workflow. In Python it stops the orchestrator.
- A late result no longer advances a workflow that has already failed.
- A model output with `NaN` in it is a run error.
- If storing a food log or panel succeeds but a follow-up fails, the call succeeds and the failure is logged.
- Database errors are returned without SQLAlchemy's wrapping.
- The generated API pages (`/docs`, `/openapi.json`) do not exist.

## Checking against Python

[`benchmarks/rust_port`](../../benchmarks/rust_port) starts either stack from source: `parity.py` records every endpoint's answers and
the resulting database rows and compares two recordings, `resilience.py` crashes things, `bench.py` measures, and
`sbml_e2e.py` runs the packaged SBML models through either stack and checks them against their reference fixtures.
