"""Shared correlation registry for async request/response over RabbitMQ.

API services fire a request on a request thread and receive the reply later on
a separate consumer thread; they cannot block the consumer to wait. This
registry matches the two halves by ``correlation_id`` so a reply can only ever
satisfy the caller that asked for it.

It is the async counterpart to ``BaseService.request_response`` (the blocking
worker-to-worker RPC primitive in ``messaging.py``): same guarantee — replies
are correlated, never first-come-first-served — for services whose consumer
thread must keep draining the queue.

Backed by caller-supplied dicts so existing module-level state (and the tests
that poke it directly) keep working unchanged; the registry only centralises
the register / resolve / take logic.
"""
import threading
from typing import Any, Dict, Optional


class CorrelationRegistry:
    def __init__(self, events: Dict[str, threading.Event], results: Dict[str, Any]):
        self._events = events
        self._results = results

    def register(self, corr_id: str) -> threading.Event:
        """Create and register the Event a caller will wait on."""
        event = threading.Event()
        self._events[corr_id] = event
        return event

    def resolve(self, corr_id: str, payload: Any) -> bool:
        """Deliver a reply to its waiting caller. Returns True if one was waiting.

        Safe to call for an unknown / already-resolved correlation_id (returns
        False) — a reply with no waiter is simply ignored, never misrouted.
        """
        if not corr_id:
            return False
        event = self._events.get(corr_id)
        if event is None:
            return False
        self._results[corr_id] = payload
        event.set()
        return True

    def take(self, corr_id: str) -> Optional[Any]:
        """Pop the result (and clear the waiter) for a completed call."""
        result = self._results.pop(corr_id, None)
        self._events.pop(corr_id, None)
        return result
