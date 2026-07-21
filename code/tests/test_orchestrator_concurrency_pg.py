"""Opt-in Postgres concurrency test for the stateless orchestrator's row lock.

The SQLite suite (test_orchestrator.py) proves the advance() read-modify-write LOGIC, but
SQLite cannot prove the `SELECT ... FOR UPDATE` serialization — its single shared connection
never actually contends. This test races two advance() calls on the SAME workflow against a
REAL Postgres so the row lock has to do its job: both step outputs must survive (no lost
update) and the workflow must complete coherently.

Opt-in (needs a running Postgres with the workflow-state schema):
    RUN_PG_TESTS=1 ORCH_PG_DSN=postgresql+psycopg2://platform:platformpass@localhost:5433/platform \
        pytest tests/test_orchestrator_concurrency_pg.py
Defaults to localhost:5433 (the start_demo DB host port) if ORCH_PG_DSN is unset.
"""
import os
import threading
import uuid

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("RUN_PG_TESTS"),
    reason="set RUN_PG_TESTS=1 (and a reachable Postgres) to run the row-lock concurrency test",
)

PARALLEL_CWL = {
    "inputs": {"x": {"type": "float"}},
    "outputs": {"a": "stepA/oa", "b": "stepB/ob"},
    "steps": {
        "stepA": {"in": {"x": "x"}, "out": ["oa"], "run": "lung-function-model:1.0.0"},
        "stepB": {"in": {"x": "x"}, "out": ["ob"], "run": "blood-analysis-model:1.0.0"},
    },
}


def _dsn() -> str:
    return os.environ.get(
        "ORCH_PG_DSN",
        "postgresql+psycopg2://platform:platformpass@localhost:5433/platform",
    )


@pytest.fixture
def pg_repo():
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from orchestrator.repository import OrchestratorRepository

    try:
        engine = create_engine(_dsn(), pool_size=5, max_overflow=5, pool_pre_ping=True)
        conn = engine.connect()
        conn.close()
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Postgres not reachable at {_dsn()}: {exc}")
    return OrchestratorRepository(sessionmaker(bind=engine, expire_on_commit=False))


def test_concurrent_advance_no_lost_update_pg(pg_repo):
    from orchestrator.engine import WorkflowState, plan_ready_steps
    from shared.orm_models import WorkflowExecution

    sr = str(uuid.uuid4())
    state = WorkflowState(service_request_id=sr, user_id="pg-test",
                          cwl=PARALLEL_CWL, workflow_inputs={"x": 1.0})
    assert pg_repo.create_workflow(state) is True
    plan = plan_ready_steps(state)                       # fires stepA + stepB
    pg_repo.record_fired_runs(state, plan.fires)
    runs = {f.step_id: f.run_id for f in plan.fires}
    assert set(runs) == {"stepA", "stepB"}

    results = {}

    def worker(step, out):
        # each thread its own session/connection → the FOR UPDATE lock must serialize them
        results[step] = pg_repo.advance(runs[step], out, "ok", "m", None, 50)

    try:
        tA = threading.Thread(target=worker, args=("stepA", {"oa": 11}))
        tB = threading.Thread(target=worker, args=("stepB", {"ob": 22}))
        tA.start(); tB.start()
        tA.join(timeout=30); tB.join(timeout=30)

        # Neither advance was a no-op; exactly one finished the workflow.
        assert results["stepA"] is not None and results["stepB"] is not None
        assert not results["stepA"].noop and not results["stepB"].noop
        assert results["stepA"].workflow_done ^ results["stepB"].workflow_done

        with pg_repo._session() as s:
            wex = s.get(WorkflowExecution, uuid.UUID(sr))
            assert wex.status == "COMPLETE"
            assert set(wex.completed_steps) == {"stepA", "stepB"}
            assert wex.step_outputs["stepA"] == {"oa": 11}   # neither write lost
            assert wex.step_outputs["stepB"] == {"ob": 22}
    finally:
        # clean up the test workflow (cascades to its runs)
        with pg_repo._session() as s:
            wex = s.get(WorkflowExecution, uuid.UUID(sr))
            if wex is not None:
                s.delete(wex)
                s.commit()
