import threading
from collections import deque
from typing import Any, Dict, Optional

from pydantic import BaseModel

from shared.api_state import record_response as _record_response
from shared.correlation import CorrelationRegistry
from shared.messaging import field

_service_instance = None
_response_log: deque = deque(maxlen=20)
_response_lock = threading.Lock()
# Async request↔response correlation. The dicts stay module-level (the bridge and
# tests reference them directly); the registry centralises the matching logic and
# shares the convention with user_api and the blocking request_response RPC.
_query_events: Dict[str, threading.Event] = {}
_query_results: Dict[str, Any] = {}
_registry = CorrelationRegistry(_query_events, _query_results)


class RequestBody(BaseModel):
    message: str = "default"
    payload: Optional[Dict[str, Any]] = None


def resolve(corr_id, payload) -> bool:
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
