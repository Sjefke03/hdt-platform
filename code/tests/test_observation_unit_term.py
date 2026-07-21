"""
Tests for the observation <-> unit-term tie (data-model v2 3a).

Every observation the platform writes must carry its observable's canonical unit_term_id,
resolved from the TERM's own declared unit (term.attributes['unit']) rather than from the
caller's/model's supplied string. The canonical unit is authoritative: a supplied unit that
differs is a warning, and the value JSONB keeps the canonical unit string for display.

Covers the three write paths (save_telemetry, save_step_complete single-value outputs, and
write_run_prediction_observations) plus the resolver itself. SQLite in-memory via the
db_session_factory fixture from conftest.
"""
import uuid
from datetime import datetime, timezone

from shared.orm_models import (
    AppUser, DataType, Executable, ExecutableVersion, Observation, Ontology, OntologySystem,
    Service, ServiceRequest, ServiceVersion, Term, UnitTerm, ValueTerm,
)
from user_data_manager.repository import UserDataRepository
from tests.conftest import (
    seed_data_type, seed_ontology, seed_ontology_system, seed_service, seed_app_user,
    seed_value_term, seed_unit_term,
)

T0 = datetime(2026, 6, 16, 8, 0, 0, tzinfo=timezone.utc)
GLU = "14749-6"   # plasma glucose, canonical mmol/L
INS = "20448-7"   # plasma insulin, canonical mU/L


def _seed_observable_with_unit(db_session_factory, code, symbol, name="Analyte"):
    """Seed a SCALAR observable term that declares `symbol` as its canonical unit (as the
    ontology upload does, in term.attributes['unit']) plus the matching seeded unit_term.
    Returns the unit_term_id (the tie target). Get-or-creates shared rows so it can be called
    more than once per DB."""
    with db_session_factory() as s:
        dt = s.query(DataType).filter_by(name="SCALAR").first() or seed_data_type(s, "SCALAR")
        ont = s.query(Ontology).filter_by(name="Canonical Ontology").first() or seed_ontology(s)
        loinc = (s.query(OntologySystem).filter_by(name="LOINC").first()
                 or seed_ontology_system(s, ont.id, "LOINC", "1.0.0"))
        ucum = (s.query(OntologySystem).filter_by(name="UCUM").first()
                or seed_ontology_system(s, ont.id, "UCUM", "1.0.0"))
        term = Term(id=uuid.uuid4(), system_id=loinc.id, code=code, display_name=name,
                    term_class="OBSERVABLE", attributes={"unit": symbol})
        s.add(term); s.flush()
        seed_value_term(s, term.id, dt.id)
        # the canonical unit as a first-class UNIT term + its unit_term row
        unit = s.query(Term).filter_by(code=symbol).first()
        if unit is None:
            unit = Term(id=uuid.uuid4(), system_id=ucum.id, code=symbol,
                        display_name=symbol, term_class="CONCEPT")
            s.add(unit); s.flush()
            seed_unit_term(s, unit.id, symbol)
        ut_id = s.query(UnitTerm.term_id).filter_by(canonical_symbol=symbol).scalar()
        s.commit()
        return ut_id


def _observations(db_session_factory, ext_user):
    """(unit_term_id, value) for each observation of a user, extracted inside the session."""
    with db_session_factory() as s:
        au = s.query(AppUser).filter_by(external_identity_id=ext_user).first()
        rows = s.query(Observation).filter_by(user_id=au.id).order_by(Observation.measured_at).all()
        return [(r.unit_term_id, r.value) for r in rows]


# -- the resolver ---------------------------------------------------------------

def test_resolver_returns_canonical_for_declared_unit(db_session_factory):
    ut_id = _seed_observable_with_unit(db_session_factory, GLU, "mmol/L")
    with db_session_factory() as s:
        term = s.query(Term).filter_by(code=GLU).first()
        rid, symbol = UserDataRepository._resolve_canonical_unit_term_id(s, term)
    assert rid == ut_id
    assert symbol == "mmol/L"


def test_resolver_none_when_term_declares_no_unit(db_session_factory):
    with db_session_factory() as s:
        dt = seed_data_type(s, "SCALAR")
        ont = seed_ontology(s)
        loinc = seed_ontology_system(s, ont.id, "LOINC", "1.0.0")
        term = Term(id=uuid.uuid4(), system_id=loinc.id, code="X-NOUNIT",
                    display_name="No unit", term_class="OBSERVABLE")
        s.add(term); s.flush()
        seed_value_term(s, term.id, dt.id)
        s.commit()
        rid, symbol = UserDataRepository._resolve_canonical_unit_term_id(s, term)
    assert rid is None
    assert symbol is None


# -- save_telemetry (measured / observation-group / cgm all route through here) --

def test_save_telemetry_stamps_canonical_unit_term(user_repo, db_session_factory):
    ut_id = _seed_observable_with_unit(db_session_factory, GLU, "mmol/L")
    user_repo.save_telemetry("u-match", GLU, 5.5, "mmol/L")
    obs = _observations(db_session_factory, "u-match")
    assert len(obs) == 1
    assert obs[0][0] == ut_id
    assert obs[0][1]["unit"] == "mmol/L"


def test_save_telemetry_no_supplied_unit_falls_back_to_canonical(user_repo, db_session_factory):
    ut_id = _seed_observable_with_unit(db_session_factory, GLU, "mmol/L")
    user_repo.save_telemetry("u-nounit", GLU, 5.5, "")   # caller sends no unit at all
    obs = _observations(db_session_factory, "u-nounit")
    assert obs[0][0] == ut_id
    assert obs[0][1]["unit"] == "mmol/L"


def test_save_telemetry_mismatch_prefers_canonical(user_repo, db_session_factory):
    ut_id = _seed_observable_with_unit(db_session_factory, GLU, "mmol/L")
    # a wrong unit for glucose: canonical wins, the observation is not mis-tagged
    user_repo.save_telemetry("u-mismatch", GLU, 99.0, "mg/dL")
    obs = _observations(db_session_factory, "u-mismatch")
    assert obs[0][0] == ut_id
    assert obs[0][1]["unit"] == "mmol/L"


def test_save_telemetry_unitless_term_leaves_unit_term_null(user_repo, db_session_factory):
    with db_session_factory() as s:
        dt = seed_data_type(s, "SCALAR")
        ont = seed_ontology(s)
        loinc = seed_ontology_system(s, ont.id, "LOINC", "1.0.0")
        term = Term(id=uuid.uuid4(), system_id=loinc.id, code="X-NOUNIT",
                    display_name="No unit", term_class="OBSERVABLE")
        s.add(term); s.flush()
        seed_value_term(s, term.id, dt.id)
        s.commit()
    user_repo.save_telemetry("u-plain", "X-NOUNIT", 1.0, "")
    obs = _observations(db_session_factory, "u-plain")
    assert obs[0][0] is None


def test_save_telemetry_two_terms_each_get_their_own_unit(user_repo, db_session_factory):
    glu_ut = _seed_observable_with_unit(db_session_factory, GLU, "mmol/L", "Glucose")
    ins_ut = _seed_observable_with_unit(db_session_factory, INS, "mU/L", "Insulin")
    user_repo.save_telemetry("u-two", GLU, 5.5, "mmol/L")
    user_repo.save_telemetry("u-two", INS, 40.0, "mU/L")
    by_unit = {ut for ut, _ in _observations(db_session_factory, "u-two")}
    assert by_unit == {glu_ut, ins_ut}


# -- save_step_complete (single-value model outputs; previously unit-less) -------

def test_save_step_complete_stamps_unit_on_scalar_output(user_repo, db_session_factory):
    ut_id = _seed_observable_with_unit(db_session_factory, GLU, "mmol/L")
    with db_session_factory() as s:
        user = seed_app_user(s, "u-step")
        svc = seed_service(s, "svc-step")
        sv = ServiceVersion(id=uuid.uuid4(), service_id=svc.id, version_tag="1.0.0",
                            is_active=True, workflow_definition={"steps": []})
        s.add(sv); s.flush()
        exe = Executable(id=uuid.uuid4(), name="exe-step")
        s.add(exe); s.flush()
        exev = ExecutableVersion(id=uuid.uuid4(), executable_id=exe.id, image_uri="img",
                                 is_active=True, execution_command=[])
        s.add(exev); s.flush()
        sr = ServiceRequest(id=uuid.uuid4(), service_version_id=sv.id, user_id=user.id,
                            is_hypothetical=False, status="COMPLETED")
        s.add(sr); s.flush()
        sr_id = str(sr.id)
        s.commit()
    # single scalar output keyed by term code -> written as one observation
    user_repo.save_step_complete(sr_id, "step-0", "exe-step", 0, {}, {GLU: 5.5}, "ok")
    obs = _observations(db_session_factory, "u-step")
    assert len(obs) == 1
    assert obs[0][0] == ut_id
    assert obs[0][1].get("unit") == "mmol/L"


# -- write_run_prediction_observations (per-point predicted series) --------------

def test_prediction_writeback_stamps_unit_per_point(user_repo, db_session_factory):
    ut_id = _seed_observable_with_unit(db_session_factory, GLU, "mmol/L")
    with db_session_factory() as s:
        user = seed_app_user(s, "u-pred")
        svc = seed_service(s, "svc-pred")
        sv = ServiceVersion(id=uuid.uuid4(), service_id=svc.id, version_tag="1.0.0",
                            is_active=True, workflow_definition={"steps": []})
        s.add(sv); s.flush()
        exe = Executable(id=uuid.uuid4(), name="exe-pred")
        s.add(exe); s.flush()
        exev = ExecutableVersion(id=uuid.uuid4(), executable_id=exe.id, image_uri="img",
                                 is_active=True, execution_command=[])
        s.add(exev); s.flush()
        sr = ServiceRequest(id=uuid.uuid4(), service_version_id=sv.id, user_id=user.id,
                            is_hypothetical=False, status="COMPLETED")
        s.add(sr); s.flush()
        from shared.orm_models import ExecutableRequest
        er = ExecutableRequest(id=uuid.uuid4(), service_request_id=sr.id,
                               executable_version_id=exev.id, step_order=0, status="COMPLETED",
                               completed_at=T0)
        s.add(er); s.flush()
        sr_id = str(sr.id)
        s.commit()
    # a forecast series with NO unit key -> canonical is stamped anyway
    series = {"timestamps_min": [0.0, 30.0, 60.0], "values": [5.0, 7.0, 6.0]}
    n = user_repo.write_run_prediction_observations("u-pred", sr_id, {GLU: series}, T0.isoformat())
    assert n == 3
    obs = _observations(db_session_factory, "u-pred")
    assert len(obs) == 3
    assert all(ut == ut_id for ut, _ in obs)
    assert all(v["unit"] == "mmol/L" for _, v in obs)
