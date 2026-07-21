"""
Tests for management_api/service.py:
- FastAPI HTTP endpoints (routing, body validation)
- Response handler correlation ID routing
"""
import threading
import pytest
from fastapi.testclient import TestClient
from unittest.mock import MagicMock

import management_api.service as svc_mod
import management_api.state as state_mod
from management_api.service import app


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def reset_global_state():
    state_mod._response_log.clear()
    state_mod._query_events.clear()
    state_mod._query_results.clear()
    yield
    state_mod._response_log.clear()
    state_mod._query_events.clear()
    state_mod._query_results.clear()


@pytest.fixture
def mock_svc(mocker):
    mock = MagicMock()
    mocker.patch.object(state_mod, "_service_instance", mock)
    return mock


@pytest.fixture
def client():
    return TestClient(app)


def _patch_mgmt(mocker, return_value=None):
    rv = return_value or {"status": "ok", "correlation_id": "test"}
    mocker.patch("management_api.messaging_bridge._mgmt_request", return_value=rv)
    return rv


def _patch_ontology(mocker, return_value=None):
    rv = return_value or {"data": [], "correlation_id": "test"}
    mocker.patch("management_api.messaging_bridge._ontology_request", return_value=rv)
    return rv


def _patch_model_mgr(mocker, return_value=None):
    rv = return_value or {"data": None, "correlation_id": "test"}
    mocker.patch("management_api.messaging_bridge._executable_manager_request", return_value=rv)
    return rv


# ── Health check ──────────────────────────────────────────────────────────────

def test_health(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


# ── GET /responses ────────────────────────────────────────────────────────────

def test_get_responses_empty(client):
    resp = client.get("/responses")
    assert resp.status_code == 200
    assert resp.json() == []


# ── GET /services ─────────────────────────────────────────────────────────────

def test_get_services(client, mocker):
    _patch_mgmt(mocker, {"services": [], "correlation_id": "t"})
    resp = client.get("/services")
    assert resp.status_code == 200


# ── GET /stats ────────────────────────────────────────────────────────────────

def test_get_stats(client, mocker):
    _patch_mgmt(mocker, {"stats": {"executable_runs": {"total": 0}}, "correlation_id": "t"})
    resp = client.get("/stats")
    assert resp.status_code == 200
    assert resp.json()["stats"]["executable_runs"]["total"] == 0


# ── GET /ontology ─────────────────────────────────────────────────────────────

def test_get_ontologies(client, mocker):
    _patch_ontology(mocker, {"data": [{"id": "1", "name": "EDES"}], "correlation_id": "t"})
    resp = client.get("/ontology")
    assert resp.status_code == 200


# ── GET /ontology/graph ───────────────────────────────────────────────────────

def test_get_ontology_graph(client, mocker):
    _patch_ontology(mocker, {"data": {"nodes": [], "edges": []}, "correlation_id": "t"})
    resp = client.get("/ontology/graph")
    assert resp.status_code == 200
    assert resp.json()["data"] == {"nodes": [], "edges": []}


# ── POST /ontology/upload ─────────────────────────────────────────────────────

def test_post_ontology_upload_valid(client, mock_svc, mocker):
    _patch_ontology(mocker, {"data": {"id": "sys-1"}, "correlation_id": "t"})
    mock_svc.produce_management_ontology_request.return_value = None
    ontology = {
        "ontology_id": "TEST-ONT",
        "version_tag": "TEST-ONT-1.0.0",
        "terms": [],
    }
    resp = client.post("/ontology/upload", json={"ontology": ontology})
    assert resp.status_code == 200


def test_post_ontology_upload_invalid_schema(client, mocker):
    _patch_ontology(mocker, {"data": {"id": "sys-1"}, "correlation_id": "t"})
    # Missing required ontology_id
    resp = client.post("/ontology/upload", json={"ontology": {"version_tag": "x", "terms": []}})
    assert resp.status_code == 422


def test_post_ontology_upload_forwards_relations(client, mock_svc, mocker):
    bridge = mocker.patch("management_api.messaging_bridge._ontology_request",
                          return_value={"data": {"id": "sys-1"}, "correlation_id": "t"})
    ontology = {
        "ontology_id": "TEST-ONT",
        "version_tag": "TEST-ONT-1.0.0",
        "terms": [{"type": "INPUT", "ontology_term_code": "A", "name": "A", "description": "d"}],
        "relations": [{"source_code": "A", "target_code": "A", "type": "SAME_AS"}],
    }
    resp = client.post("/ontology/upload", json={"ontology": ontology})
    assert resp.status_code == 200
    _, sent_payload = bridge.call_args[0]
    assert sent_payload["relations"] == ontology["relations"]


def test_post_ontology_upload_without_relations(client, mock_svc, mocker):
    bridge = mocker.patch("management_api.messaging_bridge._ontology_request",
                          return_value={"data": {"id": "sys-1"}, "correlation_id": "t"})
    ontology = {"ontology_id": "TEST-ONT", "version_tag": "TEST-ONT-1.0.0", "terms": []}
    resp = client.post("/ontology/upload", json={"ontology": ontology})
    assert resp.status_code == 200
    _, sent_payload = bridge.call_args[0]
    assert sent_payload["relations"] == []


# ── POST /executable/upload ────────────────────────────────────────────────────────

def test_post_model_upload_missing_manifest_fields(client, mocker):
    _patch_ontology(mocker, {"data": {"id": "sys-1"}, "correlation_id": "t"})
    # Missing required executable_id field
    resp = client.post("/executable/upload", json={"manifest": {"name": "x"}})
    assert resp.status_code == 422


def test_post_model_upload_ontology_not_found(client, mock_svc, mocker):
    # Ontology check returns no data → 422
    mocker.patch("management_api.messaging_bridge._ontology_request", return_value={"data": None})
    manifest = {
        "executable_id": "edes-cgm",
        "name": "EDES CGM",
        "version": "1.0.0",
        "description": "x",
        "image_uri": "localhost:5000/edes-cgm:1.0.0",
        "ontology_version_tag": "EDES-HDT-1.0.0",
        "execution_command": ["julia"],
        "definitions": [],
    }
    resp = client.post("/executable/upload", json={"manifest": manifest})
    assert resp.status_code == 422
    assert "does not exist" in resp.json()["detail"]


def _patch_ontology_for_model(mocker, known_codes):
    """Branch the ontology bridge: version exists, get_graph returns the given codes."""
    def _side(message, payload):
        if message == "get_version_by_tag":
            return {"data": {"id": "sys-1"}, "correlation_id": "t"}
        if message == "get_graph":
            return {"data": {"nodes": [{"code": c, "system": "X"} for c in known_codes],
                             "edges": []}, "correlation_id": "t"}
        return {"data": None}
    mocker.patch("management_api.messaging_bridge._ontology_request", side_effect=_side)


_EDES_MANIFEST = {
    "executable_id": "edes-cgm",
    "name": "EDES CGM",
    "version": "1.0.0",
    "description": "x",
    "image_uri": "localhost:5000/edes-cgm:1.0.0",
    "ontology_version_tag": "HDT-EDES-1.0.0",
    "execution_command": ["julia"],
    "definitions": [
        {"type": "INPUT", "ontology_term_code": "14749-6", "name": "Glucose", "description": "d"},
        {"type": "OUTPUT", "ontology_term_code": "44054006", "name": "T2DM", "description": "d"},
        {"type": "OUTPUT", "ontology_term_code": "HDT-EDES-PLASMA-GLUCOSE", "name": "Sim glucose", "description": "d"},
    ],
}


def test_post_model_upload_spans_multiple_systems(client, mock_svc, mocker):
    # Definitions reference LOINC + SNOMED + HDT-EDES; all registered → passes.
    _patch_ontology_for_model(mocker, ["14749-6", "44054006", "HDT-EDES-PLASMA-GLUCOSE"])
    resp = client.post("/executable/upload", json={"manifest": _EDES_MANIFEST})
    assert resp.status_code == 200
    assert resp.json()["executable_id"] == "edes-cgm"


def test_post_model_upload_unknown_term_rejected(client, mock_svc, mocker):
    # One definition code is not registered anywhere → 422.
    _patch_ontology_for_model(mocker, ["14749-6", "44054006"])  # missing HDT-EDES-PLASMA-GLUCOSE
    resp = client.post("/executable/upload", json={"manifest": _EDES_MANIFEST})
    assert resp.status_code == 422
    assert "Unknown ontology term codes" in resp.json()["detail"]
    assert "HDT-EDES-PLASMA-GLUCOSE" in resp.json()["detail"]


# ── POST /service/upload ──────────────────────────────────────────────────────

_SVC_MANIFEST = {
    "service_id": "cardiorespiratory",
    "name": "Cardiorespiratory",
    "version": "1.0.0",
    "workflow_definition": {"steps": {}, "inputs": {}, "outputs": {}},
}


def _patch_service_upload(mocker, return_value):
    mocker.patch("management_api.messaging_bridge._service_upload_request", return_value=return_value)


def test_post_service_upload_valid(client, mock_svc, mocker):
    _patch_service_upload(mocker, {"status": "ok", "version_id": "sv-1", "correlation_id": "t"})
    resp = client.post("/service/upload", json={"service_manifest": _SVC_MANIFEST})
    assert resp.status_code == 200
    body = resp.json()
    assert body["service_id"] == "cardiorespiratory"
    assert body["version_id"] == "sv-1"


def test_post_service_upload_duplicate_version_409(client, mock_svc, mocker):
    _patch_service_upload(mocker, {
        "status": "error", "correlation_id": "t",
        "error": "service 'cardiorespiratory' already has version '1.0.0'; "
                 "versions are immutable — bump the version instead",
    })
    resp = client.post("/service/upload", json={"service_manifest": _SVC_MANIFEST})
    assert resp.status_code == 409
    assert "already has version" in resp.json()["detail"]


def test_post_service_upload_timeout_504(client, mock_svc, mocker):
    _patch_service_upload(mocker, {"status": "error", "error": "timeout"})
    resp = client.post("/service/upload", json={"service_manifest": _SVC_MANIFEST})
    assert resp.status_code == 504


def test_post_service_upload_other_error_422(client, mock_svc, mocker):
    _patch_service_upload(mocker, {"status": "error", "error": "model 'x' not found"})
    resp = client.post("/service/upload", json={"service_manifest": _SVC_MANIFEST})
    assert resp.status_code == 422


def test_post_service_upload_invalid_manifest(client):
    resp = client.post("/service/upload", json={"service_manifest": {"name": "x"}})
    assert resp.status_code == 422


# ── GET /executable/list ───────────────────────────────────────────────────────────

def test_get_model_list(client, mocker):
    _patch_model_mgr(mocker, {"status": "ok", "executables": [{"executable_id": "edes-cgm"}], "correlation_id": "t"})
    resp = client.get("/executable/list")
    assert resp.status_code == 200
    assert resp.json()["executables"] == [{"executable_id": "edes-cgm"}]


# ── POST /dashboard ───────────────────────────────────────────────────────────

def test_post_dashboard(client, mocker):
    _patch_mgmt(mocker, {"dashboard": {"id": "d-1"}, "correlation_id": "t"})
    resp = client.post("/dashboard", json={"service_id": "svc-1", "name": "Main"})
    assert resp.status_code == 200


def test_post_dashboard_missing_name(client, mocker):
    resp = client.post("/dashboard", json={"service_id": "svc-1"})
    assert resp.status_code == 422


# ── DELETE /widget/{widget_id} ────────────────────────────────────────────────

def test_delete_widget(client, mocker):
    _patch_mgmt(mocker, {"deleted": 1, "correlation_id": "t"})
    resp = client.delete("/widget/w-001")
    assert resp.status_code == 200


# ── Response handler correlation routing ──────────────────────────────────────

def test_handle_management_api_response_routes():
    from management_api.service import ManagementApiService
    svc = ManagementApiService(host="localhost")
    corr_id = "mgmt-corr-1"
    event = threading.Event()
    state_mod._query_events[corr_id] = event

    svc.handle_management_api_response({"message": "ok", "payload": {
        "correlation_id": corr_id,
        "services": [],
    }})

    assert event.is_set()
    assert state_mod._query_results[corr_id]["services"] == []


def test_handle_ontology_response_routes():
    from management_api.service import ManagementApiService
    svc = ManagementApiService(host="localhost")
    corr_id = "ont-corr-1"
    event = threading.Event()
    state_mod._query_events[corr_id] = event

    svc.handle_management_ontology_response({"message": "list", "payload": {
        "correlation_id": corr_id,
        "data": [{"id": "1"}],
    }})

    assert event.is_set()
    assert state_mod._query_results[corr_id]["data"][0]["id"] == "1"


def test_handle_service_response_routes():
    from management_api.service import ManagementApiService
    svc = ManagementApiService(host="localhost")
    corr_id = "svc-corr-1"
    event = threading.Event()
    state_mod._query_events[corr_id] = event

    svc.handle_management_service_response({"message": "service_registered", "payload": {
        "correlation_id": corr_id,
        "status": "ok",
        "version_id": "sv-9",
    }})

    assert event.is_set()
    assert state_mod._query_results[corr_id]["version_id"] == "sv-9"
