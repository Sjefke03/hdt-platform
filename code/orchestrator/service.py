import os
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from shared.messaging import BaseService, produces, consumes, field
from shared.config import db_url_from_env, rabbit_creds_from_env
from shared.timing import ms_between
from shared.orm_models import get_engine, get_session_factory
from orchestrator.engine import (  # noqa: F401 — re-exported for back-compat (tests import these here)
    CWLWorkflowEngine, WorkflowState, StepFire, plan_ready_steps,
)
from orchestrator.repository import OrchestratorRepository


# Module-global DB-backed workflow-state store (set in __main__; monkeypatched in tests).
# The orchestrator is STATELESS — all per-workflow state lives in Postgres so N instances
# run as competing consumers. See orchestrator/repository.py for the locking contract.
_db: Optional[OrchestratorRepository] = None

# This orchestrator instance's identity (set in __main__). Docker gives each scaled container
# a unique HOSTNAME; a uuid fallback keeps it unique when run bare. Used for the heartbeat.
_instance_id: Optional[str] = None

# Sweeper knobs (env-overridable). The sweeper is a backstop that guarantees every workflow
# eventually reaches COMPLETE or FAILED, independent of the stall's cause.
_SWEEP_INTERVAL_S = float(os.environ.get("SWEEP_INTERVAL_S", "30"))  # how often each instance sweeps
_STALL_GRACE_S    = int(os.environ.get("STALL_GRACE_S", "30"))       # min idle before resuming a stalled workflow
_RUN_TIMEOUT_S    = int(os.environ.get("RUN_TIMEOUT_S", "600"))      # in-flight run older than this → FAILED
_HEARTBEAT_INTERVAL_S = float(os.environ.get("HEARTBEAT_INTERVAL_S", "10"))  # liveness upsert cadence


# ── Orchestrator service ──────────────────────────────────────────────────────

class OrchestratorService(BaseService):
    SERVICE_NAME = "orchestrator"

    # ── Producers ────────────────────────────────────────────────────────────

    @produces("executable.runner.request")
    def produce_model_runner_request(self, payload: Optional[Dict[str, Any]] = None):
        return {"message": "run", "payload": payload or {}}

    @produces("executable.orchestrator.step.complete")
    def produce_step_complete(self, payload: Optional[Dict[str, Any]] = None):
        return {"message": "step_complete", "payload": payload or {}}

    @produces("executable.orchestrator.workflow.complete")
    def produce_workflow_complete(self, payload: Optional[Dict[str, Any]] = None):
        return {"message": "workflow_complete", "payload": payload or {}}

    @produces("management.orchestrator.response")
    def produce_management_orchestrator_response(self):
        return {"message": "orchestrator status response", "payload": {"status": "ok"}}

    # ── Consumers ────────────────────────────────────────────────────────────

    @consumes("executable.orchestrator.pickup")
    def handle_executable_orchestrator_pickup(self, msg):
        payload = field(msg, "payload") or {}

        # Ingress metric: how long the pickup waited in the bus before an orchestrator
        # consumed it. enqueued_at is stamped by user_data_manager's single pickup producer,
        # so this is captured for every trigger path (executable_run / group_complete / cumulative).
        orch_received_at = datetime.now(timezone.utc)
        enqueued_at = None
        _raw_enq = payload.get("enqueued_at")
        if _raw_enq:
            try:
                enqueued_at = datetime.fromisoformat(_raw_enq)
            except (ValueError, TypeError):
                enqueued_at = None
        ingress = {
            "pickup_enqueued_at": enqueued_at,
            "orch_received_at": orch_received_at,
            "ingress_latency_ms": (ms_between(enqueued_at, orch_received_at)
                                   if enqueued_at is not None else None),
        }

        workflow_definition = payload.get("workflow_definition")
        service_request_id = payload.get("service_request_id")

        # Every run is a workflow: a service_request_id + workflow_definition are always
        # supplied by the upstream caller (user_data_manager). A pickup missing either is a
        # bug, not a legacy single-model relay — drop it loudly.
        if not (workflow_definition and service_request_id):
            print(f"[orchestrator] dropping pickup without workflow_definition/"
                  f"service_request_id: {payload}", flush=True)
            return

        raw_inputs = payload.get("inputs", {})
        # Remap inputs keyed by ontologyTermCode → workflow input name so that both
        # LOINC-code-keyed and name-keyed submissions work transparently.
        cwl_inputs_def = workflow_definition.get("inputs", {})
        code_to_name = {
            v.get("ontologyTermCode"): k
            for k, v in cwl_inputs_def.items()
            if isinstance(v, dict) and v.get("ontologyTermCode")
        }
        workflow_inputs = {code_to_name.get(k, k): v for k, v in raw_inputs.items()}
        state = WorkflowState(
            service_request_id=service_request_id,
            user_id=payload.get("user_id", ""),
            cwl=workflow_definition,
            workflow_inputs=workflow_inputs,
        )

        # Idempotent insert; a redelivered pickup (already active) is skipped — the original
        # instance fired the first steps.
        if not _db.create_workflow(state, ingress=ingress):
            print(f"[orchestrator] pickup {service_request_id} already active — "
                  f"skipping (redelivery)", flush=True)
            return

        plan = plan_ready_steps(state)
        _db.record_fired_runs(
            state, plan.fires,
            status="COMPLETE" if plan.completed_via_skips else None,
        )

        if plan.completed_via_skips:
            # Every step's `when` evaluated false → ZERO steps executed. The run completed
            # cleanly but did nothing (prerequisites not met, e.g. a meal what-if with no
            # calibration). Flag it noop so downstream can surface an "incomplete" run
            # instead of a silent empty success (lightweight — no distinct DB status).
            self.produce_workflow_complete({
                "service_request_id": service_request_id,
                "user_id": state.user_id,
                "outputs": plan.final_outputs,
                "all_step_outputs": state.step_outputs,
                "status": "ok",
                "noop": True,
            })
            return
        for f in plan.fires:  # publish AFTER persistence
            self._fire(f, service_request_id)

    @consumes("executable.runner.results")
    def handle_model_runner_results(self, msg):
        payload = field(msg, "payload") or {}
        run_id = payload.get("run_id", "")
        outputs = payload.get("outputs") or {}
        status = payload.get("status", "ok")
        executable_id = payload.get("executable_id", "")
        error = payload.get("error")
        execution_ms = payload.get("execution_ms")
        stage_timings = payload.get("stage_timings")

        # advance() row-locks the workflow + decides; we publish AFTER it commits.
        res = _db.advance(run_id, outputs, status, executable_id, error, execution_ms, stage_timings)
        if res is None:
            print(f"[orchestrator] unknown run_id {run_id}", flush=True)
            return
        if res.noop:
            return  # redelivered result for an already-completed step

        print(f"[orchestrator] step '{res.step_id}' run={run_id} status={res.status} "
              f"queue_wait={res.step_queue_wait_ms}ms exec={res.execution_ms}ms "
              f"total={res.step_total_ms}ms", flush=True)

        if res.status == "error":
            self.produce_step_complete({
                "service_request_id": res.service_request_id,
                "step_id": res.step_id,
                "run_id": run_id,
                "executable_id": res.executable_id,
                "inputs": res.step_inputs,
                "outputs": {},
                "status": "error",
                "error": res.error or f"step '{res.step_id}' failed",
                "execution_ms": res.execution_ms,
            })
            self.produce_workflow_complete({
                "service_request_id": res.service_request_id,
                "user_id": res.user_id,
                "outputs": {},
                "all_step_outputs": res.all_step_outputs,
                "status": "error",
                "error": res.error or f"step '{res.step_id}' failed",
            })
            print(f"[orchestrator] workflow {res.service_request_id} FAILED "
                  f"after {res.workflow_ms}ms", flush=True)
            return

        self.produce_step_complete({
            "service_request_id": res.service_request_id,
            "step_id": res.step_id,
            "run_id": run_id,
            "executable_id": res.executable_id,
            "inputs": res.step_inputs,
            "outputs": res.outputs,
            "status": res.status,
            "execution_ms": res.execution_ms,
        })

        if res.workflow_done:
            self.produce_workflow_complete({
                "service_request_id": res.service_request_id,
                "user_id": res.user_id,
                "outputs": res.final_outputs,
                "all_step_outputs": res.all_step_outputs,
                "status": "ok",
            })
            print(f"[orchestrator] workflow {res.service_request_id} COMPLETE "
                  f"in {res.workflow_ms}ms", flush=True)
            return
        for f in res.fires:  # publish AFTER commit
            self._fire(f, res.service_request_id)

    @consumes("management.orchestrator.request")
    def handle_management_orchestrator_request(self, msg):
        self.produce_management_orchestrator_response()

    # NOTE: the orchestrator deliberately does NOT consume executable.runner.status. That queue
    # is the executable_runners' liveness heartbeat and its sole writer is management_data_manager
    # (runner_state.last_heartbeat). Subscribing here made the orchestrators competing
    # consumers on that one queue, so fair-dispatch stole ~3/4 of every runner's heartbeats
    # and most runners showed as stale in System Performance. Orchestrator liveness is its own
    # direct DB heartbeat (orchestrator_state, _heartbeat_loop) — it never needed runner
    # status — and the management.orchestrator.response is already triggered by
    # management.orchestrator.request above.

    # ── Internal ─────────────────────────────────────────────────────────────

    def _fire(self, fire: StepFire, service_request_id: str) -> None:
        self.produce_model_runner_request({
            "run_id": fire.run_id,
            "executable_id": fire.executable_id,
            "inputs": fire.inputs,
            "workflow_context": {
                "service_request_id": service_request_id,
                "step_id": fire.step_id,
                "step_order": fire.step_order,
            },
        })

    # ── Sweeper (backstop) ─────────────────────────────────────────────────────

    def _sweep_once(self) -> None:
        """One sweep pass: resume stalled workflows / fail lost runs, then PUBLISH the
        results (post-commit, via the thread-safe publisher channel)."""
        for w in _db.sweep_stalled(stall_grace_s=_STALL_GRACE_S, run_timeout_s=_RUN_TIMEOUT_S):
            if w.action == "resume":
                print(f"[orchestrator] SWEEP resume {w.service_request_id}: "
                      f"re-firing {len(w.fires)} step(s)", flush=True)
                for f in w.fires:
                    self._fire(f, w.service_request_id)
            elif w.action == "complete":
                print(f"[orchestrator] SWEEP complete {w.service_request_id} "
                      f"(finish event was lost)", flush=True)
                self.produce_workflow_complete({
                    "service_request_id": w.service_request_id, "user_id": w.user_id,
                    "outputs": w.final_outputs, "all_step_outputs": w.all_step_outputs,
                    "status": "ok",
                })
            elif w.action == "fail":
                print(f"[orchestrator] SWEEP fail {w.service_request_id}: {w.error}", flush=True)
                if w.failed_step_id:
                    self.produce_step_complete({
                        "service_request_id": w.service_request_id,
                        "step_id": w.failed_step_id, "run_id": w.failed_run_id or "",
                        "executable_id": "", "inputs": {}, "outputs": {},
                        "status": "error", "error": w.error,
                    })
                self.produce_workflow_complete({
                    "service_request_id": w.service_request_id, "user_id": w.user_id,
                    "outputs": {}, "all_step_outputs": w.all_step_outputs,
                    "status": "error", "error": w.error,
                })

    # ── Heartbeat (instance liveness) ──────────────────────────────────────

    def _heartbeat_loop(self) -> None:
        """Periodically upsert this instance's liveness row (direct DB write, no AMQP).
        Makes the live orchestrator count visible to the management plane without coupling
        liveness to the RabbitMQ topology."""
        while not self._stop_heartbeat.is_set():
            self._stop_heartbeat.wait(_HEARTBEAT_INTERVAL_S)
            if self._stop_heartbeat.is_set():
                break
            try:
                _db.heartbeat(_instance_id)
            except Exception as exc:  # noqa: BLE001 — never let a heartbeat error kill the loop
                print(f"[orchestrator] heartbeat error: {exc}", flush=True)

    def _sweep_loop(self) -> None:
        while not self._stop_sweep.is_set():
            self._stop_sweep.wait(_SWEEP_INTERVAL_S)
            if self._stop_sweep.is_set():
                break
            try:
                self._sweep_once()
            except Exception as exc:  # noqa: BLE001 — never let a sweep error kill the loop
                print(f"[orchestrator] sweep error: {exc}", flush=True)

    def run(self):
        self._connect()
        # The sweeper runs in a daemon thread and publishes from there, so it must use the
        # dedicated thread-safe publisher channel (NOT the consumer channel).
        self._connect_publisher()
        self._stop_sweep = threading.Event()
        threading.Thread(target=self._sweep_loop, name="orchestrator-sweeper",
                         daemon=True).start()
        # Instance liveness: an initial beat on startup, then a periodic upsert.
        if _instance_id:
            try:
                _db.heartbeat(_instance_id)
            except Exception as exc:  # noqa: BLE001
                print(f"[orchestrator] initial heartbeat failed: {exc}", flush=True)
            self._stop_heartbeat = threading.Event()
            threading.Thread(target=self._heartbeat_loop, name="orchestrator-heartbeat",
                             daemon=True).start()
        self._start_consuming()


if __name__ == "__main__":
    _db = OrchestratorRepository(get_session_factory(get_engine(db_url_from_env())))
    _instance_id = os.environ.get("HOSTNAME") or uuid.uuid4().hex[:12]
    print(f"[orchestrator] instance_id={_instance_id}", flush=True)
    svc = OrchestratorService(**rabbit_creds_from_env())
    try:
        svc.run()
    except KeyboardInterrupt:
        svc.close()
