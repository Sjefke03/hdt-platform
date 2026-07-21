"""
Tests for the STATELESS orchestrator: OrchestratorService drives the CWL state
machine, but all per-workflow state lives in Postgres (OrchestratorRepository) so N
instances run as competing consumers. RabbitMQ is eliminated by patching _publish; the
DB is an in-memory SQLite (conftest db_session_factory).

The row lock (SELECT ... FOR UPDATE) in advance() is a no-op on SQLite — its correctness
is exercised logically here (read-modify-write re-reads committed state; no lost update)
and proven under real concurrency by the e2e load test on Postgres.
"""
import uuid
from datetime import datetime, timezone, timedelta
import pytest

import orchestrator.service as _orch_service_mod
from orchestrator.service import OrchestratorService
from orchestrator.engine import WorkflowState
from orchestrator.repository import OrchestratorRepository
from shared.orm_models import OrchestratorState, WorkflowExecution, WorkflowRun


SIMPLE_CWL = {
    "inputs": {"patient_weight": {"type": "float"}},
    "outputs": {"result": "step1/result"},
    "steps": {
        "step1": {
            "in": {"weight": "patient_weight"},
            "out": ["result"],
            "run": "lung-function-model:1.0.0",
        }
    },
}

TWO_STEP_CWL = {
    "inputs": {"patient_weight": {"type": "float"}},
    "outputs": {"final": "step2/final"},
    "steps": {
        "step1": {"in": {"weight": "patient_weight"}, "out": ["o2"],
                  "run": "lung-function-model:1.0.0"},
        "step2": {"in": {"o2_in": "step1/o2"}, "out": ["final"],
                  "run": "blood-analysis-model:1.0.0"},
    },
}

PARALLEL_CWL = {
    "inputs": {"x": {"type": "float"}},
    "outputs": {"a": "stepA/oa", "b": "stepB/ob"},
    "steps": {
        "stepA": {"in": {"x": "x"}, "out": ["oa"], "run": "lung-function-model:1.0.0"},
        "stepB": {"in": {"x": "x"}, "out": ["ob"], "run": "blood-analysis-model:1.0.0"},
    },
}

WHEN_FALSE_CWL = {
    "inputs": {"weight": {}},
    "outputs": {},
    "steps": {
        "step1": {"in": {}, "out": [], "run": "lung-function-model:1.0.0",
                  "when": "inputs.weight > 100"},  # False for weight=60
    },
}


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def repo(db_session_factory):
    return OrchestratorRepository(db_session_factory)


@pytest.fixture
def svc(mocker, repo, monkeypatch):
    s = OrchestratorService(host="localhost")
    mocker.patch.object(s, "_publish")
    monkeypatch.setattr(_orch_service_mod, "_db", repo)  # inject the DB-backed store
    return s


# ── Instance heartbeat ────────────────────────────────────────────────────

def test_heartbeat_inserts_instance_row(repo, db_session_factory):
    repo.heartbeat("orch-1")
    with db_session_factory() as s:
        row = s.query(OrchestratorState).filter_by(instance_id="orch-1").first()
    assert row is not None
    assert row.status == "ACTIVE"


def test_heartbeat_is_idempotent_upsert(repo, db_session_factory):
    repo.heartbeat("orch-1")
    repo.heartbeat("orch-1")
    with db_session_factory() as s:
        rows = s.query(OrchestratorState).filter_by(instance_id="orch-1").all()
    assert len(rows) == 1   # one row per instance, heartbeat refreshes it


# ── Helpers ───────────────────────────────────────────────────────────────────

def _published_queues(svc):
    return [call[0][0] for call in svc._publish.call_args_list]


def _published_payloads(svc, queue):
    return [call[0][1] for call in svc._publish.call_args_list if call[0][0] == queue]


def _pickup(svc, sr_id, cwl, inputs):
    svc.handle_executable_orchestrator_pickup({"message": "run", "payload": {
        "service_request_id": sr_id,
        "user_id": "user-001",
        "workflow_definition": cwl,
        "inputs": inputs,
    }})


def _inflight(repo, sr_id):
    """{run_id: step_id} for dispatched-but-unfinished runs of a workflow."""
    with repo._session() as s:
        rows = s.query(WorkflowRun).filter_by(service_request_id=uuid.UUID(sr_id)).all()
        return {str(r.run_id): r.step_id for r in rows if r.finished_at is None}


def _results(run_id, outputs, status="ok", executable_id="lung-function-model",
             error=None, ms=500):
    return {"message": "results", "payload": {
        "run_id": run_id, "outputs": outputs, "status": status,
        "executable_id": executable_id, "error": error, "execution_ms": ms,
    }}


def _wex(repo, sr_id):
    with repo._session() as s:
        return s.get(WorkflowExecution, uuid.UUID(sr_id))


# ── Pickup without a workflow is dropped (no legacy single-model relay) ─────────

def test_pickup_without_workflow_is_dropped(svc, repo):
    svc.handle_executable_orchestrator_pickup({"message": "run", "payload": {
        "run_id": "bare-1", "executable_id": "edes-cgm", "inputs": {"glucose": 5.5},
    }})
    svc._publish.assert_not_called()
    with repo._session() as s:
        assert s.query(WorkflowExecution).count() == 0


# ── CWL single-step complete → workflow done ────────────────────────────────────

def test_cwl_single_step_completes_workflow(svc, repo):
    sr = str(uuid.uuid4())
    _pickup(svc, sr, SIMPLE_CWL, {"patient_weight": 75})
    [(run_id, step)] = _inflight(repo, sr).items()
    assert step == "step1"
    svc._publish.reset_mock()

    svc.handle_model_runner_results(_results(run_id, {"result": 42.0}, ms=800))

    queues = _published_queues(svc)
    assert "executable.orchestrator.step.complete" in queues
    assert "executable.orchestrator.workflow.complete" in queues
    [wf] = _published_payloads(svc, "executable.orchestrator.workflow.complete")
    assert wf["payload"]["status"] == "ok"
    assert wf["payload"]["service_request_id"] == sr
    assert _wex(repo, sr).status == "COMPLETE"


# ── CWL multi-step: step1 done, step2 fires ─────────────────────────────────────

def test_cwl_two_step_fires_second_after_first(svc, repo):
    sr = str(uuid.uuid4())
    _pickup(svc, sr, TWO_STEP_CWL, {"patient_weight": 80})
    [(r1, _)] = _inflight(repo, sr).items()
    svc._publish.reset_mock()

    svc.handle_model_runner_results(_results(r1, {"o2": 97.5}))

    queues = _published_queues(svc)
    assert "executable.orchestrator.step.complete" in queues
    assert "executable.runner.request" in queues          # step2 was fired
    assert "executable.orchestrator.workflow.complete" not in queues
    assert _wex(repo, sr).status == "RUNNING"
    assert set(_inflight(repo, sr).values()) == {"step2"}  # step1 done, step2 in flight


# ── Error path: step fails → workflow complete with error ───────────────────────

def test_cwl_error_produces_workflow_complete_error(svc, repo):
    sr = str(uuid.uuid4())
    _pickup(svc, sr, SIMPLE_CWL, {"patient_weight": 75})
    [(r1, _)] = _inflight(repo, sr).items()
    svc._publish.reset_mock()

    svc.handle_model_runner_results(
        _results(r1, {}, status="error", error="container exited 1", ms=100))

    assert "executable.orchestrator.workflow.complete" in _published_queues(svc)
    [wf] = _published_payloads(svc, "executable.orchestrator.workflow.complete")
    assert wf["payload"]["status"] == "error"

    [sp] = _published_payloads(svc, "executable.orchestrator.step.complete")
    p = sp["payload"]
    assert p["status"] == "error"
    assert p["error"] == "container exited 1"
    assert p["step_id"] == "step1"
    assert p["executable_id"] == "lung-function-model"
    assert p["inputs"] == {"weight": 75}   # resolved from the CWL `in` mapping
    assert _wex(repo, sr).status == "FAILED"


# ── Unknown run_id: no-op ───────────────────────────────────────────────────────

def test_unknown_run_id_no_op(svc):
    svc.handle_model_runner_results(_results(str(uuid.uuid4()), {}, ms=0))
    svc._publish.assert_not_called()


# ── when=false skips the step (driven through pickup) ───────────────────────────

def test_pickup_when_false_skips_and_completes(svc, repo):
    sr = str(uuid.uuid4())
    _pickup(svc, sr, WHEN_FALSE_CWL, {"weight": 60})

    queues = _published_queues(svc)
    assert "executable.runner.request" not in queues               # skipped, never dispatched
    assert "executable.orchestrator.workflow.complete" in queues   # all steps done via skip
    wex = _wex(repo, sr)
    assert wex.status == "COMPLETE"
    assert "step1" in (wex.completed_steps or [])


# ── Statelessness: a DIFFERENT instance can advance a workflow it didn't start ──

def test_advance_works_from_a_fresh_repo_instance(svc, repo, db_session_factory):
    sr = str(uuid.uuid4())
    _pickup(svc, sr, SIMPLE_CWL, {"patient_weight": 75})
    [(r1, _)] = _inflight(repo, sr).items()

    # A second orchestrator instance — fresh repo, ZERO shared memory — handles the result.
    other = OrchestratorRepository(db_session_factory)
    res = other.advance(r1, {"result": 1.0}, "ok", "lung-function-model", None, 100)
    assert res is not None and not res.noop and res.workflow_done
    assert _wex(repo, sr).status == "COMPLETE"


# ── Redelivery: a repeated result for an already-completed step is a no-op ──────

def test_redelivered_result_is_idempotent(repo, svc):
    sr = str(uuid.uuid4())
    _pickup(svc, sr, TWO_STEP_CWL, {"patient_weight": 80})
    [(r1, _)] = _inflight(repo, sr).items()

    first = repo.advance(r1, {"o2": 97.5}, "ok", "lung-function-model", None, 100)
    assert first is not None and not first.noop and first.fires  # step2 fired

    second = repo.advance(r1, {"o2": 97.5}, "ok", "lung-function-model", None, 100)
    assert second is not None and second.noop                    # redelivery → no-op
    assert set(_inflight(repo, sr).values()) == {"step2"}        # not re-fired


# ── No lost update: two parallel steps both recorded (read-modify-write re-reads) ─

def test_parallel_steps_both_recorded_no_lost_update(svc, repo):
    sr = str(uuid.uuid4())
    _pickup(svc, sr, PARALLEL_CWL, {"x": 1.0})
    inflight = _inflight(repo, sr)
    assert len(inflight) == 2                                    # both fired at pickup
    (rA, _), (rB, _) = list(inflight.items())

    repo.advance(rA, {"oa": 11}, "ok", "m", None, 50)
    res2 = repo.advance(rB, {"ob": 22}, "ok", "m", None, 50)

    assert res2.workflow_done                                    # 2nd completion finishes it
    wex = _wex(repo, sr)
    assert wex.status == "COMPLETE"
    assert set(wex.completed_steps) == {"stepA", "stepB"}
    assert wex.step_outputs["stepA"] == {"oa": 11}              # 1st write not lost
    assert wex.step_outputs["stepB"] == {"ob": 22}


# ── Pickup is idempotent under redelivery ───────────────────────────────────────

def test_pickup_idempotent_on_redelivery(svc, repo):
    sr = str(uuid.uuid4())
    _pickup(svc, sr, SIMPLE_CWL, {"patient_weight": 75})
    _pickup(svc, sr, SIMPLE_CWL, {"patient_weight": 75})   # redelivered pickup

    with repo._session() as s:
        assert s.query(WorkflowExecution).filter_by(
            service_request_id=uuid.UUID(sr)).count() == 1
        # step1 fired exactly once
        assert s.query(WorkflowRun).filter_by(
            service_request_id=uuid.UUID(sr)).count() == 1


# ── Timing: a completed step carries dispatch->finish timing ────────────────────

def test_advance_reports_timing(svc, repo):
    sr = str(uuid.uuid4())
    _pickup(svc, sr, SIMPLE_CWL, {"patient_weight": 75})
    [(r1, _)] = _inflight(repo, sr).items()

    res = repo.advance(r1, {"result": 1.0}, "ok", "lung-function-model", None, 120)
    assert res.step_total_ms is not None and res.step_total_ms >= 0
    assert res.step_queue_wait_ms is not None        # total - exec, floored at 0
    assert res.workflow_ms is not None and res.workflow_ms >= 0


# ── Backlog metric (how stacked the queue is) ───────────────────────────────────

def test_backlog_counts_running_and_inflight(svc, repo):
    sr = str(uuid.uuid4())
    _pickup(svc, sr, TWO_STEP_CWL, {"patient_weight": 80})
    b = repo.backlog()
    assert b["running_workflows"] == 1
    assert b["in_flight_runs"] == 1                  # step1 dispatched, not finished


# ── Sweeper: resume stalled workflows / fail lost runs ──────────────────────────

def _commit_step_no_fire(repo, sr, step_id, out, idle_s=3600):
    """Simulate advance() committing a step's output but crashing BEFORE firing its
    successor (the crash-after-commit window), and going idle for idle_s seconds."""
    with repo._session() as s:
        wex = s.get(WorkflowExecution, uuid.UUID(sr))
        wex.completed_steps = [step_id]
        wex.step_outputs = {step_id: out}
        wex.updated_at = datetime.now(timezone.utc) - timedelta(seconds=idle_s)
        s.commit()


def _finish_run(repo, run_id, age_s=3600):
    with repo._session() as s:
        r = s.get(WorkflowRun, uuid.UUID(run_id))
        r.finished_at = datetime.now(timezone.utc) - timedelta(seconds=age_s)
        r.status = "COMPLETE"
        r.execution_ms = 100
        s.commit()


def _age_dispatch(repo, run_id, age_s=3600):
    with repo._session() as s:
        r = s.get(WorkflowRun, uuid.UUID(run_id))
        r.dispatched_at = datetime.now(timezone.utc) - timedelta(seconds=age_s)
        s.commit()


def test_sweep_resumes_stalled_workflow(svc, repo):
    # step1 done + committed, but step2 was never fired (crash window), idle 1h.
    sr = str(uuid.uuid4())
    _pickup(svc, sr, TWO_STEP_CWL, {"patient_weight": 80})
    [(r1, _)] = _inflight(repo, sr).items()
    _finish_run(repo, r1)
    _commit_step_no_fire(repo, sr, "step1", {"o2": 97.5})

    swept = repo.sweep_stalled(stall_grace_s=0, run_timeout_s=9999)

    resumes = [w for w in swept if w.service_request_id == sr and w.action == "resume"]
    assert len(resumes) == 1
    assert any(f.step_id == "step2" for f in resumes[0].fires)     # step2 re-derived
    assert set(_inflight(repo, sr).values()) == {"step2"}          # step2 now in flight
    assert _wex(repo, sr).status == "RUNNING"


def test_sweep_fails_timed_out_run(svc, repo):
    # step1 dispatched long ago and never returned (lost runner/model).
    sr = str(uuid.uuid4())
    _pickup(svc, sr, SIMPLE_CWL, {"patient_weight": 75})
    [(r1, _)] = _inflight(repo, sr).items()
    _age_dispatch(repo, r1, age_s=3600)

    swept = repo.sweep_stalled(stall_grace_s=0, run_timeout_s=60)

    fails = [w for w in swept if w.service_request_id == sr and w.action == "fail"]
    assert len(fails) == 1 and "did not return" in fails[0].error
    assert _wex(repo, sr).status == "FAILED"
    with repo._session() as s:
        assert s.get(WorkflowRun, uuid.UUID(r1)).status == "error"


def test_sweep_leaves_healthy_inflight_alone(svc, repo):
    # A recently-dispatched in-flight run is healthy — must NOT be failed or resumed.
    sr = str(uuid.uuid4())
    _pickup(svc, sr, SIMPLE_CWL, {"patient_weight": 75})

    swept = repo.sweep_stalled(stall_grace_s=0, run_timeout_s=600)

    assert [w for w in swept if w.service_request_id == sr] == []
    assert _wex(repo, sr).status == "RUNNING"


def test_sweep_respects_grace(svc, repo):
    # Stalled (no in-flight) but only just now — within the grace window, leave it alone
    # (don't race the normal advance->publish path that fires the next step in ms).
    sr = str(uuid.uuid4())
    _pickup(svc, sr, TWO_STEP_CWL, {"patient_weight": 80})
    [(r1, _)] = _inflight(repo, sr).items()
    _finish_run(repo, r1, age_s=0)
    _commit_step_no_fire(repo, sr, "step1", {"o2": 97.5}, idle_s=0)

    swept = repo.sweep_stalled(stall_grace_s=30, run_timeout_s=9999)

    assert [w for w in swept if w.service_request_id == sr] == []   # within grace → untouched


def test_sweep_once_publishes_resume(svc, repo):
    # The service-level sweep pass publishes the re-fire (proves the publish path wiring).
    sr = str(uuid.uuid4())
    _pickup(svc, sr, TWO_STEP_CWL, {"patient_weight": 80})
    [(r1, _)] = _inflight(repo, sr).items()
    _finish_run(repo, r1)
    _commit_step_no_fire(repo, sr, "step1", {"o2": 97.5})
    svc._publish.reset_mock()

    # _STALL_GRACE_S default is 30; force a 0-grace sweep for the test.
    import orchestrator.service as _m
    _m._STALL_GRACE_S = 0
    svc._sweep_once()

    assert "executable.runner.request" in _published_queues(svc)        # step2 re-fired onto the bus


# ── Management / status passthrough (unchanged) ─────────────────────────────────

def test_handle_management_orchestrator_request(svc):
    svc.handle_management_orchestrator_request({"message": "status", "payload": None})
    assert "management.orchestrator.response" in _published_queues(svc)


def test_orchestrator_does_not_consume_runner_status(svc):
    # Fix A: the orchestrator must NOT be a competing consumer on the runner liveness
    # heartbeat queue (it stole heartbeats from runner_state's sole writer,
    # management_data_manager). The handler and the registry permission are both gone.
    assert not hasattr(svc, "handle_model_runner_status")
    from shared.messaging import _REGISTRY
    assert "executable.runner.status" not in (_REGISTRY["services"]["orchestrator"]["consumes"] or [])
