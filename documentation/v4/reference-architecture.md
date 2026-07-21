# Reference Architecture (v4)

How the microservices relate — split by **communication plane** so each diagram stays
readable — plus the deployment view and the zero-trust contract.

Source: `code/docker-compose.yml`, `code/shared/registry.yaml`, `start_demo.sh`.

---

## Topology at a glance

| Service | Host port | Role | PostgreSQL |
|---------|-----------|------|:---:|
| `user_api` | 18000→8000 | User REST gateway (enroll, run, data, results) | — |
| `management_api` | 18001→8001 | Admin REST gateway (executable/service/ontology/dashboard) | — |
| `user_interface` | 5173 (vite) | React user app | — |
| `management_interface` | 5174 (vite) | React management app | — |
| `user_data_manager` | — | User profiles, observations, **trigger orchestration** | ✅ |
| `management_data_manager` | — | Runner **liveness** heartbeat only (the System Performance counts); the old diagnostics / audit / ops-log tables are dropped | ✅ |
| `executable_manager` | — | Executable/service catalog + manifest storage | ✅ |
| `ontology_manager` | — | Ontology/term/relation CRUD | ✅ |
| `orchestrator` | — | CWL workflow engine, step dispatch; **stateless** — per-workflow state in Postgres, N competing consumers | ✅ |
| `executable_runners` | — | Runs executable containers on the host Docker daemon (mounted `docker.sock`) | — |
| `user_data_ingress` | — | Wearable/IoT stream entry point (passive stub) | — |
| `nudger` | — | ENGAGE-framework health nudges; notifiable catalog + nudge history | ✅ |

**Six** services hold a DB connection: the four `*_manager` services, plus the `orchestrator`
(externalised workflow state + heartbeat) and the `nudger` (notifiable catalog + nudge
history). The `orchestrator` is still **stateless** in the scaling sense — it keeps no
per-workflow state *in process*, so N instances run as competing consumers; its DB connection is to
that externalised state, not in-memory dicts. The gateways, `executable_runners`, and `user_data_ingress`
hold no DB connection. No platform service calls another platform service directly — all
inter-service messaging is RabbitMQ. The one HTTP dependency is the executable registry (`executable_manager`
/ `executable_runners` pull image artifacts over the registry API).

---

## 1 · Management plane

Admin gateway ↔ the four data managers. `management_api` is the only producer here; each
manager answers on its paired `.response` queue.

```mermaid
graph LR
    MA[management_api]
    EM[executable_manager]
    OM[ontology_manager]
    MDM[management_data_manager]

    MA -->|api.request| MDM
    MDM -->|api.response| MA
    MA -->|executable.request / executable.upload| EM
    MA -->|service.upload| EM
    EM -->|executable.response / service.response| MA
    MA -->|ontology.request| OM
    OM -->|ontology.response| MA
    MA -->|orchestrator.request| ORC[orchestrator]
    ORC -->|orchestrator.response| MA
```

| Queue | Producer → Consumer | Schema |
|-------|---------------------|--------|
| `management.api.request` / `.response` | management_api ↔ management_data_manager | ManagementApiRequest/Response |
| `management.executable.request` / `.response` | management_api ↔ executable_manager | ManagementExecutableRequest/Response |
| `management.executable.upload` | management_api → executable_manager | ManagementExecutableUpload |
| `management.service.upload` / `.response` | management_api ↔ executable_manager | ManagementServiceUpload/Response |
| `management.ontology.request` / `.response` | management_api ↔ ontology_manager | ManagementOntologyRequest/Response |
| `management.orchestrator.request` / `.response` | management_api ↔ orchestrator | ManagementOrchestratorRequest/Response |

---

## 2 · User plane

User gateway ↔ data manager, plus the two satellite workers (ingress in, nudger alongside).

```mermaid
graph LR
    UA[user_api]
    UDM[user_data_manager]
    UDI[user_data_ingress]
    NUD[nudger]
    EM[executable_manager]

    UA -->|user.api.request| UDM
    UDM -->|user.api.response| UA
    UA -->|user.executable.request| EM
    EM -->|user.executable.response| UA
    UDI -->|user.ingress.stream| UDM
    NUD -->|user.nudger.request| UDM
    UDM -->|user.nudger.response / update| NUD
```

| Queue | Producer → Consumer | Schema |
|-------|---------------------|--------|
| `user.api.request` / `.response` | user_api ↔ user_data_manager | UserApiRequest/Response |
| `user.executable.request` / `.response` | user_api ↔ executable_manager | UserExecutableRequest/Response |
| `user.ingress.stream` | user_data_ingress → user_data_manager | UserIngressStream |
| `user.nudger.request` | nudger → user_data_manager | UserNudgerRequest |
| `user.nudger.response` / `.update` | user_data_manager → nudger | UserNudgerResponse / UserNudgerUpdate |

---

## 3 · Execution plane

The pipeline that turns a run request into stored results. `user_data_manager` hands the
workflow to the `orchestrator`, which fans steps out to `executable_runners` and streams
completion back. `management_data_manager` observes runner **liveness** out-of-band (a
heartbeat, no diagnostics store - see the note below).

```mermaid
graph TD
    UDM[user_data_manager]
    ORC[orchestrator]
    ER[executable_runners]
    EM[executable_manager]
    MDM[management_data_manager]

    UDM -->|orchestrator.pickup| ORC
    ORC -->|runner.request| ER
    ER -->|runner.results| ORC
    ORC -->|step.complete| UDM
    ORC -->|workflow.complete| UDM
    ER -.->|manager.request out-of-band| EM
    EM -.->|manager.response| ER
    ER -->|runner.status| MDM
```

| Queue | Producer → Consumer | Schema |
|-------|---------------------|--------|
| `executable.orchestrator.pickup` | user_data_manager → orchestrator | ExecutableOrchestratorPickup |
| `executable.runner.request` | orchestrator → executable_runners | ExecutableRunnerRequest |
| `executable.runner.results` | executable_runners → orchestrator | ExecutableRunnerResults |
| `executable.runner.status` | executable_runners → management_data_manager | ExecutableRunnerStatus |
| `executable.orchestrator.step.complete` | orchestrator → user_data_manager | ExecutableOrchestratorStepComplete |
| `executable.orchestrator.workflow.complete` | orchestrator → user_data_manager | ExecutableOrchestratorWorkflowComplete |
| `executable.manager.request` / `.response` | *(out-of-band)* executable_runners ↔ executable_manager | ExecutableManagerRequest/Response |

> Dotted = the off-registry RPC: `executable_runners` resolves an executable's image URI with the
> correlated `request_response` primitive (it *does* declare `executable.manager.request` in `produces`).
> The reply returns on a private exclusive reply queue keyed by `correlation_id`, so **no service
> declares `executable.manager.response` in `consumes`** — that hop sits outside the zero-trust registry.

> **The `executable.runner.diagnostics` message path is gone.** It was fully removed — the queue,
> the `ExecutableRunnerDiagnostics` schema, the `executable_runners` producer, and the
> `management_data_manager` consumer — because it duplicated a record that already exists. A failed step
> is persisted on the `executable_request` itself (the old `model_run`, renamed; `status = FAILED`
> + an `error_log` text column, written by `user_data_manager` on step-complete), so a diagnosable failure
> is already tied to the request. The diagnostics row stored the same error/inputs/outputs a second time
> and nothing ever read or joined it. `management_data_manager` therefore keeps only the **liveness**
> heartbeat behind System Performance (`executable.runner.status`); it no longer owns a diagnostics store,
> nor the dropped `operations_log` / `system_audit_log` (both write-only, no reader — see
> [data-architecture.md](data-architecture.md) §3c). If per-run runner attribution is ever wanted it is a
> single nullable `runner_id` FK on `executable_request`, not a table.

### Run lifecycle — execution state machine

The plane above is who talks to whom. The state machine below is what a run *goes through*, and it is
the same lifecycle for every executable, because the platform is model-agnostic. The orchestrator owns the
workflow state (`RUNNING → COMPLETE | FAILED`) and loops over ready steps by data dependency. Each
dispatched step becomes one `executable_runner` `Executing` cycle: resolve and pull the image, create the
container, stage the inputs into `/data`, run the container (the model's own compute), and read
`output.json` back. Two branches leave the happy path: a step whose `when`-condition is false is
**skipped** (no container runs), and a step error or a run timeout drives the workflow to `FAILED`. The
sweeper is the backstop — it resumes a stalled `RUNNING` workflow by re-firing its ready steps, or marks
it `FAILED` past the timeout, so every run reaches a terminal state.

```mermaid
stateDiagram-v2
    [*] --> Queued : executable.orchestrator.pickup

    Queued --> Running : workflow created (status RUNNING)

    state Running {
        [*] --> Planning : engine plans ready steps (data deps met)
        Planning --> Skipped : when-condition false
        Planning --> Dispatched : executable.runner.request
        Skipped --> Planning : step marked done

        state "Executing — executable_runner" as Exec {
            [*] --> PullImage : resolve + pull image
            PullImage --> CreateContainer
            CreateContainer --> StageInputs : copy inputs to /data
            StageInputs --> RunModel : container run (model compute)
            RunModel --> ReadOutput : read output.json
            ReadOutput --> [*]
        }

        Dispatched --> Exec : runner busy
        Exec --> Persisted : results ok, step.complete persisted
        Persisted --> Planning : more steps ready
    }

    Running --> Running : sweeper resume (stalled, re-fire ready steps)
    Running --> Complete : all steps done, workflow.complete
    Running --> Failed : step error / run timeout
    Complete --> [*]
    Failed --> [*] : sweeper marks FAILED
```

---

## 4 · Deployment view

```mermaid
graph TB
    subgraph storage["profile: storage"]
        DB[(hdt_db<br/>Postgres 16)]
        REG[executable_registry<br/>registry:2]
    end
    subgraph defaultp["profile: default"]
        RMQ{{RabbitMQ 3.13}}
        GW[user_api :18000<br/>management_api :18001]
        SLW[executable_runners · user_data_ingress<br/>stateless workers]
        DBW[orchestrator · nudger<br/>DB-backed workers]
        MGRS["user_data_manager · management_data_manager<br/>executable_manager · ontology_manager"]
    end
    DOCK[("host Docker daemon<br/>(mounted /var/run/docker.sock)")]

    GW <--> RMQ
    SLW <--> RMQ
    DBW <--> RMQ
    MGRS <--> RMQ
    MGRS --> DB
    DBW --> DB
    SLW -.->|"executable_runners pulls images"| REG
    SLW -.->|"executable_runners runs containers"| DOCK
```

> The `orchestrator` scales horizontally: in a load configuration several orchestrator +
> executable_runner replicas run as competing consumers. They share the externalised state in
> `hdt_db`, and report liveness via the DB heartbeat the System Performance page reads (§5).

**Compose profiles:** `storage` (DB + registry) · `database` (DB only) · `default` (full stack)
· `migrate` / `seed` / `clean` (one-shot Flyway jobs sharing the DB network).

`start_demo.sh` bootstraps in 10 phases (0–9): sync shared UI design → start storage → build
images → start stack → push executable containers to the local registry → wait for API health → upload
ontologies + executable/service manifests → enroll a test user → upload dashboards → trigger sample runs
(submits the OGTT/CGM observation-groups that fire GROUP_COMPLETE calibration).

---

## 5 · Cross-cutting contracts

- **Zero-trust messaging.** `shared/registry.yaml` is the single authority for which service
  may produce/consume which queue. `BaseService` validates its `@produces`/`@consumes` tags
  against it at startup and refuses to connect on a `RegistryViolation`. Every message is also
  validated against the Pydantic schema `registry.yaml` names (resolved via `SCHEMA_MAP` in
  `shared/schemas.py`); the per-plane **queue → schema registry** (all 27 queues) is tabled under
  §1–§3 above.
- **Sync-over-async.** Gateways turn a fire-and-forget queue into a blocking HTTP call via a
  `correlation_id` + `threading.Event` (≈5 s timeout). Executable runs instead return immediately
  (`200 {queued, run_id}`) and resolve later when `workflow.complete` arrives.
- **Every run is a CWL workflow.** Services with a `workflow_definition` run through the CWL engine —
  the 4-step cardiorespiratory `test_service`, and (since VVUQ) the consolidated `edes-{scenario}`
  services with a 2-step `calibrate → accumulate` workflow (see
  [data-architecture.md](data-architecture.md) §6 (VVUQ)). There is **no** separate legacy path: the
  orchestrator drops any pickup lacking a `service_request_id` + `workflow_definition` as a bug
  (`orchestrator/service.py`). A single-executable service is simply a one-step workflow.
- **Ontology-first uploads.** `executable_manager` rejects any executable/service whose declared term
  codes are not already registered with `ontology_manager`. (Vocabulary: an **executable** is an
  uploaded implementation that declares its own I/O contract; a **service** is an ordered chain of
  executables. The platform is model-agnostic - it never records what mathematical form an executable
  implements. See [data-architecture.md](data-architecture.md) §2.)
- **Stateless orchestrator → horizontal scaling.** Per-workflow state lives in Postgres
  (`workflow_execution` / `workflow_run`), so the orchestrator runs as N competing consumers
  (e.g. 3 orchestrators + 3 executable_runners). A row-locked `advance()` serializes step-completes,
  publishing only post-commit, and a sweeper guarantees every workflow reaches `COMPLETE`/`FAILED`
  (see [dynamic-architecture.md](dynamic-architecture.md) §7).
- **DB-heartbeat observability.** Instance liveness is a Postgres heartbeat
  (`orchestrator_state` + `runner_state`), **not** the RabbitMQ management API — the management
  **System Performance** page derives registered/active counts, backlog, and queue→finish timing
  from the DB, so it is transport-agnostic (see [dynamic-architecture.md](dynamic-architecture.md) §8).
- **Internal delivery.** A finished run fans out one `user.nudger.update` to the nudger,
  which writes **service-scoped** nudges; delivery stays inside the platform
  (see [dynamic-architecture.md](dynamic-architecture.md) §6).
