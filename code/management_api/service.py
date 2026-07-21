import os
import threading
from typing import Any, Dict, Optional

import uvicorn
from fastapi import FastAPI
from shared.messaging import BaseService, produces, consumes
from shared.config import rabbit_creds_from_env

import management_api.state as _state
from management_api.routes.management import router as management_router
from management_api.routes.executables import router as executables_router
from management_api.routes.ontology import router as ontology_router
from management_api.routes.services import router as services_router
from management_api.routes.dashboards import router as dashboards_router
from management_api.routes.vvuq import router as vvuq_router

app = FastAPI(title="Management API")
app.include_router(management_router)
app.include_router(executables_router)
app.include_router(ontology_router)
app.include_router(services_router)
app.include_router(dashboards_router)
app.include_router(vvuq_router)


class ManagementApiService(BaseService):
    SERVICE_NAME = "management_api"

    @produces("management.api.request")
    def produce_management_api_request(self, message: str = "default", payload: Optional[Dict[str, Any]] = None):
        return {"message": message, "payload": payload or {"status": "ok"}}

    @produces("management.executable.request")
    def produce_management_executable_request(self, message: str = "default", payload: Optional[Dict[str, Any]] = None):
        return {"message": message, "payload": payload or {"status": "ok"}}

    @produces("management.executable.upload")
    def produce_management_executable_upload(self, manifest: Dict[str, Any]):
        return {"message": "model_upload", "manifest": manifest}

    @produces("management.orchestrator.request")
    def produce_management_orchestrator_request(self, message: str = "default", payload: Optional[Dict[str, Any]] = None):
        return {"message": message, "payload": payload or {"status": "ok"}}

    @produces("management.ontology.request")
    def produce_management_ontology_request(self, message: str = "default", payload: Optional[Dict[str, Any]] = None):
        return {"message": message, "payload": payload or {}}

    @produces("management.service.upload")
    def produce_management_service_upload(self, service_manifest: Dict[str, Any],
                                          correlation_id: Optional[str] = None):
        return {"message": "service_upload", "service_manifest": service_manifest,
                "correlation_id": correlation_id}

    @consumes("management.api.response")
    def handle_management_api_response(self, msg):
        _state.record_and_resolve("management.api.response", msg)

    @consumes("management.executable.response")
    def handle_management_executable_response(self, msg):
        _state.record_and_resolve("management.executable.response", msg)

    @consumes("management.service.response")
    def handle_management_service_response(self, msg):
        _state.record_and_resolve("management.service.response", msg)

    @consumes("management.orchestrator.response")
    def handle_management_orchestrator_response(self, msg):
        _state.record_response("management.orchestrator.response", msg)

    @consumes("management.ontology.response")
    def handle_management_ontology_response(self, msg):
        _state.record_and_resolve("management.ontology.response", msg)

    def run(self):
        _state._service_instance = self
        self._connect()
        self._connect_publisher()
        threading.Thread(target=self._start_consuming, daemon=True).start()
        port = int(os.environ.get("HTTP_PORT", 8001))
        uvicorn.run(app, host="0.0.0.0", port=port)


if __name__ == "__main__":
    svc = ManagementApiService(**rabbit_creds_from_env())
    try:
        svc.run()
    except KeyboardInterrupt:
        svc.close()
