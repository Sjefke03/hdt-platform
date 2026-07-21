# Data Architecture (v4)

The **persistent data model**. This is the **Data** part of the standard documentation
outline (reference / static / dynamic / data); the **message bus** (the 27-queue zero-trust
registry) now lives with the communication topology in
[reference-architecture.md](reference-architecture.md) §1–§3. It is organised by the cross-cutting concerns the rest of
the documentation shares — **Ontology · Contracts · Runtime · Visualization · Nudging**,
plus **VVUQ** as its own concern — so a reader can follow one concern across views. **What-if** is
**not** a separate concern but a subsection of **Runtime** (§3d): the hypothetical-observation path
(the `is_hypothetical` flag on regular observations and runs). **VVUQ** (§6) is the predictor
tournament — a distinct concern; its **data model** (the `prediction` table) is §6 here, while the
EDES-specific tournament flows live in [edes-architecture.md](edes-architecture.md).

> **Immutability is bitemporal\cite{snodgrassDevelopingTimeorientedDatabase2000}, declared once here.** Every table called **immutable** below is
> append-only and bitemporal: it carries its own **valid time** (the row's event/measurement time,
> shown per table where it matters) plus two **transaction times** — `time_added` (the row's
> immutable birth) and `time_deleted` (supersede/soft-delete; `NULL` = live). A correction never
> mutates a row: it stamps `time_deleted` on the old row and inserts a new one with a fresh
> `time_added`; as-of reads filter `time_deleted IS NULL` (or `time_added ≤ asof < time_deleted`).
> The two transaction-time columns are **not drawn in each ERD** — a table marked *immutable* has
> them by this convention, and that **includes the §6 `prediction` rows**: a re-sim or re-score
> **supersedes** (soft-delete + insert), so they carry both `time_added` and `time_deleted` like every
> other immutable table.

---

## 1 · Ontology

The semantic core. Every data point, every executable I/O declaration, and every dashboard binding
is checked against one ontology of term codes — so the **term code is the type** the rest of
the system is defined against (*ontology-first invariant*: nothing referencing an unknown term
can be uploaded or written). A SOSA\cite{janowiczSOSALightweightOntology2019}-hub foundation links each term across systems
(LOINC\cite{mcdonaldLOINCUniversalStandard2003}/SNOMED\cite{SNOMEDTerminologiestelselNictiz}/QUDT\cite{fairsharingteamFAIRsharingRecordQuantities2015}/UCUM\cite{schadowUnitsMeasureClinical1999}/SAREF\cite{SAREFSmartApplications}) with descriptive relations.

The model reads in **two layers, one direction**. A **conceptual ontology** (open world) holds the
standards and domain vocabulary as term + relation graph rows; a missing fact there means less
knowledge, never an error. An **operational schema** (closed world) holds the platform's own small,
closed set of types and machinery - the shapes it can store, the units it computes with, the panel
and group rules it enforces; a binding here is operational because its absence or violation is a
computed error. The bridge runs one way: a concept is TIED to a known operational type (a LOINC term
binds to a platform data type, a platform unit), and the concept never defines or gates an
operational type. The **knowledge graph** is the union of the two - operational bindings projected
into the graph as derived edges, plus the authored conceptual relations.

The operational side of that split is made addressable by **definition tables**, one per
operational kind, each derived straight from `term`: `value_term`, `panel_term`, `unit_term`, and
`structural_term` — **four kinds**. A term IS a value / panel / unit / structural
target by having a row in exactly one (a term is one operational kind); each table carries only that
kind's functionality - a `value_term`
carries the value shape (`data_type`), a `panel_term` carries no format (just a member list), a
`unit_term` carries its canonical symbol, and a `structural_term` carries a viz render target (§4
resolves STRUCTURAL by anchoring those render targets in a platform anatomy ontology, `HDT-ANATOMY`).
**CONCEPT** stays the one open kind question - whether it remains absence-defined or gets a positive
`concept_term` satellite (§3a). **OBSERVABLE is a derived view,
`vw_observable` = `value_term` ∪ `panel_term`** - what an executable outputs and a contract binds. Pure
conceptual terms - abstract medical concepts such as the SNOMED disorders a diagnosis `value_term`
references - have a row in none of the four tables, and that absence is the signal they carry no
operational role. The definition tables are the operational spine the bindings point at:
`observation.term_id` → `value_term`, `observation.unit_term_id` → `unit_term`,
`observation_group.panel_term_id` → `panel_term` (§3), and contracts bind `vw_observable`. The generic
"what operational kind is this term" lookup is `vw_operational_terms`, a DERIVED union view over the
four tables - it stores nothing, can never drift, and is the mutual-exclusivity lint surface. Never a
REFRESH-based materialized view, which would go stale against a live ontology upload.

```mermaid
erDiagram
    ontology  ||--o{ system   : defines
    system    ||--o{ term     : defines
    term      ||--o{ relation : "source of"
    term      ||--o{ relation : "target of"

    ontology {
      uuid id PK
      string name
      string version
    }
    system {
        uuid id PK
        uuid ontology_id FK
        string version
        string display_name "e.g. LOINC, SNOMED"
    }

    term {
        uuid id PK
        uuid system_id FK
        string code "Internal system code"
        string display_name "human-readable label"
    }

    relation{
      uuid id PK
      uuid source_term_id FK
      uuid target_term_id FK
      string relationship_type
    }
```

And we extend it operationally with definition tables, one per operational kind, each derived
straight from `term`: `value_term`, `panel_term`, `unit_term`, and `structural_term`. A
term becomes operational by having a row in exactly one of them (a term is one operational kind);
conceptual-only terms appear in none — unless CONCEPT itself gains a positive `concept_term` satellite
(open, §3a). A **`value_term`** is a leaf - it has a value shape, so `data_type` (SCALAR /
CATEGORICAL / BOOLEAN) is FK'd only here. A **`panel_term`** has NO format of its own: it is an identity
plus a member list (`panel_member` → `value_term`, the FHIR\cite{IndexFHIRV500} `hasMember` analog), and its instances are
`observation_group`s (§3). Because a panel carries no value shape, it is NOT a `value_term` with a fake
`data_type` - it is its own table. **OBSERVABLE is then a derived view, `vw_observable` = `value_term` ∪
`panel_term`** - exactly the things an executable can output and a contract can bind (a single value or a
whole panel). `unit_term` carries the canonical unit symbol; `structural_term` carries a viz render
target and is resolved in §4 (a platform anatomy ontology, `HDT-ANATOMY`, makes body regions
addressable terms).

```mermaid
erDiagram
    term       ||--o| value_term      : "VALUE (leaf)"
    term       ||--o| panel_term       : "PANEL (composite, no format)"
    term       ||--o| unit_term        : "UNIT"
    term       ||--o| structural_term  : "STRUCTURAL"
    data_type  ||--o{ value_term       : "value shape"
    panel_term ||--o{ panel_member     : "declares members"
    value_term ||--o{ panel_member     : "member (value_term only → no nesting)"

    value_term {
      uuid term_id PK,FK
      uuid data_type_id FK "SCALAR|CATEGORICAL|BOOLEAN"
    }
    panel_term {
      uuid term_id PK,FK "no format; members via panel_member"
    }
    panel_member {
      uuid panel_term_id FK
      uuid member_term_id FK "→ value_term"
      int min_points "completeness rule"
    }
    unit_term {
      uuid term_id PK,FK
      string canonical_symbol "platform-owned; UCUM maps onto it"
    }
    structural_term {
      uuid term_id PK,FK
      string render_key "render-target group id in the anatomy asset; term lives in the HDT-ANATOMY system (§4)"
    }
    data_type {
      uuid id PK
      string name "SCALAR|CATEGORICAL|BOOLEAN"
      json validation_schema "value-shape gate at ingest"
    }
```

> **OBSERVABLE = `vw_observable` (derived).** `SELECT term_id FROM value_term UNION SELECT term_id FROM
> panel_term`. It is the contract-binding set (§2) and the "can be observed" category; it stores
> nothing. A panel is observable because it is in this union, not because it has a format.

> **`vw_operational_terms` (derived, stores nothing).** The generic kind lookup is a plain UNION view
> over the four definition tables, emitting `(term_id, operational_type)` where `operational_type`
> is derived from WHICH table matched (VALUE | PANEL | UNIT | STRUCTURAL). The coarser OBSERVABLE
> category is a second derived view, `vw_observable` = VALUE ∪ PANEL. Both are convenience + the
> mutual-exclusivity lint surface, never a source of truth — the definition tables are the model.
> Adding an operational kind is a DDL event by design: a new `<kind>_term` table plus one line in the
> union.

> **Why `data_type` is not a peer of the kind classification.** They type different things: the
> operational kind is the ROLE a term plays for the platform; `data_type` is the SHAPE one stored
> value takes, which is only a meaningful question for a leaf `value_term`. Kind-specific typing
> therefore lives in the kind's definition table: `data_type_id` is a column of `value_term`,
> `canonical_symbol` of `unit_term`; a `panel_term` has NO `data_type` at all - it is not a value, so
> it has no shape, only a member list (`panel_member`). This makes the inconsistency "a non-value term
> with a data type" UNREPRESENTABLE by construction (there is no column to put it in), where the
> earlier single-`term` schema's `term.data_type_id NOT NULL` forced exactly that state — the QUDT unit
> terms carried a filler `data_type = CONCEPT`. That column has since been dropped (`data_type_id` now
> lives only on `value_term`), so the state is gone. Mutual exclusivity across the definition tables (a
> term is one operational kind) closes the remaining path.

> The definition tables refine the coarse `term_class` (OBSERVABLE / STRUCTURAL / CONCEPT) by
> splitting out UNIT (which in the earlier schema hid inside CONCEPT), giving panels their own `panel_term`
> table (they were STRUCTURAL) with OBSERVABLE re-expressed as the derived `vw_observable` = value ∪ panel,
> and excluding pure concepts entirely. Diagnoses, formerly CONCEPT, become `value_term`s (a diagnosis
> is a dated, verifiable assertion about the patient); advice terms are removed outright (delivered via
> notifiables, §5). Bindings FK the definition tables directly (`observation.unit_term_id` → `unit_term`,
> §3), so every operational reference lands on
> real rows while the kind classification stays a zero-drift derived view.

**Operational vocabularies are seeded reference tables, not enums.** `data_type`, the unit set
(`unit_term` rows), and `observation_context`'s role (§3) are closed platform-owned sets, but
each is a seeded reference TABLE, because a bare enum value cannot carry a `validation_schema`, be
FK'd, or join to a definition table - the very schema-attachment the operational layer needs. The
operational-KIND vocabulary is the one exception: it is carried by the definition tables themselves
(one table per kind), so extending it is a schema change by design, not a seed row. Enumerated types stay only for
fixed state machines with no per-value schema (`request_status`,
`workflow_execution_status`). This mirrors how FHIR defines each data type as a StructureDefinition and
OMOP\cite{overhageValidationCommonData2012} makes each concept-class a concept row, rather than either using a bare enum.

**Anchoring to a changeable ontology.** The conceptual ontology is open and will change; the
operational layer stays coherent by touching it only through stable anchors, one way. An operational
FK points at a term's stable identity - its `(system, code)` resolved to an immutable term revision -
never at a mutable label, and it pins the revision current at write. When the ontology changes, a term
is deprecated and a successor is inserted (never mutated in place); a historical or frozen read follows
its pinned FK and keeps its original meaning, a new write takes the latest active revision, and a
supersede carries live relations forward. Because `operational_type` is derived from operational
participation, an ontology relabel can never silently reclassify a term. This is the same discipline
FHIR (`Coding{system,code,version}` + ConceptMap), openEHR\cite{bealeArchetypesConstraintbasedDomain2002} (a stable Reference Model, archetypes bound
by stable node ids), and OMOP (`concept_id` + versioned vocabulary + `concept_relationship` "Maps to")
each institutionalized.

---

## 2 · Contracts

**Vocabulary — and why it is not "model".** A **model** is the abstract form a method takes: an ODE,
a UDE, an n-body simulation. The platform is **model-agnostic and never manifests or records what an
executable implements** — that knowledge lives with whoever built it, and tracking it would buy the
platform nothing while breaking the agnosticism. What the platform actually holds is the
**executable** — an uploaded implementation that **declares its own I/O contract** — and the
**service** — an ordered chain of executables (a `workflow_definition`). So a contract is always
an *executable's* contract, never "a model's". (Rename rationale recorded below.)

```mermaid
erDiagram
    executable         ||--o{ executable_term            : "declares I/O (executable contract)"
    term               ||--o{ executable_term            : "bound to (∈ vw_observable)"
    executable         ||--o{ executable_version         : "versioned as"
    service            ||--o{ service_executable_contract : "may compose"
    executable         ||--o{ service_executable_contract : "allowed in"
    service            ||--o{ service_version            : "versioned as"
    service_version    ||--o{ service_executable         : "ordered steps"
    executable_version ||--o{ service_executable         : "runs as a step"

    executable {
        uuid id PK
    }
    executable_term {
        uuid id PK
        uuid executable_id FK
        uuid term_id FK "∈ vw_observable"
        string io_type "INPUT|OUTPUT"
        boolean is_required
    }
    executable_version {
        uuid id PK
        uuid executable_id FK
        string version_tag
        string image_uri "reference to the runnable image"
        boolean is_active
    }
    service {
        uuid id PK
    }
    service_version {
        uuid id PK
        uuid service_id FK
        string version_tag
        boolean is_active
        json workflow_definition "the service's workflow definition"
    }
    service_executable {
        uuid service_version_id FK
        uuid executable_version_id FK
        int step_order
    }
    service_executable_contract {
        uuid service_id PK,FK
        uuid executable_id PK,FK
    }
```

- **Executable contract — declared, primitive.** `executable_term` is the ontology-term INPUT/OUTPUT
  the uploader declares for their implementation, bound to a `term` from §1; upload is rejected if any
  code is unknown. It is the typed black box — the ontology term *is* the port type.
- **A contract binds OBSERVABLE terms only** *(designed; not enforced today)*, where OBSERVABLE =
  `vw_observable` = `value_term` ∪ `panel_term` (§1). Every INPUT and OUTPUT is either a leaf value
  (SCALAR / CATEGORICAL / BOOLEAN) or a panel (the whole group handed in/out as one nested object, e.g.
  the OGTT `113076002` input or the fitted parameter panel). UNIT, STRUCTURAL, and bare CONCEPT terms
  are never contract I/O. A panel's members are `value_term`s by construction (`panel_member`), so a
  panel binding is well-formed automatically. Upload should enforce `term ∈ vw_observable`, closing the
  current gap where the manager checks only that a term EXISTS, not its kind. *This narrows the current
  state, where manifests bind STRUCTURAL panels and CONCEPT diagnoses/advice unchecked; diagnoses are
  being retyped to `value_term` and advice terms removed (§1, §5).*
- **The service contract is derived, not stored — the executables' fixed contracts already imply it.**
  A service's top-level I/O is not a table: it is **computed from its steps' `executable_term` contracts
  + the DAG wiring**. An internal edge resolves when an upstream OUTPUT term equals a downstream INPUT
  term (same ontology term → a type-safe wire); the service's INPUTS are the free/unsatisfied inputs
  (what telemetry or a posted panel must supply — e.g. the OGTT panel that fires the trigger), its
  OUTPUTS the terminal outputs. Storing this as a `service_term` table would be a materialized copy of a
  derivable fact — the same drift risk `vw_observable` / `vw_operational_terms` (§1) avoid — so it is a
  derived view, never stored. This is the payoff of ontology-as-type: executables compose **because**
  their term-typed ports match.
- **"Frozen at creation" is an invariant across versions, anchored on the immutable v1.** The service
  contract is the promise to every enrolled user: *enroll in glucose prediction, and the dataset it
  consumes and produces will not change under you.* Because `service_version`s are append-only, the
  **creation version (v1)** is a permanent reference: the contract *is* v1's derived external I/O. A new
  `service_version` may replace which `executable_version` (or provider) runs each step, and is **valid
  only if its own derived external I/O equals v1's**. So the freeze needs no stored contract — just the
  cross-version validation. Versions and providers change; the I/O promise does not.
- `service_executable` is the ordered chain step (which `executable_version` at which `step_order`).
  `service_executable_contract` is a **composition allow-list** (governance — which executables a
  service may wire), a separate concern from the derived I/O contract.
- `executable_version` / `service_version` are **append-only**, so a historical run stays pinned to
  the exact version that executed.

> **Service definition, versioning & enrollment (designed direction — how a service is edited).**
> Three levels, so a service can evolve without breaking an enrolled user:
> - **Conceptual service** (`service`) — the version-independent identity and purpose, defined once. A
>   service is built from a *type* of executable at each step: a slot constrained by the contract it
>   must satisfy (and the `service_executable_contract` allow-list), **not** a hard-wired image. "This
>   service estimates glucose from an OGTT" is the concept; which implementation fills the slot is not
>   part of it.
> - **Service version** (`service_version`) — a concrete realization binding specific
>   `executable_version`s into those slots (`service_executable`). **Editing a service = adding a new
>   version** that swaps in a different executable / provider / version for a step. Every version must
>   derive the same external I/O (the frozen contract above), so versions differ in *how*, never in
>   *what*.
> - **Enrollment** (`service_enrollment`, §3b) — a user is bound to **one `service_version`** they chose:
>   `user_id` + `service_version_id`, nothing more. The conceptual service is **derived**
>   (`service_version.service_id`). The row is **immutable** like every other table here — **no status,
>   no `auto_update`** — and **unenrollment is a soft-delete** (`time_deleted`). **Moving to a newer
>   version = re-enrolling** (soft-delete the old row, insert a new pinned one), which is **safe by
>   construction**: every version derives the identical I/O contract, so the data promise never changes.
>   This keeps the frozen contract's payoff (a new version can only be a better implementation of the
>   same I/O) while modelling enrollment exactly like the rest of the schema — immutable + soft-delete —
>   instead of a mutable status/opt-in row.

---

## 3 · Runtime

The live path: a **`user`** enrolls in a service and records observations (§3a); a posted
complete panel — or a single telemetry term — fires a trigger that invokes a `service_version`, whose
steps each run an executable, recorded as an `executable_request` (§3b); the state of a run in flight is
externalised into the database so the orchestrator is stateless (§3c); and a **what-if** is that same path
run under an `is_hypothetical` flag (§3d).

**The user table.** `user` is the subject anchor — the single referent every user-scoped row
addresses. (As a SQL reserved word it is quoted — `"user"` — in DDL.) It is defined once here; the
actual `user_id` FKs are **not** drawn upfront but declared on each owning table in its own diagram,
where they belong: `observation` and `observation_group` (§3a), `service_enrollment` and
`service_request` (§3b), `nudge` (§5), `prediction` (§6). That
row-scoping is the platform's data-sovereignty boundary **today** (logical isolation inside one shared
database); physical per-user isolation / data-pod\cite{SolidYourData} extraction is future work, not built.

```mermaid
erDiagram
    user {
        uuid id PK
        string display_name 
        date date_of_birth
    }
```
### 3a · Observation

The observation is the platform's atom of recorded fact — the runtime instance of the operational
terms of §1, and what the executable manifestation (§3b) reads and writes. Everything §3 animates and
§6 scores is built on it.

**An observation is one leaf measurement.** It records exactly one `value_term` (the observed
property, `term_id`), in exactly one `unit_term` (`unit_term_id`), with a `value` and a
`measured_at` time. Its property is therefore always the **VALUE half** of `vw_observable` (§1) — an
observation is *never* a panel, because a panel is not a single measurement. This is the first
half of the observable symmetry:

> `vw_observable = value_term ∪ panel_term` lands in two different runtime places. A **`value_term`**
> is instantiated by an `observation.term_id` (one measurement); a **`panel_term`** is instantiated
> by an `observation_group.panel_term_id` (one bounded group). An executable contract (§2) may bind either;
> at runtime a value binding is satisfied by an observation, a panel binding by a group.

**A group is a panel's instance — panel is the type, group is the occurrence.** `panel_term` (§1)
is the reusable *definition* ("an OGTT is glucose + insulin, each ≥N points"); `observation_group`
is one concrete, dated *posting* validated against it (`panel_term_id` FK). This is the class/object
relationship, and the FHIR `ObservationDefinition`/panel-code (type) vs `DiagnosticReport` (instance)
split. An observation joins a group through `group_id`; it reaches the panel only transitively, via
its group.

**An observation never FKs `panel_term`.** The only structural links an observation has are
`term_id → value_term`, `unit_term_id → unit_term`, and `group_id → observation_group`. The panel is
a property of the *group*, not of any member observation. `group_id` is **nullable**: lone telemetry
(a single streamed CGM sample) is a valid ungrouped observation and can still fire a trigger on a
single `value_term` (§3b); grouping is only for bounded, atomically-posted panels, whose completion
fires a `panel_term` trigger.

**No nesting on either axis — one level of composition, deliberately.**

- *Definition level:* a panel cannot contain a panel. `panel_member.member_term_id → value_term`
  only, so a panel's members are always leaves. A "super-panel" is modeled by **flattening** (listing
  the union of leaf members), which keeps completeness (`min_points` per member) non-recursive and
  every panel-contract binding well-formed by construction.
- *Instance level:* a group cannot contain a group. A group's members are observations (leaves),
  never sub-groups. Cross-group aggregation — a VVUQ "day" spanning meals + a CGM session (§6) — is a
  **query** over user + day + term, not a structural nesting.

So the composition axis is `panel_term → panel_member → value_term` (definition) mirrored by
`observation_group → observation → value_term` (instance), joined by the single type→instance link
`observation_group.panel_term_id → panel_term`.

### Shape: provenance, immutability, and what is derived

The observation and group tables carry only what cannot be derived. Four columns fall away once
provenance is an FK and the ontology carries the group's kind:

- **`source_type` is dropped — provenance is derived from `executable_request_id`.** `executable_request_id` becomes
  a real FK to the producing `executable_request` (§3b); an observation is executable inference iff it has
  one, and measured/telemetry iff `executable_request_id IS NULL`. There is no `source_type` string to keep in sync.
  The verified/measured-only reader gate becomes `executable_request_id IS NULL` (§6).
- **The executable is the primitive; the service is derived.** Every unit of produced work is an
  `executable_request`; the *service* it ran under is just `executable_request.service_request_id`, never
  stored twice. So **all data-production provenance is executable-level** — `observation`,
  `observation_group` (the fitted-params bundle *is* saved per step, not only the terminal output), and
  `prediction` all FK the producing `executable_request`, and any service/method rollup is derived.
  The **one deliberate exception is `nudge` → `service_request`** (§5): a nudge is not production
  provenance but a **subscription** artifact — you enroll in a *service* to receive nudges and the
  notifiable is service-scoped — so service-level is the correct grain there.
- **`observation_group.group_type` is dropped — the kind comes from the ontology.** A group's kind
  (OGTT / CGM session / …) is already fully determined by the `panel_term` it instantiates
  (`panel_term_id`). A redundant `group_type` enum could only agree or disagree with the panel; the
  panel is the single source of truth, so `observation_group_type` is removed.
- **`observation_group.status` is dropped — a group is not a state machine, and panel auto-complete
  is removed.** A group is immutable and simply *is*: the panel is a **bounded, atomically-posted**
  event validated against `panel_member.min_points` at post time —
  a malformed batch is rejected, a valid one is written once and fires its `GROUP_COMPLETE` trigger
  once. There is no `OPEN→COMPLETE` promotion to track and nothing is ever "CONSUMED" (an observation
  is not consumed; the trigger firing once on the atomic post makes the CONSUMED re-fire guard
  unnecessary). The incremental panel auto-complete logic is **deprecated and removed**;
  `observation_group_status` goes with it.
- **`observation_group.metadata` is dropped.** A stringly-typed catch-all has no role once the group
  is immutable and every meaningful field is a typed column; anything worth storing earns a column.
- **`executable_request_id` is a real FK**, nullable — `NULL` = a user-posted group, non-null = the run
  that produced it (e.g. a fitted-params group). Under immutability the run/stub is written first, so the
  constraint holds.

**`observation` and `observation_group` are immutable** — bitemporal per the top-of-document
declaration, so the `time_added`/`time_deleted` transaction columns are not repeated in the ERD
below. The former bare `timestamp` is renamed **`measured_at`** (the valid-time event column), which
*is* shown because it is domain data the reader needs.

**Context references conceptual terms.** `observation_context.context_term_id` names the device /
method / site / activity / focus that qualifies a measurement; these are **conceptual** anchors
(open-world), not the platform's own operational value/panel/unit/structural terms.

> **OPEN QUESTION — how CONCEPT is represented, and whether the binding is positively typed.** Two
> unresolved, linked choices: **(a)** does CONCEPT stay *absence* from the four operational tables
> (§1), or does it get its own `concept_term` satellite (a fifth kind, positively classified)? and
> **(b)** how is `context_term_id` then guaranteed to be conceptual and not a value/panel/unit/
> structural term? If CONCEPT is absence, the binding can only be enforced *negatively* — a
> CHECK/trigger that `context_term_id ∉ vw_operational_terms` — because a view can't be an FK target;
> a `concept_term` satellite would allow a real FK but drags open-world vocabulary into the closed
> layer, cutting against the two-layer split. Leaning: absence + negative CHECK, but **unresolved**.
> Coupled to the STRUCTURAL open question below (if an `AT_SITE` body site is the *same* term as a
> STRUCTURAL viz target, an `∉ operational` rule would wrongly reject it).

- **Unit lives on the observation, as a column.** A measurement has exactly one unit, so `unit_term_id`
  is a first-class FK into the `unit_term` table (§1), not a term type and not a value-shape schema
  check. Per the one-way bridge the target is the platform's own operational unit; a UCUM/QUDT code
  maps onto that unit conceptually. This is why there is no `UNIT` term class.
- **Context is a typed term-bag with fixed roles.** `observation_context` qualifies an observation with
  role-tagged term references — the device it was measured by, the method used, the body site, the
  activity it happened during, what it is about. The `role` enum is closed and platform-owned
  (standard-agnostic verbs); the term VALUE comes from any ontology, so SAREF is just one vocabulary for
  a `MEASURED_BY` value, never a privileged binding. This is the FHIR observation-context pattern (typed
  slots device / method / bodySite / focus) generalized to one table with a role column.
- **Column vs bag is decided by cardinality, not importance.** A role becomes a COLUMN on `observation`
  only when single-cardinality is a *definitional* invariant: `unit_term_id`, observed-property
  (`term_id`), and subject (`user_id`). Roles that are only *usually* one stay in the bag — `DURING` is
  inherently multi-valued (it can be raining and cycling at once), and device / method / site are kept
  in the bag by default until one proves reliably single-valued (promoting a bag role to a column later
  is cheap; demoting a column back to the bag is not). The choice is invisible to the graph: under the
  KG-as-union, a column FK and a context row project the same derived edge.

```mermaid
erDiagram
    user ||--o{ observation : "observed for"
    user ||--o{ observation_group : "observed for"
    value_term        ||--o{ observation         : "term_id (VALUE half of vw_observable)"
    unit_term         ||--o{ observation         : "unit_term_id (exactly one unit)"
    observation_group ||--o{ observation         : "group_id (nullable — lone telemetry is ungrouped)"
    panel_term        ||--o{ observation_group   : "panel_term_id (type → instance; also gives the kind)"
    executable_request    ||--o{ observation         : "executable_request_id (NULL = measured)"
    executable_request    ||--o{ observation_group   : "executable_request_id (NULL = user-posted)"
    observation       ||--o{ observation_context : "qualified by"
    term              ||--o{ observation_context : "conceptual context value (∉ vw_operational_terms)"

    observation {
        uuid id PK
        uuid user_id FK
        uuid term_id FK "observed property → value_term (exactly one; the VALUE half of vw_observable)"
        uuid unit_term_id FK "the measurement's unit → unit_term (exactly one)"
        uuid executable_request_id FK "→ executable_request; NULL = measured/telemetry. Real FK; inference-ness derived (no source_type)"
        uuid group_id FK "→ observation_group (NULLABLE; ungrouped telemetry is valid)"
        boolean is_hypothetical
        json value
        timestamp measured_at "time of measurement (valid time); immutable — tx columns by convention"
    }
    observation_context {
        uuid id PK
        uuid observation_id FK
        uuid context_term_id FK "conceptual anchor (OPEN: absence+CHECK vs concept_term satellite)"
        observation_context_role role "MEASURED_BY|USED_METHOD|AT_SITE|DURING|ABOUT"
    }
    observation_group {
        uuid id PK
        uuid user_id FK
        uuid panel_term_id FK "→ panel_term (the definition this occurrence instantiates; also gives the kind)"
        uuid executable_request_id FK "→ executable_request; NULL = user-posted. Real FK"
        timestamp measured_at "event time (valid time);"
    }
```

### 3b · Executable manifestation

A trigger invokes a `service_version`; each ordered step runs an `executable_version` in isolation,
recorded as an `executable_request`; a run's outputs are written back into the observed view (§3a) —
observations or observation_groups, tagged with `executable_request_id` — and the combined workflow result is
the `service_request` output.

```mermaid
erDiagram
    user           ||--o{ service_enrollment : "enrolled in"
    service_version    ||--o{ service_enrollment : "pinned by"
    user           ||--o{ service_request    : requests
    service_version    ||--o{ service_request    : "invoked as"
    service_request    ||--o{ executable_request     : "step records"
    vw_observable ||--o{ service_trigger     : "term trigger"
    executable_version ||--o{ executable_request     : "executed as"
    executable_request     ||--o{ observation        : "executable_request_id → produces (value half of vw_observed; §3a)"
    executable_request     ||--o{ observation_group  : "executable_request_id → produces (panel half of vw_observed; §3a)"
    service_version    ||--o{ service_trigger        : declares

    service_enrollment {
        uuid id PK
        uuid user_id FK
        uuid service_version_id FK "the version the user runs; service derived via service_version.service_id"
    }
    service_request {
        uuid id PK
        uuid service_version_id FK
        uuid user_id FK
        request_status status
        boolean is_hypothetical "what-if driver; stamped onto produced observations (§3d)"
    }
    executable_request {
        uuid id PK
        uuid service_request_id FK
        uuid executable_version_id FK
        json input_payload
        json output_payload
        int execution_ms
        run_status status "recorded terminal outcome: COMPLETED | FAILED | SKIPPED"
        text error_log "exception string on failure; NULL otherwise (the diagnosable-failure home)"
    }
    service_trigger {
        uuid id PK
        uuid service_version_id FK
        uuid term_id FK "virtual FK (single vs group firing derived from its kind)"
    }
```

- **A service is invoked as a `service_request`** — the canonical **run_id**; each step is one
  `executable_request` tracing which `executable_version` ran and its I/O payloads. It is named
  *request*, not *run*, because it does not promise completed work. It is the **immutable per-step
  record** (the provenance anchor for `executable_request_id`). It records the step's **outcome** —
  `status` (terminal `COMPLETED`/`FAILED`/`SKIPPED`) and, on failure, the `error_log` (the diagnosable
  failure home, now that `runner_diagnostics` is dropped, §3c) — but **not** the *live* in-flight state:
  step ordering and the enqueued/running dispatch state live in the §3c orchestration tables. So
  `executable_request` carries **no `step_order`** (order is in `service_version.workflow_definition`;
  sequence is recoverable from `time_added`; §3c holds `step_order_counter` / `step_id`), and its
  `status` is the **recorded outcome** — deliberately distinct from `workflow_run`'s **live dispatch**
  status (the working-state/record split, §3c). `executable_version` /
  `service_version` are append-only, so a historical request stays pinned to the exact version that
  executed (§2). *`service_request.output_payload` was also dropped — the combined result is the
  observations it produced (`executable_request_id`) / `workflow_execution.step_outputs`, derived at read.*
- **Enrollment binds one `service_version`, immutably** *(designed, §2).* `service_enrollment` is just
  `user_id` + `service_version_id` — the exact version the user runs. The conceptual **service is
  derived** (`service_version.service_id`), so no separate `service_id` column. There is **no status
  column and no `auto_update`**: the row is immutable like every other table here, and **unenrollment is
  a soft-delete** (`time_deleted`, per the top-of-doc convention); an active enrollment is
  `time_deleted IS NULL`. **Changing version = re-enroll** — soft-delete the old row, insert a new one
  pinned to the new `service_version` — which is safe by the frozen contract (§2, identical I/O across
  versions). There is no `auto_update` opt-in: "follow latest" is just re-enrolling, and the
  immutable history of what a user was enrolled in stays intact.
- **Triggers.** A `service_trigger` names one **external free input** — its `term_id` is a **virtual FK
  → `vw_observable`** (physically a real FK to `term`; the *∈ vw_observable* restriction is a CHECK /
  upload validation, since a view can't be a FK target — the same pattern as `executable_term`, §2). The
  firing mode is **derived from that term's kind, not stored**: a `value_term` input can only arrive as
  one leaf observation (fires on that single observation); a `panel_term` input can only arrive as a
  complete group (fires when the panel is posted — atomically, validated once, so exactly once, no
  `CONSUMED` guard). This is why `condition_type` was dropped — it duplicated the value/panel split
  already carried by `vw_observable`. The trigger term must be an *external* free input (not a
  platform-supplied one like the meal sequence, §6).
- **The per-user listener set is derived, not stored.** Which of a user's enrollments fires on an
  incoming term is `user`'s active enrollments ⋈ `service_version` ⋈ `service_trigger` — a plain
  **view**, never a stored table. A per-enrollee *materialised* `trigger_subscription` table is
  deliberately **not** kept: nothing needs to populate it, so the ingress reader always derives the
  set on the fly (it is a view in disguise). The one thing that would justify materialising — a per-user
  `is_enabled` toggle to mute a single auto-run without unenrolling — is not part of the model; if it is
  ever wanted, that is the reason to bring back a real table, otherwise the view stands.
- **Outputs are written back into the observed view (both halves).** An executable's contract binds
  `vw_observable` = `value_term` ∪ `panel_term` (§2), so its OUTPUTs land in whichever half the term is:
  a value-typed output is an ordinary `observation`, a panel-typed output an `observation_group` (§3a) —
  together the **instance-level observed view `vw_observed` = `observation` ∪ `observation_group`**, the
  runtime twin of the type-level `vw_observable`. Both halves are provenance-tagged with `executable_request_id`
  (a real FK on the instance rows → the run). That FK is exactly the measured-vs-inference distinction,
  and the run/stub row is written first so the constraint holds.
- A finished run's output observations feed two downstream concerns: **Nudging** (§5) turns a watched
  output term into a user nudge, and **VVUQ** (§6) freezes a predicted series for scoring.

### 3c · Orchestration & operational state

`workflow_execution` / `workflow_run` externalise the per-workflow state the orchestrator would
otherwise hold in memory (`workflow_execution.service_request_id == service_request.id`), so the
orchestrator is **stateless** and N instances run as competing consumers. The same rows are the throughput/backlog
source, and the heartbeat tables give the management plane its liveness counts.

```mermaid
erDiagram
direction LR
    workflow_execution ||--o{ workflow_run : "step dispatch"
    workflow_execution ||..|| service_request : "conceptual key (PK == service_request.id)"
    workflow_run ||..|| executable_request : "conceptual twin (one per step)"
    orchestrator ||..o{ workflow_execution : "advances (any instance; not owned)"
    
    runner {
        string id PK "instance identity - natural key"
        runner_status status "ACTIVE/IDLE/UNAVAILABLE"
        timestamp last_heartbeat
    }
    orchestrator {
        string id PK "instance identity - natural key"
        timestamp last_heartbeat
    }
    workflow_execution {
        uuid service_request_id PK "== service_request.id (1:1)"
        workflow_execution_status status "RUNNING|COMPLETE|FAILED"
        json step_outputs
        json completed_steps
        int step_order_counter
        timestamp created_at
        timestamp finished_at
    }
    workflow_run {
        uuid run_id PK "per-step dispatch id (== the runner's run_id)"
        uuid service_request_id FK
        text step_id
        timestamp dispatched_at
        timestamp finished_at
        int execution_ms
    }

```

- **The two pairs are one 1:N skeleton seen from both sides.** `workflow_execution` / `workflow_run`
  is the orchestrator's **private, mutable working-state** twin of the **immutable record**
  `service_request` / `executable_request` (§3b). The skeleton is identical — *one parent per service
  invocation, N children one-per-step* — and the two sides are bridged by **identity, not a FK**:
  `workflow_execution.service_request_id` **is** `service_request.id` (one execution row per request,
  the PK reused verbatim), and each `workflow_run` is one dispatched step, the live counterpart of one
  `executable_request`. What differs is the **role**: `service_request` / `executable_request` are the
  durable, user-facing provenance anchor that observations FK to (the *record of what ran*);
  `workflow_execution` / `workflow_run` are the row-lockable engine scratchpad that makes the
  orchestrator **stateless** — `workflow_execution` serialises the in-flight engine internals (the
  frozen workflow definition, `step_outputs`, `completed_steps`, `step_order_counter`), and `workflow_run`
  is a lock-free **reverse index** (`run_id → workflow`) so any of N competing-consumer instances can
  resolve an inbound result that carries only a `run_id`. It is a deliberate **split between the durable record and the mutable working state**: the record
  side is written once and never mutated; the state side is updated under a row lock on every step.
  The cost is **duplicated columns, not duplicated tables** — `status`, the dispatch/finish timestamps,
  and the I/O payloads live on both sides (`workflow_run.execution_ms` == `executable_request.execution_ms`;
  `workflow_execution.status` ≈ `service_request.status` under a different enum). The **dashed lines**
  above draw exactly this identity bridge (`workflow_execution` ⇢ `service_request`, `workflow_run` ⇢
  `executable_request`) — a *conceptual key*, not a stored FK. We **keep** this working-state/record split (rather than
  folding the working-state tables into the record) — the reasoned design choice below.
- **`runner_diagnostics` is removed — the failure is already on `executable_request`.** In code the
  per-step record (`executable_request`) already carries **`status`** (`…|FAILED|…`) and an
  **`error_log`** text column: a failed step is *deliberately* persisted there with `status = FAILED` and
  the exception string in `error_log` — the code comment reads *"persist the run regardless of outcome so
  a failed model run is tied to the request … `error_log` makes the failure diagnosable."* So the error
  **is** received by the executable request. `runner_diagnostics` stored the *same* error + inputs +
  outputs + `execution_ms` + status a second time, and **nothing ever read or joined it** — its
  `executable_request_id` bridge FK was never populated (the diagnostics message carries the orchestrator's
  `run_id`, not the `executable_request` identity), and the "recent runs" view reads `executable_request` alone.
  The **only** thing it held that the record does not is **which physical `runner`** executed the step. So
  the table is dropped; if per-run runner attribution is wanted it is a single nullable **`runner_id` FK
  on `executable_request`**, not a duplicate table. (`runner` itself stays — it is the liveness heartbeat
  behind System Performance.)
- **`operations_log` and `system_audit_log` are removed.** Both were prior "management schema" tables with
  **no reader**: `operations_log` a generic write-only event sink (which also duplicated the diagnostics
  payload), and `system_audit_log` a fully-dormant zero-trust audit stub (real DDL + ORM, zero writers,
  zero readers). Neither is orchestration state and neither earns its place; they are dropped from the
  model. *(Reconsider-if: real per-actor authorization auditing is later built — then a purpose-built,
  actually-read audit table returns.)*
- **A `workflow_execution` is advanced by an orchestrator, but no orchestrator *owns* it.** The pool is
  **stateless competing-consumers**: on each step, whichever instance wins the row-lock advances the
  workflow, so successive steps of one run can be driven by *different* instances.
  Storing an `orchestrator_id` on `workflow_execution` would therefore record only the *last instance to
  touch it* — a transient value that goes stale immediately and dangles when that instance restarts
  (its `id` is an ephemeral hostname). So the link is drawn as a **dashed, non-owning** relation
  (`orchestrator ⇢ workflow_execution`) and **no FK is stored**. *(If a live "which instance is working
  on what" view is ever wanted, add a nullable `last_advanced_by` for display only — never a
  provenance key.)*
- **Design choice — keep the working-state tables separate; do *not* merge them into the record.** The
  two `workflow_*` tables are 1:1 (execution) and 1:1-per-step (run) with the record tables, and much of
  what they hold *looks* removable — `step_outputs` ≈ the steps' `output_payload`, `completed_steps` ≈
  the terminal-status steps, and the workflow-definition snapshot = the frozen `service_version.workflow_definition`. It is tempting to
  make `executable_request.id` the dispatch `run_id` and let the orchestrator work directly on
  `service_request` + `executable_request`, deleting both `workflow_*` tables. **We deliberately do
  not**, because the apparent redundancy is the intended cost of a **deliberate split** between the
  orchestrator's *command state* and the durable *record*, and merging would trade four real properties
  for cosmetic parsimony:
  1. **Single-writer-per-table ownership.** The orchestrator is the sole writer of `workflow_*`;
     `user_data_manager` is the sole writer of `executable_request` + `observation`. Merging makes the
     record a table written by **both** services — the orchestrator at dispatch, `user_data_manager` at
     completion — breaking the platform's single-writer service-boundary discipline.
  2. **A self-contained, message-driven orchestrator.** The orchestrator rebuilds its state from its own
     rows, populated straight from the result **message** — it never reads another service's tables.
     Deriving `step_outputs` from `executable_request.output_payload` (written by `user_data_manager`)
     would couple the orchestrator's advance/resume to a downstream service's write, introducing the very
     cross-service dependency and race the split exists to eliminate.
  3. **Atomic record write.** Today one transaction writes a step's `executable_request` **and** its
     `observation` rows together; merging would split that atomic write across two services.
  4. **Attempt vs. outcome granularity.** `workflow_run` records every *dispatch attempt* (including
     timed-out re-fires); `executable_request` records the *completed logical step*. Different grains —
     the merge conflates them.

  So `workflow_run.status` (live dispatch state) and `executable_request.status` (recorded outcome) hold
  the same value at rest but play different roles: this is the intended shape of that split, **not** accidental
  duplication. The only genuinely removable copy is the workflow-definition snapshot (re-readable from the immutable
  `service_version`); the rest of the "duplication" is the price — knowingly paid — of a horizontally
  scalable, crash-recoverable, single-writer orchestrator. Full rationale + the rejected merge:
  [[Decisions/workflow-state-vs-record-cqrs-split]].

> **Instance liveness.** Each scaled instance reports a heartbeat (the **System Performance**
> page). `runner` tracks executable_runners (their reported `busy`/`free` normalises to the `runner_status`
> enum `ACTIVE`/`IDLE`); `orchestrator` tracks orchestrators, which write their heartbeat
> **directly** to the database from a heartbeat process (the runner heartbeat instead arrives over the bus
> and is written by `management_data_manager`). Liveness is DB-derived (registered = checked
> in recently, active = heartbeat within a freshness TTL) and therefore **independent of the
> message-bus topology**. The row-locked advance critical section + the stalled-sweep backstop
> are in [dynamic-architecture.md](dynamic-architecture.md) §7.

### 3d · What-if

What-if is **not a separate structure** — it is regular observations and runs carrying
`is_hypothetical=true`. The same `observation` and `service_request` tables (§3) hold
counterfactual data alongside real data; one boolean separates the two, and every *real* analysis
filters `is_hypothetical=false`. So a "what would happen if…" exploration reuses the entire
runtime path — enrollment, triggers, executable runs, output observations — with no parallel store.

- **Where the flag lives.** `observation.is_hypothetical` and `service_request.is_hypothetical`
  (both in the §3 diagrams). A hypothetical run's outputs are written as ordinary inference
  observations (`executable_request_id` set — §3a), just flagged.
- **The verified-only gate.** Every real reader filters `is_hypothetical=false`. In particular the
  VVUQ tournament (§6) gates its meal sequence, params bundle, prediction rows, and scores on it,
  so a what-if can never contaminate a verified result.
- **Concrete instance — Food What-If.** The per-service "Food What-If" dashboard
  (`MealSequencePanel`, a CONTROL widget — §4) lets a user enter a *hypothetical* day's meals and
  reuse their fitted EDES params to preview an alternative curve. It rides a manual
  `is_hypothetical` run, passes the meal sequence **inline** to the `accumulate` step, and
  is **never** written as `HDT-EDES-MEAL-DOSE` observations — so it produces no `prediction` row
  and triggers no scoring. The VVUQ standings are byte-identical before and after any number of
  what-ifs.

---

## 4 · Visualization

Widgets bind to `term`s from §1 and render the value shapes a service produces. A **service** owns a
**dashboard**; a dashboard contains **widgets**; each widget is rendered by a registered **visual
component** and bound to the observable terms that feed it. Conditional styling (thresholds, body-map
colouring) is a separate **widget rule**.

```mermaid
erDiagram
    service          ||--o{ dashboard                 : owns
    dashboard        ||--o{ widget                    : contains
    visual_component ||--o{ widget                    : "rendered as"
    visual_component ||--o{ component_supported_data  : "renders shape"
    data_type        ||--o{ component_supported_data  : "supported by"
    widget           ||--o{ widget_data_binding       : "bound to terms"
    vw_observable             ||--o{ widget_data_binding       : "feeds (∈ vw_observable)"
    value_term       ||--o| vw_observable                      : OBSERVABLE
    panel_term       ||--o| vw_observable                      : OBSERVABLE
    widget           ||--o{ widget_rule               : "conditional styling"
    vw_observable             ||--o{ widget_rule               : "tested value (∈ vw_observable)"
    structural_term  ||--o{ widget_rule               : "render target"
    data_type  ||--o{ value_term :"typed by"

    dashboard {
        uuid id PK
        uuid service_id FK 
        string name
        text description
        timestamp created_at
    }
    visual_component {
        uuid id PK
        string name UK
        string component_key UK "join to the frontend renderer registry"
        text description
    }
    component_supported_data {
        uuid visual_component_id PK,FK
        uuid data_type_id PK,FK
    }
    widget {
        uuid id PK
        uuid dashboard_id FK
        uuid visual_component_id FK
        string title
        json layout_config "{x,y,w,h} grid position"
        json display_config "presentational only — NOT units/thresholds/targets"
    }
    widget_data_binding {
        uuid id PK
        uuid widget_id FK
        uuid term_id FK "∈ vw_observable; unit comes from the term"
    }
    widget_rule {
        uuid id PK
        uuid widget_id FK
        uuid source_term_id FK "tested value, ∈ vw_observable"
        uuid target_term_id FK "→ structural_term; NULL = the widget itself"
        json condition
        json visual_state
        int priority
    }
```

Constraints: `UNIQUE(service_id, name)` on `dashboard`; `UNIQUE(widget_id, term_id)` on
`widget_data_binding`; composite `PRIMARY KEY(visual_component_id, data_type_id)` on
`component_supported_data`; `UNIQUE(widget_id, priority)` on `widget_rule`, so the ascending-priority
"first match wins" is deterministic.

**A widget rule may only test an observable.** `widget_rule.source_term_id` is a physical FK to
`term` restricted to `∈ vw_observable` (`value_term ∪ panel_term`) by a write-time CHECK — the
same virtual-FK-to-view pattern `executable_term` uses in §2: a rule tests a measurement, so a UNIT, a
CONCEPT, or a render target is rejected. `widget_data_binding.term_id` is *intended* to carry the same
restriction, but a binding legitimately feeds a conceptual **parameter bundle** to a panel today (an
EDES `*-PARAMS` output, `data_type = CONCEPT`, is bound to the fitted-parameter `MetricSetPanel`), so
that CHECK is deferred until parameter bundles are decomposed into panels (∈ `vw_observable`); until
then the binding contract stays code-resolved. A widget binds a *set* of terms (a `MetricSetPanel` or
an overlay is the normal case), which is why the binding is its own table, not a column.
(`widget_rule.target_term_id`, by contrast, is a **real** FK — `structural_term` is a physical table,
not a view.)

**This binding is live end-to-end.** A dashboard rule `plasma-glucose ≥ threshold → HDT-ANATOMY-PANCREAS`
is uploaded, resolved to its `structural_term`, and served with the term's `render_key`; the body-map
widget resolves the SVG group `g[id=render_key]` and recolours the organ (ascending-priority, first
match wins) as the value crosses the threshold during playback. The anatomy asset's group ids were
aligned to the ontology `render_key`s so the ontology term drives the visual directly, with no
hard-coded organ table in the frontend.

**Units and thresholds come from the model, not from a config blob.** A widget's display **unit** is
resolved from its bound term's `observation.unit_term_id` (§3); `display_config` no longer carries a
`unit` copy (an explicit display-unit override is added only when a widget must force one canonical
axis unit across mixed-unit points). **Conditional styling** — thresholds, warning colours, the
red/amber body-map organ — lives in `widget_rule` (`condition` + `visual_state`), the one home the
model already provides. `display_config` shrinks to genuinely presentational settings not worth
normalising (a colour, an axis label).

> **Why the old `display_config` grab-bag was dropped.** A single `display_config` labelled
> "thresholds, units, render-target keys" silently duplicated three facts the model already owns:
> `unit_term_id` (§3), `widget_rule` (conditional styling), and the structural render target. That
> duplication is exactly *why* `widget_rule` sat unused — the blob quietly did its job. Splitting the
> three facts back onto the tables that own them removes the redundancy and gives `widget_rule` a
> reason to exist. What legitimately stays in `display_config` is only cosmetic (colours, labels).

**`visual_component` is a two-part registry joined by `component_key`.** The DB row is a seeded,
closed reference table (grows by schema extension): it is the palette the management UI offers and the
**validation gate** an upload checks a `component_key` against. The actual frontend renderer and its
front-end-only metadata (icon, default layout, config fields) live in the frontend widget registry,
keyed by the same `component_key` string — that string is the sole contract between the two halves.
The registry holds display widgets (TimeSeriesPanel, ScalarPanel, MetricSetPanel, ClassificationPanel,
DiagnosisStrip, BodyMapLayer, TimeSeriesPlayback) **and interactive control widgets** (RunBrowserPanel,
ScenarioRunnerPanel, CoefficientControlPanel, FoodLogPanel, OgttInputPanel, MealSequencePanel,
PlaybackPanel). The VVUQ tournament surfaces (`PredictionAccuracy` / Tournament / Overlay) are
**screen-level** components, not dashboard widgets, so they are not in the registry (§6).

**`component_supported_data` — the capability gate (kept, and cheap).** It is a small allow-list of
which render shapes (`data_type`s) a component can display — the rule that stops a line graph being
bound to a boolean. It is worth keeping and easy to build: a two-column composite-PK junction seeded
once per component, enforced by a single join at dashboard upload (does every bound term's shape
appear in its widget's component's allow-list?). It is the **platform-side** half of the guarantee —
the management API can reject a nonsensical dashboard without deferring to the frontend, in keeping
with the ontology-first, validate-at-upload philosophy. One nuance: the render "shape" set here (a
component may accept `SCALAR`, `TIME_SERIES`, a `CONTROL` input, …) is a *render category* broader
than the leaf value shape a `value_term` carries, and a `panel_term` has no `data_type` at all — so
the check maps a panel to its members' shapes.

**Control widgets write; this section draws only the read path.** The interactive widgets in the
registry drive **inputs** — an `OgttInputPanel` posts an OGTT panel, a `MealSequencePanel` drives an
`is_hypothetical` run (§3d), a `CoefficientControlPanel` overrides params. That write path is modelled
in Runtime (§3 / §3d); §4 models only how a term is displayed. A control widget is a registry row like
any other, distinguished by supporting the `CONTROL` render shape in `component_supported_data`; what
it writes is not a §4 concern.

### Structural terms — a platform anatomy ontology (resolves the STRUCTURAL open question)

STRUCTURAL is now a real operational kind. A widget rule can restyle a body-map region — colour the
pancreas amber when a glucose value crosses a threshold — and that region is addressed by a **term**,
not a bare string key. The render targets are terms in a small platform-owned system, **`HDT-ANATOMY`**,
seeded exactly like `HDT-EDES` and `HDT-CARDIO`: one term per addressable region the anatomy assets expose
(pancreas, liver, skeletal muscle, …), each with a `structural_term` row whose `render_key` is the
group id the frontend resolves in the vector asset. `widget_rule.target_term_id` FKs `structural_term`; `NULL` means the
rule restyles the whole widget rather than a sub-region.

This is a natural extension, not new machinery. The ontology already carries multiple systems,
per-system terms, and cross-system relations, so `HDT-ANATOMY` is one more domain system. It is a
platform-owned system of **37 terms**: 7 system-level views + the **18 individually addressable organs**
the whole-body anatomy asset exposes as addressable groups + 12 named skeletal parts, each term carrying
a `render_key` (the group id in the vector asset) and an asset name. Where an asset does not yet expose a
matching group — the muscle and skeleton assets are single, unsegmented graphics today — the term is
flagged `addressable=false`, which names the gap precisely: segment that asset into addressable groups
to make the part bindable. Binding then works exactly like every other term binding, and a body region
becomes a first-class, addressable, ontology-anchored target.

> **Why this is an openness argument — portable render targets across platforms.** Because a render
> target is an ontology **term** (not a hardcoded asset string), *any* external visualization embedded in
> the platform — a third-party dashboard, an anatomy viewer, a chart embedded from
> another platform — can be made bindable the same way. It publishes its own structural terms (the
> regions it exposes, each with a `render_key` into its own markup) as a small ontology, and the host
> then knows exactly how to bind its data-bearing observable terms onto that external view's inserted
> targets. The embed contract becomes "here are the structural terms I expose"; the host maps
> observations onto them through the same `widget_data_binding` / `widget_rule` path, with **no shared
> code — only a shared ontology**. Our `HDT-ANATOMY` body map is simply the first instance of that
> contract. This is the data-model expression of the platform's openness goal (EHDS\cite{RegulationEU20252025a} / EDITH\cite{edithEdithRoadmap2025}): a
> visualization, like a model, is onboarded by *declaring an ontology contract*, not by hardcoding an
> integration — so a viz built on another platform can be dropped in and bound as long as it names its
> structural terms.

> **Why not reuse SNOMED body-structure concepts as the render targets?** SNOMED already has
> body-structure codes (e.g. *Pancreas*), and a body site is also what an `AT_SITE` observation context
> points at (§3). Reusing the same term does **not** work: a term is exactly **one** operational kind,
> so making a SNOMED body-structure term STRUCTURAL would stop it being a pure CONCEPT for the `AT_SITE`
> context, and the `context_term_id ∉ vw_operational_terms` CHECK (§3a) would then reject it. So the
> render target is a **distinct** platform `HDT-ANATOMY` term that `ALIGNS_WITH` its SNOMED body
> structure through a conceptual relation. The clinical body site stays conceptual; the viz render
> target is operational; the knowledge graph still links the two. This keeps the STRUCTURAL decision
> from colliding with the still-open CONCEPT question (§3a).

> **Immutability — the viz-config subtree is mutable admin config.** `dashboard`, `widget`,
> `widget_data_binding`, and `widget_rule` are authored by a dashboard-manifest upload and re-derived
> on re-upload, so they are deliberately **exempt** from the bitemporal convention (no `time_added` /
> `time_deleted`; the plain `dashboard.created_at` is enough). `visual_component`,
> `component_supported_data`, and the `HDT-ANATOMY` terms are seeded reference data that grows by
> schema extension. This is the one place the document's default "every table is immutable" is opted out of,
> by design — stated here so the omission reads as a decision, not an oversight.

---

## 5 · Nudging

A *finished run's output term* (from §3) becomes a user nudge — but only for the service that
produced it. An admin rule watches an output term; a per-user override opts in or out; a delivered
`nudge` is the history the user UI reads.

```mermaid
erDiagram
    term               ||--o{ notifiable       : watches
    notifiable         ||--o{ user_notifiable  : "overridden by"
    service            ||--o{ notifiable       : scopes
    user           ||--o{ user_notifiable  : "opts in/out"
    user           ||--o{ nudge            : receives
    notifiable         ||--o{ nudge            : "emitted as (pinned revision)"

    user_notifiable {
        uuid id PK
        uuid user_id FK
        uuid notifiable_id FK "→ the live rule revision; carried forward when the rule is superseded"
        boolean enabled "override; absence → enabled_by_default"
    }
    nudge {
        uuid id PK
        uuid user_id FK
        uuid notifiable_id FK "→ notifiable — PINNED to the rule revision in force at send time; always resolves (revisions are never physically deleted), so the message and the watched term are DERIVED through it, not copied"
        uuid service_request_id FK "→ service_request — deliberately service-level (the ONE exception to executable-as-primitive): a nudge is a SUBSCRIPTION artifact, you enroll in a service to receive them (notifiable is service-scoped)"
        timestamp sent_at
        timestamp read_at "set by supersede, never flipped in place"
    }
    notifiable {
        uuid id PK
        uuid service_id FK "scope to service.id"
        uuid term_id FK "the watched output term"
        notifiable_condition condition_type "PRESENT|THRESHOLD_GT|THRESHOLD_LT"
        float threshold "THRESHOLD_* only"
        text message "nudge copy"
        boolean enabled_by_default
    }
```

A `notifiable` is an admin rule materialised from a service manifest's `notification` block,
**scoped to `service_id`** — its identity is `(service_id, watched term, condition_type)`, unique
among **live** rows, with the term taken by its **stable `(system, code)` identity** per §1, *not*
the pinned revision id (a §1 term carry-forward advances the live rule's pinned `term_id` without
changing which rule it is). `user_notifiable` is the per-user opt-in/out override, and `nudge` is
the delivered history the user UI reads (see
[dynamic-architecture.md](dynamic-architecture.md) §6). All three tables are **immutable**
(bitemporal per the document default — the transaction-time columns are carried by convention, not
drawn).

> **Notifiables replace ADVICE terms.** A `notifiable` watches an OBSERVABLE output term
> under a condition and emits the advice copy as its `message`. That makes the former `HDT-ADVICE-*`
> ontology terms redundant, so they are removed from the ontology and from executable contracts: advice is
> a delivery rule over an observable, not a term an executable outputs. A diagnosis, by contrast, stays a
> first-class OBSERVABLE (a verifiable assertion) and is exactly what a notifiable watches.

> **Immutability — §5 follows the bitemporal default: medical-device-grade traceability.** *(Revises the
> earlier §5 mutability exemption — owner's call: a recommendation delivered to a person may never be
> deleted, and neither may the rule state that produced it.)* All three nudging tables are **immutable**
> under the document's bitemporal convention; the viz-config subtree (§4) is now the single remaining
> exemption.
> - **`notifiable`** — a manifest re-upload never deletes a rule. A **same-identity** edit (message,
>   threshold, `enabled_by_default`) **supersedes** it (stamp `time_deleted`, insert the successor
>   revision; unchanged rules keep their live row), and the revision chain is the audit trail of exactly
>   which advice logic was in force at any moment. A re-upload that changes the **watched term or the
>   condition changes the rule's identity**: that is a *terminal* soft-delete of the old identity plus a
>   fresh first revision of the new one — deliberately **no revision chain across them**, because it is a
>   different rule.
> - **`user_notifiable`** — an opt-in/out toggle is a **supersede**, so the consent history is itself
>   traceable. On a **same-identity** rule supersede, live overrides are **carried forward** onto the
>   successor revision (§1's supersede-carries-live-relations-forward pattern) **in the same
>   transaction** that supersedes the rule — the forwarded override is itself a supersede of the old
>   override row, so the consent chain is unbroken and no read can ever observe a live rule revision
>   without its consent state (an opted-out user must never fall back to `enabled_by_default` in a
>   carry-forward window). Consent **never transfers across an identity change**: a removed or
>   re-identified rule closes its overrides with it — a user's opt-out of one rule must not silently
>   apply to a semantically different one.
> - **`nudge`** — write-once; marking it read is a **supersede** whose successor row is a *verbatim copy
>   with only `read_at` set* (the send-time pin and the `(user, notifiable, service_request)` identity
>   survive the supersede), never an in-place flip — an as-of read reproduces the unread state.
>
> Because the rule revision is now immutable and never physically deleted, `nudge` **pins**
> `notifiable_id` to the exact revision in force at send time — the FK always resolves, replacing the
> former `ON DELETE SET NULL`. That in turn makes the former frozen copies **derivable**, so they are
> dropped per the cut-everything-derivable rule: the nudge's `message` and watched `term_id` are read
> *through* the pinned revision (whose own `term_id` is the term revision current when that rule revision
> row was written — at authoring or at a §1 carry-forward; either way the frozen read keeps its original
> meaning). This
> deliberately **reverses** the earlier frozen-copy design (`nudge.message` + `nudge.term_id`): freezing
> was compensation for a deletable rule; with an immutable rule, the pin alone carries stronger
> traceability — the record names not just the term but the whole rule version (message, threshold,
> condition) that fired.
> Two consequences of revisioning the rule: the nudger's **per-run dedupe must key on the rule's
> *identity* across revisions**, never on the revision id — a redelivered at-least-once run message that
> lands after a rule supersede must still match the already-delivered nudge, or it re-fires the same
> recommendation. And derivability of the delivered text holds only while the message is a **verbatim
> copy** of `notifiable.message`; if message templating is ever added (e.g. interpolating the observed
> value), the rendered text is no longer derivable from the pin and the frozen-copy exception must
> return for it — exactly like §6's declared series exception.
> `notifiable_condition` stays a fixed **enumerated type**, not a seeded reference table: unlike
> `observation_context.role` / `data_type`, its values carry no real per-value `validation_schema` — the
> "`threshold` required iff `THRESHOLD_*`" rule is a one-line `CHECK`, so it qualifies as a fixed,
> schema-free set. *(If a range condition like `THRESHOLD_BETWEEN` is ever added, revisit: two bounds is a
> per-value shape that would tip it into a seeded table.)*

---

## 6 · VVUQ

Verification, Validation & Uncertainty Quantification — a per-patient, online **predictor
tournament** over the *verified* (`is_hypothetical=false`, §3d) data of §3. Calibrate each EDES
method on a patient's OGTT, stack their verified meals into one continuous predicted glucose
curve, score each method against the patient's real CGM, and rank which service fits best and by
what margin. It is **ontology-driven and model-agnostic**: any predicted observable the ontology
`ESTIMATES`-links to a measured one becomes verifiable automatically — glucose is just the first
instance. Nothing here hard-codes glucose/CGM/EDES.

### Prediction record

A scored prediction is recorded in one **immutable `prediction` table**, kept deliberately
separate from `observation`. A prediction row is not a clinical fact but a *frozen comparison
artifact*: it copies the predicted series an EDES run already wrote as observations (§3), freezes
a snapshot of the measured series it was scored against, and stores the evaluator verdict.

```mermaid
erDiagram
    user    ||--o{ prediction : "predicted / scored for"
    executable_request ||--o{ prediction : "freezes a predicted series + measured snapshot"
    term ||--o{ prediction : "Predicted term"
    term ||--o{ prediction : "Measured term"

    prediction {
        uuid id PK
        uuid user_id FK
        uuid executable_request_id FK "→ executable_request — the primitive run that produced the series (same run as the series-observations); the method/service is DERIVED via executable_request.service_request_id"
        uuid predicted_term_id FK "agnostic, e.g. HDT-EDES-CUMULATIVE-GLUCOSE"
        uuid measured_term_id FK "the ESTIMATES baseline, e.g. 14749-6; NULL on sim rows"
        text day_iso "scored day / alignment epoch (valid time, day-grained); bitemporal supersede by convention. OPEN (owner's call, shared with edes-simulation-continuity-plan §6): its TYPE + timezone — a bare TEXT date is UTC-implicit, but local-clock day boundaries (dawn/fast) need a DATE + a per-patient offset"
        json predicted_series "frozen {timestamps_min, values, unit}"
        json measured_series "frozen snapshot (reproducibility); NULL on sim rows"
        json score "evaluator verdict; NULL on sim rows. Kept as structured JSON for generic-over-comparator extensibility (a future discrete comparator emits Brier/calibration, not rmse); the ranking keys (rmse/mard/margin) are a stable schema the derived standings read"
    }
```
> **Resolved — two separate "rolling windows"; day-bounding stays; edits are bitemporal supersede.**
> The earlier note conflated two concerns that live in different layers and get different answers:
> - **Simulation relevance (EDES side).** The predicted curve must not reset at midnight — a
>   late-evening meal's absorption tail and the basal anchor stay relevant across the day boundary. This
>   is a *rolling relevance window on the meal sequence* + a *rolling, causal basal*, fixed entirely in
>   the EDES accumulate step and the platform inputs it is fed — **not** in this table. Design + phasing:
>   [edes-simulation-continuity-plan.md](edes-simulation-continuity-plan.md).
> - **Scoring grain (this table).** VVUQ scoring **stays day-bounded** (`day_iso` is the day-grained
>   valid time and the alignment epoch): a clean, reproducible per-day comparison, with cross-day
>   standings a derived rollup. *"Accuracy updates as new measurements arrive"* is realised
>   **bitemporally, not by mutation**: as a day's CGM accumulates or backfills, that day's row is
>   **superseded** — `time_deleted` on the old row, a new row inserted freezing the refreshed measured
>   snapshot + verdict. The chain of superseded versions is the audit trail of the day's evolving
>   verdict; every version recomputes identically forever.

- **One immutable table, two row flavours** (discriminated by `score IS NULL`), both **bitemporal**
  and **day-bounded**: an **unscored "sim" row** is the predicted series a cumulative run produced for
  one `(method, predicted_term, day)` — the queryable "latest predicted" that scoring reads; a
  **scored row** freezes that day's predicted series **and** a measured snapshot **and** the verdict,
  so it recomputes identically forever. Day-bounding is deliberate — `day_iso` is a clean, reproducible
  alignment grain; the cross-day tournament standings are a **derived rollup**, never a stored
  aggregate.
- **Edits are supersede, never mutation.** A re-sim of a day (meals added) or a re-score of a day (its
  CGM filled in or backfilled) does **not** touch the existing row: it stamps `time_deleted` on the
  prior `(method, predicted_term, day)` row and **inserts a new one** with a fresh `time_added` (the
  top-of-document bitemporal convention). "Latest sim / score for this day" is the live row
  (`time_deleted IS NULL`); the superseded versions are the **as-of history** of how that day's
  prediction and verdict evolved as data arrived. This is how *"prediction accuracy updates over time"*
  is met **without** breaking the frozen-snapshot guarantee — the roll forward is a **new immutable
  version**, not an in-place edit.
- **Why a separate table, not an `observation_group`.** An `observation_group` is a bounded panel of
  *live measured observations* (its members are read as they stand), not a frozen predicted-vs-measured
  comparison, and it has no place to carry a typed verdict. A `prediction` row points at the **same
  `executable_request`** that produced the series (the primitive run — the same run as the
  series-observations); the tournament's **method grouping is *derived*** (executable → `service_request`
  → service), not stored — consistent with the executable-as-primitive rule (§3a).
- **The frozen `predicted_series` / `measured_series` are a *declared exception* to derived-not-stored.**
  Both series also live in `observation` (the predicted series tagged `executable_request_id`, the
  measured stream as CGM telemetry), and because `observation` is now **bitemporal** (§3a — append +
  supersede, never mutate) the exact window a verdict was scored against is in principle recoverable by
  an as-of read at the row's `time_added`. So the copies are **not** kept because "measured CGM is
  mutable" — it no longer is. They are a **deliberate exception** — named like `nudge → service_request`
  (§5) and the viz-config subtree (§4) — kept so a `prediction` row is **self-contained and O(1) to
  reproduce** without a fragile multi-join as-of reconstruction, and so a frozen verdict is **insulated
  from any future `observation` retention/compaction** that might hard-delete superseded rows. *(Open,
  owner's call: if that insulation is not wanted, the copies can instead be dropped and the windows
  served by an as-of view over `observation`.)*
- **Integrity of the two flavours.** A `CHECK` makes a half-formed row unrepresentable:
  `(score IS NULL) = (measured_series IS NULL) = (measured_term_id IS NULL)`. The supersede invariant
  "at most one *live* row per (method, `predicted_term`, day)" is **application-enforced by the
  sole-writer scorer**, not a DB constraint — `method` is derived (not a stored column), so the only
  schema-level key is `(user, executable_request, predicted_term, day)`; the scorer soft-deletes the
  prior live row for the derived method before inserting the new one.
- **Verified-only** by construction: the `is_hypothetical=false` gate (§3d) keeps the meal sequence,
  the params bundle, the prediction rows, and the scores free of any what-if.

> **The three flows (EDES) live in a separate document.** The concrete EDES instantiation of this
> tournament — the **calibrate → accumulate → score** flows, the day-replay flowchart, and the
> absolute-scoring / generic-over-term / TIME_SERIES-only details — is
> [edes-architecture.md](edes-architecture.md). The `prediction` table above is the model-agnostic
> data model those flows write into.

---

## Reference — ENUM types

| Type | Values |
|------|--------|
| `request_status` | PENDING, RUNNING, COMPLETED, FAILED, CANCELLED |
| `runner_status` | ACTIVE, IDLE, UNAVAILABLE |
| `term_class` | OBSERVABLE, STRUCTURAL, CONCEPT |
| `workflow_execution_status` | RUNNING, COMPLETE, FAILED |
| `notifiable_condition` | PRESENT, THRESHOLD_GT, THRESHOLD_LT |
| ~~*(CHECK)* `service_enrollment.status`~~ | **dropped** — enrollment is immutable; unenroll = soft-delete (`time_deleted`), active = `time_deleted IS NULL`; no PAUSED/CANCELLED lifecycle (§3b) |
| *(CHECK)* `executable_term.io_type` | INPUT, OUTPUT |
| ~~`observation_group_status`~~ | **dropped** — a group is immutable; no OPEN→COMPLETE→CONSUMED, panel auto-complete removed (§3a) |
| ~~`observation_group_type`~~ | **dropped** — the group's kind comes from its `panel_term`, not a redundant enum |
| ~~`observation.source_type`~~ | **dropped** — inference-ness derives from `executable_request_id IS NULL` |
| ~~`trigger_condition_type`~~ | **dropped** — SINGLE_TERM vs GROUP_COMPLETE derives from the trigger term's kind (`value_term` → single observation, `panel_term` → complete group); trigger collapses to one `term_id` virtual-FK'd to `vw_observable` (§3b) |
| `run_status` | COMPLETED, FAILED, SKIPPED — `executable_request.status` = the **recorded terminal outcome** (with `error_log`, the diagnosable-failure home now that `runner_diagnostics` is dropped); the *live* enqueued/running dispatch state stays on `workflow_run` (the §3b/§3c working-state/record split) |

> **Designed vocabularies (not enums).** The operational KINDS (VALUE, PANEL, UNIT, STRUCTURAL) are
> carried by the four per-kind definition tables themselves and surfaced by the derived
> `vw_operational_terms` view (§1); OBSERVABLE is the derived `vw_observable` = value ∪ panel. `observation_context.role` (MEASURED_BY, USED_METHOD, AT_SITE,
> DURING, ABOUT) is a closed platform-owned set held as a seeded reference table, not an enumerated type,
> so each value can carry metadata and be FK'd (§1). `DURING` is multi-valued (raining *and* cycling
> at once), which is why context is a bag, not a column (§3).

---

## Reference — defining data-model features

1. **Ontology-first contracts** — `executable_term` binds every executable I/O to a `term`; upload is
   rejected if any code is unknown. A **model** (ODE/UDE/n-body) is never manifested — model-agnostic
   by design; the platform holds only the executable and its declared contract (§2).
2. **Term-class DB guard** — only `OBSERVABLE` terms may be written as observations, enforced by a
   constraint trigger.
3. **Unified `observation` table** — telemetry and executable inference share one store; inference-ness
   is derived from `executable_request_id` (a real FK to `executable_request`; measured = `IS NULL`), not a
   `source_type` flag.
4. **First-class observation groups** — an OGTT/CGM panel is an immutable, referenceable object,
   validated against `panel_member.min_points` at post time; it has no status lifecycle and no
   `group_type` (its kind comes from its `panel_term`).
5. **Derived-mode triggers** — a `service_trigger` is one `term_id` (virtual FK → `vw_observable`, an
   *external* free input); its firing mode is derived from that term's kind, not stored (`value_term` →
   fires on a single observation; `panel_term` → fires when the *complete* panel is posted, atomically
   and once, so the old `CONSUMED` re-fire guard is unnecessary and removed). `condition_type` dropped.
6. **Immutable versioning** — `executable_version` / `service_version` are append-only; historical
   runs stay pinned to the exact version that executed. A service's I/O contract is **derived** from its
   chain (not stored); "frozen at creation" is enforced as a cross-version invariant against the
   immutable creation version (v1) — new versions may swap executable versions/providers per step but
   must still derive the same external I/O (§2).
7. **Stateless orchestrator state** — per-workflow state lives in `workflow_execution` /
   `workflow_run`, not in memory; a row-locked advance lets N orchestrator instances run as
   competing consumers, and the tables double as the throughput/backlog source.
8. **Service-scoped notifiables** — a finished run's output term becomes a user nudge only for the
   *producing* service; the rule is materialised from the service manifest, opt-out per user.
9. **Hypothetical observations** — what-if reuses the regular `observation` / `service_request`
   tables under an `is_hypothetical` flag; every real reader gates on `is_hypothetical=false` (§3d).
10. **Immutable VVUQ predictions** — a prediction is a frozen, self-contained record (predicted +
    measured series + verdict) under bitemporal supersede. Because `observation` is itself now
    bitemporal, the frozen series are a *declared exception* to derived-not-stored — kept for O(1)
    self-contained reproduction and insulation from any future observation retention/compaction, not
    because observations are mutable (§6).
11. **Two-layer model** — an open-world conceptual ontology (standards + domain vocab)
    and a closed-world operational schema (the platform's own types), bridged one way (a concept is
    tied to a known operational type, never the reverse); the knowledge graph is their union (§1).
12. **Per-kind definition tables** — a term is operational by having a row in exactly
    one of four `<kind>_term` tables (value / panel / unit / structural), each carrying only that
    kind's typing (`data_type_id` lives in `value_term`; a `panel_term` has no format, just members via
    `panel_member`; a `structural_term` carries a viz render target anchored in the `HDT-ANATOMY`
    platform ontology, §4). OBSERVABLE is the derived `vw_observable` = `value_term` ∪ `panel_term`. `vw_operational_terms` is
    the derived, store-nothing union view for the generic kind lookup; conceptual-only terms are
    absent by construction (§1).
13. **Unit as a column, context as a typed bag** — `observation.unit_term_id` FKs into
    `unit_term` (a measurement has exactly one unit); multi-valued qualifiers live in
    `observation_context` under a fixed, closed role vocabulary; a role graduates to a column only
    when single-cardinality is definitional (§3). Context values are conceptual; how CONCEPT is
    represented (absence + CHECK vs a `concept_term` satellite) is an **open question** (§3).
14. **Bitemporal immutability** — declared **once** at the top of the document and
    applied by convention to every table marked *immutable* (`observation`, `observation_group`, the
    §5 nudging tables `notifiable`/`user_notifiable`/`nudge` — medical-device-grade traceability, a
    delivered recommendation and the rule state that produced it are never deleted — and the
    §6 `prediction` rows — the latter now **superseded**, not append-only-only: a re-sim/re-score
    of a `(method, predicted_term, day)` soft-deletes the prior row and inserts a new one). Valid time
    (`measured_at`; `day_iso` for `prediction`) is shown per table; the `time_added`/`time_deleted`
    transaction columns are not repeated in the ERDs. A correction stamps `time_deleted` and inserts a
    new row rather than mutating — what lets an old VVUQ verdict and an as-of read stay reproducible (§6).
15. **Two contracts: executable (declared) + service (derived, frozen)** — the platform is
    model-agnostic and never records what an executable implements; it holds only the executable and its
    declared `executable_term` I/O. A service's I/O contract is *derived* from its executables' contracts
    + the DAG (a wire resolves when an upstream OUTPUT term = a downstream INPUT term), **not stored**;
    "frozen at creation" is a cross-version invariant (new `service_version`s swap executable
    versions/providers per step but must derive the same external I/O as the immutable v1) (§2).
