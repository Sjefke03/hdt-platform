import os
import threading
from typing import Any, Dict, Optional

import uvicorn
from fastapi import FastAPI
from shared.messaging import BaseService, produces, consumes
from shared.config import rabbit_creds_from_env

import user_api.state as _state
from user_api.routes.user import router as user_router
from user_api.routes.executables import router as executables_router

app = FastAPI(title="User API")
app.include_router(user_router)
app.include_router(executables_router)


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/responses")
def get_responses():
    with _state._response_lock:
        return list(_state._response_log)


class UserApiService(BaseService):
    SERVICE_NAME = "user_api"

    @produces("user.api.request")
    def produce_user_api_request(self, message: str = "default", payload: Optional[Dict[str, Any]] = None):
        return {"message": message, "payload": payload or {"status": "ok"}}

    @produces("user.executable.request")
    def produce_user_executable_request(self, message: str = "default", payload: Optional[Dict[str, Any]] = None):
        return {"message": message, "payload": payload or {"status": "ok"}}

    @consumes("user.api.response")
    def handle_user_api_response(self, msg):
        _state.record_and_resolve("user.api.response", msg)

    @consumes("user.executable.response")
    def handle_user_executable_response(self, msg):
        _state.record_and_resolve("user.executable.response", msg)

    def run(self):
        _state._service_instance = self
        self._connect()
        self._connect_publisher()
        threading.Thread(target=self._start_consuming, daemon=True).start()
        port = int(os.environ.get("HTTP_PORT", 8000))
        uvicorn.run(app, host="0.0.0.0", port=port)


if __name__ == "__main__":
    svc = UserApiService(**rabbit_creds_from_env())
    try:
        svc.run()
    except KeyboardInterrupt:
        svc.close()
