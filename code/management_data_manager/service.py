from typing import Any, Dict, Optional

from shared.messaging import BaseService, produces, consumes, field
from shared.config import db_url_from_env, rabbit_creds_from_env
from shared.orm_models import get_engine, get_session_factory
from management_data_manager.repository import ManagementRepository
from management_data_manager.handlers import ManagementApiHandlers


_db: ManagementRepository = None


class ManagementDataManagerService(BaseService):
    SERVICE_NAME = "management_data_manager"

    @produces("management.api.response")
    def produce_management_api_response(self, message: str = "ack", payload: Optional[Dict[str, Any]] = None):
        return {"message": message, "payload": payload or {"status": "ok"}}

    @consumes("management.api.request")
    def handle_management_api_request(self, msg):
        message = field(msg, "message")
        payload = field(msg, "payload") or {}
        corr_id = payload.get("correlation_id", "")
        ManagementApiHandlers(_db, self.produce_management_api_response).dispatch(message, payload, corr_id)

    @consumes("executable.runner.status")
    def handle_model_runner_status(self, msg):
        try:
            _db.log_runner_status(msg)
        except Exception as exc:
            print(f"[management_data_manager] DB write failed (runner_status): {exc}")

    def run(self):
        self._connect()
        self._start_consuming()


if __name__ == "__main__":
    _db = ManagementRepository(get_session_factory(get_engine(db_url_from_env())))
    svc = ManagementDataManagerService(**rabbit_creds_from_env())
    try:
        svc.run()
    except KeyboardInterrupt:
        svc.close()
