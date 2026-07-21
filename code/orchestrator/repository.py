"""OrchestratorRepository — the DB-backed workflow-state store that makes the
orchestrator STATELESS, so N instances run as competing RabbitMQ consumers.

Replaces the old in-memory `_active_workflows` / `_run_to_workflow` dicts. The
correctness contract lives in advance(): one transaction row-locks the
workflow_execution row (SELECT ... FOR UPDATE) so concurrent step-completes for the
SAME workflow serialize (no lost update); the handler publishes AFTER commit, never
holding the lock across an AMQP round-trip.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert

from shared.orm_models import OrchestratorState, WorkflowExecution, WorkflowRun, BaseRepository
from shared.timing import ms_between as _ms_between
from orchestrator.engine import (
    CWLWorkflowEngine, WorkflowState, StepFire, plan_ready_steps,
)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _age_s(ts, now) -> float:
    """Seconds between ts and now (tz-tolerant); 0 if ts is None."""
    ms = _ms_between(ts, now)
    return (ms / 1000.0) if ms is not None else 0.0


@dataclass
class AdvanceResult:
    """Decisions made under the row lock; the handler PUBLISHES these post-commit."""
    noop: bool = False
    service_request_id: str = ""
    user_id: str = ""
    step_id: str = ""
    executable_id: str = ""
    step_inputs: dict = field(default_factory=dict)
    outputs: dict = field(default_factory=dict)
    status: str = "ok"
    error: Optional[str] = None
    execution_ms: Optional[int] = None
    fires: List[StepFire] = field(default_factory=list)
    workflow_done: bool = False
    final_outputs: dict = field(default_factory=dict)
    all_step_outputs: dict = field(default_factory=dict)
    # timing (logged for throughput/queue metrics)
    step_queue_wait_ms: Optional[int] = None
    step_total_ms: Optional[int] = None
    workflow_ms: Optional[int] = None


@dataclass
class SweptWorkflow:
    """A stalled workflow the sweeper acted on; the caller PUBLISHES the result post-commit."""
    service_request_id: str
    user_id: str = ""
    action: str = ""                 # 'resume' | 'fail' | 'complete'
    fires: List[StepFire] = field(default_factory=list)   # for 'resume'
    final_outputs: dict = field(default_factory=dict)      # for 'complete'
    all_step_outputs: dict = field(default_factory=dict)
    error: Optional[str] = None      # for 'fail'
    failed_step_id: Optional[str] = None
    failed_run_id: Optional[str] = None


class OrchestratorRepository(BaseRepository):

    # ── instance liveness ───────────────────────────────────────────────────

    def heartbeat(self, instance_id: str, status: str = "ACTIVE") -> None:
        """Upsert this orchestrator instance's liveness row. Written DIRECTLY to Postgres
        (the orchestrator already has DB access + a daemon thread), so liveness never
        depends on the RabbitMQ topology. The management plane derives registered/active
        (last_heartbeat freshness) from it."""
        with self._session() as s:
            stmt = (
                insert(OrchestratorState)
                .values(instance_id=instance_id, status=status, last_heartbeat=func.now())
                .on_conflict_do_update(
                    index_elements=["instance_id"],
                    set_={"status": status, "last_heartbeat": func.now()},
                )
            )
            s.execute(stmt)
            s.commit()

    # ── pickup ──────────────────────────────────────────────────────────────────

    def create_workflow(self, state: WorkflowState, ingress: Optional[dict] = None) -> bool:
        """Insert the workflow row (idempotent). Returns True if newly created, False if it
        already existed (a redelivered pickup → the original instance already fired).

        `ingress` records the pickup→orchestrator queue gap on the new row:
        {pickup_enqueued_at, orch_received_at, ingress_latency_ms}."""
        ingress = ingress or {}
        with self._session() as s:
            stmt = (
                insert(WorkflowExecution)
                .values(
                    service_request_id=uuid.UUID(str(state.service_request_id)),
                    user_id=state.user_id,
                    cwl=state.cwl,
                    workflow_inputs=state.workflow_inputs,
                    step_outputs={},
                    completed_steps=[],
                    run_to_inputs={},
                    step_order_counter=0,
                    status="RUNNING",
                    pickup_enqueued_at=ingress.get("pickup_enqueued_at"),
                    orch_received_at=ingress.get("orch_received_at"),
                    ingress_latency_ms=ingress.get("ingress_latency_ms"),
                )
                .on_conflict_do_nothing(index_elements=["service_request_id"])
            )
            result = s.execute(stmt)
            s.commit()
            return (result.rowcount or 0) > 0

    def record_fired_runs(self, state: WorkflowState, fires: List[StepFire],
                          status: Optional[str] = None) -> None:
        """Persist the (post-plan) workflow state + a workflow_run row per fire. Used by the
        pickup path; status='COMPLETE' when the workflow finished entirely via skips."""
        with self._session() as s:
            wex = s.get(WorkflowExecution, uuid.UUID(str(state.service_request_id)))
            if wex is None:
                return
            self._save_state(wex, state)
            now = _now()
            for f in fires:
                s.add(self._new_run(f, wex.service_request_id, now))
            if status:
                wex.status = status
                wex.finished_at = now
            s.commit()

    # ── results — the locked critical section ────────────────────────────────────

    def advance(self, run_id: str, outputs: dict, status: str, executable_id: str,
                error: Optional[str], execution_ms: Optional[int],
                stage_timings: Optional[dict] = None) -> Optional[AdvanceResult]:
        """Resolve run_id -> workflow, row-lock it, record the step, recompute + fire next
        steps (or complete). Returns None for an unknown run_id (caller acks, no-op), an
        AdvanceResult(noop=True) for an already-completed step (redelivery), else the
        decisions for the handler to publish post-commit."""
        with self._session() as s:
            wr = s.get(WorkflowRun, uuid.UUID(run_id))
            if wr is None:
                return None  # unknown run_id — never started here, nothing to advance

            # Lock the parent workflow row: serializes concurrent step-completes for it.
            wex = s.execute(
                select(WorkflowExecution)
                .where(WorkflowExecution.service_request_id == wr.service_request_id)
                .with_for_update()
            ).scalar_one_or_none()
            if wex is None:
                return None

            # Idempotency: a redelivered result for an already-recorded step is a no-op.
            if wr.step_id in set(wex.completed_steps or []):
                s.commit()
                return AdvanceResult(noop=True)

            now = _now()
            wr.finished_at = now
            wr.execution_ms = execution_ms
            wr.status = "error" if status == "error" else "COMPLETE"

            state = self._hydrate(s, wex)  # in-flight runs exclude wr (just marked finished)
            step_id = wr.step_id
            total_ms = _ms_between(wr.dispatched_at, now)
            queue_wait_ms = (max(0, total_ms - execution_ms)
                             if total_ms is not None and execution_ms is not None else total_ms)
            # Persist per-step timing: advance() already computed these; store them, with
            # the runner-side per-stage breakdown, so the offline collector reads queue-wait + the
            # deployment-vs-compute split per step, not just the lumped execution_ms.
            wr.step_total_ms = total_ms
            wr.step_queue_wait_ms = queue_wait_ms
            wr.stage_timings = stage_timings
            res = AdvanceResult(
                service_request_id=str(wex.service_request_id),
                user_id=wex.user_id,
                step_id=step_id,
                executable_id=executable_id,
                step_inputs=state.run_to_inputs.get(run_id, {}),
                outputs=outputs,
                status=status,
                error=error,
                execution_ms=execution_ms,
                step_total_ms=total_ms,
                step_queue_wait_ms=queue_wait_ms,
            )

            if status == "error":
                wex.status = "FAILED"
                wex.finished_at = now
                res.workflow_done = True
                res.all_step_outputs = state.step_outputs
                res.workflow_ms = _ms_between(wex.created_at, now)
                s.commit()
                return res

            state.step_outputs[step_id] = outputs
            state.completed_steps.add(step_id)
            engine = CWLWorkflowEngine(state.cwl)

            if state.completed_steps == engine.all_steps():
                res.workflow_done = True
                res.final_outputs = engine.resolve_workflow_outputs(state.step_outputs)
                res.all_step_outputs = state.step_outputs
                self._save_state(wex, state)
                wex.status = "COMPLETE"
                wex.finished_at = now
                res.workflow_ms = _ms_between(wex.created_at, now)
                s.commit()
                return res

            plan = plan_ready_steps(state)  # mutates state: skips + new fires
            for f in plan.fires:
                s.add(self._new_run(f, wex.service_request_id, now))
            self._save_state(wex, state)
            if plan.completed_via_skips:
                res.workflow_done = True
                res.final_outputs = plan.final_outputs
                res.all_step_outputs = state.step_outputs
                wex.status = "COMPLETE"
                wex.finished_at = now
                res.workflow_ms = _ms_between(wex.created_at, now)
            else:
                res.fires = plan.fires
            s.commit()
            return res

    def mark_complete(self, service_request_id: str, status: str) -> None:
        with self._session() as s:
            wex = s.get(WorkflowExecution, uuid.UUID(str(service_request_id)))
            if wex is not None:
                wex.status = status
                wex.finished_at = _now()
                s.commit()

    # ── sweeper — guarantee every workflow reaches COMPLETE or FAILED ─────────────

    def sweep_stalled(self, stall_grace_s: int = 30,
                      run_timeout_s: int = 600) -> List[SweptWorkflow]:
        """Find RUNNING workflows that have stalled and either RESUME them (re-fire ready
        steps — the crash-after-commit window where a step committed but its successor was
        never published) or FAIL them (a dispatched run that never returned within
        run_timeout_s — a lost runner/model). Backstop that makes "every workflow always
        reaches COMPLETE or FAILED" a guarantee, independent of the stall's cause.

        Concurrency-safe: each candidate is row-locked with FOR UPDATE SKIP LOCKED, so a
        concurrent advance() (or another orchestrator's sweeper) is never blocked and the
        same workflow is never double-acted. Returns the actions for the caller to PUBLISH
        AFTER the commit (same publish-post-commit discipline as advance())."""
        out: List[SweptWorkflow] = []
        with self._session() as s:
            candidate_ids = [row[0] for row in s.execute(
                select(WorkflowExecution.service_request_id)
                .where(WorkflowExecution.status == "RUNNING")
            ).all()]

        for sr_id in candidate_ids:
            with self._session() as s:
                wex = s.execute(
                    select(WorkflowExecution)
                    .where(WorkflowExecution.service_request_id == sr_id,
                           WorkflowExecution.status == "RUNNING")
                    .with_for_update(skip_locked=True)
                ).scalar_one_or_none()
                if wex is None:
                    continue  # locked by advance()/another sweeper, or already finished

                now = _now()
                runs = s.execute(
                    select(WorkflowRun).where(WorkflowRun.service_request_id == sr_id)
                ).scalars().all()
                in_flight = [r for r in runs if r.finished_at is None]

                # FAIL: a dispatched run that never returned within run_timeout_s.
                timed_out = [r for r in in_flight if _age_s(r.dispatched_at, now) > run_timeout_s]
                if timed_out:
                    for r in timed_out:
                        r.finished_at = now
                        r.status = "error"
                    wex.status = "FAILED"
                    wex.finished_at = now
                    wex.updated_at = now
                    s.commit()
                    out.append(SweptWorkflow(
                        service_request_id=str(sr_id), user_id=wex.user_id, action="fail",
                        all_step_outputs=dict(wex.step_outputs or {}),
                        failed_step_id=timed_out[0].step_id,
                        failed_run_id=str(timed_out[0].run_id),
                        error=f"run '{timed_out[0].step_id}' did not return within "
                              f"{run_timeout_s}s (lost runner/model)",
                    ))
                    continue

                if in_flight:
                    continue  # healthy, still running — leave it alone

                # No in-flight runs but RUNNING → stalled. Respect the grace so we never
                # race the normal advance->publish path (which fires the next step in ms).
                last_activity = max(
                    [r.finished_at for r in runs if r.finished_at is not None]
                    + [wex.updated_at, wex.created_at]
                )
                if _age_s(last_activity, now) < stall_grace_s:
                    continue

                state = self._hydrate(s, wex)
                engine = CWLWorkflowEngine(state.cwl)

                if state.completed_steps == engine.all_steps():
                    # all steps done but the completion event was never emitted (crash at
                    # the finish line) — emit it now.
                    final = engine.resolve_workflow_outputs(state.step_outputs)
                    wex.status = "COMPLETE"
                    wex.finished_at = now
                    wex.updated_at = now
                    s.commit()
                    out.append(SweptWorkflow(
                        str(sr_id), wex.user_id, "complete",
                        final_outputs=final, all_step_outputs=dict(state.step_outputs)))
                    continue

                plan = plan_ready_steps(state)
                if plan.fires:
                    for f in plan.fires:
                        s.add(self._new_run(f, sr_id, now))
                    self._save_state(wex, state)
                    s.commit()
                    out.append(SweptWorkflow(
                        str(sr_id), wex.user_id, "resume", fires=plan.fires))
                elif plan.completed_via_skips:
                    self._save_state(wex, state)
                    wex.status = "COMPLETE"
                    wex.finished_at = now
                    s.commit()
                    out.append(SweptWorkflow(
                        str(sr_id), wex.user_id, "complete",
                        final_outputs=plan.final_outputs,
                        all_step_outputs=dict(state.step_outputs)))
                else:
                    # not complete, nothing ready to fire → a broken/blocked DAG; fail it.
                    wex.status = "FAILED"
                    wex.finished_at = now
                    s.commit()
                    out.append(SweptWorkflow(
                        str(sr_id), wex.user_id, "fail",
                        all_step_outputs=dict(state.step_outputs),
                        error="workflow stalled with no ready steps (broken dependency)"))
        return out

    # ── metrics — how stacked is the queue? ───────────────────────────────────────

    def backlog(self) -> dict:
        """RUNNING workflows + in-flight (dispatched-but-unfinished) runs = current backlog."""
        with self._session() as s:
            running = s.execute(
                select(func.count()).select_from(WorkflowExecution)
                .where(WorkflowExecution.status == "RUNNING")
            ).scalar() or 0
            in_flight = s.execute(
                select(func.count()).select_from(WorkflowRun)
                .where(WorkflowRun.finished_at.is_(None))
            ).scalar() or 0
            return {"running_workflows": int(running), "in_flight_runs": int(in_flight)}

    # ── helpers ───────────────────────────────────────────────────────────────────

    @staticmethod
    def _new_run(f: StepFire, sr_id, dispatched_at: datetime) -> WorkflowRun:
        return WorkflowRun(
            run_id=uuid.UUID(f.run_id),
            service_request_id=sr_id,
            step_id=f.step_id,
            dispatched_at=dispatched_at,
            status="RUNNING",
        )

    def _hydrate(self, s, wex) -> WorkflowState:
        runs = s.execute(
            select(WorkflowRun).where(WorkflowRun.service_request_id == wex.service_request_id)
        ).scalars().all()
        in_flight = {str(r.run_id): r.step_id for r in runs if r.finished_at is None}
        return WorkflowState(
            service_request_id=str(wex.service_request_id),
            user_id=wex.user_id,
            cwl=wex.cwl,
            workflow_inputs=dict(wex.workflow_inputs or {}),
            step_outputs=dict(wex.step_outputs or {}),
            completed_steps=set(wex.completed_steps or []),
            run_to_step=in_flight,
            run_to_inputs=dict(wex.run_to_inputs or {}),
            step_order_counter=wex.step_order_counter or 0,
        )

    @staticmethod
    def _save_state(wex, state: WorkflowState) -> None:
        # Reassign (not in-place mutate) so SQLAlchemy flags the JSONB columns dirty.
        wex.step_outputs = dict(state.step_outputs)
        wex.completed_steps = sorted(state.completed_steps)
        wex.run_to_inputs = dict(state.run_to_inputs)
        wex.step_order_counter = state.step_order_counter
        wex.updated_at = _now()
