# Dynamic Architecture (v4)

The defining runtime flows, one sequence diagram each. All backend traffic is async over
RabbitMQ; queue names match `shared/registry.yaml`.

Source: `code/{user_api,user_data_manager,orchestrator,executable_runners,executable_manager}/`,
`services/test_service/workflow/cardiorespiratory.cwl`. Data-model names follow
[data-architecture.md](data-architecture.md): a run's per-step record is an `executable_request`
(the old `model_run`, renamed), and a run is invoked as a `service_request`. Infra component
and queue names were renamed to match on 2026-07-06: `executable_manager`, `executable_runners`, and
`executable.runner.*` / `executable.manager.*` / `executable.orchestrator.*` (the old `model.models.*`
became `executable.manager.*`), so the code now carries the same names as the data model.

### Notation

Sequence-message arrows follow the UML convention:

| Mermaid | UML message | Used for |
|---------|-------------|----------|
| `->>` | **synchronous call / request** (solid line, filled arrowhead) | a request, a forwarded message, a DB write/query, or a self-action |
| `-->>` | **reply / return** (dashed line, filled arrowhead) | the response to an earlier request — RPC replies, `*.response` messages, HTTP `200/422/504`, and a container handing back its `output.json` |

The rule applied throughout: a message is dashed **iff** it is the answer to a prior solid
request on the same interaction; everything else (requests, forwards, self-processing) is solid.

---

## 1 · Correlation-ID sync-over-async (enrollment)

The pattern behind every user-facing read: the HTTP gateway sends a message with a
`correlation_id`, then blocks a `threading.Event` (≈5 s) until the matching response arrives.

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant UA as user_api
    participant MQ as RabbitMQ
    participant UDM as user_data_manager
    participant DB as PostgreSQL

    User ->> UA : POST /user/enroll {user_id, service_version_id, trigger_codes[]}
    UA   ->> UA : correlation_id = uuid4()
    UA   ->> MQ : user.api.request [enroll, correlation_id]
    UA   ->> UA : event.wait(5s) — block HTTP thread
    MQ   ->> UDM: user.api.request
    UDM  ->> DB : UPSERT app_user
    UDM  ->> DB : INSERT service_enrollment(user_id, service_version_id) — immutable

    Note over UDM,DB: the per-user listener set is DERIVED (enrollment ⋈ service_version ⋈ service_trigger), not stored
    UDM -->> MQ : user.api.response [correlation_id, service_id]
    MQ  -->> UA : user.api.response
    UA   ->> UA : event.set() → unblock
    UA  -->> User: 200 OK {enrollment}  (504 if event.wait times out)
```

The enroll body is just `{user_id, service_version_id, trigger_codes[]}` (`EnrollBody`,
`user_api/routes/user.py`) — **no manifest**; executables/services are uploaded out-of-band (§5), and
enrolling only writes the `service_enrollment` row, which pins one `service_version` (the design
direction — the code still keys enrollment on `service_id`). The row is
**immutable** — no `status`, no `auto_update`: unenrolling is a soft-delete (`time_deleted`) and moving
to a newer version is a re-enroll, both safe by the frozen service contract (data-architecture.md §2).
There is **no** `trigger_subscription` table to materialise: which of a user's enrollments fires on an
incoming term is a **derived view** (active enrollments ⋈ `service_version` ⋈ `service_trigger`), read
on the fly at ingress. *(As built: the `trigger_subscription` table was dropped and the listener set is derived
in `get_trigger_subscriptions`, and enrollment is now a `time_deleted` soft-delete with no
`status`. One design gap remains — the code still keys enrollment on `service_id` rather than pinning a
`service_version_id` — see data-architecture.md §3b.)* The 504 is **intentional**: `_sync()` (`user_api/state.py`) blocks the HTTP thread on a
`threading.Event` for ≈5 s and returns `504 {error: "timeout"}` if the async reply never arrives, so a
stuck data-manager surfaces as a timeout instead of a hung request; there is no retry — the caller
resubmits.

---

## 2 · CWL multi-step run (cardiorespiratory)

Services with a `workflow_definition` run through the orchestrator's CWL engine. Steps fire
when their data dependencies are satisfied; `when:` skips a branch, `coalesce:` merges the
branch that ran. In the cardiorespiratory example, weight gates light-vs-heavy respiratory, and
`o2_saturation` flows into the blood model via `coalesce`. The diagram shows **one** step cycle;
every step of every service runs the same one, so a three-step run is three passes through the loop.

A run enters as a `executable.orchestrator.pickup`, whether fired by a panel trigger (§3) or by a manual
`POST /executable/run` (which returns `{queued, run_id}` immediately while `user_data_manager` INSERTs the
`service_request`, parses the `workflow_definition`, and hands the run over). On `workflow.complete`
the `service_request` is marked COMPLETED and any waiting `/executable/run` caller is unblocked (§6).

**Every image runs an identical cycle** (`executable_runners/service.py` → `docker_utils.py`): the
runner resolves the image via a correlated RPC to `executable_manager`, creates the container and
injects `input.json` (`put_archive`), then — crucially — reads the **answer back** with
`get_archive("/data/output.json")` (`docker_utils.py:81`), parses it, and publishes
`executable.runner.results`. The orchestrator turns each result into a `step.complete`, and
`user_data_manager` persists it as an `executable_request` + `observation[]` row — so the answer is
saved **once per step, for every image**, not just emitted to the daemon. (Infra names —
`executable_runners`, `executable_manager`, `executable.runner.*` — carry the 2026-07-06 rename; the
per-step *record* is an `executable_request`, the old `model_run` renamed,
data-architecture.md §3b.)

**The run is a pipeline.** The orchestrator persists intermediate state after every step
(`workflow_execution.step_outputs`, §7) — that is what makes it stateless and crash-safe — but it
**never fetches newer platform data mid-run**: `resolve_step_inputs` (`engine.py`) draws only from
the workflow inputs snapshotted at pickup plus upstream step outputs, and `plan_ready_steps` is a
pure planner that neither reads nor writes anything else. Data that arrives while the run is in
flight is not seen; it participates in the next run (e.g. the next fired trigger).

```mermaid
sequenceDiagram
    autonumber
    participant UDM as user_data_manager
    participant ORC as orchestrator
    participant MR as executable_runners
    participant DOC as Docker daemon

    UDM ->> ORC : executable.orchestrator.pickup [workflow_definition, inputs]
    Note over UDM,ORC: run entry - a trigger (§3) or a manual run.<br/>Inputs are snapshotted at pickup.

    loop each ready step (dependencies met)
        ORC ->> MR  : executable.runner.request [executable, step inputs]
        MR  ->> MR  : resolve image (RPC to executable_manager)
        MR  ->> DOC : run container with input.json
        DOC -->> MR : read back output.json
        MR  -->> ORC: executable.runner.results [term-coded outputs]
        ORC ->> ORC : advance: record outputs, plan next steps
        ORC ->> UDM : executable.orchestrator.step.complete
        UDM ->> UDM : INSERT executable_request + observation[]
    end

    Note over ORC: state is saved after every step,<br/>but newer data is never fetched mid-run.<br/>The run is a pipeline.

    ORC ->> UDM : executable.orchestrator.workflow.complete [outputs]
    UDM ->> UDM : mark service_request COMPLETED
```

---

## 3 · GROUP_COMPLETE auto-trigger (the headline v4 flow)

The platform's signature behaviour: an executable fires **when a clinical panel is posted**, not on a
button press. An OGTT is a bounded, owner-posted event — submitted as ONE complete batch. The post
is validated against the panel term's completeness rule (`panel_member.min_points`); a valid batch is
written as one **immutable** group and the EDES estimator auto-runs on the reconstructed curve. A
malformed batch (a required member missing/under-min) is rejected and nothing fires — there is no
incremental count-promotion and no per-draw accumulation. A group has **no `OPEN`/`COMPLETE`/`CONSUMED`
lifecycle**: it is validated once at the atomic post and its `GROUP_COMPLETE` trigger fires exactly
once, so nothing is ever "consumed" and no re-fire guard is needed (data-architecture.md §3a).

```mermaid
sequenceDiagram
    autonumber
    actor User
    participant UA as user_api
    participant UDM as user_data_manager
    participant DB as PostgreSQL
    participant ORC as orchestrator

    User ->> UA : POST /user/observation-group {panel 113076002, members[] (glucose+insulin)}
    UA   ->> UDM: user.api.request [submit_observation_group]
    UDM  ->> UDM: validate_panel_members() — batch vs panel attributes.completeness

    alt batch valid (all required members present)
        UDM ->> DB : INSERT observation_group + observation[] (group_id) — immutable, no status
        UDM ->> DB : derive GROUP_COMPLETE listeners (enrollment ⋈ service_version ⋈ service_trigger on panel_term)
        Note over UDM: _evaluate_group() → maybe_trigger_group_completion()
        UDM ->> DB : get_group_series(group_id) → {term: {timestamps_min, values}}
        UDM ->> UDM: _assemble_inputs() — hand the executable the full curve, not scalars
        UDM ->> ORC: executable.orchestrator.pickup [EDES estimator, glucose/insulin curves]
        Note over UDM,DB: no CONSUMED write — the atomic post fires the trigger exactly once<br/>(one pickup per listening service — a complete OGTT fires both edes-ogtt3 and edes-ogtt4)
        UDM -->> UA : user.api.response [status: posted, run queued]
        UA  -->> User: 200 OK {status: posted, run queued}
    else batch invalid (validation raises)
        UDM -->> UA : user.api.response [error] — no group created, nothing fires
        UA  -->> User: 404/500 {error} (honest HTTP status, user_api _sync)
    end

    Note over ORC,UDM: EDES runs → workflow.complete →<br/>fitted params stored as observation_group (a panel, produced-ness carried by executable_request_id) ·<br/>step observations carry executable_request_id (no wrapper group)
```

> **Extended by the VVUQ tournament — see [data-architecture.md](data-architecture.md) §6.** This OGTT-triggered run
> is now **step 1 (`calibrate`)** of the consolidated `edes-{scenario}` service, which persists a
> `HDT-EDES-{scenario}-PARAMS` bundle. Two further flows complete the VVUQ loop: **accumulate**
> (each verified `HDT-EDES-MEAL-DOSE` re-runs the day's meal-stacking predictor → an unscored
> `prediction` row) and **score** (each `/user/cgm-batch` ranks the services against the patient's
> CGM via the shared evaluator → scored `prediction` rows, predicted + measured series frozen).

---

## 4 · Telemetry / wearable ingress

Telemetry today enters through `user_api` and lands as measured observations (`executable_request_id
IS NULL`). `POST /user/data` writes **ungrouped** scalars (and a single `value_term` such as a meal
dose may fire its own trigger, since a value-term trigger fires on one leaf observation — the firing
mode is derived from the term's kind, not a stored `condition_type`). CGM streams arrive via
`POST /user/cgm-batch`, which groups them into a CGM session (`upsert_cgm_session`); the group's kind
comes from its `panel_term`, not a stored `group_type`. The dedicated `user_data_ingress` worker owns
the `user.ingress.stream` queue but is currently a **passive stub** (no HTTP endpoint; its `run()`
just sleeps), so the live path is drawn below.

```mermaid
sequenceDiagram
    autonumber
    actor Client as Client / Wearable
    participant UA as user_api
    participant UDM as user_data_manager
    participant DB as PostgreSQL
    participant UDI as user_data_ingress

    Note over UDI: passive stub — owns user.ingress.stream<br/>but has no HTTP endpoint yet
    Client ->> UA : POST /user/data {user_id, loinc_code, entries[]}
    UA   ->> UDM: user.api.request [submit_data]
    loop each entry
        UDM ->> DB : save_telemetry (term_id, unit_term_id, value, measured_at) — ungrouped, executable_request_id NULL
    end
    Note over UDM,DB: a meal dose (HDT-EDES-MEAL-DOSE) is a value_term, so it fires on one leaf observation +<br/>re-runs the cumulative predictors (§ VVUQ). CGM-session grouping is the /user/cgm-batch path.
    UDM -->> UA : user.api.response [saved]
    UA  -->> Client : 200 OK {saved}
```

---

## 5 · Executable / CWL-service upload (ontology-first gate)

The ontology-first gate lives in `management_api` and (today) guards **executable** uploads: the
request is rejected (`422`) unless the ontology version exists and every declared term code is known.
`executable_manager` itself is lenient — it logs and **skips** unknown
term codes rather than aborting. Executable uploads are **fire-and-forget**; CWL-service uploads are
**synchronous** (correlated request/response). Executables and services use distinct queues. What is
uploaded is an *executable* — an implementation that declares its own I/O contract (`executable_term`);
the platform is model-agnostic and never records what mathematical form it implements
(data-architecture.md §2). The Pydantic payload class is `ExecutableManifest` (renamed with the code
on 2026-07-06; its declarations populate the `executable` tables, and the legacy `model_id` manifest
field is still accepted via an alias for `executable_id`).

```mermaid
sequenceDiagram
    autonumber
    actor Admin
    participant MA as management_api
    participant MM as executable_manager
    participant DB as PostgreSQL

    Admin ->> MA : POST /executable/upload {ExecutableManifest}  ~or~  POST /service/upload {ServiceManifest}
    MA    ->> MA : validate schema (Pydantic)

    alt executable upload
        MA ->> MA : check ontology version + every declared term code is known
        Note over MA: abort 422 here if any term unknown<br/>(ontology-first gate — executable upload only)
        MA ->> MM : management.executable.upload (fire-and-forget)
        MA -->> Admin: 200 OK {queued, executable_id}
        MM ->> DB : UPSERT executable / executable_version / executable_term (declared I/O contract)
        Note over MM,DB: unknown term codes are logged and skipped, not fatal
    else CWL service upload
        MA ->> MM : management.service.upload (correlated, awaited)
        MM ->> DB : INSERT service / service_version (workflow_definition)
        MM ->> DB : INSERT service_executable(+contract), service_trigger (firing mode derived from term kind)
        MM ->> DB : UPSERT notifiable from workflow OUTPUT `notification` blocks (scoped to service.id)
        MM -->> MA : management.service.response [version_id]
        MA -->> Admin: 200 OK {service_id, version_id}  (409 on duplicate)
    end
```

Like `service_trigger`, **notifiable rows are materialised from the manifest** on service upload:
a `notification` block on a workflow OUTPUT becomes a `notifiable` keyed by
`(service_id, term_id, condition_type)` — where `condition_type` here is the notifiable's own
`PRESENT|THRESHOLD_GT|THRESHOLD_LT` enum (data-architecture.md §5), unrelated to the dropped
*trigger* `condition_type`. The manifest is the single source of truth; these rows are what §6 fires.
*(Code lags the design here: the as-built upsert preserves the row id across version bumps — which is
what keeps per-user opt-ins attached today — and hard-DELETEs undeclared rules (CASCADE onto
`user_notifiable`). In the design `notifiable` is **immutable**: a same-identity edit is a bitemporal
**supersede** that carries live per-user overrides forward onto the successor revision in the same
transaction, and a removed or re-identified rule is a *terminal* soft-delete that closes its overrides
with it — consent never transfers across an identity change, and no rule state a nudge was sent under
is ever deleted — data-architecture.md §5.)*

---

## 6 · Notification delivery (post-run nudges)

When a workflow finishes, `user_data_manager` does three things in `handle_orchestrator_workflow_complete`:
persists the result, unblocks the waiting `/executable/run` caller (if any), and emits **one** delivery
message — `user.nudger.update` carrying the run's `{run_id, user_id, outputs, status}`. The nudger
turns that into actionable nudges. **Delivery is internal-only**: the nudger writes `Nudge` rows the
user UI reads; nothing leaves the platform.

The defining rule is **service-scoping**: the message carries no service id, so the nudger
resolves the *producing* service from the run id (`service_request → service_version.service_id`)
and fires **only that service's** notifiables — so a user enrolled in several services that all emit
the same term gets one nudge per service, opt-out-able per service. This is why a `nudge` attributes to
`service_request_id`, not the producing `executable_request` — the deliberate one exception to the
executable-as-primitive rule, because a nudge is a **subscription** artifact and the notifiable is
service-scoped (data-architecture.md §5). The delivered `nudge` also **pins** the `notifiable`
**revision** in force at send time — the nudging tables are immutable, so the pin always resolves and
the message + watched term are **derived** through it, never copied or free-text (data-architecture.md
§5).

```mermaid
sequenceDiagram
    autonumber
    participant ORC as orchestrator
    participant UDM as user_data_manager
    participant MQ as RabbitMQ
    participant NUD as nudger
    participant DB as PostgreSQL

    ORC ->> UDM : executable.orchestrator.workflow.complete [run_id, outputs, status]
    UDM ->> DB  : complete_workflow(run_id, outputs, status)
    opt corr_id present — a waiting /executable/run
        UDM -->> MQ : user.api.response [correlation_id, outputs]
    end
    UDM ->> MQ  : user.nudger.update [run_id, user_id, outputs, status]
    MQ  ->> NUD : user.nudger.update
    NUD ->> NUD : generate_nudges(user_id, outputs, run_id)
    NUD ->> DB  : resolve producing service (run_id → service_version.service_id)
    NUD ->> DB  : SELECT notifiable WHERE service_id = producing_service (service scope)
    NUD ->> DB  : SELECT user_notifiable overrides (absence → enabled_by_default)
    loop each enabled notifiable whose term is in outputs
        NUD ->> NUD : _condition_met? (PRESENT / THRESHOLD_GT / THRESHOLD_LT)
        NUD ->> DB  : INSERT nudge (service_request_id, pinned notifiable revision, deduped per run by rule identity) — user-facing
    end
```

> EDES already emits actionable ADVICE/DIAGNOSIS terms (e.g. `HDT-ADVICE-REDUCE-CARBS`, SNOMED
> `44054006`) keyed by code in the workflow outputs, so a notifiable on one of those codes turns a
> finished calibration into a nudge with no extra wiring. `user.nudger.update` is fire-and-forget;
> the nudger is a terminal consumer (its replies are not awaited).

---

## 7 · Stateless orchestrator advance (the scaling inner-working)

The orchestrator holds **no** per-workflow state in memory — it all lives in `workflow_execution` /
`workflow_run`, so any number of orchestrator instances run as **competing consumers** on the
same queues. Correctness rests on one critical section: `OrchestratorRepository.advance()` row-locks
the workflow row (`SELECT … FOR UPDATE`), records the finished step, recomputes the next fires, and
the handler **publishes only after the transaction commits** — never holding the lock across an AMQP
round-trip. A redelivered result for an already-recorded step is a no-op (idempotent).

Below, two executable results for the **same** workflow land on two instances at once; the row lock
serializes them so neither overwrites the other's progress.

```mermaid
sequenceDiagram
    autonumber
    participant MR as executable_runners
    participant O1 as orchestrator-1
    participant O2 as orchestrator-2
    participant DB as PostgreSQL
    participant UDM as user_data_manager

    par step A result
        MR ->> O1 : executable.runner.results [run_id A]
        O1 ->> DB : BEGIN · SELECT workflow_execution FOR UPDATE  🔒
        O1 ->> DB : mark run A finished · step_outputs[A]=… · plan_ready_steps
        O1 ->> DB : INSERT workflow_run (next fires) · COMMIT  🔓
        O1 ->> MR : executable.runner.request [next step]   (published post-commit)
    and step B result (same workflow)
        MR ->> O2 : executable.runner.results [run_id B]
        O2 ->> DB : SELECT … FOR UPDATE — BLOCKS until #1 commits  ⏳
        Note over O2,DB: acquires lock after #1; re-hydrates fresh state (sees A done)
        O2 ->> DB : mark run B finished · recompute · COMMIT
        O2 ->> UDM : executable.orchestrator.workflow.complete   (if all steps done)
    end

    Note over O1,O2: a redelivered result for an already-completed step → AdvanceResult(noop) — acked, no double-fire
```

A separate **sweeper** daemon (`sweep_stalled()`, run on a timer by every instance) is the backstop
that makes "every workflow always reaches `COMPLETE`/`FAILED`" a guarantee independent of crashes:

```mermaid
sequenceDiagram
    autonumber
    participant SW as orchestrator sweeper
    participant DB as PostgreSQL
    participant MR as executable_runners
    participant UDM as user_data_manager

    Note over SW: any instance, on a timer
    loop every sweep interval
        SW ->> DB : SELECT RUNNING workflows · lock each FOR UPDATE SKIP LOCKED
        alt dispatched run exceeded run_timeout_s
            SW ->> DB : mark FAILED — lost runner/executable · COMMIT
            SW ->> UDM : workflow.complete [status=FAILED]
        else committed but successor never published — crash-after-commit
            SW ->> DB : plan_ready_steps then INSERT next runs · COMMIT
            SW ->> MR : executable.runner.request [resumed step]
        else all steps done but completion never emitted
            SW ->> DB : mark COMPLETE · COMMIT
            SW ->> UDM : workflow.complete [final outputs]
        end
    end
```

`workflow_execution.created_at`/`finished_at` and `workflow_run.dispatched_at`/`finished_at` also give
the platform per-step **queue-wait** and end-to-end **latency** (the throughput metrics §8 reads).

---

## 8 · Instance liveness → System Performance

The management **System Performance** page needs to know how many orchestrators and executable_runners are
alive without trusting the RabbitMQ topology. Liveness is therefore a **DB heartbeat**: each
orchestrator writes its own `orchestrator_state` row directly (it already has DB access + a daemon),
and each executable_runner reports status over the bus, which `management_data_manager` upserts into
`runner_state`. The read derives *registered* (row present) vs *active* (heartbeat within a freshness
TTL) — transport-agnostic, so it works across a single broker, a cluster, or independent brokers.

```mermaid
sequenceDiagram
    autonumber
    participant ORC as orchestrator xN
    participant DB as PostgreSQL
    participant MR as executable_runners xN
    participant MQ as RabbitMQ
    participant MDM as management_data_manager
    participant MA as management_api
    actor Admin

    loop every HEARTBEAT_INTERVAL_S, about 10s
        ORC ->> DB : UPSERT orchestrator_state(instance_id, status, last_heartbeat)  (direct write)
        MR  ->> MQ : executable.runner.status [runner_id, BUSY|FREE]
        MQ  ->> MDM: executable.runner.status
        MDM ->> DB : UPSERT runner_state(runner_id, status, last_heartbeat)
    end

    Admin ->> MA : GET /system-performance
    MA   ->> MDM: management.orchestrator/api.request [system_performance]
    MDM  ->> DB : read orchestrator_state + runner_state (registered = present, active = fresh TTL)
    MDM  ->> DB : read workflow_execution / workflow_run → backlog + queue→finish timing
    MDM -->> MA : rosters + utilization + backlog
    MA  -->> Admin: 200 OK — live orchestration view
```

> `runner_state` is mapped onto the `runner_status` enum (`BUSY→ACTIVE` / `FREE→IDLE`);
> `orchestrator_state` reuses the same enum. Backlog and timing come from the
> `workflow_execution` / `workflow_run` tables (§7), so the whole page is DB-derived.
