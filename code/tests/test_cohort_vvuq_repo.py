"""
Repository tests for the ADMIN cohort-wide VVUQ accuracy aggregation —
ManagementRepository.cohort_comparable_terms / cohort_leaderboard / cohort_patient_detail.
SQLite in-memory via management_repo. Aggregates the existing per-user SCORED `prediction`
rows across patients, per comparable output term. Same-term model: a forecast lives on the
measured value term, so predicted_term == measured_term (no ESTIMATES relation).
"""
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from shared.orm_models import (
    AppUser, DataType, Ontology, OntologySystem, Prediction, Term,
)
from tests.conftest import (
    seed_data_type, seed_ontology, seed_ontology_system, seed_app_user,
    seed_value_term,
)

_VALUE_TYPES = {"SCALAR", "TIME_SERIES", "CATEGORICAL", "BOOLEAN"}

T0 = datetime(2026, 6, 16, 8, 0, 0, tzinfo=timezone.utc)
GLU = "14749-6"       # same-term: a forecast lives on the measured glucose term
INS = "20448-7"

# Interior-point series so evaluator.align scores all points (no boundary ambiguity).
_PRED = {"timestamps_min": [0, 30, 60, 90, 120], "values": [5.0, 5.5, 6.0, 5.7, 5.4], "unit": "mmol/L"}
_MEAS = {"timestamps_min": [10, 60, 110], "values": [5.1, 6.1, 5.5], "unit": "mmol/L"}


def _term(s, code, data_type_name, term_class="OBSERVABLE", unit="mmol/L"):
    t = s.query(Term).filter_by(code=code).first()
    if t is not None:
        return t
    dt = s.query(DataType).filter_by(name=data_type_name).first() or seed_data_type(s, data_type_name)
    ont = s.query(Ontology).filter_by(name="Canonical Ontology").first() or seed_ontology(s)
    sys_ = (s.query(OntologySystem).filter_by(name="HDT").first()
            or seed_ontology_system(s, ont.id, "HDT", "1.0.0"))
    t = Term(id=uuid.uuid4(), system_id=sys_.id, code=code,
             display_name=code, term_class=term_class,
             attributes={"unit": unit} if unit else None)
    s.add(t); s.flush()
    if (data_type_name or "").upper() in _VALUE_TYPES:
        seed_value_term(s, t.id, dt.id)
    return t


def _scored(s, user, method, *, rank, rmse, trid, term=GLU, minutes=0,
            margin=None, with_series=True, drop_rmse=False, time_deleted=None):
    """Insert a SCORED prediction row (same-term: measured == predicted). `time_deleted` set →
    a SUPERSEDED (historical) row; None → the LIVE verdict (one-live-per-(user,term,method))."""
    score = {"rmse": rmse, "margin_of_error": margin if margin is not None else round(rmse * 0.5, 4),
             "mae": round(rmse * 0.9, 4), "mard_pct": 10.0, "coverage_ratio": 1.0,
             "n_points": 3, "window_start_min": 0.0, "window_end_min": 120.0,
             "predicted_term_code": term, "measured_term_code": term}
    if drop_rmse:
        score.pop("rmse")
    p = Prediction(
        id=uuid.uuid4(), user_id=user.id, method=method, predicted_term_code=term,
        measured_term_code=term, day_iso="2026-06-16",
        predicted_series=dict(_PRED) if with_series else {},
        measured_series=dict(_MEAS) if with_series else {},
        score=score, tournament_run_id=trid, rank=rank, is_hypothetical=False,
        grouped_at=T0 + timedelta(minutes=minutes), time_deleted=time_deleted,
    )
    s.add(p); s.flush()
    return p


# ── cohort_comparable_terms ──────────────────────────────────────────────────

def test_comparable_terms_lists_every_scored_term(management_repo, db_session_factory):
    """Same-term model: every scored predicted term is comparable (its measured baseline is
    the term itself — a scored row only exists when scoring found a measured overlap). Both
    glucose and insulin surface, each with measured_term == predicted_term."""
    with db_session_factory() as s:
        u = seed_app_user(s, "user-001")
        _term(s, GLU, "SCALAR"); _term(s, INS, "SCALAR", unit="mU/L")
        trid = uuid.uuid4()
        _scored(s, u, "edes-cgm", rank=1, rmse=0.5, trid=trid)
        _scored(s, u, "baseline", rank=2, rmse=0.9, trid=trid)
        _scored(s, u, "edes-cgm", rank=1, rmse=0.3, trid=trid, term=INS)
        s.commit()
    terms = management_repo.cohort_comparable_terms()
    codes = {t["predicted_term"] for t in terms}
    assert GLU in codes and INS in codes
    g = next(t for t in terms if t["predicted_term"] == GLU)
    assert g["measured_term"] == GLU                    # same-term
    assert sorted(g["methods"]) == ["baseline", "edes-cgm"]
    assert g["n_patients"] == 1


def test_comparable_terms_single_method_included(management_repo, db_session_factory):
    # A CGM-only cohort is single-method (baseline can't calibrate on CGM-only data); its
    # glucose term must still surface — the cohort accuracy of the one model is the point.
    with db_session_factory() as s:
        _term(s, GLU, "SCALAR")
        for ext in ("user-002", "user-003"):
            u = seed_app_user(s, ext)
            _scored(s, u, "edes-cgm", rank=1, rmse=0.5, trid=uuid.uuid4())
        s.commit()
    terms = management_repo.cohort_comparable_terms()
    g = next((t for t in terms if t["predicted_term"] == GLU), None)
    assert g is not None
    assert g["methods"] == ["edes-cgm"]
    assert g["n_patients"] == 2


# ── cohort_leaderboard: win-rate ─────────────────────────────────────────────

def test_leaderboard_win_rate_and_n_patients(management_repo, db_session_factory):
    with db_session_factory() as s:
        _term(s, GLU, "SCALAR")
        for ext in ("user-001", "user-002"):
            u = seed_app_user(s, ext)
            trid = uuid.uuid4()
            _scored(s, u, "edes-cgm", rank=1, rmse=0.5, trid=trid)
            _scored(s, u, "baseline", rank=2, rmse=0.9, trid=trid)
        s.commit()
    res = management_repo.cohort_leaderboard(GLU)
    assert res["n_patients"] == 2
    lb = {row["method"]: row for row in res["leaderboard"]}
    assert lb["edes-cgm"]["win_rate"] == 1.0 and lb["edes-cgm"]["wins"] == 2
    assert lb["baseline"]["win_rate"] == 0.0
    assert lb["edes-cgm"]["n_patients"] == 2
    assert res["leaderboard"][0]["method"] == "edes-cgm"
    assert len(res["patients"]) == 2
    assert "series" not in res["patients"][0]["methods"][0]


def test_leaderboard_mixed_winners_tiebreak_by_rmse_mean(management_repo, db_session_factory):
    with db_session_factory() as s:
        _term(s, GLU, "SCALAR")
        u1 = seed_app_user(s, "user-001"); t1 = uuid.uuid4()
        _scored(s, u1, "ogtt3", rank=1, rmse=0.40, trid=t1)
        _scored(s, u1, "ogtt4", rank=2, rmse=0.80, trid=t1)
        u2 = seed_app_user(s, "user-002"); t2 = uuid.uuid4()
        _scored(s, u2, "ogtt3", rank=2, rmse=0.90, trid=t2)
        _scored(s, u2, "ogtt4", rank=1, rmse=0.50, trid=t2)
        s.commit()
    res = management_repo.cohort_leaderboard(GLU)
    lb = {row["method"]: row for row in res["leaderboard"]}
    assert lb["ogtt3"]["win_rate"] == 0.5 and lb["ogtt4"]["win_rate"] == 0.5
    # Tie on win-rate → equal mean RMSE (both 0.65) → alphabetical final tiebreak.
    assert res["leaderboard"][0]["method"] == "ogtt3"


def test_leaderboard_uses_latest_run_only(management_repo, db_session_factory):
    """The old run's rows are superseded (time_deleted set); the cohort reader sees only the
    live latest run — one live row per (user, term, method)."""
    superseded_at = T0 + timedelta(minutes=100)
    with db_session_factory() as s:
        _term(s, GLU, "SCALAR")
        u = seed_app_user(s, "user-001")
        old = uuid.uuid4()
        _scored(s, u, "edes-cgm", rank=2, rmse=2.0, trid=old, minutes=0, time_deleted=superseded_at)
        _scored(s, u, "baseline", rank=1, rmse=0.4, trid=old, minutes=0, time_deleted=superseded_at)
        new = uuid.uuid4()
        _scored(s, u, "edes-cgm", rank=1, rmse=0.3, trid=new, minutes=100)
        _scored(s, u, "baseline", rank=2, rmse=0.7, trid=new, minutes=100)
        s.commit()
    res = management_repo.cohort_leaderboard(GLU)
    lb = {row["method"]: row for row in res["leaderboard"]}
    assert lb["edes-cgm"]["win_rate"] == 1.0
    assert lb["edes-cgm"]["rmse_mean"] == 0.3


def test_hypothetical_rows_ignored(management_repo, db_session_factory):
    with db_session_factory() as s:
        _term(s, GLU, "SCALAR")
        u = seed_app_user(s, "user-001"); trid = uuid.uuid4()
        _scored(s, u, "edes-cgm", rank=1, rmse=0.5, trid=trid)
        _scored(s, u, "baseline", rank=2, rmse=0.9, trid=trid)
        hyp = Prediction(id=uuid.uuid4(), user_id=u.id, method="edes-cgm",
                         predicted_term_code=GLU, measured_term_code=GLU,
                         predicted_series=dict(_PRED), measured_series=dict(_MEAS),
                         score={"rmse": 0.01}, tournament_run_id=uuid.uuid4(), rank=1,
                         is_hypothetical=True, grouped_at=T0 + timedelta(minutes=200))
        s.add(hyp); s.commit()
    res = management_repo.cohort_leaderboard(GLU)
    lb = {row["method"]: row for row in res["leaderboard"]}
    assert lb["edes-cgm"]["rmse_mean"] == 0.5   # the hypothetical 0.01 is excluded


def test_missing_rmse_key_does_not_crash(management_repo, db_session_factory):
    with db_session_factory() as s:
        _term(s, GLU, "SCALAR")
        u = seed_app_user(s, "user-001"); trid = uuid.uuid4()
        _scored(s, u, "edes-cgm", rank=1, rmse=0.5, trid=trid, drop_rmse=True)
        _scored(s, u, "baseline", rank=2, rmse=0.9, trid=trid)
        s.commit()
    res = management_repo.cohort_leaderboard(GLU)
    lb = {row["method"]: row for row in res["leaderboard"]}
    assert lb["edes-cgm"]["rmse_mean"] is None
    assert lb["edes-cgm"]["win_rate"] == 1.0


def test_pooled_residuals_pool_across_patients(management_repo, db_session_factory):
    with db_session_factory() as s:
        _term(s, GLU, "SCALAR")
        for ext in ("user-001", "user-002"):
            u = seed_app_user(s, ext); trid = uuid.uuid4()
            _scored(s, u, "edes-cgm", rank=1, rmse=0.5, trid=trid)
        s.commit()
    res = management_repo.cohort_leaderboard(GLU, min_points=1)
    cgm = next(r for r in res["leaderboard"] if r["method"] == "edes-cgm")
    assert cgm["pooled_points"] == 6
    assert cgm["pooled_rmse"] is not None


# ── cohort_patient_detail ────────────────────────────────────────────────────

def test_patient_detail_returns_standings_and_series(management_repo, db_session_factory):
    with db_session_factory() as s:
        _term(s, GLU, "SCALAR")
        u = seed_app_user(s, "user-001"); trid = uuid.uuid4()
        _scored(s, u, "edes-cgm", rank=1, rmse=0.5, trid=trid)
        _scored(s, u, "baseline", rank=2, rmse=0.9, trid=trid)
        s.commit()
    det = management_repo.cohort_patient_detail(GLU, "user-001")
    assert det["winner"] == "edes-cgm"
    assert [st["method"] for st in det["standings"]] == ["edes-cgm", "baseline"]
    assert det["standings"][0]["accumulated_error"] == 0.5
    sbm = det["series_by_method"]
    assert sbm["edes-cgm"]["predicted"]["values"] == _PRED["values"]
    assert sbm["edes-cgm"]["measured"]["values"] == _MEAS["values"]


def test_patient_detail_unknown_user_empty(management_repo, db_session_factory):
    with db_session_factory() as s:
        _term(s, GLU, "SCALAR")
        s.commit()
    det = management_repo.cohort_patient_detail(GLU, "nobody")
    assert det["standings"] == [] and det["series_by_method"] == {}
