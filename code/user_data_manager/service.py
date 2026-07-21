import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from shared.messaging import BaseService, produces, consumes, field
from shared.config import db_url_from_env, rabbit_creds_from_env
from shared.orm_models import get_engine, get_session_factory
from user_data_manager.repository import UserDataRepository
from user_data_manager.handlers import UserApiHandlers
from user_data_manager.vvuq import on_run_complete


_db: UserDataRepository = None

# In-memory map: service_request_id → {user_id, correlation_id, executable_id}
# Used to route workflow.complete back to the right user.api.response.
_pending_workflows: Dict[str, dict] = {}


class UserDataManagerService(BaseService):
    SERVICE_NAME = "user_data_manager"

    @produces("user.api.response")
    def produce_user_api_response(self, message: str = "ack", payload: Optional[Dict[str, Any]] = None):
        return {"message": message, "payload": payload or {"status": "ok"}}

    @produces("user.nudger.response")
    def produce_user_nudger_response(self):
        return {"message": "nudge data response", "payload": {"status": "ok"}}

    @produces("executable.orchestrator.pickup")
    def produce_executable_orchestrator_pickup(self, payload: Optional[Dict[str, Any]] = None):
        payload = payload if payload is not None else {"status": "ok"}
        # Ingress metric: stamp the publish time on EVERY pickup (one producer serves all
        # trigger paths — executable_run / group_complete / cumulative), so the orchestrator can
        # measure the pickup->consume queue gap without threading a timestamp through each handler.
        if isinstance(payload, dict) and "enqueued_at" not in payload:
            payload = {**payload, "enqueued_at": datetime.now(timezone.utc).isoformat()}
        return {"message": "run", "payload": payload}

    @produces("user.nudger.update")
    def produce_user_nudger_update(self, message: str = "update", payload: Optional[Dict[str, Any]] = None):
        return {"message": message, "payload": payload or {"status": "ok"}}

    @consumes("user.api.request")
    def handle_user_api_request(self, msg):
        message = field(msg, "message")
        payload = field(msg, "payload") or {}
        corr_id = payload.get("correlation_id", "")
        UserApiHandlers(
            _db, self.produce_user_api_response,
            self.produce_executable_orchestrator_pickup,
            self.produce_user_nudger_update,
            _pending_workflows,
        ).dispatch(message, payload, corr_id)

    @consumes("user.ingress.stream")
    def handle_user_ingress_stream(self, msg):
        self.produce_executable_orchestrator_pickup()

    @consumes("user.nudger.request")
    def handle_user_nudger_request(self, msg):
        self.produce_user_nudger_response()

    @consumes("executable.orchestrator.step.complete")
    def handle_orchestrator_step_complete(self, msg):
        payload = field(msg, "payload") or {}
        service_request_id = payload.get("service_request_id", "")
        step_id    = payload.get("step_id", "")
        executable_id   = payload.get("executable_id", "")
        inputs     = payload.get("inputs") or {}
        outputs    = payload.get("outputs") or {}
        status     = payload.get("status", "ok")
        error      = payload.get("error")
        execution_ms = payload.get("execution_ms")

        context = _pending_workflows.get(service_request_id, {})
        step_order = context.get("_step_counter", 0)
        context["_step_counter"] = step_order + 1

        try:
            _db.save_step_complete(
                service_request_id, step_id, executable_id,
                step_order, inputs, outputs, status, execution_ms, error,
            )
        except Exception as exc:
            print(f"[user_data_manager] save_step_complete failed {service_request_id}/{step_id}: {exc}",
                  flush=True)

    @consumes("executable.orchestrator.workflow.complete")
    def handle_orchestrator_workflow_complete(self, msg):
        payload = field(msg, "payload") or {}
        service_request_id = payload.get("service_request_id")
        user_id  = payload.get("user_id", "user-001")
        outputs  = payload.get("outputs") or {}
        status   = payload.get("status", "ok")
        error    = payload.get("error")
        noop     = bool(payload.get("noop"))  # zero steps ran (all `when` false) — incomplete run

        context = _pending_workflows.pop(service_request_id, {})
        corr_id = context.get("correlation_id")

        try:
            _db.complete_workflow(service_request_id, outputs, status)
        except Exception as exc:
            print(f"[user_data_manager] complete_workflow failed {service_request_id}: {exc}",
                  flush=True)

        # VVUQ: ANY completed run may be a predictor. Write its predictions back as
        # provenance observations, then — only if it actually produced verifiable
        # predictions — schedule a scoring job. Generic: a non-predictor run (calibration,
        # telemetry, cardio…) is a clean no-op, no per-model flag.
        if status in ("ok", "COMPLETED"):
            try:
                on_run_complete(_db, user_id, service_request_id, outputs,
                                context.get("t0_iso"))
            except Exception as exc:
                print(f"[user_data_manager] VVUQ on_run_complete failed "
                      f"{service_request_id}: {exc}", flush=True)

        if corr_id:
            self.produce_user_api_response("executable_run_result", {
                # Echo the client-facing run id when present (manual /executable/run) so the
                # browser's poll matches; fall back to the DB id for other callers.
                "run_id": context.get("client_run_id") or service_request_id,
                "correlation_id": corr_id,
                "user_id": user_id,
                "outputs": outputs,
                "status": status,
                "error": error,
                "noop": noop,
            })
        self.produce_user_nudger_update("executable_run_result", {
            "run_id": service_request_id,
            "user_id": user_id,
            "outputs": outputs,
            "status": status,
        })

    def run(self):
        self._connect()
        self._start_consuming()


if __name__ == "__main__":
    _db = UserDataRepository(get_session_factory(get_engine(db_url_from_env())))
    svc = UserDataManagerService(**rabbit_creds_from_env())
    try:
        svc.run()
    except KeyboardInterrupt:
        svc.close()
