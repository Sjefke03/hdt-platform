import uuid
from typing import Optional
from fastapi import APIRouter

import user_api.state as _state
from user_api.routes.schemas import (
    EnrollBody, DataSubmitBody, ObservationGroupBody, ProfileCreateBody,
    ProfileUpdateBody, UnenrollBody, FoodLogBody, DeleteDataBody, CgmBatchBody,
    NotifiableToggleBody,
)

router = APIRouter()


@router.post("/user/enroll")
def post_enroll(body: EnrollBody):
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("enroll", {
            "user_id": body.user_id, "service_id": body.service_id,
            "trigger_codes": body.trigger_codes,
            "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.get("/users")
def list_users():
    """All registered users (id + display name) for the UI user-switcher."""
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("list_users", {
            "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.get("/user/enrollments")
def get_enrollments(user_id: str = "user-001"):
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("get_enrollments", {
            "user_id": user_id, "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.delete("/user/enrollment")
def delete_enrollment(user_id: str = "user-001", service_id: str = ""):
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("unenroll", {
            "user_id": user_id, "service_id": service_id, "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.get("/service/{service_id}/dashboards")
def get_service_dashboards(service_id: str):
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("get_service_dashboards", {
            "service_id": service_id, "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.get("/service/{service_id}/terms")
def get_service_terms(service_id: str):
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("get_service_terms", {
            "service_id": service_id, "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.get("/user/params")
def get_params(user_id: str = "user-001", executable_id: str = ""):
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("get_params", {
            "user_id": user_id, "executable_id": executable_id, "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.get("/user/runs")
def get_user_runs(user_id: str = "user-001"):
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("get_runs", {
            "user_id": user_id, "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.get("/user/runs/{run_id}")
def get_run_by_id(run_id: str, user_id: str = "user-001"):
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("get_run", {
            "user_id": user_id, "run_id": run_id, "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.post("/user/data")
def post_user_data(body: DataSubmitBody):
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("submit_data", {
            "user_id": body.user_id,
            "loinc_code": body.loinc_code,
            "entries": [{"unit": body.unit, **e} for e in body.entries],
            "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.post("/user/observation-group")
def post_observation_group(body: ObservationGroupBody):
    """Atomically post a complete panel group (e.g. an OGTT) in one call: validates
    the batch against the panel rule (rejected if a required member is missing), writes
    its member scalar draws as one COMPLETE group, and fires EDES estimation once."""
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("submit_observation_group", {
            "user_id": body.user_id,
            "panel_term_code": body.panel_term_code,
            "group_type": body.group_type,
            "members": body.members,
            "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.get("/user/observation-group/latest")
def get_latest_observation_group(user_id: str = "user-001", group_type: str = "OGTT"):
    """Reconstructed series of the user's most recent group (default OGTT) — used to
    pre-fill the calibration what-if editor with the last real test."""
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("get_latest_group", {
            "user_id": user_id, "group_type": group_type, "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.get("/user/data")
def get_user_data(user_id: str = "user-001", loinc_code: str = None, limit: int = 20):
    loinc_codes = [loinc_code] if loinc_code else None
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("get_data", {
            "user_id": user_id, "loinc_codes": loinc_codes,
            "limit": limit, "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.get("/user/data/{loinc_code}")
def get_user_data_by_loinc(loinc_code: str, user_id: str = "user-001", limit: int = 20):
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("get_data", {
            "user_id": user_id, "loinc_codes": [loinc_code],
            "limit": limit, "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.delete("/user/data")
def delete_user_data(body: DeleteDataBody):
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("delete_data", {
            "user_id": body.user_id,
            "loinc_code": body.loinc_code,
            "before_ts": body.before_ts,
            "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.post("/user/profile")
def post_user_profile(body: ProfileCreateBody):
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("create_profile", {
            "user_id": body.user_id,
            "display_name": body.display_name,
            "date_of_birth": body.date_of_birth,
            "biological_sex": body.biological_sex,
            "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.get("/user/profile")
def get_user_profile(user_id: str = "user-001"):
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("get_profile", {
            "user_id": user_id, "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.put("/user/profile")
def put_user_profile(body: ProfileUpdateBody):
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("update_profile", {
            "user_id": body.user_id,
            "display_name": body.display_name,
            "date_of_birth": body.date_of_birth,
            "biological_sex": body.biological_sex,
            "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.post("/user/foodlog")
def post_foodlog(body: FoodLogBody):
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("submit_foodlog", {
            "user_id": body.user_id,
            "name": body.name,
            "grams": body.grams,
            "meal_type": body.meal_type,
            "meal_time": body.meal_time,
            "recorded_at": body.recorded_at,
            "dose_term_code": body.dose_term_code,
            "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.get("/user/foodlogs")
def get_foodlogs(user_id: str = "user-001", limit: int = 50):
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("get_foodlogs", {
            "user_id": user_id, "limit": limit, "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.get("/user/nudges")
def get_nudges(user_id: str = "user-001", limit: int = 50):
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("get_nudges", {
            "user_id": user_id, "limit": limit, "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.get("/user/notifiables")
def get_notifiables(user_id: str = "user-001", service_id: Optional[str] = None):
    """The notifiable catalog with this user's effective opt-in flag. When `service_id`
    (a service slug) is given, only that service's notifications are returned."""
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("get_notifiables", {
            "user_id": user_id, "service_id": service_id, "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.put("/user/notifiable")
def put_notifiable(body: NotifiableToggleBody):
    """Opt a user in/out of one notifiable."""
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("set_notifiable", {
            "user_id": body.user_id,
            "notifiable_id": body.notifiable_id,
            "enabled": body.enabled,
            "correlation_id": corr_id,
        }),
        corr_id,
    )


# ── VVUQ predictor tournament ─────────────────────────────────────────────

@router.post("/user/cgm-batch")
def post_cgm_batch(body: CgmBatchBody):
    """Ingest a batch of real CGM samples (the ground truth) and (re)score the
    tournament of EDES methods against them."""
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("submit_cgm_batch", {
            "user_id": body.user_id,
            "cgm_term_code": body.cgm_term_code,
            "samples": body.samples,
            "session_window_min": body.session_window_min,
            "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.get("/user/prediction-terms")
def get_prediction_terms(user_id: str = "user-001"):
    """Ontology-discovered verifiable predicted terms (a predicted observable with a
    measured SAME_AS baseline the user records) — drives the generic term explorer."""
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("get_prediction_terms", {
            "user_id": user_id, "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.get("/user/prediction-tournament")
def get_prediction_tournament(user_id: str = "user-001", term: str = None):
    """Latest standings for a predicted term (default: any): which method predicts the
    patient's measured baseline best, ranked, each with its margin of error."""
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("get_prediction_tournament", {
            "user_id": user_id, "term": term, "correlation_id": corr_id,
        }),
        corr_id,
    )


@router.get("/user/prediction-vs-measured")
def get_prediction_vs_measured(user_id: str = "user-001", term: str = "", method: str = "",
                               day: str = None, mode: str = "absolute"):
    """One (predicted term, method, day)'s series overlaid on the measured ground truth,
    with per-point error and the score — generic over the observable. `day` selects which
    day (default: most recent); the response lists `available_days`."""
    corr_id = str(uuid.uuid4())
    return _state._sync(
        lambda: _state._service_instance.produce_user_api_request("get_prediction_vs_measured", {
            "user_id": user_id, "term": term, "method": method, "day": day, "mode": mode,
            "correlation_id": corr_id,
        }),
        corr_id,
    )
