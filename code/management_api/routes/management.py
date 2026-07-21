from fastapi import APIRouter

import management_api.state as _state
import management_api.messaging_bridge as _bridge
from management_api.state import RequestBody

router = APIRouter()


@router.get("/stats")
def get_stats():
    return _bridge._mgmt_request("platform_stats", {})


@router.get("/health")
def health():
    return {"status": "ok"}


@router.get("/responses")
def get_responses():
    with _state._response_lock:
        return list(_state._response_log)


@router.post("/api/request")
def post_api_request(body: RequestBody):
    _state._service_instance.produce_management_api_request(body.message, body.payload)
    return {"queued": "management.api.request"}


@router.post("/orchestrator/request")
def post_orchestrator_request(body: RequestBody):
    _state._service_instance.produce_management_orchestrator_request(body.message, body.payload)
    return {"queued": "management.orchestrator.request"}


@router.get("/executable-runs")
def get_executable_runs():
    # Recent raw run log (distinct from /executable-run-stats). Keep the {"runs": []}
    # timeout fallback so the UI's empty-state renders unchanged.
    return _bridge._request(
        lambda cid: _state._service_instance.produce_management_api_request(
            "query_executable_runs", {"correlation_id": cid, "limit": 50}),
        timeout=3.0, error_default={"runs": []})


@router.get("/executable-run-stats")
def get_executable_run_stats():
    # Aggregated metrics (overall, per-service, per-model) computed in SQL over
    # all runs — distinct from /executable-runs which returns the recent raw log.
    return _bridge._mgmt_request("executable_run_stats", {})


@router.get("/system-performance")
def get_system_performance():
    # Live orchestration view: orchestrator/runner liveness (DB heartbeat), services in
    # flight, queue backlog, and queue→finish timing. DB-derived (broker-topology-independent).
    return _bridge._mgmt_request("system_performance", {})
