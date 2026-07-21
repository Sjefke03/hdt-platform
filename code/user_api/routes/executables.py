import uuid
from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict
from typing import Any, Dict, Optional

import user_api.state as _state

router = APIRouter()


class ExecutableRunBody(BaseModel):
    model_config = ConfigDict(protected_namespaces=())
    executable_id: str
    user_id: str = "user-001"
    run_type: str = "simulation"
    inputs: Dict[str, Any]


class RequestBody(BaseModel):
    message: str = "default"
    payload: Optional[Dict[str, Any]] = None


@router.get("/executables")
def get_executables():
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_executable_request(
            "list_executables", {"correlation_id": corr_id}
        ),
        corr_id,
    )


@router.get("/services")
def get_services():
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_executable_request(
            "list_services", {"correlation_id": corr_id}
        ),
        corr_id,
    )


@router.post("/executable/run")
def post_model_run(body: ExecutableRunBody):
    run_id = str(uuid.uuid4())[:8]
    _state._service_instance.produce_user_api_request(
        message="executable_run",
        payload={
            "executable_id": body.executable_id,
            "user_id":  body.user_id,
            "run_type": body.run_type,
            "inputs":   body.inputs,
            "run_id":   run_id,
            # Echoed back on the workflow-complete executable_run_result so the client
            # (useExecutableRun polling /api/responses) can match it. A fire-and-forget
            # run has no _sync waiter; this id is purely the result-routing key.
            "correlation_id": run_id,
        },
    )
    return {"queued": "user.api.request", "run_id": run_id}


@router.post("/api/request")
def post_api_request(body: RequestBody):
    _state._service_instance.produce_user_api_request(body.message, body.payload)
    return {"queued": "user.api.request"}


@router.post("/executable/request")
def post_model_request(body: RequestBody):
    _state._service_instance.produce_user_executable_request(body.message, body.payload)
    return {"queued": "user.executable.request"}
