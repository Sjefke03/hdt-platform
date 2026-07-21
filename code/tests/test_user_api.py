"""
Tests for user_api/service.py:
- FastAPI HTTP endpoints (routing, validation)
- _sync helper (timeout, success paths)
- Response handler correlation ID routing
"""
import threading
import pytest
from fastapi.testclient import TestClient
from unittest.mock import MagicMock

import user_api.service as svc_mod
import user_api.state as state_mod
from user_api.service import app
from user_api.state import _sync, _query_events, _query_results


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def reset_global_state():
    """Clear module-level dicts between tests."""
    _query_events.clear()
    _query_results.clear()
    state_mod._response_log.clear()
    yield
    _query_events.clear()
    _query_results.clear()
    state_mod._response_log.clear()


@pytest.fixture
def mock_svc(mocker):
    """Patch _service_instance with a MagicMock."""
    mock = MagicMock()
    mocker.patch.object(state_mod, "_service_instance", mock)
    return mock


@pytest.fixture
def mock_sync_call(mocker):
    """Patch _sync so it calls producer_fn then returns a fixed result."""
    def fake_sync(producer_fn, corr_id, timeout=5.0):
        producer_fn()
        return {"status": "ok", "correlation_id": corr_id}
    mocker.patch("user_api.state._sync", side_effect=fake_sync)


@pytest.fixture
def client():
    return TestClient(app)


# ── Health / responses ────────────────────────────────────────────────────────

def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_get_responses_empty(client):
    resp = client.get("/responses")
    assert resp.status_code == 200
    assert resp.json() == []


# ── GET /executables ───────────────────────────────────────────────────────────────

def test_get_models_calls_produce(client, mock_svc, mock_sync_call):
    resp = client.get("/executables")
    assert resp.status_code == 200
    mock_svc.produce_user_executable_request.assert_called_once()
    call_args = mock_svc.produce_user_executable_request.call_args
    assert call_args[0][0] == "list_executables"


# ── POST /user/enroll ─────────────────────────────────────────────────────────

def test_post_enroll_valid(client, mock_svc, mock_sync_call):
    resp = client.post("/user/enroll", json={
        "user_id": "user-001",
        "service_id": "cardiorespiratory",
    })
    assert resp.status_code == 200
    mock_svc.produce_user_api_request.assert_called_once()
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "enroll"
    assert call_args[0][1]["service_id"] == "cardiorespiratory"


def test_post_enroll_missing_service_id(client):
    resp = client.post("/user/enroll", json={"user_id": "user-001"})
    assert resp.status_code == 422


# ── POST /user/data ───────────────────────────────────────────────────────────

def test_post_user_data_unit_merged_into_entries(client, mock_svc, mock_sync_call):
    resp = client.post("/user/data", json={
        "user_id": "user-001",
        "loinc_code": "8867-4",
        "unit": "bpm",
        "entries": [{"value": 72, "recorded_at": "2026-05-01T10:00:00Z"}],
    })
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    entries = call_args[0][1]["entries"]
    assert entries[0]["unit"] == "bpm"
    assert entries[0]["value"] == 72


def test_post_user_data_missing_loinc_code(client):
    resp = client.post("/user/data", json={
        "user_id": "user-001",
        "unit": "bpm",
        "entries": [],
    })
    assert resp.status_code == 422


# ── POST /user/foodlog ────────────────────────────────────────────────────────

def test_post_foodlog_valid(client, mock_svc, mock_sync_call):
    resp = client.post("/user/foodlog", json={
        "user_id": "user-001",
        "grams": 150.0,
        "meal_type": "lunch",
        "meal_time": "2026-05-30T12:00:00Z",
    })
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "submit_foodlog"
    assert call_args[0][1]["grams"] == 150.0


def test_post_foodlog_missing_grams(client):
    resp = client.post("/user/foodlog", json={"user_id": "user-001", "meal_type": "lunch"})
    assert resp.status_code == 422


# ── VVUQ predictor tournament ────────────────────────────────────────────

def test_post_cgm_batch_valid(client, mock_svc, mock_sync_call):
    resp = client.post("/user/cgm-batch", json={
        "user_id": "user-001",
        "samples": [{"ts": "2026-06-16T08:00:00Z", "value": 5.4, "unit": "mmol/L"}],
    })
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "submit_cgm_batch"
    assert call_args[0][1]["samples"][0]["value"] == 5.4
    assert call_args[0][1]["cgm_term_code"] == "14749-6"


def test_post_cgm_batch_missing_samples(client):
    resp = client.post("/user/cgm-batch", json={"user_id": "user-001"})
    assert resp.status_code == 422


def test_get_prediction_terms(client, mock_svc, mock_sync_call):
    resp = client.get("/user/prediction-terms?user_id=user-001")
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "get_prediction_terms"
    assert call_args[0][1]["user_id"] == "user-001"


def test_get_prediction_tournament(client, mock_svc, mock_sync_call):
    resp = client.get("/user/prediction-tournament?user_id=user-001&term=14749-6")
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "get_prediction_tournament"
    assert call_args[0][1]["term"] == "14749-6"


def test_get_prediction_vs_measured(client, mock_svc, mock_sync_call):
    resp = client.get("/user/prediction-vs-measured?user_id=user-001&term=14749-6&method=edes-ogtt4")
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "get_prediction_vs_measured"
    assert call_args[0][1]["method"] == "edes-ogtt4"   # method is now the producing service name
    assert call_args[0][1]["term"] == "14749-6"


# ── POST /executable/run (fire-and-forget) ─────────────────────────────────────────

def test_post_model_run_fire_and_forget(client, mock_svc):
    resp = client.post("/executable/run", json={
        "executable_id": "edes-cgm",
        "user_id": "user-001",
        "inputs": {"glucose": 5.5},
    })
    assert resp.status_code == 200
    data = resp.json()
    assert "run_id" in data
    assert data["queued"] == "user.api.request"
    mock_svc.produce_user_api_request.assert_called_once()


# ── DELETE /user/data ─────────────────────────────────────────────────────────

def test_delete_user_data(client, mock_svc, mock_sync_call):
    resp = client.request("DELETE", "/user/data", json={
        "user_id": "user-001",
        "loinc_code": "8867-4",
    })
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "delete_data"


# ── _sync function ────────────────────────────────────────────────────────────

def test_sync_success_returns_result():
    corr_id = "corr-001"
    expected = {"data": [1, 2, 3], "correlation_id": corr_id}

    def producer():
        _query_results[corr_id] = expected
        _query_events[corr_id].set()

    result = _sync(producer, corr_id, timeout=1.0)
    assert result == expected


def test_sync_timeout_returns_504():
    corr_id = "corr-timeout"
    result = _sync(lambda: None, corr_id, timeout=0.05)
    assert result.status_code == 504
    assert b'"error":"timeout"' in result.body


def test_sync_downstream_error_returns_500():
    corr_id = "corr-err"

    def producer():
        _query_results[corr_id] = {"correlation_id": corr_id, "error": "db exploded"}
        _query_events[corr_id].set()

    result = _sync(producer, corr_id, timeout=1.0)
    assert result.status_code == 500
    assert b"db exploded" in result.body


def test_sync_not_found_error_returns_404():
    corr_id = "corr-404"

    def producer():
        _query_results[corr_id] = {
            "correlation_id": corr_id,
            "error": "Service 'x' not found — register the service first",
        }
        _query_events[corr_id].set()

    result = _sync(producer, corr_id, timeout=1.0)
    assert result.status_code == 404


def test_sync_cleans_up_events_after_call():
    corr_id = "corr-cleanup"

    def producer():
        _query_results[corr_id] = {"ok": True}
        _query_events[corr_id].set()

    _sync(producer, corr_id, timeout=1.0)
    assert corr_id not in _query_events


# ── handle_user_api_response correlation routing ──────────────────────────────

def test_handle_api_response_routes_to_waiting_caller():
    from user_api.service import UserApiService
    svc = UserApiService(host="localhost")
    corr_id = "corr-route"
    event = threading.Event()
    _query_events[corr_id] = event

    svc.handle_user_api_response({"message": "ok", "payload": {
        "correlation_id": corr_id,
        "data": "hello",
    }})

    assert event.is_set()
    assert _query_results[corr_id]["data"] == "hello"


def test_handle_api_response_unknown_corr_id_no_error():
    from user_api.service import UserApiService
    svc = UserApiService(host="localhost")

    # Should not raise even if corr_id is not in _query_events
    svc.handle_user_api_response({"message": "ok", "payload": {
        "correlation_id": "unknown-id",
        "data": "hello",
    }})


def test_handle_model_response_routes_correctly():
    from user_api.service import UserApiService
    svc = UserApiService(host="localhost")
    corr_id = "corr-model"
    event = threading.Event()
    _query_events[corr_id] = event

    svc.handle_user_executable_response({"message": "executables", "payload": {
        "correlation_id": corr_id,
        "executables": [],
    }})

    assert event.is_set()


# ── GET /responses populated ──────────────────────────────────────────────────

def test_get_responses_with_entries(client):
    state_mod._response_log.appendleft({
        "queue": "user.api.response",
        "message": "m",
        "payload": {},
        "received_at": "2026-01-01T00:00:00Z",
    })
    resp = client.get("/responses")
    assert resp.status_code == 200
    assert len(resp.json()) == 1
    assert resp.json()[0]["message"] == "m"


# ── record_response ───────────────────────────────────────────────────────────

def test_record_response_with_dict_message():
    state_mod.record_response("user.api.response", {"message": "hello", "payload": {"x": 1}})
    entry = state_mod._response_log[0]
    assert entry["message"] == "hello"
    assert entry["payload"] == {"x": 1}


def test_record_response_with_object_message():
    from unittest.mock import MagicMock
    msg = MagicMock()
    msg.message = "obj_msg"
    msg.payload = {"y": 2}
    state_mod.record_response("user.api.response", msg)
    entry = state_mod._response_log[0]
    assert entry["message"] == "obj_msg"
    assert entry["payload"] == {"y": 2}


def test_record_response_stores_queue_and_received_at():
    state_mod.record_response("user.api.response", {"message": "ping", "payload": None})
    entry = state_mod._response_log[0]
    assert entry["queue"] == "user.api.response"
    assert "received_at" in entry


# ── _sync result cleanup ──────────────────────────────────────────────────────

def test_sync_cleans_up_results_after_success():
    corr_id = "corr-results-cleanup"

    def producer():
        _query_results[corr_id] = {"ok": True}
        _query_events[corr_id].set()

    _sync(producer, corr_id, timeout=1.0)
    assert corr_id not in _query_results


# ── GET /services ─────────────────────────────────────────────────────────────

def test_get_services_calls_list_services(client, mock_svc, mock_sync_call):
    resp = client.get("/services")
    assert resp.status_code == 200
    mock_svc.produce_user_executable_request.assert_called_once()
    call_args = mock_svc.produce_user_executable_request.call_args
    assert call_args[0][0] == "list_services"


# ── POST /api/request ─────────────────────────────────────────────────────────

def test_post_api_request_fire_and_forget(client, mock_svc):
    resp = client.post("/api/request", json={"message": "custom_msg", "payload": {"key": "val"}})
    assert resp.status_code == 200
    assert resp.json() == {"queued": "user.api.request"}
    mock_svc.produce_user_api_request.assert_called_once_with("custom_msg", {"key": "val"})


def test_post_api_request_default_payload(client, mock_svc):
    resp = client.post("/api/request", json={})
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "default"


# ── POST /executable/request ───────────────────────────────────────────────────────

def test_post_model_request_fire_and_forget(client, mock_svc):
    resp = client.post("/executable/request", json={"message": "run_model", "payload": {"executable_id": "edes"}})
    assert resp.status_code == 200
    assert resp.json() == {"queued": "user.executable.request"}
    mock_svc.produce_user_executable_request.assert_called_once_with("run_model", {"executable_id": "edes"})


def test_post_model_request_none_payload(client, mock_svc):
    resp = client.post("/executable/request", json={"message": "ping"})
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_executable_request.call_args
    assert call_args[0][1] is None


# ── GET /user/data loinc branching ────────────────────────────────────────────

def test_get_user_data_with_loinc_code(client, mock_svc, mock_sync_call):
    client.get("/user/data?user_id=user-001&loinc_code=8867-4&limit=10")
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][1]["loinc_codes"] == ["8867-4"]
    assert call_args[0][1]["limit"] == 10


def test_get_user_data_without_loinc_code(client, mock_svc, mock_sync_call):
    client.get("/user/data?user_id=user-001")
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][1]["loinc_codes"] is None


# ── GET /user/data/{loinc_code} path param ────────────────────────────────────

def test_get_user_data_by_loinc_path_param(client, mock_svc, mock_sync_call):
    resp = client.get("/user/data/8867-4?user_id=user-001&limit=5")
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "get_data"
    assert call_args[0][1]["loinc_codes"] == ["8867-4"]
    assert call_args[0][1]["limit"] == 5


# ── Enrollment and dashboard endpoints ───────────────────────────────────────

def test_get_enrollments(client, mock_svc, mock_sync_call):
    resp = client.get("/user/enrollments?user_id=user-001")
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "get_enrollments"
    assert call_args[0][1]["user_id"] == "user-001"


def test_delete_enrollment(client, mock_svc, mock_sync_call):
    resp = client.delete("/user/enrollment?user_id=user-001&service_id=cardio")
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "unenroll"
    assert call_args[0][1]["service_id"] == "cardio"


def test_get_service_dashboards(client, mock_svc, mock_sync_call):
    resp = client.get("/service/cardiorespiratory/dashboards")
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "get_service_dashboards"
    assert call_args[0][1]["service_id"] == "cardiorespiratory"


# ── Params and runs endpoints ─────────────────────────────────────────────────

def test_get_params(client, mock_svc, mock_sync_call):
    resp = client.get("/user/params?user_id=user-001&executable_id=edes-cgm")
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "get_params"
    assert call_args[0][1]["executable_id"] == "edes-cgm"


def test_get_user_runs(client, mock_svc, mock_sync_call):
    resp = client.get("/user/runs?user_id=user-001")
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "get_runs"


def test_get_run_by_id(client, mock_svc, mock_sync_call):
    resp = client.get("/user/runs/run-abc?user_id=user-001")
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "get_run"
    assert call_args[0][1]["run_id"] == "run-abc"


# ── Profile endpoints ─────────────────────────────────────────────────────────

def test_post_user_profile_minimal(client, mock_svc, mock_sync_call):
    resp = client.post("/user/profile", json={"user_id": "user-001"})
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "create_profile"
    payload = call_args[0][1]
    assert payload["display_name"] is None
    assert payload["date_of_birth"] is None
    assert payload["biological_sex"] is None


def test_post_user_profile_full(client, mock_svc, mock_sync_call):
    resp = client.post("/user/profile", json={
        "user_id": "user-001",
        "display_name": "Alice",
        "date_of_birth": "1990-01-01",
        "biological_sex": "female",
    })
    assert resp.status_code == 200
    payload = mock_svc.produce_user_api_request.call_args[0][1]
    assert payload["display_name"] == "Alice"
    assert payload["date_of_birth"] == "1990-01-01"
    assert payload["biological_sex"] == "female"


def test_get_user_profile(client, mock_svc, mock_sync_call):
    resp = client.get("/user/profile?user_id=user-001")
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "get_profile"
    assert call_args[0][1]["user_id"] == "user-001"


def test_put_user_profile_partial_fields(client, mock_svc, mock_sync_call):
    resp = client.put("/user/profile", json={"user_id": "user-001", "display_name": "Alice"})
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "update_profile"
    payload = call_args[0][1]
    assert payload["display_name"] == "Alice"
    assert payload["date_of_birth"] is None


# ── Foodlogs and nudges ───────────────────────────────────────────────────────

def test_post_foodlog_with_recorded_at(client, mock_svc, mock_sync_call):
    resp = client.post("/user/foodlog", json={
        "user_id": "user-001",
        "grams": 200.0,
        "meal_type": "dinner",
        "meal_time": "2026-05-30T18:00:00Z",
        "recorded_at": "2026-05-30T18:05:00Z",
    })
    assert resp.status_code == 200
    payload = mock_svc.produce_user_api_request.call_args[0][1]
    assert payload["recorded_at"] == "2026-05-30T18:05:00Z"


def test_get_foodlogs(client, mock_svc, mock_sync_call):
    resp = client.get("/user/foodlogs?user_id=user-001&limit=10")
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "get_foodlogs"
    assert call_args[0][1]["limit"] == 10


def test_get_nudges(client, mock_svc, mock_sync_call):
    resp = client.get("/user/nudges?user_id=user-001&limit=5")
    assert resp.status_code == 200
    call_args = mock_svc.produce_user_api_request.call_args
    assert call_args[0][0] == "get_nudges"
    assert call_args[0][1]["limit"] == 5


# ── Validation edge cases ─────────────────────────────────────────────────────

def test_post_enroll_with_trigger_codes(client, mock_svc, mock_sync_call):
    resp = client.post("/user/enroll", json={
        "user_id": "user-001",
        "service_id": "cardiorespiratory",
        "trigger_codes": ["T1", "T2"],
    })
    assert resp.status_code == 200
    payload = mock_svc.produce_user_api_request.call_args[0][1]
    assert payload["trigger_codes"] == ["T1", "T2"]


def test_delete_user_data_minimal_body(client, mock_svc, mock_sync_call):
    resp = client.request("DELETE", "/user/data", json={"user_id": "user-001"})
    assert resp.status_code == 200
    payload = mock_svc.produce_user_api_request.call_args[0][1]
    assert payload["loinc_code"] is None
    assert payload["before_ts"] is None


def test_post_model_run_missing_inputs(client):
    resp = client.post("/executable/run", json={"executable_id": "edes-cgm"})
    assert resp.status_code == 422
