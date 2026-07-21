"""
Tests for user_data_manager/service.py — UserDataManagerService.
PostgreSQL DB replaced with MagicMock. Tests cover handle_user_api_request dispatch
and orchestrator workflow completion handling.
"""
import pytest
from unittest.mock import MagicMock
import user_data_manager.service as svc_mod
from user_data_manager.service import UserDataManagerService
from user_data_manager.logic import wrap_output_value as _wrap_output_value


@pytest.fixture(autouse=True)
def reset_pending():
    svc_mod._pending_workflows.clear()
    yield
    svc_mod._pending_workflows.clear()


@pytest.fixture
def svc(mocker):
    mock_db = MagicMock()
    mocker.patch.object(svc_mod, "_db", mock_db)
    s = UserDataManagerService(host="localhost")
    mocker.patch.object(s, "_publish")
    return s, mock_db


def _call(svc, message, payload=None):
    svc.handle_user_api_request({"message": message, "payload": payload or {}})


def _api_responses(svc):
    return [c[0][1] for c in svc._publish.call_args_list
            if c[0][0] == "user.api.response"]


# ── create_profile ────────────────────────────────────────────────────────────

def test_create_profile(svc):
    s, db = svc
    db.create_user_profile.return_value = {"user_id": "user-001", "display_name": "Alice"}
    _call(s, "create_profile", {
        "user_id": "user-001",
        "display_name": "Alice",
        "correlation_id": "c1",
    })
    db.create_user_profile.assert_called_once_with("user-001", "Alice", None, None)
    [resp] = _api_responses(s)
    assert resp["payload"]["profile"]["display_name"] == "Alice"


# ── get_profile ───────────────────────────────────────────────────────────────

def test_get_profile_found(svc):
    s, db = svc
    db.get_user_profile.return_value = {"user_id": "user-001"}
    _call(s, "get_profile", {"user_id": "user-001", "correlation_id": "c2"})
    db.get_user_profile.assert_called_once_with("user-001")
    [resp] = _api_responses(s)
    assert resp["payload"]["status"] == "ok"


def test_get_profile_not_found(svc):
    s, db = svc
    db.get_user_profile.return_value = None
    _call(s, "get_profile", {"user_id": "user-001", "correlation_id": "c3"})
    [resp] = _api_responses(s)
    assert resp["payload"]["status"] == "not_found"


# ── enroll ────────────────────────────────────────────────────────────────────

def test_enroll(svc):
    s, db = svc
    db.enroll_model.return_value = {"enrolled": True}
    _call(s, "enroll", {
        "user_id": "user-001",
        "service_id": "cardiorespiratory",
        "trigger_codes": [],
        "correlation_id": "c4",
    })
    db.enroll_model.assert_called_once_with("user-001", "cardiorespiratory", [])
    [resp] = _api_responses(s)
    assert resp["payload"]["status"] == "ok"


def test_enroll_db_error(svc):
    s, db = svc
    db.enroll_model.side_effect = ValueError("Already enrolled")
    _call(s, "enroll", {"user_id": "user-001", "service_id": "x", "correlation_id": "c5"})
    [resp] = _api_responses(s)
    assert "Already enrolled" in resp["payload"]["error"]


# ── get_enrollments ───────────────────────────────────────────────────────────

def test_get_enrollments(svc):
    s, db = svc
    db.get_enrollments.return_value = [{"service_id": "cardio"}]
    _call(s, "get_enrollments", {"user_id": "user-001", "correlation_id": "c6"})
    db.get_enrollments.assert_called_once_with("user-001")
    [resp] = _api_responses(s)
    assert resp["payload"]["enrollments"][0]["service_id"] == "cardio"


# ── list_users ────────────────────────────────────────────────────────────────

def test_list_users(svc):
    s, db = svc
    db.list_users.return_value = [
        {"user_id": "user-001", "display_name": "Tournament Demo"},
        {"user_id": "user-002", "display_name": "CGMacros-023 (T2D, A1c 8.2%)"},
    ]
    _call(s, "list_users", {"correlation_id": "cu1"})
    db.list_users.assert_called_once_with()
    [resp] = _api_responses(s)
    assert resp["message"] == "users"
    assert [u["user_id"] for u in resp["payload"]["users"]] == ["user-001", "user-002"]


# ── submit_data ───────────────────────────────────────────────────────────────

def test_submit_data_calls_save_telemetry(svc, mocker):
    s, db = svc
    mocker.patch("user_data_manager.handlers.maybe_trigger_auto_simulation", return_value={})
    mocker.patch("user_data_manager.handlers.maybe_trigger_sequence_predictors",
                 return_value={"triggered": False})
    mocker.patch("user_data_manager.handlers.settle_on_measurement", return_value={"scored": False})
    _call(s, "submit_data", {
        "user_id": "user-001",
        "loinc_code": "8867-4",
        "entries": [{"value": 72, "unit": "bpm", "recorded_at": None}],
        "correlation_id": "c7",
    })
    db.save_telemetry.assert_called_once()
    call_kwargs = db.save_telemetry.call_args
    assert call_kwargs[1]["loinc_code"] == "8867-4"
    assert call_kwargs[1]["value"] == 72.0


# ── get_data ──────────────────────────────────────────────────────────────────

def test_get_data(svc):
    s, db = svc
    db.get_recent_telemetry.return_value = [{"value": 5.5}]
    _call(s, "get_data", {
        "user_id": "user-001",
        "loinc_codes": ["14749-6"],
        "limit": 10,
        "correlation_id": "c8",
    })
    db.get_recent_telemetry.assert_called_once_with("user-001", ["14749-6"], 10)
    [resp] = _api_responses(s)
    assert resp["payload"]["rows"][0]["value"] == 5.5


# ── submit_data → cumulative accumulator (VVUQ) ─────────────────────────────────

def test_submit_data_fires_sequence_predictors_generically(svc, mocker):
    s, db = svc
    mocker.patch("user_data_manager.handlers.maybe_trigger_auto_simulation", return_value={})
    mocker.patch("user_data_manager.handlers.settle_on_measurement", return_value={"scored": False})
    pred = mocker.patch("user_data_manager.handlers.maybe_trigger_sequence_predictors",
                        return_value={"triggered": True})
    _call(s, "submit_data", {
        "user_id": "user-001", "loinc_code": "HDT-EDES-MEAL-DOSE", "unit": "g",
        "entries": [{"value": 75.0}], "correlation_id": "cd1",
    })
    # De-hardcoded: the ingest path calls the trigger for the observation's term (no MEAL_DOSE
    # literal); whether anything fires is decided structurally inside (DERIVED_FROM).
    pred.assert_called_once()
    assert pred.call_args[0][4] == "HDT-EDES-MEAL-DOSE"   # source term passed through


def test_submit_data_non_derived_term_surfaces_no_predictors(svc, mocker):
    s, db = svc
    mocker.patch("user_data_manager.handlers.maybe_trigger_auto_simulation", return_value={})
    mocker.patch("user_data_manager.handlers.settle_on_measurement", return_value={"scored": False})
    # A term nothing is DERIVED_FROM → the trigger reports not-triggered; the handler surfaces
    # no "predictors" result (body weight never accumulates a sequence). The gating now lives
    # structurally inside the trigger, not in a MEAL_DOSE literal at the call site.
    pred = mocker.patch("user_data_manager.handlers.maybe_trigger_sequence_predictors",
                        return_value={"triggered": False, "trigger_reason": "no_sequence_predictor"})
    _call(s, "submit_data", {
        "user_id": "user-001", "loinc_code": "29463-7", "unit": "kg",
        "entries": [{"value": 80.0}], "correlation_id": "cd2",
    })
    pred.assert_called_once()
    assert pred.call_args[0][4] == "29463-7"   # called generically for the observed term
    resp = _api_responses(s)[0]["payload"]
    assert "predictors" not in resp            # not-triggered → not surfaced


def test_submit_data_settles_measured_term(svc, mocker):
    """Measurement edge: the ingest path settles the observation's OWN term (point-by-point
    upload → VVUQ), scoped to that loinc_code — no CGM/batch coupling."""
    s, db = svc
    mocker.patch("user_data_manager.handlers.maybe_trigger_auto_simulation", return_value={})
    mocker.patch("user_data_manager.handlers.maybe_trigger_sequence_predictors",
                 return_value={"triggered": False})
    settle = mocker.patch("user_data_manager.handlers.settle_on_measurement",
                          return_value={"scored": False})
    _call(s, "submit_data", {
        "user_id": "user-001", "loinc_code": "14749-6", "unit": "mmol/L",
        "entries": [{"value": 5.4}], "correlation_id": "cd3",
    })
    settle.assert_called_once()
    assert settle.call_args[0][2] == "14749-6"   # scoped to the measured term


def test_submit_cgm_batch_settles_batch_term(svc, mocker):
    """CGM batch settles ITS OWN term, not a glucose-assuming full recompute (de-hardcoded)."""
    s, db = svc
    settle = mocker.patch("user_data_manager.handlers.settle_on_measurement",
                          return_value={"scored": True})
    _call(s, "submit_cgm_batch", {
        "user_id": "user-001", "cgm_term_code": "14749-6",
        "samples": [{"ts": "2026-06-16T08:00:00+00:00", "value": 5.4, "unit": "mmol/L"}],
        "correlation_id": "cb1",
    })
    settle.assert_called_once()
    assert settle.call_args[0][2] == "14749-6"   # scoped to the batch's term


# ── submit_foodlog ────────────────────────────────────────────────────────────

def test_submit_foodlog(svc, mocker):
    s, db = svc
    mocker.patch("user_data_manager.handlers.maybe_trigger_auto_simulation", return_value={})
    _call(s, "submit_foodlog", {
        "user_id": "user-001",
        "name": "Apple",
        "grams": 150.0,
        "meal_type": "snack",
        "meal_time": "2026-05-30T12:00:00Z",
        "dose_term_code": "HDT-EDES-MEAL-DOSE",  # the model-intake term, supplied by config
        "correlation_id": "c9",
    })
    # With a configured dose term, a food log writes two rows: the generic
    # HDT-FOOD-LOG history entry and the configured intake term (no hardcoded term).
    codes = [c[1]["loinc_code"] for c in db.save_telemetry.call_args_list]
    assert codes == ["HDT-FOOD-LOG", "HDT-EDES-MEAL-DOSE"]
    assert all(c[1]["value"] == 150.0 for c in db.save_telemetry.call_args_list)


def test_submit_foodlog_without_dose_term_only_logs(svc, mocker):
    s, db = svc
    mocker.patch("user_data_manager.handlers.maybe_trigger_auto_simulation", return_value={})
    _call(s, "submit_foodlog", {"user_id": "user-001", "name": "Apple", "grams": 150.0,
                                "correlation_id": "c9b"})
    # No dose term configured → only the generic food-log row is written (no EDES term).
    codes = [c[1]["loinc_code"] for c in db.save_telemetry.call_args_list]
    assert codes == ["HDT-FOOD-LOG"]


# ── get_runs ──────────────────────────────────────────────────────────────────

def test_get_runs(svc):
    s, db = svc
    db.get_user_runs.return_value = [{"run_id": "r1"}]
    _call(s, "get_runs", {"user_id": "user-001", "correlation_id": "c10"})
    db.get_user_runs.assert_called_once_with("user-001")
    [resp] = _api_responses(s)
    assert resp["payload"]["runs"][0]["run_id"] == "r1"


# ── unenroll ──────────────────────────────────────────────────────────────────

def test_unenroll(svc):
    s, db = svc
    db.unenroll_model.return_value = 1
    _call(s, "unenroll", {"user_id": "user-001", "service_id": "cardio", "correlation_id": "c11"})
    db.unenroll_model.assert_called_once_with("user-001", "cardio")
    [resp] = _api_responses(s)
    assert resp["payload"]["deleted"] == 1


# ── executable_run (CWL path) ──────────────────────────────────────────────────────

def test_model_run_cwl_path(svc):
    s, db = svc
    db.get_workflow_definition.return_value = ("sv-1", {"steps": {}, "inputs": {}, "outputs": {}})
    db.create_service_request.return_value = "sr-1"

    pickup_payloads = []
    original_publish = s._publish.side_effect

    def capture(queue, payload):
        if queue == "executable.orchestrator.pickup":
            pickup_payloads.append(payload)

    s._publish.side_effect = capture

    _call(s, "executable_run", {
        "user_id": "user-001",
        "executable_id": "edes-cgm",
        "inputs": {"glucose": 5.5},
        "correlation_id": "c12",
    })

    db.create_service_request.assert_called_once()
    assert "sr-1" in svc_mod._pending_workflows


# ── executable_run with no runnable service → error, no relay ──────────────────────

def test_model_run_without_workflow_errors(svc):
    s, db = svc
    db.get_workflow_definition.return_value = (None, None)
    _call(s, "executable_run", {
        "user_id": "user-001",
        "executable_id": "edes-cgm",
        "inputs": {},
        "correlation_id": "c13",
    })
    # A model with no active workflow is not runnable: no service_request, no pickup.
    db.create_service_request.assert_not_called()
    queues = [c[0][0] for c in s._publish.call_args_list]
    assert "executable.orchestrator.pickup" not in queues
    # An error is returned to the caller instead of a silent legacy relay.
    [resp] = _api_responses(s)
    assert resp["message"] == "error"


# ── handle_orchestrator_workflow_complete ─────────────────────────────────────

def test_workflow_complete_ok(svc):
    s, db = svc
    svc_mod._pending_workflows["sr-ok"] = {
        "user_id": "user-001",
        "correlation_id": "wf-corr",
        "executable_id": "edes-cgm",
    }
    db.complete_workflow.return_value = None

    s.handle_orchestrator_workflow_complete({"message": "workflow_complete", "payload": {
        "service_request_id": "sr-ok",
        "user_id": "user-001",
        "outputs": {"result": 42.0},
        "all_step_outputs": {"step1": {"result": 42.0}},
        "status": "ok",
    }})

    db.complete_workflow.assert_called_once()
    [resp] = _api_responses(s)
    assert resp["payload"]["status"] == "ok"


def test_model_run_stores_client_run_id(svc):
    """A manual /executable/run is recorded hypothetical and remembers the short
    client-facing run id so the result can be routed back to the browser."""
    s, db = svc
    db.get_workflow_definition.return_value = ("sv-1", {"steps": {}, "inputs": {}, "outputs": {}})
    db.create_service_request.return_value = "sr-cli"
    _call(s, "executable_run", {
        "user_id": "user-001",
        "executable_id": "edes-ogtt3",
        "inputs": {"HDT-EDES-MEAL-SEQUENCE": {"meals": [{"clock_min": 0, "dose": 60}], "now_min": 240}},
        "run_id": "abc12345",
        "correlation_id": "abc12345",
    })
    ctx = svc_mod._pending_workflows["sr-cli"]
    assert ctx["client_run_id"] == "abc12345"
    _, kwargs = db.create_service_request.call_args
    assert kwargs.get("is_hypothetical") is True


def test_workflow_complete_echoes_client_run_id(svc, mocker):
    """The result the browser polls for must carry the short client run id, not the
    DB service_request_id (otherwise useExecutableRun never matches → 3-min timeout)."""
    s, db = svc
    mocker.patch.object(svc_mod, "on_run_complete", return_value={})   # isolate VVUQ hook
    svc_mod._pending_workflows["sr-cli"] = {
        "user_id": "user-001", "correlation_id": "abc12345",
        "executable_id": "edes-ogtt3", "client_run_id": "abc12345",
    }
    s.handle_orchestrator_workflow_complete({"message": "workflow_complete", "payload": {
        "service_request_id": "sr-cli",
        "user_id": "user-001",
        "outputs": {"14749-6": {"timestamps_min": [0, 60], "values": [5.0, 6.0]}},
        "status": "ok",
    }})
    [resp] = _api_responses(s)
    assert resp["message"] == "executable_run_result"
    assert resp["payload"]["run_id"] == "abc12345"


def test_workflow_complete_whatif_carries_no_forecast_epoch(svc, mocker):
    """A hypothetical food what-if run carries NO t0 in its context, so on_run_complete is
    invoked with t0_iso=None → the prediction writeback is a no-op and nothing is scored;
    the verified tournament is untouched. (Scoring exclusion is also enforced downstream by
    is_hypothetical, but the epoch-less context is the first guard.)"""
    s, db = svc
    hook = mocker.patch.object(svc_mod, "on_run_complete", return_value={})
    svc_mod._pending_workflows["sr-wi"] = {
        "user_id": "user-001", "correlation_id": "wi-1",
        "executable_id": "edes-ogtt3", "client_run_id": "wi-1",
    }
    s.handle_orchestrator_workflow_complete({"message": "workflow_complete", "payload": {
        "service_request_id": "sr-wi",
        "user_id": "user-001",
        "outputs": {"14749-6": {"timestamps_min": [0, 60], "values": [5.0, 7.0]}},
        "status": "ok",
    }})
    hook.assert_called_once()
    assert hook.call_args[0][4] is None   # t0_iso arg — a what-if has no forecast epoch


# ── _wrap_output_value (pure function) ───────────────────────────────────────

def test_wrap_output_value_scalar():
    assert _wrap_output_value(5.5, "SCALAR") == {"v": 5.5}


def test_wrap_output_value_time_series():
    assert _wrap_output_value([1, 2, 3], "TIME_SERIES") == {"series": [1, 2, 3]}


def test_wrap_output_value_categorical():
    assert _wrap_output_value("high", "CATEGORICAL") == {"v": "high"}


def test_wrap_output_value_boolean():
    assert _wrap_output_value(True, "BOOLEAN") == {"v": True}


def test_wrap_output_value_dict_passthrough():
    assert _wrap_output_value({"v": 1.0}, "SCALAR") == {"v": 1.0}


def test_wrap_output_value_none_for_unsupported():
    assert _wrap_output_value("text", "SCALAR") is None
