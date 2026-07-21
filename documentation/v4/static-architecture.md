# Static Architecture (v4)

Class-level view of the **defining abstractions**: the messaging core, the per-service layering
anatomy, the CWL engine, the message contracts, and the frontend visualization system. One grouped
class diagram per subsystem — not an exhaustive class dump. The EDES engine's own Julia module
structure lives with the rest of the EDES material in [edes-architecture.md](edes-architecture.md).

Source: `code/shared/{messaging,orm_models,correlation,api_state,config}.py`, each service's
`code/<service>/{service.py, handlers.py, logic.py, repository.py, routes/*}`,
`code/orchestrator/engine.py`, `code/shared/schemas.py`, `code/user_interface/src/viz/*`,
`code/shared-ui/widgets/*`.

### Notation

All class diagrams below use standard UML relationship arrows. The vocabulary used in this
document:

| Mermaid | UML relationship | Meaning here |
|---------|------------------|--------------|
| `<\|--` | **Inheritance** (generalization) | subclass *is-a* superclass — e.g. each service subclasses `BaseService` |
| `*--` | **Composition** | the part is owned by, and lifecycle-bound to, the whole — e.g. a panel owns the `WidgetBase` instance it renders |
| `o--` | **Aggregation** | the whole references a part that can outlive it (not currently used) |
| `-->` | **Association** | a structural, held reference (a typed field) from one instance to another |
| `..>` | **Dependency** | transient *uses* — calls a function, reads config, raises/handles, or carries a duck-typed dict; no held reference |

Composition vs. dependency is the distinction to watch: a panel **composes** its `WidgetBase`
(filled diamond, `*--`), whereas the renderer merely **depends on** the registry it queries
(`..>`).

---

## 1 · Messaging core — zero-trust RabbitMQ base

Every backend service subclasses `BaseService`. Handlers are tagged with `@produces` /
`@consumes`; at construction `_validate_registry()` checks each tag against `registry.yaml`
and raises `RegistryViolation` *before* connecting — a service that touches an undeclared
queue fails loudly at startup. A dedicated publisher channel (separate from the consume
channel) avoids AMQP heartbeat timeouts while a service is idle. Correlated request/response
RPC uses `request_response()` (blocks on a private exclusive reply queue keyed by
`correlation_id`), answered by the callee's `reply()`.

```mermaid
classDiagram
    class BaseService {
        +SERVICE_NAME
        -_connection
        -_pub_connection
        +run()
        +request_response(request_queue, payload, timeout) dict
        +reply(payload)
        -_validate_registry()
        -_publish(queue, payload)
        -_start_consuming()
    }
    class produces {
        <<decorator>>
        +queue
    }
    class consumes {
        <<decorator>>
        +queue
    }
    class RegistryViolation {
        <<Exception>>
    }
    class registry_yaml {
        <<config>>
        +queues
        +services
    }

    BaseService <|-- UserApiService
    BaseService <|-- UserDataManagerService
    BaseService <|-- OrchestratorService
    BaseService <|-- ExecutableManagerService
    BaseService <|-- OtherServices

    BaseService ..> produces
    BaseService ..> consumes
    BaseService ..> registry_yaml
    BaseService ..> RegistryViolation
```

The five subclass arrows are representative — **every** backend service is a `BaseService`
subclass. The full set, and how each service decomposes internally, is §2.

---

## 2 · Service anatomy — front / handlers / repository

Every backend service decomposes into the same layered file layout: a **front** that gathers the
request, a **handling layer** that executes it, and — when the service owns data — a **repository**
that is the only code touching Postgres.

| Layer | File(s) | Role |
|-------|---------|------|
| **Front** | `service.py` | The `BaseService` subclass (§1). Gathers the request: `@consumes` handler methods for bus workers, a FastAPI app + `routes/` package for the HTTP gateways. Owns every `@produces` reply path, so only the front publishes. |
| **Handlers / logic** | `handlers.py` · `logic.py` | Executes the request. `handlers.py` holds a per-message dispatch class; `logic.py` holds stateless module functions. Small services fold this layer into the front (a dispatch `if/elif` in `service.py`) or into the repository. |
| **Repository** | `repository.py` | `<X>Repository` subclassing the shared `BaseRepository` (`shared/orm_models.py`), constructor-injected with `get_session_factory(get_engine(db_url_from_env()))`. One short-lived session per method (`with self._session() as s`), explicit commit, Postgres-dialect `on_conflict_*` upserts. |

```mermaid
classDiagram
    class BaseService {
        <<shared/messaging.py>>
    }
    class XService {
        <<service.py (front)>>
        +SERVICE_NAME
        +handle_x(msg)
        +produce_x(payload)
    }
    class XHandlers {
        <<handlers.py (transient)>>
        +dispatch(message, payload, corr_id)
        -_handle_verb()
    }
    class logic_py {
        <<logic.py (module functions)>>
        +pure_fn(repo, produce_fn, args)
    }
    class XRepository {
        <<repository.py>>
        +reads_and_upserts()
    }
    class BaseRepository {
        <<shared/orm_models.py>>
        +_session()
    }

    XService --|> BaseService
    XService ..> XHandlers : new per message
    XService ..> logic_py
    XHandlers ..> XRepository : via module global _db
    XHandlers ..> logic_py
    logic_py ..> XRepository : repo passed in
    XRepository --|> BaseRepository
```

The wiring is deliberately flat. `__main__` builds the repository **once** into a module-global
`_db` and starts the service; the service class never holds the repository as an attribute —
handlers reach the global (the unit-test seam: tests monkeypatch `_db`). `handlers.py` classes are
**transient**: the front constructs a fresh instance per message, injecting `_db` plus its own bound
`produce_*` methods, so the reply path is dependency-injected while publishing stays with the front.
`logic.py` functions take the repository and producer callables as **arguments** — dependency
passing, never composition. Only the six repository-bearing services install
`sqlalchemy`/`psycopg2`; the gateways, runners, and ingress stub do not — which is why
`shared/config.py` imports `orm_models` **lazily** inside `db_url_from_env()`: a gateway may import
`shared.config` for `rabbit_creds_from_env()` but must never transitively load the ORM (importing
`orm_models` loads SQLAlchemy eagerly).

| Service | Front — where a request enters | Handlers / logic | Repository |
|---------|-------------------------------|------------------|------------|
| `user_api` | HTTP: `routes/user.py` (27 endpoints) + `routes/executables.py`; bus, replies only: `user.api.response` · `user.executable.response` | `state.py` — the `_sync()` bridge (below) | — (bus RPC to user_data_manager / executable_manager) |
| `management_api` | HTTP: six routers under `routes/`; bus, replies only: five `management.*.response` queues | `messaging_bridge.py` + `state.py` — the `_request()` bridge; manifest pre-validation in `routes/executables.py` | — (bus RPC to the three managers) |
| `user_data_manager` | `@consumes` `user.api.request` (27-verb dispatch) · `user.ingress.stream` · `user.nudger.request` · `executable.orchestrator.step.complete` · `executable.orchestrator.workflow.complete` | `handlers.py` (`UserApiHandlers`) + `logic.py` (trigger engine + VVUQ tournament) | `UserDataRepository` — observations/groups, predictions, enrollments, runs, dashboards |
| `management_data_manager` | `@consumes` `management.api.request` (19-verb dispatch) · `executable.runner.status` (**sole consumer**) | `handlers.py` (`ManagementApiHandlers`); the analytics live in the repository | `ManagementRepository` — run stats, DB-heartbeat liveness (System Performance), dashboards, cohort VVUQ |
| `executable_manager` | `@consumes` `executable.manager.request` (runner RPC, answered via `reply()`) · `user.executable.request` · `management.executable.request` · `management.executable.upload` · `management.service.upload` | `logic.py` (`registry_status()` Docker-registry cross-check); manifest-upsert rules live in the repository | `ExecutableRepository` — executable/version/term, service/version, service_trigger, notifiable |
| `orchestrator` | `@consumes` `executable.orchestrator.pickup` · `executable.runner.results` · `management.orchestrator.request` | `engine.py` — the pure CWL core (§3) | `OrchestratorRepository` — workflow_execution/run, orchestrator_state (§3) |
| `executable_runners` | `@consumes` `executable.runner.request` (competing instances) | `docker_utils.py` — `_run_container()` over the Docker SDK + per-stage timings | — (blocking `request_response()` RPC to executable_manager; its `runner_state` row is written by management_data_manager) |
| `nudger` | `@consumes` `user.nudger.update` (+ `user.nudger.response`, an empty stub) | folded into the repository (`generate_nudges()`, `_condition_met()`) | `NudgerRepository` — notifiable/user_notifiable/nudge (§6) |
| `ontology_manager` | `@consumes` `management.ontology.request` (12-verb dispatch) | dispatch inline in `service.py`; term/relation-resolution rules live in the repository | `OntologyRepository` — ontology, system, term, relation |
| `user_data_ingress` | none — a passive stub: `run()` is overridden to connect and idle; its `@produces user.ingress.stream` is never called | — | — |

`orchestrator` and `executable_runners` set no `container_name`, so N instances compete on their queues
(§3); `user_data_ingress` only reserves the future telemetry-stream entry point — live telemetry
enters via `user_api`.

### The HTTP gateways — same anatomy, with the repository on the far side of the bus

`user_api` and `management_api` are DB-less HTTP→bus bridges, so the three layers rotate: the
**front** is the FastAPI `routes/` package (Pydantic-validated bodies), the **handling layer** is a
sync-over-async bridge, and the **repository lives in another service** — the data manager that
answers the RPC. Each route handler generates a `corr_id`, registers a `threading.Event` in the
shared `CorrelationRegistry` (`shared/correlation.py`), fires the matching `@produces` request with
the `corr_id` embedded in the payload, and blocks ≤ timeout — a timeout surfaces as 504 (user_api)
or the call's error default (management_api), and downstream `{error}` payloads map to
404/409/500. The `BaseService` consumer thread is a second, **reply-only** front: the correlated
`handle_*_response` handlers call `record_and_resolve()`, which appends to the `/responses` debug
ring buffer (`shared/api_state.py`) and resolves the waiting event (the one exception is
management_api's orchestrator-response handler — record-only, since `/orchestrator/request` is
fire-and-forget). This is the async counterpart
of §1's blocking worker-to-worker `request_response()` — a gateway cannot block its consumer
thread, because that same thread must keep draining replies.

```mermaid
classDiagram
    class routes_pkg {
        <<routes/ (HTTP front)>>
        +endpoint_fns()
        +pydantic_bodies
    }
    class bridge_state {
        <<state.py + messaging_bridge.py>>
        +_sync(producer, corr_id, timeout)
        +record_and_resolve(queue, msg)
        -_service_instance
    }
    class CorrelationRegistry {
        <<shared/correlation.py>>
        +register(corr_id) Event
        +resolve(corr_id, payload) bool
        +take(corr_id) dict
    }
    class ApiService {
        <<service.py (reply front)>>
        +produce_x_request()
        +handle_x_response(msg)
    }
    class DataManagerService {
        <<far side, owns the repository>>
    }

    routes_pkg ..> bridge_state : _sync
    bridge_state *-- CorrelationRegistry
    bridge_state ..> ApiService : via _service_instance
    ApiService ..> DataManagerService : x.request queue
    DataManagerService ..> ApiService : x.response queue + corr_id
    ApiService ..> bridge_state : record_and_resolve
```

Two concurrency domains meet in the bridge: uvicorn's HTTP worker threads block on events; the
single consumer daemon resolves them. `run()` wires the service instance into the module global
`state._service_instance` (a service locator, not constructor injection) and starts
`_start_consuming` on a daemon thread before uvicorn takes the main thread. A few endpoints are
deliberately fire-and-forget (`POST /executable/run`, `POST /executable/request`, `POST /api/request`,
`POST /orchestrator/request`): they publish and return `{"queued": …}` without registering an event. management_api's timeout
ladder encodes the contract — 3 s queries, 5 s stats, 10 s service upload (awaited synchronously so
an immutable-version rejection surfaces as HTTP 409).

### Naming conventions — what holds and what lags

- **Holds everywhere:** directory name = compose service name = `SERVICE_NAME` = `registry.yaml`
  key, and the entry class is `<PascalName>Service` in `service.py` (10/10 services). The only
  compose-vs-directory mismatches are the frontends (`user_ui` ← `code/user_interface/`,
  `management_ui` ← `code/management_interface/`).
- **Repositories:** all six subclass `BaseRepository`. Two follow `<Service>Repository` exactly
  (`OrchestratorRepository`, `NudgerRepository`); four shorten to the domain noun
  (`UserDataRepository`, `ManagementRepository`, `ExecutableRepository`, `OntologyRepository`) — code
  symbols that lag the strict pattern, kept as-is.
- **Handler classes are named for the queue they serve, not the service:** `UserApiHandlers` (in
  user_data_manager, serving `user.api.request`) and `ManagementApiHandlers` (in
  management_data_manager, serving `management.api.request`).
- **The logic file is named for what the logic is,** not uniformly `logic.py`: `logic.py`
  (user_data_manager, executable_manager) · `engine.py` (orchestrator — the pure CWL core) ·
  `docker_utils.py` (executable_runners) · `state.py` (both gateways) + `messaging_bridge.py`
  (management_api only).
- **Annotated smells (kept, not hidden):** `docker_utils.py` exports de-facto public functions with
  leading underscores (`_run_container`); user_data_manager's `repository.py` imports
  `wrap_output_value` **from** `logic.py` (a repository→logic inversion); executable_manager and nudger
  fold domain rules into the repository (`upsert_service`'s trigger/notifiable materialisation,
  `generate_nudges()`).

---

## 3 · CWL orchestration engine

The orchestrator parses an **HDT-CWL** workflow document (a CWL dialect where `run:` names an
executable slug like `edes-cgm-estimator:1.0.0`, not a file) and drives steps by data dependency.
Two extensions over plain CWL: `when:` (Python conditional skip) and `coalesce:` (first-non-null
source). Every run is a workflow — the orchestrator **drops** any pickup that arrives without a
`service_request_id` + `workflow_definition` as a bug (`orchestrator/service.py`); there is no
separate legacy single-executable path. A one-executable service is simply a one-step workflow.
(The step-fire wire field carrying that slug is `executable_id` (the old `model_id`), routed to
the `executable_runners` - both renamed in the 2026-07-06 model→executable rename.)

The engine is split into a **pure core** and a **stateful store** (the stateless-orchestrator design, `Decisions/stateless-orchestrator-horizontal-scaling`).
`CWLWorkflowEngine` and `plan_ready_steps()` are pure functions over a `WorkflowState` — they
parse the DAG, evaluate `when`/`coalesce`, and decide what to fire, but do **no** I/O.
`OrchestratorRepository` owns all per-workflow state in Postgres (`workflow_execution` /
`workflow_run`), replacing the old in-memory `_active_workflows` / `_run_to_workflow` dicts, so
**N orchestrator instances run as competing consumers**. Its `advance()` row-locks the workflow
row (`SELECT … FOR UPDATE`) so concurrent step-completes serialize, and the handler **publishes
post-commit** (never holding the lock across an AMQP round-trip); `sweep_stalled()` is a backstop
that guarantees every workflow reaches `COMPLETE`/`FAILED`.

```mermaid
classDiagram
    class CWLWorkflowEngine {
        <<pure>>
        +inputs
        +outputs
        +steps
        -_build_graph()
        +get_ready_steps(completed) list
        +eval_condition(when_expr, wf_inputs, step_outputs) bool
        +resolve_step_inputs(step_id, wf_inputs, step_outputs) dict
        +resolve_workflow_outputs(step_outputs) dict
        +all_steps() set
    }
    class WorkflowState {
        <<dataclass>>
        +service_request_id
        +user_id
        +cwl
        +workflow_inputs
        +step_outputs
        +completed_steps
        +run_to_step
        +run_to_inputs
        +step_order_counter
    }
    class StepFire {
        <<dataclass>>
        +run_id
        +step_id
        +model_id
        +inputs
        +step_order
    }
    class PlanResult {
        <<dataclass>>
        +fires
        +completed_via_skips
        +final_outputs
    }
    class plan_ready_steps {
        <<pure function>>
        +mutates WorkflowState
        +returns PlanResult
    }
    class OrchestratorRepository {
        <<Postgres-backed>>
        +heartbeat(instance_id)
        +create_workflow(state) bool
        +advance(run_id, outputs, ...) AdvanceResult
        +sweep_stalled() list~SweptWorkflow~
        +backlog() dict
        -_hydrate(wex) WorkflowState
        -_save_state(wex, state)
    }
    class AdvanceResult {
        <<dataclass>>
        +fires
        +workflow_done
        +final_outputs
        +step_queue_wait_ms
        +workflow_ms
    }
    class SweptWorkflow {
        <<dataclass>>
        +action "resume / fail / complete"
        +fires
        +final_outputs
    }

    plan_ready_steps ..> CWLWorkflowEngine
    plan_ready_steps ..> WorkflowState
    plan_ready_steps ..> StepFire
    plan_ready_steps --> PlanResult
    OrchestratorRepository ..> plan_ready_steps
    OrchestratorRepository ..> CWLWorkflowEngine
    OrchestratorRepository ..> WorkflowState : hydrate / save
    OrchestratorRepository --> AdvanceResult
    OrchestratorRepository --> SweptWorkflow
```

`WorkflowState.service_request_id` is the canonical run_id; `resolve_workflow_outputs` applies
`coalesce`; `eval_condition` evaluates `when`. `WorkflowState` is the *hydrated* in-memory view —
`_hydrate()` rebuilds it from the `workflow_execution` row + in-flight `workflow_run` rows, and
`_save_state()` writes the mutated JSONB columns back inside the locked transaction. `AdvanceResult`
/ `SweptWorkflow` carry the decisions the handler publishes **after** commit (see
[dynamic-architecture.md](dynamic-architecture.md) §7). The concrete run/timing flow is in
[data-architecture.md](data-architecture.md) §6 (VVUQ) and dynamic §2.

---

## 4 · Message contracts (Pydantic)

`shared/schemas.py` defines all 27 wire schemas; `SCHEMA_MAP` resolves a queue's schema name
to its class for validation. The defining group is the orchestration triad plus the two upload
manifests.

```mermaid
classDiagram
    class ExecutableOrchestratorPickup {
        +message
        +payload
    }
    note for ExecutableOrchestratorPickup "payload carries: service_request_id, workflow_definition, user_id, inputs"
    class ExecutableOrchestratorStepComplete {
        +message
        +payload
    }
    class ExecutableOrchestratorWorkflowComplete {
        +message
        +payload
    }
    note for ExecutableOrchestratorWorkflowComplete "payload carries: service_request_id, outputs, all_step_outputs"
    class ManagementExecutableUpload {
        +message
        +manifest
    }
    class ManagementServiceUpload {
        +message
        +service_manifest
        +correlation_id
    }
    class ExecutableManifest {
        +executable_id
        +model_id "legacy alias (accepted)"
        +name
        +version
        +executable: ExecutableSpec
        +image_uri "legacy (back-compat)"
        +execution_command "legacy (back-compat)"
        +ontology_version_tag
        +definitions
    }
    class ExecutableSpec {
        +image_uri
        +execution_command
        +env_vars
    }
    class ServiceManifest {
        +service_id
        +name
        +version
        +ontology_version_tag
        +workflow_definition
    }
    ManagementExecutableUpload ..> ExecutableManifest : manifest dict
    ManagementServiceUpload ..> ServiceManifest : service_manifest dict
```

Per the platform vocabulary, the **executable** is an uploaded implementation that **declares its
own I/O contract**, and a **service** is an ordered chain of executables (a CWL
`workflow_definition`). There is no **model** in the data model - a model is the abstract
mathematical form (ODE / UDE / n-body), and the platform is **model-agnostic**: it never manifests
or records what an executable implements ([data-architecture.md](data-architecture.md) §2). The
payload class is `ExecutableManifest` (the old `ModelManifest`, renamed 2026-07-06 with the rest of
the stack) - it carries the executable's declaration: its `definitions[]` are the executable's I/O
contract, and the nested
`ExecutableSpec` (`executable.image_uri` + command + env) is the runnable image. The legacy top-level
`image_uri`/`execution_command` remain accepted and are auto-normalized onto/from `executable`, and a
legacy `model_id` slug is aliased onto `executable_id`, so existing manifests are unaffected.
`ExecutableManifest.definitions[]` bind each I/O to an
`ontology_term_code`; service **triggers** are declared **inside** `workflow_definition.inputs[*].trigger`
(and become `service_trigger` rows on upload) — `ServiceManifest` has no top-level `triggers` field. The orchestration messages are thin
`{message, payload}` envelopes; correlation for the sync-over-async bridge rides on the AMQP
`correlation_id` property + a private reply queue, not a schema field (only `ManagementServiceUpload`
declares an explicit `correlation_id`). The post-run **delivery** message (`UserNudgerUpdate` on
`user.nudger.update`) is the same thin `{message, payload}` shape — it carries a finished run's
`{run_id, user_id, outputs, status}` to the nudger (see [dynamic-architecture.md](dynamic-architecture.md) §6).

---

## 5 · Frontend visualization system

Model outputs reach the screen with **zero hardcoding**: a `VizRegistry` maps ontology term
codes to display config, and `WidgetRenderer` dispatches each widget's `component_key` to a
shared React component, binding data by term code (scalar, time-series, or fitted-param bundle).

```mermaid
classDiagram
    class VizRegistry {
        +registerMeasurement()
        +registerOrganMarker()
        +loadManifestJSON()
    }
    class DynamicDashboard {
        +layout_config
        +currentTime
        +playing
    }
    class WidgetRenderer {
        +widget
        +runOutputs
        +currentTime
        +component_key_dispatch
    }
    class WidgetBase
    class TimeSeriesPanel
    class ScalarPanel
    class MetricSetPanel
    class ClassificationPanel
    class DiagnosisStrip
    class BodyMapLayer {
        +svg_inject
        +glow_by_value
        +organMap_js
    }
    class ControlPanels {
        +RunBrowserPanel
        +ScenarioRunnerPanel
        +CoefficientControlPanel
        +FoodLogPanel
        +OgttInputPanel
        +MealSequencePanel
        +PlaybackPanel
    }

    DynamicDashboard *-- WidgetRenderer : owns one per widget
    WidgetRenderer ..> VizRegistry : looks up term config
    WidgetRenderer ..> TimeSeriesPanel : dispatch by component_key
    WidgetRenderer ..> ScalarPanel : dispatch by component_key
    WidgetRenderer ..> MetricSetPanel : dispatch by component_key
    WidgetRenderer ..> ClassificationPanel : dispatch by component_key
    WidgetRenderer ..> DiagnosisStrip : dispatch by component_key
    WidgetRenderer ..> BodyMapLayer : dispatch by component_key
    WidgetRenderer ..> ControlPanels : dispatch by component_key
    TimeSeriesPanel *-- WidgetBase
    ScalarPanel *-- WidgetBase
    MetricSetPanel *-- WidgetBase
    ClassificationPanel *-- WidgetBase
    DiagnosisStrip *-- WidgetBase
    BodyMapLayer *-- WidgetBase
    ControlPanels *-- WidgetBase
```

Widgets live once in `code/shared-ui/widgets/` and are re-exported by both apps' vendored
`design-system/widgets/`, so management's DashboardBuilder previews the *real* components.
`BodyMapLayer` injects an anatomy SVG and applies a glow proportional to the normalized value;
`organMap.js` maps SNOMED diagnosis codes to SVG organ groups. `MealSequencePanel` is the
CONTROL widget for the food what-if dashboard (an editable day of meal rows feeding the EDES
`accumulate` step). The VVUQ prediction surfaces (`PredictionAccuracy` / Tournament / Overlay) are
**screen-level** components, not dashboard widgets, so they are not in the `WIDGET_REGISTRY` — see
[data-architecture.md](data-architecture.md) §6 (VVUQ).

---

## 6 · Notification + liveness abstractions

Two thin, DB-backed subsystems sit beside the model-execution core: the **nudger** turns a
finished run's outputs into user-facing nudges (the notifiable catalog + nudge history), and **instance liveness** lets the
management plane count live workers (the DB heartbeat). Both are repositories over the shared ORM, not new
services in the request path.

```mermaid
classDiagram
    class NudgerService {
        +handle_user_nudger_update(msg)
    }
    class NudgerRepository {
        +generate_nudges(user_id, outputs, source_run_id) int
    }
    class Notifiable {
        <<admin rule>>
        +term_id
        +condition_type "PRESENT / THRESHOLD_GT / THRESHOLD_LT"
        +threshold
        +message
        +service_id "service scope"
        +enabled_by_default
    }
    class UserNotifiable {
        +user_id
        +notifiable_id
        +enabled "per-user override"
    }
    class Nudge {
        <<delivered history, immutable in design>>
        +user_id
        +notifiable_id "code lags: designed → pinned rule revision"
        +term_code "code lags: designed → derived via pinned revision"
        +message "code lags: designed → derived via pinned revision"
        +source_model_run_id "code lags: designed → service_request_id"
        +sent_at
    }
    class OrchestratorRepository {
        +heartbeat(instance_id)
    }
    class OrchestratorState {
        <<liveness>>
        +instance_id
        +status
        +last_heartbeat
    }

    NudgerService ..> NudgerRepository
    NudgerRepository ..> Notifiable : service-scoped query
    NudgerRepository ..> UserNotifiable : override lookup
    NudgerRepository ..> Nudge : writes
    OrchestratorRepository ..> OrchestratorState : upsert
```

`generate_nudges()` resolves the **producing service** from the run id and only fires that
service's notifiables (service scoping), applies the per-user `UserNotifiable` override, checks the
`condition_type`, and dedupes per run before writing a `Nudge`. A nudge is a **subscription**
artifact - you enroll in a *service* to receive them and the notifiable is service-scoped - so the
designed grain is service-level: the `Nudge` row attributes to `service_request_id` and pins the
`notifiable` **revision** in force at send time. In the design all three nudging tables are
**immutable/bitemporal** (medical-device-grade traceability - a delivered recommendation, and the
rule state that produced it, may never be deleted; [data-architecture.md](data-architecture.md) §5),
so the pinned revision always resolves and the nudge's `message` + watched term are **derived**
through it, never copied or free-text. The code still lags this - it re-materialises notifiables
with a hard delete of undeclared rules, writes `source_model_run_id`, a free-text `term_code` and a
frozen `message`, flips `read_at` in place, and `generate_nudges` takes a `source_run_id` - so the
class fields above are the current symbols, annotated with the design.
The orchestrator (and, over the bus, each model_runner) writes a heartbeat the management plane
reads as live/registered counts — the runtime flows are
[dynamic-architecture.md](dynamic-architecture.md) §6 (notification) and §8 (liveness).
