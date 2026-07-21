"""
Tests for user_data_manager/repository.py — UserDataRepository.
Uses SQLite in-memory DB via db_session_factory fixture from conftest.
"""
import uuid
import pytest
from shared.orm_models import (
    AppUser, DataType, ExecutableTerm, Notifiable, Observation, ObservationGroup, Ontology,
    OntologySystem, ServiceEnrollment, Term, Service, ServiceVersion, ServiceExecutable,
    ServiceRequest, Executable, ExecutableVersion, UserNotifiable,
)
from tests.conftest import (
    seed_data_type, seed_ontology, seed_ontology_system, seed_service, seed_app_user,
    seed_value_term,
)


def _ensure_bundle_terms(s, scenario):
    """Get-or-create the per-variant params bundle term: ONE BUNDLE-typed value_term (v2:
    the fitted-parameter bundle is an observable, stored as ONE addressable Observation)
    that the estimator produces and the predictor consumes under the same code (e.g.
    HDT-EDES-OGTT4-PARAMS). Returns (code, code) so existing two-name call sites unpack."""
    dt = s.query(DataType).filter_by(name="BUNDLE").first() or seed_data_type(s, "BUNDLE")
    ont = s.query(Ontology).filter_by(name="Canonical Ontology").first() or seed_ontology(s)
    sys_ = (s.query(OntologySystem).filter_by(name="HDT-EDES").first()
            or seed_ontology_system(s, ont.id, "HDT-EDES", "1.0.0"))
    code = f"HDT-EDES-{scenario.upper()}-PARAMS"
    t = s.query(Term).filter_by(code=code).first()
    if t is None:
        t = Term(id=uuid.uuid4(), system_id=sys_.id, code=code, display_name=code,
                 term_class="OBSERVABLE", attributes={"io_type": "OUTPUT"})
        s.add(t); s.flush()
        seed_value_term(s, t.id, dt.id)  # BUNDLE value → value_term (addressable observation)
    return code, code


# ── Helpers ───────────────────────────────────────────────────────────────────

def _seed_observable_term(db_session_factory, code: str = "8867-4"):
    """Seed a SCALAR OBSERVABLE term. Returns the term's code."""
    with db_session_factory() as s:
        dt = seed_data_type(s, "SCALAR")
        ont = seed_ontology(s, "Canonical Ontology")
        sys_ = seed_ontology_system(s, ont.id, "LOINC", "1.0.0")
        term = Term(
            id=uuid.uuid4(), system_id=sys_.id,
            code=code, display_name="Heart Rate", term_class="OBSERVABLE",
        )
        s.add(term)
        s.flush()
        seed_value_term(s, term.id, dt.id)  # SCALAR value → value_term (v2 §1 / C2)
        s.commit()
    return code


# ── upsert_user ───────────────────────────────────────────────────────────────

def test_upsert_user_creates_app_user(user_repo, db_session_factory):
    user_repo.upsert_user("user-001")
    with db_session_factory() as s:
        row = s.query(AppUser).filter_by(external_identity_id="user-001").first()
    assert row is not None


def test_upsert_user_idempotent(user_repo, db_session_factory):
    user_repo.upsert_user("user-001")
    user_repo.upsert_user("user-001")
    with db_session_factory() as s:
        rows = s.query(AppUser).filter_by(external_identity_id="user-001").all()
    assert len(rows) == 1


# ── create_user_profile / get_user_profile ────────────────────────────────────

def test_create_user_profile(user_repo):
    result = user_repo.create_user_profile("alice", "Alice Smith", None, None)
    assert result["display_name"] == "Alice Smith"
    assert result["id"]


def test_create_user_profile_duplicate_returns_already_exists(user_repo):
    user_repo.create_user_profile("alice2", "Alice", None, None)
    result = user_repo.create_user_profile("alice2", "Alice Again", None, None)
    assert result["status"] == "already_exists"


def test_get_user_profile_found(user_repo):
    user_repo.create_user_profile("bob", "Bob", None, "M")
    result = user_repo.get_user_profile("bob")
    assert result is not None
    assert result["biological_sex"] == "M"


def test_get_user_profile_not_found(user_repo):
    result = user_repo.get_user_profile("no-such-user")
    assert result is None


# ── EDES_PARAMS handoff (split estimator → predictor) ─────────────────────────

def _seed_estimation_request(db_session_factory, scenario="ogtt4", ext_user="user-001",
                             is_hypothetical=False):
    """Seed a minimal estimation service (one step; the image is scenario-strict, so
    execution_command is empty) and a ServiceRequest for the user. Returns
    (service_request_id, service_version_id, params_term_code)."""
    with db_session_factory() as s:
        out_code, _in_code = _ensure_bundle_terms(s, scenario)
        user = (s.query(AppUser).filter_by(external_identity_id=ext_user).first()
                or seed_app_user(s, ext_user))
        svc = (s.query(Service).filter_by(name=f"edes-{scenario}-calibration").first()
               or seed_service(s, f"edes-{scenario}-calibration"))
        sv = s.query(ServiceVersion).filter_by(service_id=svc.id).first()
        if sv is None:
            sv = ServiceVersion(id=uuid.uuid4(), service_id=svc.id, version_tag="1.0.0", is_active=True)
            s.add(sv); s.flush()
            dm = Executable(id=uuid.uuid4(), name=f"edes-{scenario}-estimator")
            s.add(dm); s.flush()
            dmv = ExecutableVersion(
                id=uuid.uuid4(), executable_id=dm.id, image_uri="img", is_active=True,
                execution_command=[],
            )
            s.add(dmv); s.flush()
            s.add(ServiceExecutable(id=uuid.uuid4(), service_version_id=sv.id,
                               executable_version_id=dmv.id, step_order=0))
        sr = ServiceRequest(id=uuid.uuid4(), service_version_id=sv.id,
                            user_id=user.id, status="RUNNING", is_hypothetical=is_hypothetical)
        s.add(sr); s.flush()
        ids = (str(sr.id), str(sv.id), out_code)
        s.commit()
    return ids


def test_params_handoff_roundtrip(user_repo, db_session_factory):
    """The estimator step writes its fitted-parameter bundle as ONE Observation of the
    BUNDLE-typed params term (v2), and the predictor resolves it directly under the same
    per-variant term — no scenario, no SAME_AS hop, no MODEL_BUNDLE group."""
    sr_id, _sv, out_code = _seed_estimation_request(db_session_factory, "ogtt4")
    params = {"k1": 0.02, "k5": 0.03, "k6": 1.2, "k8": 4.0, "sigma_g": 0.2, "sigma_i": 3.0}
    user_repo.save_step_complete(sr_id, "step-0", "edes-ogtt4-estimator", 0, {},
                                 {out_code: params}, "ok")

    # producer and consumer share one term code → direct lookup, both ways
    assert user_repo.get_latest_bundle("user-001", out_code) == params
    assert user_repo.get_input_bundle("user-001", "HDT-EDES-OGTT4-PARAMS") == params
    # a different variant's term sees nothing
    assert user_repo.get_latest_bundle("user-001", "HDT-EDES-OGTT3-PARAMS") is None

    # stored as a first-class model-produced Observation, not a MODEL_BUNDLE group
    with db_session_factory() as s:
        obs = (s.query(Observation).join(Term, Term.id == Observation.term_id)
               .filter(Term.code == out_code).all())
        assert len(obs) == 1
        assert obs[0].executable_request_id is not None  # model-produced
        assert obs[0].value == params
        assert s.query(ObservationGroup).filter_by(group_type="MODEL_BUNDLE").count() == 0


def test_no_bundle_without_bundle_output(user_repo, db_session_factory):
    """A step completion with no params output writes no bundle observation."""
    sr_id, _sv, out_code = _seed_estimation_request(db_session_factory, "cgm", ext_user="u2")
    user_repo.save_step_complete(sr_id, "step-0", "edes-cgm-estimator", 0, {}, {}, "ok")
    assert user_repo.get_latest_bundle("u2", out_code) is None


def _seed_prediction_service(db_session_factory, scenario="ogtt4", ext_user="user-001"):
    """Seed a split prediction service (one predict step) whose model declares the
    scenario's CONCEPT param term as a required INPUT."""
    with db_session_factory() as s:
        _, in_code = _ensure_bundle_terms(s, scenario)
        in_term = s.query(Term).filter_by(code=in_code).first()
        if not s.query(AppUser).filter_by(external_identity_id=ext_user).first():
            seed_app_user(s, ext_user)
        svc = seed_service(s, f"edes-{scenario}-prediction")
        sv = ServiceVersion(id=uuid.uuid4(), service_id=svc.id, version_tag="1.0.0", is_active=True)
        s.add(sv); s.flush()
        dm = Executable(id=uuid.uuid4(), name=f"edes-{scenario}-predictor")
        s.add(dm); s.flush()
        dmv = ExecutableVersion(
            id=uuid.uuid4(), executable_id=dm.id, image_uri="img", is_active=True,
            execution_command=[],
        )
        s.add(dmv); s.flush()
        s.add(ServiceExecutable(id=uuid.uuid4(), service_version_id=sv.id,
                           executable_version_id=dmv.id, step_order=0))
        s.add(ExecutableTerm(id=uuid.uuid4(), executable_id=dm.id, term_id=in_term.id,
                          io_type="INPUT", is_required=True))
        s.commit()
    return f"edes-{scenario}-prediction"


def test_prediction_prefill_resolves_directly(user_repo, db_session_factory):
    """The prediction dashboard prefills its coefficient sliders from the bundle the
    calibration produced, resolved directly under the shared per-variant param term."""
    cal_id, _sv, out_code = _seed_estimation_request(db_session_factory, "ogtt4", ext_user="p1")
    params = {"k1": 0.02, "k5": 0.03, "k6": 1.2, "k8": 4.0, "sigma_g": 0.2, "sigma_i": 3.0}
    user_repo.save_step_complete(cal_id, "step-0", "edes-ogtt4-estimator", 0, {},
                                 {out_code: params}, "ok")
    pred_svc = _seed_prediction_service(db_session_factory, "ogtt4", ext_user="p1")

    assert user_repo.get_calibration_params_for_service("p1", pred_svc) == params


def test_hypothetical_bundle_excluded_from_real_consumer(user_repo, db_session_factory):
    """A hypothetical (what-if) calibration's bundle must NEVER reach a real consumer;
    it is visible only when hypothetical use is explicitly allowed."""
    sr_id, _sv, out_code = _seed_estimation_request(db_session_factory, "ogtt4", ext_user="u3",
                                                    is_hypothetical=True)
    params = {"k1": 0.02, "k5": 0.03, "k6": 1.2, "k8": 4.0, "sigma_g": 0.2, "sigma_i": 3.0}
    user_repo.save_step_complete(sr_id, "step-0", "edes-ogtt4-estimator", 0, {},
                                 {out_code: params}, "ok")

    assert user_repo.get_latest_bundle("u3", out_code) is None
    assert user_repo.get_latest_bundle("u3", out_code, include_hypothetical=True) == params
    assert user_repo.get_input_bundle("u3", "HDT-EDES-OGTT4-PARAMS") is None


def test_real_bundle_takes_precedence_over_later_hypothetical(user_repo, db_session_factory):
    """A real calibration's bundle stays available to a real consumer even after a
    later hypothetical what-if (the hypothetical is skipped, the real one is found)."""
    real_id, _sv, out_code = _seed_estimation_request(db_session_factory, "ogtt3", ext_user="u4",
                                                      is_hypothetical=False)
    real_params = {"k1": 0.01, "k5": 0.02, "k6": 1.0, "sigma_g": 0.1, "sigma_i": 2.0}
    user_repo.save_step_complete(real_id, "step-0", "edes-ogtt3-estimator", 0, {},
                                 {out_code: real_params}, "ok")

    hyp_id, _sv2, _out2 = _seed_estimation_request(db_session_factory, "ogtt3", ext_user="u4",
                                                   is_hypothetical=True)
    user_repo.save_step_complete(hyp_id, "step-0", "edes-ogtt3-estimator", 0, {},
                                 {out_code: {"k1": 9.9}}, "ok")

    assert user_repo.get_latest_bundle("u4", out_code) == real_params
    assert user_repo.get_input_bundle("u4", "HDT-EDES-OGTT3-PARAMS") == real_params


def test_get_latest_bundle_falls_back_to_model_bundle_group(user_repo, db_session_factory):
    """A legacy CONCEPT bundle (no BUNDLE observation) is still resolved from its MODEL_BUNDLE
    group metadata — so an un-migrated model (e.g. baseline's HDT-BASELINE-PARAMS) keeps handing
    off. Regression guard: the v2 observation read must NOT drop the legacy fallback."""
    params = {"a": 1.0, "b": 2.0}
    with db_session_factory() as s:
        user = seed_app_user(s, "ub")
        s.add(ObservationGroup(user_id=user.id, group_type="MODEL_BUNDLE", status="COMPLETE",
                               metadata_={"output_term_code": "HDT-BASELINE-PARAMS",
                                          "params": params, "is_hypothetical": False}))
        s.commit()
    assert user_repo.get_latest_bundle("ub", "HDT-BASELINE-PARAMS") == params
    assert user_repo.get_input_bundle("ub", "HDT-BASELINE-PARAMS") == params


def test_is_bundle_recognizes_bundle_and_concept():
    """The reusable-bundle predicate treats a BUNDLE-typed observable and a legacy CONCEPT
    hand-off identically (both fetched whole, gated by a prior run); a SCALAR is not a bundle."""
    from user_data_manager.logic import _is_bundle
    assert _is_bundle({"operational_type": "VALUE", "data_type": "BUNDLE"}) is True
    assert _is_bundle({"operational_type": None, "data_type": "CONCEPT"}) is True
    assert _is_bundle({"operational_type": "VALUE", "data_type": "SCALAR"}) is False
    assert _is_bundle({"operational_type": "PANEL", "data_type": None}) is False


# ── update_user_profile ───────────────────────────────────────────────────────

def test_update_user_profile(user_repo):
    user_repo.upsert_user("carol")
    result = user_repo.update_user_profile("carol", {"display_name": "Carol Jones"})
    assert result["display_name"] == "Carol Jones"


def test_update_user_profile_no_valid_fields(user_repo):
    user_repo.upsert_user("dave")
    result = user_repo.update_user_profile("dave", {"unknown_field": "x"})
    assert result["status"] == "no_changes"


# ── save_telemetry / get_recent_telemetry ─────────────────────────────────────

def test_save_and_get_telemetry(user_repo, db_session_factory):
    _seed_observable_term(db_session_factory, "8867-4")
    user_repo.upsert_user("user-tel")
    user_repo.save_telemetry("user-tel", "8867-4", 72.0, "bpm")
    rows = user_repo.get_recent_telemetry("user-tel", ["8867-4"])
    assert len(rows) == 1
    assert rows[0]["loinc_code"] == "8867-4"
    assert rows[0]["value"]["v"] == 72.0


def test_get_recent_telemetry_empty(user_repo):
    rows = user_repo.get_recent_telemetry("no-user")
    assert rows == []


def test_get_recent_telemetry_filter_by_code(user_repo, db_session_factory):
    _seed_observable_term(db_session_factory, "8867-4")
    user_repo.upsert_user("user-filt")
    user_repo.save_telemetry("user-filt", "8867-4", 70.0, "bpm")
    rows = user_repo.get_recent_telemetry("user-filt", ["UNKNOWN-CODE"])
    assert rows == []


# ── get_latest_telemetry_value ────────────────────────────────────────────────

def test_get_latest_telemetry_value(user_repo, db_session_factory):
    _seed_observable_term(db_session_factory, "8867-4")
    user_repo.upsert_user("user-latest")
    user_repo.save_telemetry("user-latest", "8867-4", 65.0, "bpm")
    user_repo.save_telemetry("user-latest", "8867-4", 80.0, "bpm")
    val = user_repo.get_latest_telemetry_value("user-latest", "8867-4")
    assert val == 80.0


def test_get_latest_telemetry_value_no_data(user_repo):
    result = user_repo.get_latest_telemetry_value("ghost", "8867-4")
    assert result is None


# ── delete_telemetry ──────────────────────────────────────────────────────────

def test_delete_telemetry_all(user_repo, db_session_factory):
    _seed_observable_term(db_session_factory, "8867-4")
    user_repo.upsert_user("user-del")
    user_repo.save_telemetry("user-del", "8867-4", 72.0, "bpm")
    user_repo.save_telemetry("user-del", "8867-4", 75.0, "bpm")
    count = user_repo.delete_telemetry("user-del")
    assert count == 2
    assert user_repo.get_recent_telemetry("user-del") == []


def test_delete_telemetry_no_user(user_repo):
    count = user_repo.delete_telemetry("ghost-user")
    assert count == 0


# ── enroll_model / get_enrollments / unenroll_model ──────────────────────────

def test_enroll_model(user_repo, db_session_factory):
    with db_session_factory() as s:
        seed_service(s, "cardiorespiratory")
        s.commit()
    result = user_repo.enroll_model("user-enroll", "cardiorespiratory")
    assert result["service_id"] == "cardiorespiratory"
    assert result["status"] == "ACTIVE"


def test_enroll_model_idempotent(user_repo, db_session_factory):
    with db_session_factory() as s:
        seed_service(s, "cardio-idem")
        s.commit()
    user_repo.enroll_model("user-idem", "cardio-idem")
    result = user_repo.enroll_model("user-idem", "cardio-idem")
    assert result["status"] == "ACTIVE"
    with db_session_factory() as s:
        rows = s.query(ServiceEnrollment).all()
    assert len(rows) == 1


def test_enroll_model_unknown_service_raises(user_repo):
    with pytest.raises(ValueError, match="not found"):
        user_repo.enroll_model("user-err", "no-such-service")


def test_enroll_model_by_uuid(user_repo, db_session_factory):
    with db_session_factory() as s:
        svc = seed_service(s, "cardio-by-uuid")
        svc_uuid = str(svc.id)
        s.commit()
    result = user_repo.enroll_model("user-uuid", svc_uuid)
    assert result["service_id"] == svc_uuid
    assert result["status"] == "ACTIVE"


def test_enroll_model_unknown_uuid_raises(user_repo):
    with pytest.raises(ValueError, match="not found"):
        user_repo.enroll_model("user-err", "00000000-0000-0000-0000-000000000000")


def test_unenroll_model_by_uuid(user_repo, db_session_factory):
    with db_session_factory() as s:
        svc = seed_service(s, "svc-unenroll-uuid")
        svc_uuid = str(svc.id)
        s.commit()
    user_repo.enroll_model("user-un-uuid", "svc-unenroll-uuid")
    count = user_repo.unenroll_model("user-un-uuid", svc_uuid)
    assert count == 1


def test_get_enrollments(user_repo, db_session_factory):
    with db_session_factory() as s:
        seed_service(s, "svc-enroll")
        s.commit()
    user_repo.enroll_model("user-list", "svc-enroll")
    rows = user_repo.get_enrollments("user-list")
    assert len(rows) == 1
    assert rows[0]["executable_id"] == "svc-enroll"


def test_get_enrollments_empty(user_repo):
    assert user_repo.get_enrollments("nobody") == []


def test_get_enrollments_excludes_cancelled(user_repo, db_session_factory):
    # After unenroll (soft-delete → time_deleted set) the service must not reappear
    # as enrolled — otherwise the UI shows it re-enrolled after a reload.
    with db_session_factory() as s:
        seed_service(s, "svc-cancel")
        s.commit()
    user_repo.enroll_model("user-cancel", "svc-cancel")
    user_repo.unenroll_model("user-cancel", "svc-cancel")
    assert user_repo.get_enrollments("user-cancel") == []


def test_unenroll_model(user_repo, db_session_factory):
    with db_session_factory() as s:
        seed_service(s, "svc-unenroll")
        s.commit()
    user_repo.enroll_model("user-un", "svc-unenroll")
    count = user_repo.unenroll_model("user-un", "svc-unenroll")
    assert count == 1
    with db_session_factory() as s:
        row = s.query(ServiceEnrollment).first()
    assert row.time_deleted is not None


def test_unenroll_model_user_not_found(user_repo):
    count = user_repo.unenroll_model("ghost", "svc-x")
    assert count == 0


# ── get_user_notifiables: per-service scoping ───────────────────────────

def _seed_two_services_one_term(db_session_factory):
    """Two services each with a notifiable on the SAME term; one user with an opt-out
    override on service A's notifiable. Returns nothing — query via the repo."""
    with db_session_factory() as s:
        dt = seed_data_type(s, "CONCEPT")
        ont = seed_ontology(s)
        sys_ = seed_ontology_system(s, ont.id, "HDT-EDES", "1.0.0")
        term = Term(id=uuid.uuid4(), system_id=sys_.id,
                    code="HDT-ADVICE-REDUCE-CARBS", display_name="Reduce carbs", term_class="OBSERVABLE")
        user = seed_app_user(s, "user-001")
        svc_a, svc_b = seed_service(s, "edes-cgm"), seed_service(s, "edes-ogtt4")
        s.add(term); s.flush()
        nf_a = Notifiable(id=uuid.uuid4(), term_id=term.id, service_id=svc_a.id,
                          condition_type="PRESENT", message="from A", enabled_by_default=True)
        nf_b = Notifiable(id=uuid.uuid4(), term_id=term.id, service_id=svc_b.id,
                          condition_type="PRESENT", message="from B", enabled_by_default=False)
        s.add_all([nf_a, nf_b]); s.flush()
        # user opted OUT of A's notifiable
        s.add(UserNotifiable(id=uuid.uuid4(), user_id=user.id, notifiable_id=nf_a.id, enabled=False))
        s.commit()
        return str(svc_a.id), str(svc_b.id)


def test_get_user_notifiables_scoped_to_service(user_repo, db_session_factory):
    _seed_two_services_one_term(db_session_factory)

    a = user_repo.get_user_notifiables("user-001", "edes-cgm")
    assert [n["message"] for n in a] == ["from A"]
    assert a[0]["enabled"] is False          # user override wins over the default

    b = user_repo.get_user_notifiables("user-001", "edes-ogtt4")
    assert [n["message"] for n in b] == ["from B"]
    assert b[0]["enabled"] is False          # enabled_by_default=False, no override


def test_get_user_notifiables_resolves_service_uuid(user_repo, db_session_factory):
    # The UI passes the service UUID (from GET /services), not the slug — both must resolve.
    svc_a_id, _ = _seed_two_services_one_term(db_session_factory)
    a = user_repo.get_user_notifiables("user-001", svc_a_id)
    assert [n["message"] for n in a] == ["from A"]
    assert a[0]["enabled"] is False


def test_get_user_notifiables_unknown_service_is_empty(user_repo, db_session_factory):
    _seed_two_services_one_term(db_session_factory)
    assert user_repo.get_user_notifiables("user-001", "no-such-service") == []


def test_get_user_notifiables_no_service_returns_all(user_repo, db_session_factory):
    _seed_two_services_one_term(db_session_factory)
    alln = user_repo.get_user_notifiables("user-001")
    assert {n["message"] for n in alln} == {"from A", "from B"}
