"""Timestamp helpers shared across DB repositories.

Timestamp-difference timing is computed in Python rather than SQL (EXTRACT EPOCH
is not portable to SQLite) and must tolerate naive (SQLite) vs aware (Postgres)
datetimes. This is the single source for that conversion, previously duplicated
in orchestrator.repository and management_data_manager.repository.
"""
from datetime import timezone
from typing import Optional


def ms_between(start, end) -> Optional[int]:
    """Milliseconds between two timestamps, tolerant of naive (SQLite) vs aware (PG)."""
    if start is None or end is None:
        return None
    if getattr(start, "tzinfo", None) is None:
        start = start.replace(tzinfo=timezone.utc)
    if getattr(end, "tzinfo", None) is None:
        end = end.replace(tzinfo=timezone.utc)
    return round((end - start).total_seconds() * 1000)
