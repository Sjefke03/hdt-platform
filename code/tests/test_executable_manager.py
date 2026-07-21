"""
Tests for executable_manager/service.py — ExecutableManagerService.
PostgreSQL DB is replaced with a MagicMock.
"""
import pytest
from unittest.mock import MagicMock
import executable_manager.service as svc_mod
from executable_manager.service import ExecutableManagerService
from executable_manager.logic import parse_image_ref as _parse_image_ref


@pytest.fixture
def svc(mocker):
    mock_db = MagicMock()
    mocker.patch.object(svc_mod, "_db", mock_db)
    s = ExecutableManagerService(host="localhost")
    mocker.patch.object(s, "_publish")
    return s, mock_db


def _published(svc, queue):
    return [c[0][1] for c in svc._publish.call_args_list if c[0][0] == queue]


# ── _parse_image_ref (pure function) ─────────────────────────────────────────

def test_parse_image_ref_with_registry_and_tag():
    name, tag = _parse_image_ref("executable_registry:5000/lung-function-model:1.0.0")
    assert name == "lung-function-model"
    assert tag == "1.0.0"


def test_parse_image_ref_no_tag_defaults_latest():
    name, tag = _parse_image_ref("myimage")
    assert tag == "latest"


def test_parse_image_ref_no_registry_prefix():
    name, tag = _parse_image_ref("edes-cgm:2.0.0")
    assert name == "edes-cgm"
    assert tag == "2.0.0"


# ── handle_executable_manager_request ───────────────────────────────────────────────

def test_handle_executable_manager_request_list_all(svc):
    s, db = svc
    db.list_executables.return_value = [{"executable_id": "edes-cgm"}]
    s.handle_executable_manager_request({"message": "default", "payload": {}})
    db.list_executables.assert_called_once()
    [resp] = _published(s, "executable.manager.response")
    assert resp["payload"]["executables"] == [{"executable_id": "edes-cgm"}]


def test_handle_executable_manager_request_specific_model(svc):
    s, db = svc
    db.get_executable.return_value = {"executable_id": "edes-cgm"}
    s.handle_executable_manager_request({"message": "get_executable", "payload": {"executable_id": "edes-cgm"}})
    db.get_executable.assert_called_once_with("edes-cgm")


# ── handle_user_executable_request ─────────────────────────────────────────────────

def test_handle_user_executable_request_list_executables(svc):
    s, db = svc
    db.list_executables.return_value = []
    s.handle_user_executable_request({"message": "default", "payload": {"correlation_id": "c1"}})
    [resp] = _published(s, "user.executable.response")
    assert resp["payload"]["correlation_id"] == "c1"


def test_handle_user_executable_request_list_services(svc):
    s, db = svc
    db.list_services.return_value = [{"service_id": "cardio"}]
    s.handle_user_executable_request({"message": "list_services", "payload": {"correlation_id": "c2"}})
    db.list_services.assert_called_once()


# ── handle_management_executable_request ──────────────────────────────────────────

def test_handle_management_executable_request_list_services(svc):
    s, db = svc
    db.list_services.return_value = [{"service_id": "cardio"}]
    db.list_executables.return_value = []
    s.handle_management_executable_request({"message": "list_services", "payload": {"correlation_id": "c3"}})
    db.list_services.assert_called_once()
    [resp] = _published(s, "management.executable.response")
    assert "services" in resp["payload"]


def test_handle_management_executable_request_list_executables_echoes_corr_id(svc):
    s, db = svc
    db.list_executables.return_value = [{"executable_id": "edes-cgm"}]
    s.handle_management_executable_request({"message": "list_executables", "payload": {"correlation_id": "c9"}})
    [resp] = _published(s, "management.executable.response")
    assert resp["payload"]["correlation_id"] == "c9"
    assert resp["payload"]["executables"] == [{"executable_id": "edes-cgm"}]


def test_handle_management_executable_request_default(svc):
    s, db = svc
    db.list_executables.return_value = []
    s.handle_management_executable_request({"message": "default", "payload": {"correlation_id": "c4"}})
    [resp] = _published(s, "management.executable.response")
    assert resp["payload"]["status"] == "ok"


# ── handle_management_executable_upload ────────────────────────────────────────────

def test_handle_management_executable_upload_success(svc):
    s, db = svc
    db.upsert_executable.return_value = "version-uuid-123"
    db.list_executables.return_value = []
    manifest = {
        "executable_id": "edes-cgm",
        "name": "EDES CGM",
        "version": "1.0.0",
        "description": "",
        "image_uri": "localhost/edes-cgm:1.0.0",
        "ontology_version_tag": "EDES-1.0.0",
        "execution_command": [],
        "definitions": [],
    }
    s.handle_management_executable_upload({"message": "model_upload", "manifest": manifest})
    db.upsert_executable.assert_called_once_with(manifest)
    [resp] = _published(s, "management.executable.response")
    assert resp["payload"]["version_id"] == "version-uuid-123"


def test_handle_management_executable_upload_db_error(svc):
    s, db = svc
    db.upsert_executable.side_effect = RuntimeError("insert failed")
    s.handle_management_executable_upload({"message": "model_upload", "manifest": {}})
    [resp] = _published(s, "management.executable.response")
    assert resp["payload"]["status"] == "error"
    assert "insert failed" in resp["payload"]["error"]


# ── handle_management_service_upload ─────────────────────────────────────────

def test_handle_management_service_upload_success(svc):
    s, db = svc
    db.upsert_service.return_value = "sv-uuid-456"
    manifest = {
        "service_id": "cardio",
        "version": "1.0.0",
        "workflow_definition": {},
    }
    s.handle_management_service_upload({"message": "service_upload", "service_manifest": manifest})
    db.upsert_service.assert_called_once_with(manifest)
    [resp] = _published(s, "management.service.response")
    assert resp["payload"]["version_id"] == "sv-uuid-456"


def test_handle_management_service_upload_db_error(svc):
    s, db = svc
    db.upsert_service.side_effect = RuntimeError("service insert failed")
    s.handle_management_service_upload({"message": "service_upload", "service_manifest": {}})
    [resp] = _published(s, "management.service.response")
    assert resp["payload"]["status"] == "error"


def test_handle_management_service_upload_echoes_corr_id(svc):
    s, db = svc
    db.upsert_service.return_value = "sv-uuid-789"
    s.handle_management_service_upload({
        "message": "service_upload",
        "service_manifest": {"service_id": "cardio", "version": "1.0.1", "workflow_definition": {}},
        "correlation_id": "corr-42",
    })
    [resp] = _published(s, "management.service.response")
    assert resp["payload"]["status"] == "ok"
    assert resp["payload"]["correlation_id"] == "corr-42"


def test_handle_management_service_upload_error_echoes_corr_id(svc):
    s, db = svc
    db.upsert_service.side_effect = ValueError(
        "service 'cardio' already has version '1.0.0'; versions are immutable — bump the version instead")
    s.handle_management_service_upload({
        "message": "service_upload",
        "service_manifest": {"service_id": "cardio", "version": "1.0.0", "workflow_definition": {}},
        "correlation_id": "corr-43",
    })
    [resp] = _published(s, "management.service.response")
    assert resp["payload"]["status"] == "error"
    assert "already has version" in resp["payload"]["error"]
    assert resp["payload"]["correlation_id"] == "corr-43"
