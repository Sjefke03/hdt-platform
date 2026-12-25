"""
SQLAlchemy 2.0 ORM model definitions for the HDT platform.

All table schemas are owned by Flyway migrations (a single consolidated
baseline; the model tables were renamed to executable naming). Do NOT call Base.metadata.create_all()
— Flyway owns the DDL.

PostgreSQL enum types are declared with create_type=False so SQLAlchemy
never attempts CREATE TYPE (they already exist from the migrations).
"""

import uuid
from datetime import datetime, date
from typing import Optional

from sqlalchemy import (
    Boolean, Date, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint, func, text,
)
from sqlalchemy import Enum as SAEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


# ── PostgreSQL custom enum types ───────────────────────────────────────────────
# create_type=False: Flyway migrations define these; SA must never attempt CREATE TYPE.

runner_status_enum = SAEnum(
    "ACTIVE", "IDLE", "UNAVAILABLE",
    name="runner_status", create_type=False,
)
request_status_enum = SAEnum(
    "PENDING", "RUNNING", "COMPLETED", "FAILED", "CANCELLED",
    name="request_status", create_type=False,
)
run_status_enum = SAEnum(
    "ENQUEUED", "RUNNING", "COMPLETED", "FAILED", "SKIPPED",
    name="run_status", create_type=False,
)
term_class_enum = SAEnum(
    "OBSERVABLE", "STRUCTURAL", "CONCEPT",
    name="term_class", create_type=False,
)
observation_group_status_enum = SAEnum(
    "OPEN", "COMPLETE", "CONSUMED",
    name="observation_group_status", create_type=False,
)
trigger_condition_type_enum = SAEnum(
    "SINGLE_TERM", "GROUP_COMPLETE",
    name="trigger_condition_type", create_type=False,
)
observation_group_type_enum = SAEnum(
    "OGTT", "CGM_SESSION", "MODEL_BUNDLE",
    name="observation_group_type", create_type=False,
)
notifiable_condition_enum = SAEnum(
    "PRESENT", "THRESHOLD_GT", "THRESHOLD_LT",
    name="notifiable_condition", create_type=False,
)


# ── Declarative base ───────────────────────────────────────────────────────────

class Base(DeclarativeBase):
    pass


# ── Ontology layer ────────────────────────────────────────────────────────

class Ontology(Base):
    __tablename__ = "ontology"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)


class OntologySystem(Base):
    # "system" is a PostgreSQL reserved word; SQLAlchemy auto-quotes it in ORM queries.
    __tablename__ = "system"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    ontology_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("ontology.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    version: Mapped[str] = mapped_column(String(100), nullable=False)
    format: Mapped[Optional[str]] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    __table_args__ = (UniqueConstraint("name", "version"),)


class DataType(Base):
    __tablename__ = "data_type"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    description: Mapped[Optional[str]] = mapped_column(Text)
    validation_schema: Mapped[Optional[dict]] = mapped_column(JSONB)


class Term(Base):
    __tablename__ = "term"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    system_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("system.id"), nullable=False
    )
    # data_type lives on value_term (v2 §1 / C2), NOT here: a term carries a data_type
    # only when it is a value_term. A conceptual term has none.
    code: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(500), nullable=False)
    attributes: Mapped[Optional[dict]] = mapped_column(JSONB)
    term_class: Mapped[str] = mapped_column(
        term_class_enum, nullable=False, server_default="OBSERVABLE"
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    __table_args__ = (UniqueConstraint("system_id", "code"),)


class Relation(Base):
    __tablename__ = "relation"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    source_term_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("term.id"), nullable=False
    )
    target_term_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("term.id"), nullable=False
    )
    relationship_type: Mapped[str] = mapped_column(String(100), nullable=False)

    __table_args__ = (UniqueConstraint("source_term_id", "target_term_id", "relationship_type"),)


# ── Operational-ontology layer: per-kind definition tables ───────────────
# A term becomes operational by having a row in EXACTLY ONE of these (a term in none is
# conceptual-only). data_type lives ONLY on value_term; panels list members via panel_member;
# units carry a canonical symbol; structural terms carry a render target. vw_observable
# (value ∪ panel) and vw_operational_terms (all four) are derived views owned by the DB.

class ValueTerm(Base):
    __tablename__ = "value_term"

    term_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("term.id", ondelete="CASCADE"), primary_key=True
    )
    data_type_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("data_type.id"), nullable=False
    )


class PanelTerm(Base):
    __tablename__ = "panel_term"

    term_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("term.id", ondelete="CASCADE"), primary_key=True
    )


class PanelMember(Base):
    __tablename__ = "panel_member"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    panel_term_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("panel_term.term_id", ondelete="CASCADE"), nullable=False
    )
    member_term_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("value_term.term_id"), nullable=False
    )
    min_points: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")

    __table_args__ = (UniqueConstraint("panel_term_id", "member_term_id"),)


class UnitTerm(Base):
    __tablename__ = "unit_term"

    term_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("term.id", ondelete="CASCADE"), primary_key=True
    )
    canonical_symbol: Mapped[str] = mapped_column(String(100), nullable=False)


class StructuralTerm(Base):
    __tablename__ = "structural_term"

    term_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("term.id", ondelete="CASCADE"), primary_key=True
    )
    render_key: Mapped[str] = mapped_column(String(255), nullable=False)


# ── Model layer ───────────────────────────────────────────────────────

class Executable(Base):
    __tablename__ = "executable"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    description: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ExecutableVersion(Base):
    __tablename__ = "executable_version"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    executable_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("executable.id", ondelete="CASCADE"), nullable=False
    )
    # format selects how this version runs: 'docker' (an image in the executable
    # registry) or 'sbml' (a model document stored right here). image_uri is
    # therefore nullable; a CHECK constraint (V2__executable_formats.sql) keeps
    # each format's required column populated.
    format: Mapped[str] = mapped_column(String(32), nullable=False, server_default="docker")
    image_uri: Mapped[Optional[str]] = mapped_column(String(1024))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="FALSE")
    execution_command: Mapped[Optional[list]] = mapped_column(JSONB)
    env_vars: Mapped[Optional[dict]] = mapped_column(JSONB)
    # The format-specific spec minus the document (simulation, parameters,
    # outputs, provenance…), the document itself, and the sha256 of the document
    # — which is the runner's compiled-model cache key, so a changed document can
    # never be served from a stale cache.
    artifact: Mapped[Optional[dict]] = mapped_column(JSONB)
    artifact_document: Mapped[Optional[str]] = mapped_column(Text)
    artifact_checksum: Mapped[Optional[str]] = mapped_column(String(128))
    performance_profile: Mapped[Optional[dict]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ExecutableTerm(Base):
    # executable_id replaced executable_version_id — IO contracts are model-level.
    __tablename__ = "executable_term"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    executable_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("executable.id", ondelete="CASCADE"), nullable=False
    )
    term_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("term.id"), nullable=False
    )
    io_type: Mapped[str] = mapped_column(String(10), nullable=False)
    is_required: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="TRUE")
    # the manifest output name (EDES emits output.json keyed by name, not term code),
    # so save_step_complete can resolve a step output back to its term.
    output_name: Mapped[Optional[str]] = mapped_column(String(255))

    __table_args__ = (UniqueConstraint("executable_id", "term_id", "io_type"),)


class Service(Base):
    __tablename__ = "service"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    description: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ServiceVersion(Base):
    __tablename__ = "service_version"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("service.id", ondelete="CASCADE"), nullable=False
    )
    version_tag: Mapped[str] = mapped_column(String(100), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="FALSE")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    workflow_definition: Mapped[Optional[dict]] = mapped_column(JSONB)

    __table_args__ = (UniqueConstraint("service_id", "version_tag"),)


class ServiceExecutable(Base):
    # The denormalized service_id/executable_id columns were removed; constraint is now a trigger.
    __tablename__ = "service_executable"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    service_version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("service_version.id", ondelete="CASCADE"), nullable=False
    )
    executable_version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("executable_version.id"), nullable=False
    )
    step_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    __table_args__ = (UniqueConstraint("service_version_id", "step_order"),)


class ServiceExecutableContract(Base):
    # declares which executables a service is composed of.
    __tablename__ = "service_executable_contract"

    service_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("service.id", ondelete="CASCADE"),
        nullable=False, primary_key=True
    )
    executable_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("executable.id"),
        nullable=False, primary_key=True
    )


# ── User data layer ───────────────────────────────────────────────────────

class AppUser(Base):
    __tablename__ = "app_user"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    external_identity_id: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    display_name: Mapped[Optional[str]] = mapped_column(String(255))
    date_of_birth: Mapped[Optional[date]] = mapped_column(Date)
    biological_sex: Mapped[Optional[str]] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ServiceEnrollment(Base):
    __tablename__ = "service_enrollment"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_user.id", ondelete="CASCADE"), nullable=False
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("service.id"), nullable=False
    )
    # unenrollment is a soft-delete (bitemporal convention, round 9 partial);
    # an active enrollment is time_deleted IS NULL. Replaces the ACTIVE/PAUSED/CANCELLED status.
    time_deleted: Mapped[Optional[datetime]] = mapped_column()
    enrolled_at: Mapped[datetime] = mapped_column(server_default=func.now())

    __table_args__ = (UniqueConstraint("user_id", "service_id"),)


class ServiceTrigger(Base):
    # observation terms that should auto-run a service version. Populated on
    # service upload from workflow inputs flagged `trigger: true` in the manifest.
    # condition_type/panel_term_id add GROUP_COMPLETE (OGTT-panel) triggers.
    __tablename__ = "service_trigger"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    service_version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("service_version.id", ondelete="CASCADE"), nullable=False
    )
    term_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("term.id")
    )
    condition_type: Mapped[str] = mapped_column(
        trigger_condition_type_enum, nullable=False, server_default="SINGLE_TERM"
    )
    panel_term_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("term.id")
    )

    __table_args__ = (UniqueConstraint("service_version_id", "term_id"),)


# TriggerSubscription was dropped. The per-user listener set is DERIVED on the fly
# from each active enrollment's service_version and its SINGLE_TERM service_trigger terms
# (see user_data_manager.get_trigger_subscriptions) — no materialisation table.


class ObservationGroup(Base):
    # first-class grouping of scalar observations (OGTT panel, CGM session,
    # EDES prediction). The referenceable object that makes "series-ness" emergent
    # rather than a property of the term.
    __tablename__ = "observation_group"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_user.id", ondelete="CASCADE"), nullable=False
    )
    # constrained to the live set (OGTT | CGM_SESSION | MODEL_BUNDLE);
    # MODEL_PREDICTION / CUMULATIVE_PREDICTION were removed by the tournament collapse.
    group_type: Mapped[str] = mapped_column(observation_group_type_enum, nullable=False)
    panel_term_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("term.id")
    )
    executable_request_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True))
    status: Mapped[str] = mapped_column(
        observation_group_status_enum, nullable=False, server_default="OPEN"
    )
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    ended_at: Mapped[Optional[datetime]] = mapped_column()
    metadata_: Mapped[Optional[dict]] = mapped_column("metadata", JSONB)


class Observation(Base):
    __tablename__ = "observation"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_user.id", ondelete="CASCADE"), nullable=False
    )
    term_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("term.id"), nullable=False
    )
    # inference-ness is derived, not stored: measured/telemetry ⇔ executable_request_id IS NULL,
    # executable inference ⇔ IS NOT NULL (the redundant source_type column was dropped, R9).
    executable_request_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True))
    is_hypothetical: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="FALSE")
    value: Mapped[dict] = mapped_column(JSONB, nullable=False)
    # unit promoted to a first-class unit_term reference (v2 §1 / D); the value JSONB keeps its
    # `unit` string transitionally for display. measured_at is the bitemporal "measured at" instant.
    unit_term_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("unit_term.term_id")
    )
    measured_at: Mapped[datetime] = mapped_column(server_default=func.now())
    group_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("observation_group.id", ondelete="SET NULL")
    )


# ── Execution layer ───────────────────────────────────────────────────────

class ServiceRequest(Base):
    __tablename__ = "service_request"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    service_version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("service_version.id"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_user.id"), nullable=False
    )
    is_hypothetical: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="FALSE")
    status: Mapped[str] = mapped_column(request_status_enum, nullable=False, server_default="PENDING")
    requested_at: Mapped[datetime] = mapped_column(server_default=func.now())
    completed_at: Mapped[Optional[datetime]] = mapped_column()
    output_payload: Mapped[Optional[dict]] = mapped_column(JSONB)


class ExecutableRequest(Base):
    __tablename__ = "executable_request"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    service_request_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("service_request.id", ondelete="CASCADE"), nullable=False
    )
    executable_version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("executable_version.id"), nullable=False
    )
    step_order: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(run_status_enum, nullable=False, server_default="ENQUEUED")
    input_payload: Mapped[Optional[dict]] = mapped_column(JSONB)
    output_payload: Mapped[Optional[dict]] = mapped_column(JSONB)
    started_at: Mapped[Optional[datetime]] = mapped_column()
    completed_at: Mapped[Optional[datetime]] = mapped_column()
    error_log: Mapped[Optional[str]] = mapped_column(Text)
    execution_ms: Mapped[Optional[int]] = mapped_column(Integer)


# ── Orchestrator workflow-state layer ────────────────────────────────────
# Externalized so N orchestrator instances run as competing consumers. advance()
# row-locks the workflow_execution row (SELECT FOR UPDATE) to serialize concurrent
# step-completes for one workflow. created_at/finished_at give end-to-end latency.

workflow_execution_status_enum = SAEnum(
    "RUNNING", "COMPLETE", "FAILED",
    name="workflow_execution_status", create_type=False,
)


class WorkflowExecution(Base):
    __tablename__ = "workflow_execution"

    service_request_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    user_id: Mapped[str] = mapped_column(Text, nullable=False)
    cwl: Mapped[dict] = mapped_column(JSONB, nullable=False)
    workflow_inputs: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    step_outputs: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    completed_steps: Mapped[list] = mapped_column(JSONB, nullable=False, server_default="[]")
    run_to_inputs: Mapped[dict] = mapped_column(JSONB, nullable=False, server_default="{}")
    step_order_counter: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    status: Mapped[str] = mapped_column(
        workflow_execution_status_enum, nullable=False, server_default="RUNNING"
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    finished_at: Mapped[Optional[datetime]] = mapped_column()
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())
    # ingress instrumentation: the pickup -> orchestrator queue gap (previously
    # invisible — created_at is stamped at the DB insert, already past this hop).
    pickup_enqueued_at: Mapped[Optional[datetime]] = mapped_column()
    orch_received_at: Mapped[Optional[datetime]] = mapped_column()
    ingress_latency_ms: Mapped[Optional[int]] = mapped_column(Integer)


class WorkflowRun(Base):
    # run_id -> workflow map (was the in-memory _run_to_workflow), plus per-step
    # dispatch->finish timing. queue_wait_ms = (finished_at - dispatched_at) - execution_ms.
    __tablename__ = "workflow_run"

    run_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    service_request_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("workflow_execution.service_request_id", ondelete="CASCADE"),
        nullable=False,
    )
    step_id: Mapped[str] = mapped_column(Text, nullable=False)
    dispatched_at: Mapped[datetime] = mapped_column(server_default=func.now())
    finished_at: Mapped[Optional[datetime]] = mapped_column()
    execution_ms: Mapped[Optional[int]] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text, nullable=False, server_default="RUNNING")
    # per-step timing (advance() already computed these; now persisted) + the runner-side
    # per-stage breakdown of the previously-lumped execution_ms.
    step_queue_wait_ms: Mapped[Optional[int]] = mapped_column(Integer)
    step_total_ms: Mapped[Optional[int]] = mapped_column(Integer)
    stage_timings: Mapped[Optional[dict]] = mapped_column(JSONB)


# ── VVUQ prediction layer ────────────────────────────────────────────────

class Prediction(Base):
    # ONE immutable-append record per prediction/scoring event, fully
    # self-contained. Two flavours (both immutable), discriminated by `score`:
    #   * sim row     (score IS NULL)     — the predicted series a cumulative run
    #     produced; the queryable "latest predicted per (method, day)" that scoring
    #     reads. Replaces the CUMULATIVE_PREDICTION group.
    #   * scored row  (score IS NOT NULL) — a scoring pass froze the predicted series
    #     AND a measured snapshot + the evaluator verdict + rank + tournament_run_id,
    #     so the score recomputes identically forever (immune to measured backfill).
    # Model/term-agnostic: keyed on predicted_term_code / measured_term_code (ontology
    # ESTIMATES discovery). "predicted is derivable by run id" survives as source_run_id.
    __tablename__ = "prediction"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_user.id", ondelete="CASCADE"), nullable=False
    )
    method: Mapped[str] = mapped_column(Text, nullable=False)
    predicted_term_code: Mapped[str] = mapped_column(Text, nullable=False)
    measured_term_code: Mapped[Optional[str]] = mapped_column(Text)
    day_iso: Mapped[Optional[str]] = mapped_column(Text)
    source_run_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True))
    predicted_series: Mapped[dict] = mapped_column(JSONB, nullable=False)
    measured_series: Mapped[Optional[dict]] = mapped_column(JSONB)
    basal: Mapped[Optional[float]] = mapped_column()
    score: Mapped[Optional[dict]] = mapped_column(JSONB)
    tournament_run_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True))
    rank: Mapped[Optional[int]] = mapped_column(Integer)
    is_hypothetical: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="FALSE")
    grouped_at: Mapped[datetime] = mapped_column(server_default=func.now())   # time_added
    # bitemporal supersede. grouped_at = time_added; time_deleted marks a superseded row.
    # Settlement is event-driven, so a term re-settles on every measured point that lands in a
    # forecast window; without supersede the table would grow without bound. A settlement pass
    # soft-deletes the prior live row(s) for the (user, predicted_term, method) scope, then
    # inserts the fresh verdict — exactly ONE live row per that scope, history preserved.
    time_deleted: Mapped[Optional[datetime]] = mapped_column()

    __table_args__ = (
        # One LIVE, REAL verdict per (user, predicted term, method). Partial (live + non-hypothetical
        # only) so the supersede insert never collides with the row it just soft-deleted (flush
        # between), and a what-if scored row never competes for the live slot. Declared here so the
        # SQLite test schema (Base.metadata.create_all) gets it too; the supersede migration is the
        # Postgres source of truth. Dialect-split boolean literal: SQLite `= 0`, Postgres `= false`.
        Index("uq_prediction_live", "user_id", "predicted_term_code", "method", unique=True,
              sqlite_where=text("time_deleted IS NULL AND is_hypothetical = 0"),
              postgresql_where=text("time_deleted IS NULL AND is_hypothetical = false")),
    )


# ── Notifiable / nudge layer ─────────────────────────────────────────────

class Notifiable(Base):
    # admin-defined rule turning a finished model's output term into a nudge.
    # condition_type PRESENT fires when the term appears (advice/diagnosis dicts);
    # THRESHOLD_GT/LT compares the term's scalar value against `threshold`.
    __tablename__ = "notifiable"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    term_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("term.id", ondelete="CASCADE"), nullable=False
    )
    # the service that declares this notifiable (via a `notification` block on one of
    # its workflow outputs). Nullable only as a safety hatch for pre-scoping global rows.
    service_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("service.id", ondelete="CASCADE")
    )
    condition_type: Mapped[str] = mapped_column(
        notifiable_condition_enum, nullable=False, server_default="PRESENT"
    )
    threshold: Mapped[Optional[float]] = mapped_column()
    message: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[Optional[str]] = mapped_column(Text)
    enabled_by_default: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="TRUE")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    __table_args__ = (UniqueConstraint("service_id", "term_id", "condition_type"),)


class UserNotifiable(Base):
    # per-user override of a notifiable's default (opt in/out). Absence => default.
    __tablename__ = "user_notifiable"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_user.id", ondelete="CASCADE"), nullable=False
    )
    notifiable_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("notifiable.id", ondelete="CASCADE"), nullable=False
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="TRUE")
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())

    __table_args__ = (UniqueConstraint("user_id", "notifiable_id"),)


class Nudge(Base):
    # delivered nudge history. Shaped for Nudges.jsx (action_id=term_code, message, sent_at).
    __tablename__ = "nudge"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("app_user.id", ondelete="CASCADE"), nullable=False
    )
    notifiable_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("notifiable.id", ondelete="SET NULL")
    )
    term_code: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    # the run a nudge came from is a service request (a nudge is a subscription
    # artifact, service-scoped); the old executable_request_id always stored this id
    service_request_id: Mapped[Optional[uuid.UUID]] = mapped_column(UUID(as_uuid=True))
    sent_at: Mapped[datetime] = mapped_column(server_default=func.now())
    read_at: Mapped[Optional[datetime]] = mapped_column()


# ── Visualization layer ─────────────────────────────────────────

class VisualComponent(Base):
    __tablename__ = "visual_component"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    description: Mapped[Optional[str]] = mapped_column(Text)
    component_key: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)


class ComponentSupportedData(Base):
    __tablename__ = "component_supported_data"

    component_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("visual_component.id", ondelete="CASCADE"),
        nullable=False, primary_key=True
    )
    data_type_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("data_type.id"),
        nullable=False, primary_key=True
    )


class Dashboard(Base):
    __tablename__ = "dashboard"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    service_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("service.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Widget(Base):
    __tablename__ = "widget"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    dashboard_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("dashboard.id", ondelete="CASCADE"), nullable=False
    )
    visual_component_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("visual_component.id"), nullable=False
    )
    title: Mapped[Optional[str]] = mapped_column(String(255))
    layout_config: Mapped[Optional[dict]] = mapped_column(JSONB)
    display_config: Mapped[Optional[dict]] = mapped_column(JSONB)


class WidgetDataBinding(Base):
    __tablename__ = "widget_data_binding"

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    widget_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("widget.id", ondelete="CASCADE"), nullable=False
    )
    term_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("term.id"), nullable=False
    )


class WidgetRule(Base):
    # target_term_id → structural_term (v2 §1 / C4, reversing the earlier target_key move): the rule's render target is a
    # term, not a bare string. target_key kept transitionally as the derived render-key string.
    __tablename__ = "widget_rule"
    # UNIQUE(widget_id, priority): the ascending "first match wins" ordering is deterministic.
    __table_args__ = (UniqueConstraint("widget_id", "priority", name="uq_widget_rule_widget_priority"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=func.gen_random_uuid()
    )
    widget_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("widget.id", ondelete="CASCADE"), nullable=False
    )
    source_term_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("term.id"), nullable=False
    )
    # A restyle rule anchors a body region: its target is a structural_term (render target).
    target_term_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("structural_term.term_id")
    )
    target_key: Mapped[Optional[str]] = mapped_column(String(255))
    condition: Mapped[dict] = mapped_column(JSONB, nullable=False)
    visual_state: Mapped[dict] = mapped_column(JSONB, nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")


# ── Management layer ──────────────────────────────────────────────────────

class RunnerState(Base):
    __tablename__ = "runner_state"

    runner_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    status: Mapped[str] = mapped_column(runner_status_enum, nullable=False, server_default="UNAVAILABLE")
    last_heartbeat: Mapped[datetime] = mapped_column(server_default=func.now())


class OrchestratorState(Base):
    # orchestrator instance liveness (counterpart of RunnerState). Each stateless
    # orchestrator instance upserts its row on a heartbeat tick; the management plane reads
    # "registered" = rows present, "active" = last_heartbeat within a freshness TTL.
    __tablename__ = "orchestrator_state"

    instance_id: Mapped[str] = mapped_column(String(255), primary_key=True)
    status: Mapped[str] = mapped_column(runner_status_enum, nullable=False, server_default="ACTIVE")
    last_heartbeat: Mapped[datetime] = mapped_column(server_default=func.now())
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())


# ── Session factory helpers ────────────────────────────────────────────────────

def build_db_url(host: str, port: int, name: str, user: str, password: str) -> str:
    return f"postgresql+psycopg2://{user}:{password}@{host}:{port}/{name}"


def get_engine(db_url: str):
    from sqlalchemy import create_engine
    return create_engine(db_url, pool_pre_ping=True, pool_size=5, max_overflow=10)


def get_session_factory(engine):
    from sqlalchemy.orm import sessionmaker
    # expire_on_commit=False: prevents lazy-load errors when ORM objects are accessed
    # after session.commit() closes the transaction (repositories return dicts immediately).
    return sessionmaker(bind=engine, expire_on_commit=False)


# ── Repository base ─────────────────────────────────────────────────────────────

class BaseRepository:
    """Common session plumbing shared by every repository.

    Holds the session factory and hands out sessions; subclasses add the queries.
    Previously each repository re-declared this identical __init__/_session pair.
    """

    def __init__(self, session_factory):
        self._session_factory = session_factory

    def _session(self):
        return self._session_factory()
