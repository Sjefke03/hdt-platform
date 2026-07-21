"""
Repository tests for the VVUQ predictor tournament — UserDataRepository, SQLite in-memory
via db_session_factory. The chapter model: a model's forecast is written back as PER-POINT
provenance observations on the measured value term; the tournament discovers predicted-vs-
measured STRUCTURALLY (provenance non-null vs null, same term), scores by RMSE, and freezes
immutable scored rows. `method` = the producing service name. Covers: verified meal-sequence
assembly, CGM ingest + t0-rebasing, prediction writeback → per-point obs, get_predicted_series
(by service), structural verifiable-term discovery, DERIVED_FROM predictor discovery, scored-row
append + tournament read, and run_tournament_scoring end-to-end (real repo + real evaluator).
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from shared.orm_models import (
    AppUser, DataType, Executable, ExecutableRequest, ExecutableTerm, ExecutableVersion,
    Observation, ObservationGroup, Ontology, OntologySystem, Prediction, Relation, Service,
    ServiceExecutable, ServiceRequest, ServiceVersion, Term,
)
from user_data_manager.vvuq import (
    prediction_vs_measured, run_tournament_scoring, settle_on_measurement,
)
from tests.conftest import (
    seed_data_type, seed_ontology, seed_ontology_system, seed_service, seed_app_user,
    seed_value_term,
)

_VALUE_TYPES = {"SCALAR", "TIME_SERIES", "CATEGORICAL", "BOOLEAN"}

T0 = datetime(2026, 6, 16, 8, 0, 0, tzinfo=timezone.utc)
GLU = "14749-6"       # a forecast lives on the MEASURED value term (same-term model)
INS = "20448-7"


def _term(s, code, data_type_name, term_class="OBSERVABLE", attributes=None):
    """Get-or-create a term of the given data_type + class."""
    t = s.query(Term).filter_by(code=code).first()
    if t is not None:
        return t
    dt = s.query(DataType).filter_by(name=data_type_name).first() or seed_data_type(s, data_type_name)
    ont = s.query(Ontology).filter_by(name="Canonical Ontology").first() or seed_ontology(s)
    sys_ = (s.query(OntologySystem).filter_by(name="HDT").first()
            or seed_ontology_system(s, ont.id, "HDT", "1.0.0"))
    t = Term(id=uuid.uuid4(), system_id=sys_.id, code=code,
             display_name=code, term_class=term_class, attributes=attributes)
    s.add(t); s.flush()
    # data_type lives on value_term (v2 §1 / C2): a value-typed term is a value_term.
    if (data_type_name or "").upper() in _VALUE_TYPES:
        seed_value_term(s, t.id, dt.id)
    return t


def _insert_obs(s, user, term, value, ts, is_hypothetical=False, group_id=None, unit="g"):
    # measured observation: executable_request_id left NULL (inference-ness is derived)
    o = Observation(
        id=uuid.uuid4(), user_id=user.id, term_id=term.id,
        is_hypothetical=is_hypothetical, value={"v": float(value), "unit": unit},
        measured_at=ts, group_id=group_id,
    )
    s.add(o); s.flush()
    return o


def _seed_run(s, user, service_name, is_hyp=False):
    """Create a completed run (service → version → request → terminal executable step) so a
    prediction writeback can hang provenance observations off it and get_predicted_series can
    recover the producing SERVICE name. The service/version/executable chain is get-or-created
    (natural keys) so repeated runs of one service reuse it; only the request rows are per-run.
    Returns the service_request id (str)."""
    svc = s.query(Service).filter_by(name=service_name).first() or seed_service(s, service_name)
    sv = s.query(ServiceVersion).filter_by(service_id=svc.id).first()
    if sv is None:
        sv = ServiceVersion(id=uuid.uuid4(), service_id=svc.id, version_tag="1.0.0",
                            is_active=True, workflow_definition={"steps": []})
        s.add(sv); s.flush()
    exe = s.query(Executable).filter_by(name=f"{service_name}-exe").first()
    if exe is None:
        exe = Executable(id=uuid.uuid4(), name=f"{service_name}-exe")
        s.add(exe); s.flush()
    exev = s.query(ExecutableVersion).filter_by(executable_id=exe.id).first()
    if exev is None:
        exev = ExecutableVersion(id=uuid.uuid4(), executable_id=exe.id, image_uri="img",
                                 is_active=True, execution_command=[])
        s.add(exev); s.flush()
    sr = ServiceRequest(id=uuid.uuid4(), service_version_id=sv.id, user_id=user.id,
                        is_hypothetical=is_hyp, status="COMPLETED")
    s.add(sr); s.flush()
    er = ExecutableRequest(id=uuid.uuid4(), service_request_id=sr.id,
                           executable_version_id=exev.id, step_order=0, status="COMPLETED",
                           completed_at=T0)
    s.add(er); s.flush()
    return str(sr.id)


def _seed_predicted(user_repo, db_session_factory, user_ext, service_name, series,
                    term_code=GLU, t0=T0, is_hyp=False):
    """End-to-end predicted writeback: seed a run, then write its series back as per-point
    provenance observations (the real path). Returns the service_request id."""
    with db_session_factory() as s:
        user = s.query(AppUser).filter_by(external_identity_id=user_ext).first() \
            or seed_app_user(s, user_ext)
        _term(s, term_code, "SCALAR")
        sr_id = _seed_run(s, user, service_name, is_hyp=is_hyp)
        s.commit()
    user_repo.write_run_prediction_observations(user_ext, sr_id, {term_code: series}, t0.isoformat())
    return sr_id


def _scored(s, user, trid, method, rank, score, minutes, term_code=GLU, time_deleted=None):
    """Insert a SCORED prediction row (same-term) with an explicit grouped_at + score JSONB.
    `time_deleted` set → a SUPERSEDED (historical) row; None → the LIVE verdict."""
    p = Prediction(
        id=uuid.uuid4(), user_id=user.id, method=method,
        predicted_term_code=term_code, measured_term_code=term_code,
        predicted_series={"timestamps_min": [], "values": []},
        measured_series={"timestamps_min": [], "values": []},
        score=score, tournament_run_id=uuid.UUID(trid), rank=rank,
        grouped_at=T0 + timedelta(minutes=minutes), is_hypothetical=False,
        time_deleted=time_deleted,
    )
    s.add(p); s.flush()
    return p


# ── get_verified_meal_sequence ─────────────────────────────────────────────────

def test_verified_meal_sequence_orders_and_rebases(user_repo, db_session_factory):
    # One meal EPISODE (meals <4h apart). Clock is minutes since the episode's FIRST meal (t0).
    with db_session_factory() as s:
        user = seed_app_user(s, "u-seq")
        dose = _term(s, "HDT-EDES-MEAL-DOSE", "SCALAR")
        _insert_obs(s, user, dose, 75, T0)
        _insert_obs(s, user, dose, 60, T0 + timedelta(minutes=120))
        _insert_obs(s, user, dose, 90, T0 + timedelta(minutes=240))
        s.commit()
    seq = user_repo.get_verified_meal_sequence("u-seq", "HDT-EDES-MEAL-DOSE")
    assert [m["clock_min"] for m in seq["meals"]] == [0.0, 120.0, 240.0]
    assert [m["dose"] for m in seq["meals"]] == [75.0, 60.0, 90.0]
    assert seq["now_min"] == 480.0
    assert seq["t0_iso"] == T0.isoformat()
    assert seq["day_iso"] == T0.isoformat()


def test_verified_meal_sequence_splits_on_fasting_gap(user_repo, db_session_factory):
    with db_session_factory() as s:
        user = seed_app_user(s, "u-fast")
        dose = _term(s, "HDT-EDES-MEAL-DOSE", "SCALAR")
        _insert_obs(s, user, dose, 50, T0)
        _insert_obs(s, user, dose, 70, T0 + timedelta(minutes=300))
        _insert_obs(s, user, dose, 30, T0 + timedelta(minutes=360))
        s.commit()
    seq = user_repo.get_verified_meal_sequence("u-fast", "HDT-EDES-MEAL-DOSE")
    assert [m["dose"] for m in seq["meals"]] == [70.0, 30.0]
    assert [m["clock_min"] for m in seq["meals"]] == [0.0, 60.0]
    assert seq["t0_iso"] == (T0 + timedelta(minutes=300)).isoformat()
    ep1 = user_repo.get_verified_meal_sequence("u-fast", "HDT-EDES-MEAL-DOSE", day_iso=T0.isoformat())
    assert [m["dose"] for m in ep1["meals"]] == [50.0]


def test_verified_meal_sequence_excludes_hypothetical(user_repo, db_session_factory):
    with db_session_factory() as s:
        user = seed_app_user(s, "u-seq2")
        dose = _term(s, "HDT-EDES-MEAL-DOSE", "SCALAR")
        _insert_obs(s, user, dose, 75, T0)
        _insert_obs(s, user, dose, 999, T0 + timedelta(minutes=60), is_hypothetical=True)
        s.commit()
    seq = user_repo.get_verified_meal_sequence("u-seq2", "HDT-EDES-MEAL-DOSE")
    assert len(seq["meals"]) == 1
    assert seq["meals"][0]["dose"] == 75.0


def test_verified_meal_sequence_none_when_empty(user_repo, db_session_factory):
    with db_session_factory() as s:
        seed_app_user(s, "u-empty")
        _term(s, "HDT-EDES-MEAL-DOSE", "SCALAR")
        s.commit()
    assert user_repo.get_verified_meal_sequence("u-empty", "HDT-EDES-MEAL-DOSE") is None


def test_verified_meal_sequence_excludes_panel_grouped_dose(user_repo, db_session_factory):
    """A panel-grouped dose (the calibration glucose LOAD) is NOT a logged daily meal — only
    ungrouped /user/data doses count."""
    later = T0 + timedelta(days=1)
    with db_session_factory() as s:
        user = seed_app_user(s, "u-grp")
        dose = _term(s, "HDT-EDES-MEAL-DOSE", "SCALAR")
        _insert_obs(s, user, dose, 75, T0)
        og = ObservationGroup(id=uuid.uuid4(), user_id=user.id,
                              group_type="CGM_SESSION", status="COMPLETE")
        s.add(og); s.flush()
        _insert_obs(s, user, dose, 75, later, group_id=og.id)
        s.commit()
    seq = user_repo.get_verified_meal_sequence("u-grp", "HDT-EDES-MEAL-DOSE")
    assert seq is not None
    assert len(seq["meals"]) == 1
    assert seq["day_iso"] == T0.isoformat()


# ── CGM session ingest + t0-rebased series ─────────────────────────────────────

def test_cgm_session_ingest_and_rebased_series(user_repo, db_session_factory):
    with db_session_factory() as s:
        seed_app_user(s, "u-cgm")
        _term(s, GLU, "SCALAR")
        s.commit()
    samples = [
        {"ts": T0.isoformat(), "value": 5.0, "unit": "mmol/L"},
        {"ts": (T0 + timedelta(minutes=30)).isoformat(), "value": 7.0, "unit": "mmol/L"},
        {"ts": (T0 + timedelta(minutes=60)).isoformat(), "value": 6.0, "unit": "mmol/L"},
    ]
    gid = user_repo.upsert_cgm_session("u-cgm", samples)
    assert gid is not None
    series = user_repo.get_measured_series("u-cgm", GLU, T0.isoformat())
    assert series["timestamps_min"] == [0.0, 30.0, 60.0]
    assert series["values"] == [5.0, 7.0, 6.0]
    assert series["unit"] == "mmol/L"


# ── basal (resting floor) — the day-replay MODEL anchor, not a scoring term ─────

def test_measured_basal_is_p10_per_day_and_generic(user_repo, db_session_factory):
    """The day-replay anchor is the p10 resting floor, scoped PER CALENDAR DAY and GENERIC over
    the term: a low-nadir day and a higher day each get their OWN floor (not the deepest nadir
    across the record), and the same definition works for insulin as for glucose."""
    day_a = datetime(2026, 6, 16, tzinfo=timezone.utc)   # T0's day
    day_b = datetime(2026, 6, 17, tzinfo=timezone.utc)
    with db_session_factory() as s:
        user = seed_app_user(s, "u-basal")
        glu = _term(s, GLU, "SCALAR")
        ins = _term(s, INS, "SCALAR")
        # Day A: low glucose floor (p10 = 4.0) + an insulin stream (p10 = 6.0)
        for i, v in enumerate([4.0, 4.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0]):
            _insert_obs(s, user, glu, v, T0 + timedelta(minutes=5 * i), unit="mmol/L")
        for i, v in enumerate([6.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0, 13.0, 14.0]):
            _insert_obs(s, user, ins, v, T0 + timedelta(minutes=5 * i), unit="mU/L")
        # Day B: HIGHER glucose floor (p10 = 7.0), no insulin
        for i, v in enumerate([7.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0, 13.0, 14.0, 15.0]):
            _insert_obs(s, user, glu, v, T0 + timedelta(days=1, minutes=5 * i), unit="mmol/L")
        s.commit()
    a_iso, b_iso = day_a.isoformat(), day_b.isoformat()
    # per-day scoping: each day rides its OWN floor
    assert user_repo.get_measured_basal("u-basal", GLU, day_iso=a_iso) == pytest.approx(4.0)
    assert user_repo.get_measured_basal("u-basal", GLU, day_iso=b_iso) == pytest.approx(7.0)
    # generic over the term: insulin floor, same p10 definition
    assert user_repo.get_measured_basal("u-basal", INS, day_iso=a_iso) == pytest.approx(6.0)
    assert user_repo.get_measured_basal("u-basal", INS, day_iso=b_iso) is None   # no insulin day B
    # the bug this fixes: the GLOBAL floor (all days pooled) is dragged to the deepest nadir,
    # so day B's own floor (7.0) is strictly above it.
    assert user_repo.get_measured_basal("u-basal", GLU) == pytest.approx(4.0)
    assert user_repo.get_measured_basal("nobody", GLU, day_iso=a_iso) is None


def test_verified_meal_sequence_basal_is_per_term_map(user_repo, db_session_factory):
    """`seq['basal']` is a per-term MAP scoped to the episode's calendar day: every ESTIMATES-
    target measured term (glucose + insulin) the user streams contributes its own p10 floor."""
    with db_session_factory() as s:
        user = seed_app_user(s, "u-bmap")
        dose = _term(s, "HDT-EDES-MEAL-DOSE", "SCALAR")
        glu = _term(s, GLU, "SCALAR")
        ins = _term(s, INS, "SCALAR")
        # predicted cumulative terms ESTIMATES the measured ones → anchorable set = {GLU, INS}
        cg = _term(s, "HDT-EDES-CUMULATIVE-GLUCOSE", "TIME_SERIES")
        ci = _term(s, "HDT-EDES-CUMULATIVE-INSULIN", "TIME_SERIES")
        s.add(Relation(id=uuid.uuid4(), source_term_id=cg.id, target_term_id=glu.id,
                       relationship_type="ESTIMATES"))
        s.add(Relation(id=uuid.uuid4(), source_term_id=ci.id, target_term_id=ins.id,
                       relationship_type="ESTIMATES"))
        _insert_obs(s, user, dose, 75, T0)   # one meal, day A
        for i, v in enumerate([5.0, 5.0, 6.0, 7.0, 8.0, 9.0, 10.0, 11.0, 12.0, 13.0]):
            _insert_obs(s, user, glu, v, T0 + timedelta(minutes=5 * i), unit="mmol/L")
        for i, v in enumerate([8.0, 8.0, 9.0, 10.0, 11.0, 12.0, 13.0, 14.0, 15.0, 16.0]):
            _insert_obs(s, user, ins, v, T0 + timedelta(minutes=5 * i), unit="mU/L")
        s.commit()
    seq = user_repo.get_verified_meal_sequence("u-bmap", "HDT-EDES-MEAL-DOSE")
    assert set(seq["basal"].keys()) == {GLU, INS}
    assert seq["basal"][GLU] == pytest.approx(5.0)
    assert seq["basal"][INS] == pytest.approx(8.0)


# ── prediction writeback → per-point provenance obs → get_predicted_series ─────

def test_writeback_creates_per_point_provenance_observations(user_repo, db_session_factory):
    """A run's SCALAR-term series output is written back as per-point observations tagged with
    provenance (executable_request_id) and future-dated measured_at = t0 + offset."""
    series = {"timestamps_min": [0, 30, 60], "values": [5.0, 7.0, 6.0], "unit": "mmol/L"}
    _seed_predicted(user_repo, db_session_factory, "u-wb", "edes-ogtt4", series)
    with db_session_factory() as s:
        term = s.query(Term).filter_by(code=GLU).first()
        rows = (s.query(Observation)
                .filter(Observation.term_id == term.id,
                        Observation.executable_request_id.isnot(None))
                .order_by(Observation.measured_at).all())
    assert [r.value["v"] for r in rows] == [5.0, 7.0, 6.0]     # one obs per point
    assert all(r.executable_request_id is not None for r in rows)   # provenance ⇒ predicted
    assert (rows[1].measured_at - rows[0].measured_at) == timedelta(minutes=30)  # dated from t0


def test_get_predicted_series_grouped_by_service(user_repo, db_session_factory):
    """get_predicted_series keys segments by the PRODUCING SERVICE name, rebased to each run's
    epoch t0 = its earliest predicted point."""
    _seed_predicted(user_repo, db_session_factory, "u-ps", "edes-ogtt4",
                    {"timestamps_min": [0, 30, 60], "values": [5.0, 7.0, 6.0], "unit": "mmol/L"})
    _seed_predicted(user_repo, db_session_factory, "u-ps", "baseline",
                    {"timestamps_min": [0, 30], "values": [5.0, 5.5], "unit": "mmol/L"})
    by_service = user_repo.get_predicted_series("u-ps", predicted_term_code=GLU)
    assert set(by_service.keys()) == {"edes-ogtt4", "baseline"}
    assert by_service["edes-ogtt4"][0]["series"]["values"] == [5.0, 7.0, 6.0]
    assert by_service["edes-ogtt4"][0]["series"]["timestamps_min"] == [0.0, 30.0, 60.0]


def test_hypothetical_prediction_excluded_from_predicted_series(user_repo, db_session_factory):
    """A what-if run's predictions (is_hypothetical) never enter the scored predicted stream."""
    _seed_predicted(user_repo, db_session_factory, "u-hyp", "edes-ogtt4",
                    {"timestamps_min": [0, 30], "values": [5.0, 6.0], "unit": "mmol/L"}, is_hyp=True)
    assert user_repo.get_predicted_series("u-hyp", predicted_term_code=GLU) == {}


# ── structural verifiable-term discovery (no ESTIMATES) ────────────────────────

def test_verifiable_terms_require_both_predicted_and_measured(user_repo, db_session_factory):
    """A term is verifiable only when the user has BOTH a predicted (provenance) and a measured
    (non-provenance) stream — discovered structurally, no ontology relation."""
    _seed_predicted(user_repo, db_session_factory, "u-disc", "edes-ogtt4",
                    {"timestamps_min": [0, 30], "values": [5.0, 6.0], "unit": "mmol/L"})
    # prediction exists but no measured baseline recorded yet → not verifiable
    assert user_repo.get_verifiable_prediction_terms("u-disc") == []
    # once the user records a measured stream on the same term → verifiable
    user_repo.upsert_cgm_session("u-disc", [{"ts": T0.isoformat(), "value": 5.4, "unit": "mmol/L"}])
    terms = user_repo.get_verifiable_prediction_terms("u-disc")
    assert len(terms) == 1
    assert terms[0]["predicted_term"] == GLU
    assert terms[0]["measured_term"] == GLU        # same-term
    assert terms[0]["methods"] == ["edes-ogtt4"]


def test_ogtt_panel_draw_does_not_make_insulin_verifiable(user_repo, db_session_factory):
    """An OGTT insulin DRAW (in an OGTT group) is calibration input, not a continuous measured
    stream, so it must not make the insulin term verifiable; an independent ungrouped reading does."""
    _seed_predicted(user_repo, db_session_factory, "u-ins", "edes-ogtt4",
                    {"timestamps_min": [0, 30], "values": [8.0, 40.0], "unit": "mU/L"}, term_code=INS)
    with db_session_factory() as s:
        user = s.query(AppUser).filter_by(external_identity_id="u-ins").first()
        ins = _term(s, INS, "SCALAR")
        og = ObservationGroup(id=uuid.uuid4(), user_id=user.id, group_type="OGTT", status="COMPLETE")
        s.add(og); s.flush()
        _insert_obs(s, user, ins, 80.0, T0, group_id=og.id, unit="mU/L")   # OGTT draw → excluded
        s.commit()
    assert user_repo.get_verifiable_prediction_terms("u-ins") == []
    with db_session_factory() as s:
        user = s.query(AppUser).filter_by(external_identity_id="u-ins").first()
        ins = _term(s, INS, "SCALAR")
        _insert_obs(s, user, ins, 9.0, T0 + timedelta(minutes=5), unit="mU/L")   # ungrouped → verifiable
        s.commit()
    terms = user_repo.get_verifiable_prediction_terms("u-ins")
    assert [t["predicted_term"] for t in terms] == [INS]


# ── DERIVED_FROM predictor discovery (de-hardcoded trigger) ────────────────────

def _seed_sequence_service(s, name, with_seq_input):
    svc = seed_service(s, name)
    sv = ServiceVersion(id=uuid.uuid4(), service_id=svc.id, version_tag="1.0.0",
                        is_active=True, workflow_definition={"steps": []})
    s.add(sv); s.flush()
    dm = Executable(id=uuid.uuid4(), name=f"{name}-model")
    s.add(dm); s.flush()
    dmv = ExecutableVersion(id=uuid.uuid4(), executable_id=dm.id, image_uri="img",
                            is_active=True, execution_command=[])
    s.add(dmv); s.flush()
    s.add(ServiceExecutable(id=uuid.uuid4(), service_version_id=sv.id,
                            executable_version_id=dmv.id, step_order=0))
    if with_seq_input:
        seqterm = _term(s, "HDT-EDES-MEAL-SEQUENCE", "TIME_SERIES")
        s.add(ExecutableTerm(id=uuid.uuid4(), executable_id=dm.id, term_id=seqterm.id,
                             io_type="INPUT", is_required=True))
    return svc


def test_predictors_discovered_via_derived_from(user_repo, db_session_factory):
    """A source observation fires only services whose aggregate input S is DERIVED_FROM it —
    the structural trigger signal that replaces the hardcoded meal-dose gate."""
    with db_session_factory() as s:
        _seed_sequence_service(s, "edes-ogtt4", with_seq_input=True)
        _seed_sequence_service(s, "edes-ogtt4-prediction", with_seq_input=False)
        seq = _term(s, "HDT-EDES-MEAL-SEQUENCE", "TIME_SERIES")
        dose = _term(s, "HDT-EDES-MEAL-DOSE", "SCALAR")
        s.add(Relation(id=uuid.uuid4(), source_term_id=seq.id, target_term_id=dose.id,
                       relationship_type="DERIVED_FROM"))   # S DERIVED_FROM source
        s.commit()
    user_repo.enroll_model("u-trig", "edes-ogtt4")
    user_repo.enroll_model("u-trig", "edes-ogtt4-prediction")
    found = user_repo.get_predictors_for_source_term("u-trig", "HDT-EDES-MEAL-DOSE")
    assert [f["executable_id"] for f in found] == ["edes-ogtt4"]
    assert found[0]["sequence_term"] == "HDT-EDES-MEAL-SEQUENCE"
    # nothing is DERIVED_FROM an unrelated term → no predictor
    assert user_repo.get_predictors_for_source_term("u-trig", GLU) == []


# ── enrollment gate: services producing a measured term (settlement gate (a)) ──

def _seed_output_service(s, name, output_codes):
    """Service → active version → executable → exe_version → service_executable, with an OUTPUT
    ExecutableTerm per code (value terms, so the gate's VALUE filter passes)."""
    svc = seed_service(s, name)
    sv = ServiceVersion(id=uuid.uuid4(), service_id=svc.id, version_tag="1.0.0",
                        is_active=True, workflow_definition={"steps": []})
    s.add(sv); s.flush()
    exe = Executable(id=uuid.uuid4(), name=f"{name}-exe")
    s.add(exe); s.flush()
    exev = ExecutableVersion(id=uuid.uuid4(), executable_id=exe.id, image_uri="img",
                             is_active=True, execution_command=[])
    s.add(exev); s.flush()
    s.add(ServiceExecutable(id=uuid.uuid4(), service_version_id=sv.id,
                            executable_version_id=exev.id, step_order=0))
    for code in output_codes:
        t = _term(s, code, "SCALAR")
        s.add(ExecutableTerm(id=uuid.uuid4(), executable_id=exe.id, term_id=t.id,
                             io_type="OUTPUT", is_required=False))
    s.flush()
    return svc


def test_enrolled_services_producing_term(user_repo, db_session_factory):
    """Gate (a): only services the user is ACTIVELY enrolled in AND whose active version OUTPUTs
    the measured term qualify — scored cumulative services, not the display-only predictors, and
    only for terms they actually output."""
    with db_session_factory() as s:
        seed_app_user(s, "u-gate")
        _seed_output_service(s, "edes-cgm", [GLU, INS])           # cumulative → glucose + insulin
        _seed_output_service(s, "baseline", [GLU])               # baseline → glucose only
        _seed_output_service(s, "edes-cgm-prediction", ["HDT-EDES-PLASMA-GLUCOSE"])  # display-only
        s.commit()
    for name in ("edes-cgm", "baseline", "edes-cgm-prediction"):
        user_repo.enroll_model("u-gate", name)
    # glucose: the two cumulative-style services, NOT the plasma-only display predictor
    assert user_repo.get_enrolled_services_producing_term("u-gate", GLU) == ["baseline", "edes-cgm"]
    # insulin: only the service that declares 20448-7 as output
    assert user_repo.get_enrolled_services_producing_term("u-gate", INS) == ["edes-cgm"]
    # a term no enrolled service outputs (body weight) → empty (settlement no-ops)
    assert user_repo.get_enrolled_services_producing_term("u-gate", "29463-7") == []


def test_enrolled_services_producing_term_excludes_unenrolled(user_repo, db_session_factory):
    with db_session_factory() as s:
        seed_app_user(s, "u-unenr")
        _seed_output_service(s, "edes-cgm", [GLU])
        s.commit()
    user_repo.enroll_model("u-unenr", "edes-cgm")
    assert user_repo.get_enrolled_services_producing_term("u-unenr", GLU) == ["edes-cgm"]
    user_repo.unenroll_model("u-unenr", "edes-cgm")   # soft-delete (time_deleted set)
    assert user_repo.get_enrolled_services_producing_term("u-unenr", GLU) == []


# ── immutable scored-row append + tournament read ──────────────────────────────

def test_write_prediction_scores_supersedes_to_one_live(user_repo, db_session_factory):
    """Bitemporal supersede: re-settling the same (user, term, method) keeps exactly ONE
    LIVE row (the latest verdict) and preserves the prior as a superseded (time_deleted) row —
    history immutable in content, only liveness flips."""
    with db_session_factory() as s:
        seed_app_user(s, "u-score1")
        s.commit()

    def _row(err):
        return {"method": "edes-ogtt4", "rank": 1,
                "predicted_term_code": GLU, "measured_term_code": GLU,
                "day_iso": None, "source_run_id": None,
                "predicted_series": {"timestamps_min": [0], "values": [5.0]},
                "measured_series": {"timestamps_min": [0], "values": [5.0]},
                "basal": None,
                "score": {"rmse": err, "margin_of_error": err * 2}}
    user_repo.write_prediction_scores("u-score1", str(uuid.uuid4()), [_row(0.4)])
    user_repo.write_prediction_scores("u-score1", str(uuid.uuid4()), [_row(0.3)])
    with db_session_factory() as s:
        all_rows = s.query(Prediction).filter(Prediction.score.isnot(None)).all()
        live = [r for r in all_rows if r.time_deleted is None]
        superseded = [r for r in all_rows if r.time_deleted is not None]
    assert len(all_rows) == 2                        # history preserved (append, not overwrite)
    assert len(live) == 1 and live[0].score["rmse"] == 0.3   # one live verdict = the latest
    assert len(superseded) == 1 and superseded[0].score["rmse"] == 0.4
    assert all(r.is_hypothetical is False for r in all_rows)


def test_live_uniqueness_index_is_enforced(db_session_factory):
    """Backstop: the partial unique index rejects a SECOND live row for the same
    (user, term, method) — the DB-level guarantee behind the app-code supersede."""
    from sqlalchemy.exc import IntegrityError
    with db_session_factory() as s:
        user = seed_app_user(s, "u-uniq")
        _scored(s, user, str(uuid.uuid4()), "edes-cgm", 1, {"rmse": 0.4}, 0)   # 1st live
        s.commit()
    with db_session_factory() as s:
        user = s.query(AppUser).filter_by(external_identity_id="u-uniq").first()
        with pytest.raises(IntegrityError):
            _scored(s, user, str(uuid.uuid4()), "edes-cgm", 1, {"rmse": 0.3}, 5)  # 2nd live → reject


def test_get_tournament_returns_latest_run_ranked(db_session_factory, user_repo):
    """The tournament reads LIVE rows only. run1 was superseded by run2 (time_deleted set),
    so only run2's live standings show — one live row per (term, method)."""
    run1, run2 = str(uuid.uuid4()), str(uuid.uuid4())
    superseded_at = T0 + timedelta(minutes=10)
    with db_session_factory() as s:
        user = seed_app_user(s, "u-score")
        _scored(s, user, run1, "edes-ogtt4", 1, {"rmse": 0.4, "margin_of_error": 0.8}, 0,
                time_deleted=superseded_at)
        _scored(s, user, run1, "edes-ogtt3", 2, {"rmse": 0.6, "margin_of_error": 1.2}, 0,
                time_deleted=superseded_at)
        _scored(s, user, run2, "edes-ogtt3", 1, {"rmse": 0.3, "margin_of_error": 0.6}, 10)
        _scored(s, user, run2, "edes-ogtt4", 2, {"rmse": 0.5, "margin_of_error": 1.0}, 10)
        s.commit()
    tour = user_repo.get_tournament("u-score")
    assert tour["tournament_run_id"] == run2
    assert tour["winner"] == "edes-ogtt3"
    assert [s_["method"] for s_ in tour["standings"]] == ["edes-ogtt3", "edes-ogtt4"]
    assert tour["standings"][0]["accumulated_error"] == 0.3
    assert tour["standings"][0]["margin_of_error"] == 0.6


def test_prediction_reproducible_against_frozen_measured(user_repo, db_session_factory):
    snapshot = {"timestamps_min": [0, 30, 60], "values": [5.0, 6.0, 5.5], "unit": "mmol/L"}
    with db_session_factory() as s:
        seed_app_user(s, "u-frozen")
        s.commit()
    user_repo.write_prediction_scores("u-frozen", str(uuid.uuid4()), [{
        "method": "edes-ogtt4", "rank": 1, "predicted_term_code": GLU,
        "measured_term_code": GLU, "day_iso": None, "source_run_id": None,
        "predicted_series": {"timestamps_min": [0, 30, 60], "values": [5.1, 6.1, 5.6]},
        "measured_series": snapshot, "basal": None,
        "score": {"rmse": 0.1, "margin_of_error": 0.2},
    }])
    with db_session_factory() as s:
        row = s.query(Prediction).filter(Prediction.score.isnot(None)).first()
    assert row.measured_series == snapshot


# ── run_tournament_scoring (real repo + real evaluator) ────────────────────────

def test_run_tournament_scoring_ranks_closer_method(user_repo, db_session_factory):
    with db_session_factory() as s:
        seed_app_user(s, "u-rank")
        _term(s, GLU, "SCALAR")
        s.commit()
    ts = list(range(0, 245, 15))
    cgm_vals = [5.0 + 3.0 * (1 - abs(t - 60) / 120) for t in ts]
    user_repo.upsert_cgm_session("u-rank", [
        {"ts": (T0 + timedelta(minutes=t)).isoformat(), "value": v, "unit": "mmol/L"}
        for t, v in zip(ts, cgm_vals)
    ])
    # close tracks the curve tightly (+0.2); far is flat and misses the excursion.
    _seed_predicted(user_repo, db_session_factory, "u-rank", "edes-ogtt4",
                    {"timestamps_min": ts, "values": [v + 0.2 for v in cgm_vals], "unit": "mmol/L"})
    _seed_predicted(user_repo, db_session_factory, "u-rank", "edes-ogtt3",
                    {"timestamps_min": ts, "values": [6.0 for _ in cgm_vals], "unit": "mmol/L"})
    result = run_tournament_scoring(user_repo, "u-rank", min_points=3)
    assert result["scored"] is True
    assert result["terms"][0]["winner"] == "edes-ogtt4"
    tour = user_repo.get_tournament("u-rank", predicted_term=GLU)
    ranks = {s_["method"]: s_["rank"] for s_ in tour["standings"]}
    assert ranks["edes-ogtt4"] == 1
    assert tour["winner"] == "edes-ogtt4"


def test_tournament_scopes_to_requested_term(user_repo, db_session_factory):
    """A term-scoped pass (settlement) writes a live row only for the requested term, leaving any
    other term's live verdict untouched."""
    with db_session_factory() as s:
        seed_app_user(s, "u-scope"); _term(s, GLU, "SCALAR"); _term(s, INS, "SCALAR")
        s.commit()
    ts = list(range(0, 121, 30))
    for term, unit in ((GLU, "mmol/L"), (INS, "mU/L")):
        vals = [5.0, 6.0, 7.0, 6.0, 5.0] if term == GLU else [8.0, 20.0, 40.0, 25.0, 12.0]
        user_repo.upsert_cgm_session("u-scope", [
            {"ts": (T0 + timedelta(minutes=t)).isoformat(), "value": v, "unit": unit}
            for t, v in zip(ts, vals)], cgm_code=term)
        _seed_predicted(user_repo, db_session_factory, "u-scope", "edes-cgm",
                        {"timestamps_min": ts, "values": [v + 0.1 for v in vals], "unit": unit},
                        term_code=term)
    # scope to insulin only → only the insulin term gets a live scored row
    run_tournament_scoring(user_repo, "u-scope", terms={INS}, min_points=3)
    with db_session_factory() as s:
        live = (s.query(Prediction)
                .filter(Prediction.score.isnot(None), Prediction.time_deleted.is_(None)).all())
    assert {r.predicted_term_code for r in live} == {INS}


def test_settle_on_measurement_end_to_end(user_repo, db_session_factory):
    """Full measurement-edge settlement on a real repo: an enrolled producing service + a
    predicted stream + a measured stream → settle scores it; a term with no enrolled producer
    is a clean no-op (the body-weight case)."""
    ext = "u-settle"
    with db_session_factory() as s:
        seed_app_user(s, ext)
        _seed_output_service(s, "edes-cgm", [GLU])   # enrolled service that OUTPUTS glucose
        s.commit()
    user_repo.enroll_model(ext, "edes-cgm")
    ts = list(range(0, 121, 30))
    cgm = [5.0, 6.0, 7.0, 6.0, 5.0]
    _seed_predicted(user_repo, db_session_factory, ext, "edes-cgm",
                    {"timestamps_min": ts, "values": [v + 0.1 for v in cgm], "unit": "mmol/L"})
    user_repo.upsert_cgm_session(ext, [
        {"ts": (T0 + timedelta(minutes=t)).isoformat(), "value": v, "unit": "mmol/L"}
        for t, v in zip(ts, cgm)])
    res = settle_on_measurement(user_repo, ext, GLU)
    assert res["scored"] is True
    tour = user_repo.get_tournament(ext, predicted_term=GLU)
    assert tour["winner"] == "edes-cgm"
    # a term no enrolled service produces → clean no-op, nothing scored
    assert settle_on_measurement(user_repo, ext, "29463-7")["scored"] is False


def test_tournament_pools_across_days(user_repo, db_session_factory):
    """Per-episode → pooled: predictions on 2 episodes are each scored against THAT episode's
    measured window, then pooled into ONE error per method."""
    with db_session_factory() as s:
        seed_app_user(s, "u-multi")
        _term(s, GLU, "SCALAR")
        s.commit()
    ts = list(range(0, 121, 30))
    cgm = [5.0, 6.0, 7.0, 6.0, 5.0]
    for day in (datetime(2026, 6, 16, tzinfo=timezone.utc), datetime(2026, 6, 17, tzinfo=timezone.utc)):
        user_repo.upsert_cgm_session("u-multi", [
            {"ts": (day + timedelta(minutes=t)).isoformat(), "value": v, "unit": "mmol/L"}
            for t, v in zip(ts, cgm)])
        _seed_predicted(user_repo, db_session_factory, "u-multi", "edes-ogtt4",
                        {"timestamps_min": ts, "values": [v + 0.1 for v in cgm], "unit": "mmol/L"},
                        t0=day)
        _seed_predicted(user_repo, db_session_factory, "u-multi", "edes-ogtt3",
                        {"timestamps_min": ts, "values": [6.0] * len(ts), "unit": "mmol/L"},
                        t0=day)
    result = run_tournament_scoring(user_repo, "u-multi", min_points=3)
    assert result["scored"] is True
    assert result["terms"][0]["n_days"] == 2
    tour = user_repo.get_tournament("u-multi", predicted_term=GLU)
    by = {s_["method"]: s_ for s_ in tour["standings"]}
    assert by["edes-ogtt4"]["rank"] == 1
    assert by["edes-ogtt4"]["metrics"]["n_points"] == 10
    assert by["edes-ogtt4"]["metrics"]["n_days"] == 2


# ── prediction_vs_measured overlay: group by CALENDAR DAY ──────────────────────

def test_prediction_vs_measured_groups_by_calendar_day(user_repo, db_session_factory):
    """The user overlay groups a service's meal-episode forecasts by CALENDAR DAY: two meals on
    one day collapse to ONE `available_days` entry and return TWO predicted_segments laid on the
    day clock (minutes since midnight), over the day's one measured stream; a third meal the next
    day is a second available day. Default day = the most recent."""
    with db_session_factory() as s:
        seed_app_user(s, "u-day")
        _term(s, GLU, "SCALAR")
        s.commit()
    day_a = datetime(2026, 6, 16, tzinfo=timezone.utc)
    day_b = datetime(2026, 6, 17, tzinfo=timezone.utc)
    ts = [0.0, 30.0, 60.0]
    # Two meal episodes on day A (08:00, 14:00) + one on day B (08:00), same service — three runs.
    episodes = [
        (day_a + timedelta(hours=8), [5.0, 6.0, 5.5]),
        (day_a + timedelta(hours=14), [5.2, 6.4, 5.8]),
        (day_b + timedelta(hours=8), [4.9, 6.1, 5.6]),
    ]
    for t0, vals in episodes:
        _seed_predicted(user_repo, db_session_factory, "u-day", "edes-ogtt4",
                        {"timestamps_min": ts, "values": vals, "unit": "mmol/L"}, t0=t0)
    # A measured CGM stream over each episode window (so both days have a measured ground truth).
    user_repo.upsert_cgm_session("u-day", [
        {"ts": (t0 + timedelta(minutes=m)).isoformat(), "value": 5.5, "unit": "mmol/L"}
        for t0, _vals in episodes for m in ts
    ])

    # Default day = most recent (day B) → one episode, on the day clock (08:00 = 480 min).
    ov = prediction_vs_measured(user_repo, "u-day", GLU, "edes-ogtt4")
    assert ov["status"] == "ok"
    assert ov["available_days"] == ["2026-06-16", "2026-06-17"]   # one entry per DATE, not episode
    assert ov["day_iso"] == "2026-06-17"
    assert ov["unit"] == "mmol/L"
    assert len(ov["predicted_segments"]) == 1
    b0 = ov["predicted_segments"][0]
    assert b0["timestamps_min"] == [480.0, 510.0, 540.0]   # EVERY point offset to the day clock
    assert b0["values"] == [4.9, 6.1, 5.6]
    assert b0["t0_iso"] and b0["source_run_id"]             # provenance carried through per segment

    # Day A groups the TWO meal episodes onto one chart, each at its real time of day.
    ov_a = prediction_vs_measured(user_repo, "u-day", GLU, "edes-ogtt4", day_iso="2026-06-16")
    assert ov_a["status"] == "ok"
    assert ov_a["day_iso"] == "2026-06-16"
    assert ov_a["unit"] == "mmol/L"
    segs = ov_a["predicted_segments"]
    assert len(segs) == 2
    # Every point of every segment is offset onto the day clock (08:00 → 480, 14:00 → 840).
    assert [sg["timestamps_min"] for sg in segs] == [[480.0, 510.0, 540.0], [840.0, 870.0, 900.0]]
    assert [sg["values"] for sg in segs] == [[5.0, 6.0, 5.5], [5.2, 6.4, 5.8]]
    assert all(sg["t0_iso"] and sg["source_run_id"] for sg in segs)
    # Measured is the whole day on the same day clock; the flat predicted is the two episodes.
    assert ov_a["measured"]["values"]
    assert min(ov_a["measured"]["timestamps_min"]) >= 0.0
    assert len(ov_a["predicted"]["values"]) == 6                        # 2 episodes × 3 points


def test_prediction_vs_measured_no_prediction_when_absent(user_repo, db_session_factory):
    """A method with no predicted stream returns no_prediction with empty available_days."""
    with db_session_factory() as s:
        seed_app_user(s, "u-none")
        _term(s, GLU, "SCALAR")
        s.commit()
    ov = prediction_vs_measured(user_repo, "u-none", GLU, "edes-ogtt4")
    assert ov["status"] == "no_prediction"
    assert ov["available_days"] == []


def test_prediction_vs_measured_no_measured_for_that_day(user_repo, db_session_factory):
    """Predictions exist for a day but the user recorded NO measured stream that day → no_measured,
    with available_days + day_iso still populated so the UI can still offer the day picker."""
    with db_session_factory() as s:
        seed_app_user(s, "u-nomeas")
        _term(s, GLU, "SCALAR")
        s.commit()
    _seed_predicted(user_repo, db_session_factory, "u-nomeas", "edes-ogtt4",
                    {"timestamps_min": [0.0, 30.0], "values": [5.0, 6.0], "unit": "mmol/L"},
                    t0=datetime(2026, 6, 16, 8, tzinfo=timezone.utc))
    ov = prediction_vs_measured(user_repo, "u-nomeas", GLU, "edes-ogtt4")
    assert ov["status"] == "no_measured"
    assert ov["available_days"] == ["2026-06-16"]
    assert ov["day_iso"] == "2026-06-16"
