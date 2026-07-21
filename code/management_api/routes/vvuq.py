"""Admin cohort-wide VVUQ accuracy — combined predictor-tournament performance across
all patients, per comparable output term. Read-only aggregation over the existing scored
`prediction` rows (computed in management_data_manager); mirrors the management.api RPC
bridge used by /stats and /executable-run-stats."""
from fastapi import APIRouter

import management_api.messaging_bridge as _bridge

router = APIRouter()


@router.get("/vvuq/cohort/terms")
def cohort_terms():
    """Comparable output terms (predicted ↔ measured SAME_AS) with ≥2 competing methods."""
    return _bridge._mgmt_request("cohort_comparable_terms", {})


@router.get("/vvuq/cohort/leaderboard")
def cohort_leaderboard(term: str, min_points: int = 3):
    """Per-method cohort leaderboard for one term: win-rate + per-patient RMSE distribution
    + pooled residual figure, plus compact per-patient summary rows (no series)."""
    return _bridge._mgmt_request("cohort_leaderboard",
                                 {"predicted_term_code": term, "min_points": min_points})


@router.get("/vvuq/cohort/patient")
def cohort_patient(term: str, user_id: str):
    """One patient's standings for a term + frozen predicted/measured series per method
    (the drill-down overlay feed)."""
    return _bridge._mgmt_request("cohort_patient_detail",
                                 {"predicted_term_code": term, "user_id": user_id})
