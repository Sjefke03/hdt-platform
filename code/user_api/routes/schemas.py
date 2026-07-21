from pydantic import BaseModel
from typing import Any, Dict, List, Optional


class EnrollBody(BaseModel):
    user_id: str
    service_id: str
    trigger_codes: List[str] = []


class DataSubmitBody(BaseModel):
    # Ungrouped telemetry. A bounded panel (OGTT) is posted atomically via
    # /user/observation-group; a CGM stream groups via /user/cgm-batch.
    user_id: str = "user-001"
    loinc_code: str
    # Client-supplied unit is optional: the platform resolves the observable's canonical
    # unit from the term (unit_term-backed) on write, so a caller need not declare one.
    unit: Optional[str] = None
    entries: List[Dict[str, Any]]


class ObservationGroupBody(BaseModel):
    """Batch submission of a complete (or partial) panel group, e.g. an OGTT.

    members: [{loinc_code, value, unit?, recorded_at?, t_min?, metadata?}, ...]
    """
    user_id: str = "user-001"
    panel_term_code: str
    group_type: str = "OGTT"
    members: List[Dict[str, Any]]


class ProfileCreateBody(BaseModel):
    user_id: str = "user-001"
    display_name: Optional[str] = None
    date_of_birth: Optional[str] = None
    biological_sex: Optional[str] = None


class ProfileUpdateBody(BaseModel):
    user_id: str = "user-001"
    display_name: Optional[str] = None
    date_of_birth: Optional[str] = None
    biological_sex: Optional[str] = None


class UnenrollBody(BaseModel):
    user_id: str = "user-001"
    service_id: str


class FoodLogBody(BaseModel):
    user_id: str = "user-001"
    name: str = ""
    grams: float
    meal_type: str = ""
    meal_time: str = ""
    recorded_at: Optional[str] = None
    # Optional model-intake term a logged meal feeds (e.g. a meal-dose term). When
    # set, the grams are also recorded under it and any model listening on it runs.
    dose_term_code: Optional[str] = None


class DeleteDataBody(BaseModel):
    user_id: str = "user-001"
    loinc_code: Optional[str] = None
    before_ts: Optional[str] = None


class NotifiableToggleBody(BaseModel):
    """A user's opt-in/out for one notifiable (notification preference)."""
    user_id: str = "user-001"
    notifiable_id: str
    enabled: bool


class CgmBatchBody(BaseModel):
    """A batch of real CGM samples (the VVUQ ground truth). Ingesting a batch groups
    them into a CGM_SESSION and (re)scores the predictor tournament.

    samples: [{ts|recorded_at, value, unit?}, ...]
    """
    user_id: str = "user-001"
    cgm_term_code: str = "14749-6"
    samples: List[Dict[str, Any]]
    session_window_min: int = 240
