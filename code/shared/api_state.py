"""Shared HTTP-API state helper for the user_api / management_api bridges.

Both API services keep a small in-memory ring buffer of the most recent responses
they observed on their @consumes handlers (surfaced at /responses for debugging).
The buffer + its lock stay module-level in each service's state.py (callers and
tests reference them directly); this module owns the one piece they shared
verbatim — how a consumed message is recorded — so it lives in exactly one place.
"""
from datetime import datetime, timezone

from shared.messaging import field


def record_response(response_log, lock, queue, msg):
    """Append a consumed message (dict or validated Pydantic model) to a ring buffer."""
    with lock:
        response_log.appendleft({
            "queue": queue,
            "message": field(msg, "message"),
            "payload": field(msg, "payload"),
            "received_at": datetime.now(timezone.utc).isoformat(),
        })
