"""
Tests for ManagementRepository.system_performance() — the live orchestration view that
backs the System Performance page. Uses the SQLite in-memory DB (conftest db_session_factory).

Liveness is DB-derived: orchestrator_state + runner_state heartbeats (registered = checked in
recently, active = within a freshness TTL); services-in-flight / backlog / queue→finish timing
come from the workflow_execution / workflow_run tables.
"""
import uuid
from datetime import datetime, timezone, timedelta

from shared.orm_models import (
    OrchestratorState, RunnerState, WorkflowExecution, WorkflowRun,
)

def _now():
    """Read the clock per row, not once at import.

    These ages are compared against a freshness TTL by the repository, so a
    module-level _now() makes the module's verdict depend on how long the *rest* of
    the suite took before it: an "age_s=3" heartbeat is stale once more than a
    minute of other tests has gone by (the opt-in sbml reference cross-check
    takes two and a half).
    """
    return datetime.now(timezone.utc)


def _orch(s, instance_id, age_s, status="ACTIVE"):
    s.add(OrchestratorState(
        instance_id=instance_id, status=status,
        last_heartbeat=_now() - timedelta(seconds=age_s),
        started_at=_now() - timedelta(seconds=age_s + 100),
    ))


def _runner(s, runner_id, age_s, status="ACTIVE"):
    s.add(RunnerState(
        runner_id=runner_id, status=status,
        last_heartbeat=_now() - timedelta(seconds=age_s),
    ))


def _wf(s, status, created_age=None, finished_age=None):
    sr = uuid.uuid4()
    s.add(WorkflowExecution(
        service_request_id=sr, user_id="u", cwl={}, workflow_inputs={},
        step_outputs={}, completed_steps=[], run_to_inputs={}, step_order_counter=0,
        status=status,
        created_at=_now() - timedelta(seconds=created_age) if created_age else _now(),
        finished_at=_now() - timedelta(seconds=finished_age) if finished_age else None,
        updated_at=_now(),
    ))
    return sr


def _run(s, sr, step_id, dispatched_age, finished_age, execution_ms, status="COMPLETE"):
    s.add(WorkflowRun(
        run_id=uuid.uuid4(), service_request_id=sr, step_id=step_id,
        dispatched_at=_now() - timedelta(seconds=dispatched_age),
        finished_at=(_now() - timedelta(seconds=finished_age)) if finished_age is not None else None,
        execution_ms=execution_ms, status=status,
    ))


# ── empty ──────────────────────────────────────────────────────────────────────

def test_system_performance_empty(management_repo):
    out = management_repo.system_performance()
    assert out["instances"]["orchestrators"] == {
        "registered": 0, "active": 0, "by_status": {}, "active_by_status": {}, "instances": []}
    assert out["instances"]["runners"]["registered"] == 0
    assert out["workflows"]["total"] == 0
    assert out["workflows"]["in_flight"] == 0
    assert out["queue"]["in_flight_runs"] == 0
    assert out["queue"]["queue_wait_ms"]["n"] == 0
    assert "steps" not in out                       # per-step timing removed (queue wait is system-wide)


# ── instance liveness ────────────────────────────────────────────────────────────

def test_orchestrator_registered_vs_active(management_repo, db_session_factory):
    with db_session_factory() as s:
        _orch(s, "orch-fresh", age_s=5)      # active
        _orch(s, "orch-stale", age_s=120)    # registered, not active (within 3600 window)
        _orch(s, "orch-dead", age_s=7200)    # dropped from the roster entirely
        s.commit()
    block = management_repo.system_performance()["instances"]["orchestrators"]
    assert block["registered"] == 2
    assert block["active"] == 1
    ids = {i["id"] for i in block["instances"]}
    assert ids == {"orch-fresh", "orch-stale"}


def test_runner_liveness_and_status_breakdown(management_repo, db_session_factory):
    with db_session_factory() as s:
        _runner(s, "runner-busy", age_s=3, status="ACTIVE")
        _runner(s, "runner-idle", age_s=3, status="IDLE")
        s.commit()
    block = management_repo.system_performance()["instances"]["runners"]
    assert block["registered"] == 2
    assert block["active"] == 2
    assert block["by_status"] == {"ACTIVE": 1, "IDLE": 1}
    # active_by_status (busy vs free among alive runners) drives the utilization gauge
    assert block["active_by_status"] == {"ACTIVE": 1, "IDLE": 1}


# ── workflows (services) ─────────────────────────────────────────────────────────

def test_workflow_status_counts_and_latency(management_repo, db_session_factory):
    with db_session_factory() as s:
        _wf(s, "RUNNING")
        _wf(s, "COMPLETE", created_age=30, finished_age=25)   # 5000 ms end-to-end
        _wf(s, "COMPLETE", created_age=60, finished_age=50)   # 10000 ms end-to-end
        _wf(s, "FAILED")
        s.commit()
    wf = management_repo.system_performance()["workflows"]
    assert wf["total"] == 4
    assert wf["in_flight"] == 1            # RUNNING = services in flight
    assert wf["completed"] == 2
    assert wf["failed"] == 1
    assert wf["latency_ms"]["n"] == 2
    assert wf["latency_ms"]["avg"] == 7500   # (5000 + 10000) / 2


# ── queue / backlog + per-step timing ────────────────────────────────────────────

def test_queue_backlog_and_queue_wait(management_repo, db_session_factory):
    with db_session_factory() as s:
        sr = _wf(s, "RUNNING")
        # two finished runs → queue_wait = (finished - dispatched) - execution_ms
        _run(s, sr, "calibrate", dispatched_age=10, finished_age=5, execution_ms=3000)   # qw 2000
        _run(s, sr, "accumulate", dispatched_age=20, finished_age=12, execution_ms=5000)  # qw 3000
        # one in-flight run (not finished) → backlog
        _run(s, sr, "accumulate", dispatched_age=2, finished_age=None, execution_ms=None)
        s.commit()
    out = management_repo.system_performance()
    queue = out["queue"]
    assert queue["in_flight_runs"] == 1          # dispatched, not finished
    # no runners seeded here → nothing can execute → it's all queued
    assert queue["executing"] == 0
    assert queue["queued"] == 1
    assert queue["executing"] + queue["queued"] == queue["in_flight_runs"]
    # queue wait is pooled across ALL containers (system-wide), not per step
    assert queue["queue_wait_ms"]["n"] == 2
    assert queue["queue_wait_ms"]["avg"] == 2500  # (2000 + 3000) / 2
    assert "steps" not in out


def test_queue_executing_vs_queued_split(management_repo, db_session_factory):
    # in-flight runs split into (executing on a runner) + (queued waiting), capped by runner count
    with db_session_factory() as s:
        _runner(s, "r1", age_s=3, status="ACTIVE")        # one alive runner
        sr = _wf(s, "RUNNING")
        for i in range(3):                                 # three dispatched-but-unfinished runs
            _run(s, sr, f"step{i}", dispatched_age=2, finished_age=None, execution_ms=None)
        s.commit()
    q = management_repo.system_performance()["queue"]
    assert q["in_flight_runs"] == 3
    assert q["executing"] == 1     # min(3 in-flight, 1 runner)
    assert q["queued"] == 2        # the rest wait for a free runner
    assert q["executing"] + q["queued"] == q["in_flight_runs"]
