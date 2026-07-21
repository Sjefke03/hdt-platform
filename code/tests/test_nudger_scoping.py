"""Tests for nudger/repository.py generate_nudges — per-service scoping.

A run only fires the notifiables belonging to the service that produced it: two
services declaring a notifiable on the SAME term must not cross-fire.
"""
import uuid

from nudger.repository import NudgerRepository
from shared.orm_models import Notifiable, Nudge, ServiceRequest, ServiceVersion, Term
from tests.conftest import (
    seed_app_user, seed_data_type, seed_ontology, seed_ontology_system, seed_service,
)

TERM_CODE = "HDT-ADVICE-REDUCE-CARBS"
OUTPUTS = {TERM_CODE: {"present": True}}


def _seed_world(db_session_factory):
    """Two services (A, B), each with an active version and a notifiable on the SAME
    term. Returns (run_a_id, run_b_id) — completed runs, one per service."""
    with db_session_factory() as s:
        dt = seed_data_type(s, "CONCEPT")
        ont = seed_ontology(s)
        sys_ = seed_ontology_system(s, ont.id, "HDT-EDES", "1.0.0")
        term = Term(id=uuid.uuid4(), system_id=sys_.id,
                    code=TERM_CODE, display_name="Reduce carbs", term_class="OBSERVABLE")
        user = seed_app_user(s, "user-001")
        svc_a, svc_b = seed_service(s, "edes-cgm"), seed_service(s, "edes-ogtt4")
        s.add(term)
        s.flush()
        sv_a = ServiceVersion(id=uuid.uuid4(), service_id=svc_a.id, version_tag="1.0.0", is_active=True)
        sv_b = ServiceVersion(id=uuid.uuid4(), service_id=svc_b.id, version_tag="1.0.0", is_active=True)
        s.add_all([sv_a, sv_b])
        s.flush()
        s.add_all([
            Notifiable(id=uuid.uuid4(), term_id=term.id, service_id=svc_a.id,
                       condition_type="PRESENT", message="from A", enabled_by_default=True),
            Notifiable(id=uuid.uuid4(), term_id=term.id, service_id=svc_b.id,
                       condition_type="PRESENT", message="from B", enabled_by_default=True),
        ])
        run_a = ServiceRequest(id=uuid.uuid4(), service_version_id=sv_a.id, user_id=user.id)
        run_b = ServiceRequest(id=uuid.uuid4(), service_version_id=sv_b.id, user_id=user.id)
        s.add_all([run_a, run_b])
        s.flush()
        ids = (str(run_a.id), str(run_b.id))
        s.commit()
        return ids


def test_run_fires_only_its_own_services_notifiable(db_session_factory):
    run_a_id, _ = _seed_world(db_session_factory)
    repo = NudgerRepository(db_session_factory)

    written = repo.generate_nudges("user-001", OUTPUTS, run_a_id)

    assert written == 1
    with db_session_factory() as s:
        rows = s.query(Nudge).all()
        assert [r.message for r in rows] == ["from A"]


def test_other_service_run_fires_other_notifiable(db_session_factory):
    _, run_b_id = _seed_world(db_session_factory)
    repo = NudgerRepository(db_session_factory)

    written = repo.generate_nudges("user-001", OUTPUTS, run_b_id)

    assert written == 1
    with db_session_factory() as s:
        assert [r.message for r in s.query(Nudge).all()] == ["from B"]


def test_unknown_run_fires_nothing(db_session_factory):
    _seed_world(db_session_factory)
    repo = NudgerRepository(db_session_factory)

    # A run id that maps to no service → no service-scoped notifiable matches.
    written = repo.generate_nudges("user-001", OUTPUTS, str(uuid.uuid4()))

    assert written == 0
