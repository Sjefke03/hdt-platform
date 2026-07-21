import threading
from collections import deque
from typing import Any, Dict

from fastapi.responses import JSONResponse

from shared.api_state import record_response as _record_response
from shared.correlation import CorrelationRegistry
from shared.messaging import field

_service_instance = None
_response_log: deque = deque(maxlen=50)
_response_lock = threading.Lock()
# Async request↔response correlation. The dicts stay module-level (callers and
# tests reference them directly); the registry centralises the matching logic
# and shares the convention with executable_runners' blocking request_response RPC.
_query_events: Dict[str, threading.Event] = {}
_query_results: Dict[str, Any] = {}
_registry = CorrelationRegistry(_query_events, _query_results)


def resolve(corr_id: str, payload: Any) -> bool:
    """Deliver a correlated reply to a waiting caller (used by the consumers)."""
    return _registry.resolve(corr_id, payload)


def record_response(queue: str, msg):
    _record_response(_response_log, _response_lock, queue, msg)


def record_and_resolve(queue: str, msg):
    """Log a consumed response and, if it carries a correlation_id, wake its caller."""
    record_response(queue, msg)
    payload = field(msg, "payload")
    if isinstance(payload, dict):
        resolve(payload.get("correlation_id"), payload)


def _sync(producer_fn, corr_id: str, timeout: float = 5.0):
    """Fire a producer, wait for the matching correlation_id response.

    Downstream errors keep their {error, correlation_id} body but are returned
    with an honest HTTP status instead of 200.
    """
    event = _registry.register(corr_id)
    producer_fn()
    event.wait(timeout=timeout)
    result = _registry.take(corr_id)
    if result is None:
        return JSONResponse(status_code=504,
                            content={"error": "timeout", "correlation_id": corr_id})
    if isinstance(result, dict) and result.get("error"):
        status = 404 if "not found" in str(result["error"]).lower() else 500
        return JSONResponse(status_code=status, content=result)
    return result
