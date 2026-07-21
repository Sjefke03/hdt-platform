import uuid
from typing import Any, Optional

from shared.orm_models import (
    BaseRepository,
    AppUser, Notifiable, Nudge, ServiceRequest, ServiceVersion, Term, UserNotifiable,
)


def _scalar(val: Any) -> Optional[float]:
    """Coerce a model output value to a scalar for threshold comparison.
    Accepts a bare number or a wrapped SCALAR {"v": ...}; returns None otherwise
    (TIME_SERIES / non-numeric → no threshold match)."""
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, dict) and isinstance(val.get("v"), (int, float)) and not isinstance(val.get("v"), bool):
        return float(val["v"])
    return None


def _condition_met(notifiable: Notifiable, val: Any) -> bool:
    """Decide whether a notifiable's condition is satisfied by an output value."""
    cond = notifiable.condition_type
    if cond == "PRESENT":
        # Advice/diagnosis come as dicts carrying a `present` flag; anything else that
        # is simply present and truthy also counts.
        if isinstance(val, dict):
            return bool(val.get("present", True))
        return bool(val)
    if cond in ("THRESHOLD_GT", "THRESHOLD_LT"):
        if notifiable.threshold is None:
            return False
        num = _scalar(val)
        if num is None:
            return False
        return num > notifiable.threshold if cond == "THRESHOLD_GT" else num < notifiable.threshold
    return False


class NudgerRepository(BaseRepository):

    def generate_nudges(self, user_id: str, outputs: dict, source_run_id: Optional[str]) -> int:
        """Evaluate a finished run's outputs against the user's effective notifiables and
        persist a nudge per match. `user_id` is the external identity id (e.g. "user-001").
        Returns the number of nudges written."""
        if not outputs:
            return 0
        run_uuid = None
        if source_run_id:
            try:
                run_uuid = uuid.UUID(str(source_run_id))
            except (ValueError, TypeError):
                run_uuid = None

        written = 0
        with self._session() as s:
            user = s.query(AppUser).filter_by(external_identity_id=user_id).first()
            if user is None:
                return 0

            # Only the producing service's notifiables fire. Resolve the service from
            # the run (run_id == service_request.id → service_version.service_id); this is
            # valid for every trigger path. The message itself carries no service id.
            producing_service_id = None
            if run_uuid is not None:
                row = (
                    s.query(ServiceVersion.service_id)
                    .join(ServiceRequest, ServiceRequest.service_version_id == ServiceVersion.id)
                    .filter(ServiceRequest.id == run_uuid)
                    .first()
                )
                producing_service_id = row[0] if row else None

            # Per-user overrides: notifiable_id -> enabled. Absence => enabled_by_default.
            overrides = {
                un.notifiable_id: un.enabled
                for un in s.query(UserNotifiable).filter_by(user_id=user.id).all()
            }

            for notifiable, term in (
                s.query(Notifiable, Term)
                .join(Term, Term.id == Notifiable.term_id)
                .filter(Notifiable.service_id == producing_service_id)
                .all()
            ):
                enabled = overrides.get(notifiable.id, notifiable.enabled_by_default)
                if not enabled:
                    continue
                val = outputs.get(term.code)
                if val is None:
                    continue
                if not _condition_met(notifiable, val):
                    continue
                # Dedupe per run: don't write the same notifiable twice for one run.
                if run_uuid is not None and s.query(Nudge).filter_by(
                    user_id=user.id, notifiable_id=notifiable.id, service_request_id=run_uuid
                ).first():
                    continue
                s.add(Nudge(
                    user_id=user.id,
                    notifiable_id=notifiable.id,
                    term_code=term.code,
                    message=notifiable.message,
                    service_request_id=run_uuid,
                ))
                written += 1
            s.commit()
        return written
