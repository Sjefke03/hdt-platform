import os
from typing import Dict, Optional

from shared.messaging import BaseService, produces, consumes, field
from shared.config import db_url_from_env, rabbit_creds_from_env
from shared.orm_models import get_engine, get_session_factory
from shared.schemas import ManagementExecutableUpload, ManagementServiceUpload
from executable_manager.repository import ExecutableRepository
from executable_manager.logic import registry_status


_db: ExecutableRepository = None


class ExecutableManagerService(BaseService):
    SERVICE_NAME = "executable_manager"

    @produces("executable.manager.response")
    def produce_executable_manager_response(self, model_data: dict = None):
        return {
            "message": "executable_manager_response",
            "payload": model_data or {"status": "not_found"},
        }

    @produces("management.executable.response")
    def produce_management_executable_response(self, version_id: str = None, error: str = None, extra: dict = None):
        if error:
            return {"message": "model_upload_error", "payload": {"status": "error", "error": error}}
        payload = {"status": "ok", "executables": _db.list_executables(), "version_id": version_id}
        if extra:
            payload.update(extra)
        return {"message": "management_executable_response", "payload": payload}

    @produces("management.service.response")
    def produce_management_service_response(self, version_id: str = None, error: str = None,
                                            correlation_id: str = ""):
        if error:
            return {"message": "service_upload_error",
                    "payload": {"status": "error", "error": error, "correlation_id": correlation_id}}
        return {"message": "service_registered",
                "payload": {"status": "ok", "version_id": version_id, "correlation_id": correlation_id}}

    @produces("user.executable.response")
    def produce_user_executable_response(self, correlation_id: str = ""):
        return {
            "message": "user_executable_response",
            "payload": {"executables": _db.list_executables(), "correlation_id": correlation_id},
        }

    @produces("user.executable.response")
    def produce_user_service_response(self, services: list, correlation_id: str = ""):
        return {
            "message": "user_service_response",
            "payload": {"services": services, "correlation_id": correlation_id},
        }

    @consumes("executable.manager.request")
    def handle_executable_manager_request(self, msg):
        executable_id = (field(msg, "payload") or {}).get("executable_id")

        if executable_id:
            data = _db.get_executable(executable_id)
        else:
            data = {"executables": _db.list_executables()}
        # Answer on the requester's private reply queue with the matching
        # correlation_id (BaseService.reply), so the executable_runners RPC can never
        # pick up a stale/foreign reply. Falls back to the legacy fixed queue
        # only if the request carried no reply_to (older callers).
        if self._active_props is not None and getattr(self._active_props, "reply_to", None):
            self.reply({"message": "executable_manager_response", "payload": data or {"status": "not_found"}})
        else:
            self.produce_executable_manager_response(data)

    @consumes("user.executable.request")
    def handle_user_executable_request(self, msg):
        payload = field(msg, "payload") or {}
        message = field(msg, "message") or ""
        corr_id = payload.get("correlation_id", "")
        if message == "list_services":
            self.produce_user_service_response(_db.list_services(), corr_id)
        else:
            self.produce_user_executable_response(corr_id)

    @consumes("management.executable.request")
    def handle_management_executable_request(self, msg):
        message = field(msg, "message", "default")
        payload = field(msg, "payload") or {}
        corr_id = payload.get("correlation_id", "")
        if message == "list_services":
            services = _db.list_services()
            self.produce_management_executable_response(extra={"services": services, "correlation_id": corr_id})
        elif message == "list_executables":
            # payload already carries models; echo corr_id so the sync bridge can resolve it
            self.produce_management_executable_response(extra={"correlation_id": corr_id})
        elif message == "registry_check":
            registry_url = os.environ.get("REGISTRY_URL", "http://executable_registry:5000")
            status = registry_status(registry_url, _db.list_executables())
            self.produce_management_executable_response(extra={
                "registry_check": True,
                "executables_with_status": status.get("executables_with_status", []),
                "orphans": status.get("orphans", []),
                "registry_error": status.get("error"),
                "correlation_id": corr_id,
            })
        else:
            self.produce_management_executable_response()

    @consumes("management.executable.upload")
    def handle_management_executable_upload(self, msg):
        manifest = field(msg, "manifest")
        try:
            version_id = _db.upsert_executable(manifest)
            self.produce_management_executable_response(version_id=version_id)
        except Exception as exc:
            self.produce_management_executable_response(error=str(exc))

    @consumes("management.service.upload")
    def handle_management_service_upload(self, msg):
        service_manifest = field(msg, "service_manifest")
        corr_id = field(msg, "correlation_id") or ""
        try:
            version_id = _db.upsert_service(service_manifest)
            self.produce_management_service_response(version_id=version_id, correlation_id=corr_id)
        except Exception as exc:
            self.produce_management_service_response(error=str(exc), correlation_id=corr_id)

    def run(self):
        self._connect()
        self._start_consuming()


if __name__ == "__main__":
    _db = ExecutableRepository(get_session_factory(get_engine(db_url_from_env())))
    svc = ExecutableManagerService(**rabbit_creds_from_env())
    try:
        svc.run()
    except KeyboardInterrupt:
        svc.close()
