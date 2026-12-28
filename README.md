# HDT Platform

The **Human Digital Twin (HDT)** platform: a model-agnostic, ontology-driven system for
running personalized physiological simulations over a microservice architecture. It fits
and forecasts a person's glucose/insulin dynamics (the **EDES** engine) and cardiorespiratory
state, scores competing forecasting methods against measured data (the **VVUQ tournament**),
and drives dashboards + nudges — all without hard-coding any single model. New measurement
types, models, visualizations, and nudges are added through **ontology terms + manifests**,
not platform code (see [`demo/WALKTHROUGH.md`](demo/WALKTHROUGH.md)).

Everything is orchestrated by one script, [`start_demo.sh`](#start_demosh--platform-bootstrap),
which builds the images, brings the stack up, seeds a demo user, and fires the tournaments.

**▶ [Video walkthrough of the system](#video-walkthrough)** — start here.

---

## Contents

- [Video walkthrough](#video-walkthrough)
- [Prerequisites](#prerequisites)
- [Quickstart](#quickstart)
- [Repository layout](#repository-layout)
- [Tools reference](#tools-reference) — concrete CLI for every runnable tool
  - [`start_demo.sh`](#start_demosh--platform-bootstrap)
  - [`feed_cgm.py`](#feed_cgmpy--data--load-generator)
  - [`datasets/build_cgmacros_profiles.py`](#datasetsbuild_cgmacros_profilespy--real-patient-profile-builder)
  - [`upload_dashboards.py`](#upload_dashboardspy--dashboard-uploader)
  - [EDES Julia runner](#edes-julia-runner--edes_universal_runnerjl)
  - [`benchmarks/`](#benchmarks--scaleload-test-harness)
  - [`code/ui-tests/`](#code-ui-tests--frontend-smoke-tests)
- [Platform services](#platform-services)
- [Configuration (`code/.env`)](#configuration-codeenv)
- [Verifying it works](#verifying-it-works)

---

## Video walkthrough

A recorded tour of the platform — what the Human Digital Twin is, how the ontology-driven
architecture hangs together, and what the running system looks like end to end.

<a href="https://youtu.be/JdgsxKATvrw">
  <img src="https://img.youtube.com/vi/JdgsxKATvrw/maxresdefault.jpg"
       alt="Watch the HDT Platform walkthrough on YouTube" width="640">
</a>

Watch this first if you are new to the project; the sections below are the reference you need
once you start running it yourself.

---

## Prerequisites

| Tool | Needed for | Notes |
|------|-----------|-------|
| **Docker** (Compose v2) | everything | `docker compose version` must work |
| **curl** | `start_demo.sh` API calls | |
| **Bash** | `start_demo.sh` | Git Bash on Windows is fine |
| **python3** | Phase 9 tournament seed, all `*.py` tools | pure stdlib — **no pip needed** for `feed_cgm.py` |
| **node** | Phase 0 design-system sync | vendors `code/shared-ui/` into each frontend build |
| **julia** | running EDES models directly (not needed for the Docker demo) | optional |

`start_demo.sh` degrades gracefully: no `node` → frontends use the committed design copy;
no `python3` → the tournament seed is skipped (platform still boots, calibration-only).

---

## Quickstart

```bash
cp code/.env.example code/.env      # first run only — see “Configuration” below
./start_demo.sh --clean             # build everything, wipe+seed the DB, fire tournaments
```

When it prints `Platform is ready!`:

| Surface | URL |
|---------|-----|
| User UI | http://localhost:5173 |
| Management UI | http://localhost:5174 |
| User API | http://localhost:18000 |
| Management API | http://localhost:18001 |
| RabbitMQ dashboard | http://localhost:15672 |
| Model registry catalog | http://localhost:8005/v2/_catalog |

Tear down with `docker compose -f code/docker-compose.yml down` (add `-v` to also drop volumes).

---

## Repository layout

```
code/           # Platform microservices, both React frontends, DB migrations, shared libs
services/       # Model services (built into Docker images):
                #   edes_service/          Julia glucose/insulin engine (9 images)
                #                          and the same models as SBML (sbml/)
                #   test_service/          4 cardiorespiratory models
                #   baseline_service/      naive baseline predictor (tournament control)
                #   flat_baseline_service/ flat baseline predictor
ontologies/     # SOSA-hub ontology — foundation/ (UCUM/QUDT/SAREF/SOSA/LOINC/SNOMED) + domain/
documentation/  # Architecture & requirements (v4/ is the current source of truth)
datasets/       # Reference datasets, research notes, build_cgmacros_profiles.py
profiles/       # Generated patient profiles fed to the demo/benchmarks
demo/           # Low-code end-to-end walkthrough (a brand-new "caffeine" measurement)
benchmarks/     # Scale/load-test harness + captured results
start_demo.sh   feed_cgm.py   upload_dashboards.py     # top-level run scripts
```

---

## Tools reference

### `start_demo.sh` — platform bootstrap

The single entry point. Runs 10 phases end-to-end.

```bash
./start_demo.sh [OPTIONS]
```

| Flag | Effect |
|------|--------|
| `--clean` | Drop + re-migrate + re-seed the DB; purge live RabbitMQ queues so no stale messages survive |
| `--no-build` | Skip all Docker builds (use cached images) |
| `--skip-push` | Skip pushing model images to the local registry (they must already be there) |
| `--skip-edes` | Skip build + push of the EDES images (`--rust` needs none: it runs EDES as SBML) |
| `--skip-tm` | Skip build + push of the `test_service` images |
| `--rust` | Run the platform services from [`code/rust`](code/rust/README.md) instead of the Python ones |

**Environment knobs** (via `code/.env` or the shell):
`REGISTRY_PORT` (default 8005), `EXECUTABLE_TAG` (default 1.0.0),
`RUNNER_REPLICAS` / `ORCH_REPLICAS` (scale the executable_runners / orchestrators),
`RABBITMQ_USER`/`RABBITMQ_PASS`, `DB_NAME`/`DB_USER`/`DB_PASS`.

**The 10 phases:** `0` sync design system → `1` DB + registry up → `2` build all images →
`3` start platform stack → `4` push model images → `5` wait for API health →
`6` upload ontologies + manifests → `7` enroll `user-001` → `8` upload dashboards →
`9` fire sample runs + seed a synthetic day so **both VVUQ tournaments score**.

```bash
./start_demo.sh --clean                 # full cold build + seed (first run)
./start_demo.sh --no-build              # restart from cached images
RUNNER_REPLICAS=6 ORCH_REPLICAS=3 ./start_demo.sh --clean   # scaled stack
```

### `feed_cgm.py` — data / load generator

Pushes a whole day's workload into the User API (`enroll → calibration panel → CGM batches →
meals`) as fast as possible. Pure stdlib (urllib + threads). Run **after** the platform is up.
Two data sources with the same normalized shape: a formula-generated **synthetic** day
(default, calibrates via a 7-point OGTT panel → fires ogtt3 + ogtt4) or a **real** profile
(`--profile`/`--cohort`, calibrates via the CGM panel → fires edes-cgm).

```bash
python feed_cgm.py [OPTIONS]
```

| Flag | Default | Purpose |
|------|---------|---------|
| `--base-url` | `http://localhost:18000` | User API target |
| `--user` | `user-001` | user id (with `--users>1`, distinct ids are derived) |
| `--date` | `2026-06-16` | synthetic only: day to stamp (`YYYY-MM-DD`) |
| `--profile PATH` | — | replay one real profile JSON (skips synthetic) |
| `--cohort DIR` | — | load every profile JSON in a directory |
| `--users N` | `1` | virtual copies **per** profile — the scale knob |
| `--concurrency N` | `16` | max virtual users firing at once (thread pool) |
| `--interval S` | `0.0` | seconds between a user's CGM batches (0 = flat out) |
| `--batch-min N` | `60` | CGM minutes per batch |
| `--no-seed` | off | skip enroll+calibration+meals; only stream CGM |
| `--stream-only` | off | skip enroll+calibration (already done by `start_demo`); wait for params, then stream meals + CGM + insulin → accumulate → both tournaments |
| `--no-await-calibration` | off | pure fire-hose: don't wait for params (no predictions/VVUQ; throughput tests only) |
| `--calibration-timeout S` | `90.0` | max wait for calibration params per user |
| `--verbose` | off | print every HTTP error |

```bash
python feed_cgm.py                                   # 1 synthetic user
python feed_cgm.py --users 20 --concurrency 16       # 20 virtual users (load)
python feed_cgm.py --cohort profiles/ --users 5      # replay the CGMacros cohort ×5
python feed_cgm.py --profile profiles/cgmacros_user-002.json
python feed_cgm.py --date 2026-06-17 --no-seed       # add a second measured day
```

### `datasets/build_cgmacros_profiles.py` — real patient-profile builder

Turns the open **CGMacros** T2D dataset into normalized HDT patient profiles
(`profiles/cgmacros_user-00N.json`) that `feed_cgm.py` can replay. **Run from the repo root**
(paths are relative to the working directory).

```bash
python datasets/build_cgmacros_profiles.py [OPTIONS]
```

| Flag | Default | Purpose |
|------|---------|---------|
| `--data DIR` | `datasets/cgmacros` | extracted CGMacros root |
| `--out DIR` | `profiles` | output directory for profile JSONs |
| `--n-users N` | `5` | number of subjects to build |
| `--n-days N` | `3` | days per subject |
| `--start-index N` | `2` | first subject index (user-00N numbering) |

The dataset itself (627 MB, CC-BY-NC-SA) is **not committed** — download it into
`datasets/cgmacros/` from https://physionet.org/content/cgmacros/1.0.0/
(`CGMacros_dateshifted365.zip`). Units are converted to platform units (mmol/L, kg, mU/L);
carbs are mapped naively (glucose 1:1).

```bash
python datasets/build_cgmacros_profiles.py                        # → profiles/ ×5, 3 days each
python datasets/build_cgmacros_profiles.py --n-users 3 --n-days 5
```

### `upload_dashboards.py` — dashboard uploader

Uploads dashboard definitions (widgets + term bindings) to the Management API. Idempotent —
skips a dashboard if one with the same name already exists for the service. Called
automatically in `start_demo.sh` Phase 8; run standalone to add or update a dashboard.

```bash
python upload_dashboards.py <mgmt_api_url> <dashboard.json> [dashboard2.json ...]

python upload_dashboards.py http://localhost:18001 \
    services/edes_service/workflow/dashboard_cgm_calibration.json
```

Each JSON has `{ service_id, name, widgets: [{ title, component_key, layout_config,
display_config, bindings: [{ term_code, term_system }] }] }`.

### EDES Julia runner — `edes_universal_runner.jl`

Runs the glucose/insulin engine directly (outside Docker) for development. Scenarios:
`cgm` (CGM stream fit), `ogtt3` / `ogtt4` (3- / 4-point OGTT).

```bash
cd services/edes_service
julia edes_universal_runner.jl -scenario cgm   -data testinput/test_data_cgm.json   -json out.json
julia edes_universal_runner.jl -scenario ogtt3 -data testinput/test_data_ogtt3.json -json out.json
```

| Flag | Purpose |
|------|---------|
| `-scenario NAME` | `cgm` \| `ogtt3` \| `ogtt4` (default `cgm`) |
| `-mode MODE` | `estimate` (fit params), `predict` (single-meal 240-min forecast), `cumulative` (day-long meal-stacking carry-over solve — the *accumulate* step that feeds the tournament) |
| `-data FILE` | input JSON (estimate mode) |
| `-resolution MIN` | output step, cumulative mode (default 5) |
| `-horizon MIN` | simulation horizon, cumulative mode |
| `-json [file]` | save JSON output |
| `-image [file]` | save a figure PNG |

Unit tests: `cd services/edes_service && julia --project=. test/runtests.jl`.

### `benchmarks/` — scale/load test harness

Measures throughput, latency, and per-operation cost across replica counts. See
[`benchmarks/RESULTS_GUIDE.md`](benchmarks/RESULTS_GUIDE.md); captured runs are in
`benchmarks/results/`.

- **`run_scale_matrix.py`** — the whole system-performance test end to end: for each cell
  (replica count × offered load) it rewrites `code/.env`, re-runs `./start_demo.sh --clean`
  at that scale, drives load, and collects metrics.
  ```bash
  python benchmarks/run_scale_matrix.py --runners 1,2,3,6 --orchestrators 3 --users 20
  ```
- **`closed_loop_load.py`** — bounded closed-loop load for **one** cell (keeps ~N in-flight
  workflows per runner rather than a fixed rate). `--label` and `--runners` are required.
  ```bash
  python benchmarks/closed_loop_load.py --label R6_O3_CL --runners 6 --per-runner-cap 2
  ```
- **`collect_perf.py`** — samples one cell's metrics (resources + DB per-op) from the
  Management API.
  ```bash
  python benchmarks/collect_perf.py --label R6_O3_U20 --duration 60 --once
  ```
- **`viz.py` / `visualize_results.ipynb`** — render the comparison plots.
- **`rust_port/`** — compares the Rust services with the Python ones: same answers, behaviour under failure, speed.

### `code/ui-tests/` — frontend smoke tests

Playwright tests that load every route in both frontends and assert each renders with no
uncaught exceptions.

```bash
cd code/ui-tests
npm install
npm test           # or: npm run test:headed / npm run report
```

---

## Platform services

Started by `code/docker-compose.yml`; with `docker-compose.rust.yml` added, the backend services are the Rust
ones in [`code/rust`](code/rust/README.md). Profiles: `storage` (DB + registry), `default` (all
services), `migrate` / `seed` / `clean` (DB lifecycle).

| Service | Port | Role |
|---------|------|------|
| `management_api` | 18001 | Admin REST API (executables, services, ontologies, dashboards, system-performance) |
| `user_api` | 18000 | User REST API (enroll, run, observations, results) |
| `management_ui` | 5174 | React (Vite) management UI — **blue** theme |
| `user_ui` | 5173 | React (Vite) user UI — **green** theme |
| `orchestrator` | — | Runs CWL workflows via RabbitMQ |
| `executable_runners` | — | Pull model images from the registry and execute them |
| `executable_manager` | — | Executable metadata in the DB |
| `ontology_manager` | — | Ontology CRUD |
| `nudger` | — | Health nudges (ENGAGE framework) |
| `user_data_manager` / `management_data_manager` | — | User / admin data CRUD |
| `user_data_ingress` | — | Telemetry stream stub (live data enters via `user_api`) |
| `hdt_db` | 5432 | PostgreSQL — one instance, 6 schemas (ontology, model, user_data, execution, viz, management) |
| `executable_registry` | 8005 | Local Docker registry the runners pull model images from |
| `rabbitmq` | 5672 / 15672 | Message bus + management dashboard |

**Model images built by `start_demo.sh`:** 9 EDES (`edes-{cgm,ogtt3,ogtt4}-{estimator,predictor,cumulative}`,
not with `--rust`),
2 baseline, 1 flat-baseline, 4 cardiorespiratory (`input-validator`, `lung-function-model`,
`blood-analysis-model`, `heavy-respiratory-model`), and `demo-caffeine`.

---

## Configuration (`code/.env`)

Copy `code/.env.example` → `code/.env`. Compose supplies a default for every variable, but the
`.env` file is what keeps the **registry port** consistent: `start_demo.sh` pushes to
`localhost:8005`, while compose defaults the registry to `5000` — so set `REGISTRY_PORT=8005`
in `.env`. Other keys: `RABBITMQ_USER`/`RABBITMQ_PASS`, `DB_NAME`/`DB_USER`/`DB_PASS`,
`EXECUTABLE_TAG`, `VERBOSE_PRODUCE`/`VERBOSE_CONSUME`, `RUNNER_REPLICAS`/`ORCH_REPLICAS`.
(`DOCKER_HOST` is intentionally **not** set here — sourcing it would break the Docker CLI on
Windows/macOS; the container gets it from compose + the socket bind mount.)

---

## Verifying it works

After `Platform is ready!`:

```bash
curl -fs localhost:18001/health && curl -fs localhost:18000/health      # both → 200
curl -fs localhost:8005/v2/_catalog                                     # 17 model images
curl -fs "localhost:18000/user/prediction-terms?user_id=user-001"       # glucose + insulin terms
curl -fs "localhost:18000/user/prediction-tournament?user_id=user-001"  # ranked standings
curl -fs "localhost:18000/user/prediction-vs-measured?user_id=user-001&day=<day>"
curl -fs localhost:18001/system-performance                             # orchestrators/runners live
```

A healthy run scores **two** tournaments — glucose (`baseline`/`edes-cgm`/`ogtt3`/`ogtt4`/`flat-baseline`)
and insulin (`edes-cgm`/`ogtt3`/`ogtt4`) — and shows all workflows `COMPLETE` with `0` failed on
`/system-performance`.

---

> **Research software — not medical advice.** This platform simulates physiological dynamics
> for research and demonstration. Its outputs are model estimates, not clinical guidance, and
> must not be used to make treatment or medication decisions.
