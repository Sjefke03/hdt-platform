"""
Tests for management_data_manager/service.py — ManagementDataManagerService.
PostgreSQL DB replaced with MagicMock.
"""
import pytest
from unittest.mock import MagicMock
import management_data_manager.service as svc_mod
from management_data_manager.service import ManagementDataManagerService


@pytest.fixture
def svc(mocker):
    mock_db = MagicMock()
    mocker.patch.object(svc_mod, "_db", mock_db)
    s = ManagementDataManagerService(host="localhost")
    mocker.patch.object(s, "_publish")
    return s, mock_db


def _call(svc, message, payload=None):
    svc.handle_management_api_request({"message": message, "payload": payload or {}})


def _responses(svc):
    return [c[0][1] for c in svc._publish.call_args_list
            if c[0][0] == "management.api.response"]


# ── list_services ─────────────────────────────────────────────────────────────

def test_list_services(svc):
    s, db = svc
    db.list_services.return_value = [{"id": "1", "name": "cardio"}]
    _call(s, "list_services", {"correlation_id": "c1"})
    db.list_services.assert_called_once()
    [resp] = _responses(s)
    assert resp["payload"]["services"][0]["name"] == "cardio"


# ── system_performance ────────────────────────────────────────────────────────

def test_system_performance(svc):
    s, db = svc
    db.system_performance.return_value = {
        "instances": {"orchestrators": {"registered": 3, "active": 3}},
    }
    _call(s, "system_performance", {"correlation_id": "sp1"})
    db.system_performance.assert_called_once()
    [resp] = _responses(s)
    assert resp["payload"]["stats"]["instances"]["orchestrators"]["active"] == 3


# ── list_dashboards ───────────────────────────────────────────────────────────

def test_list_dashboards(svc):
    s, db = svc
    db.list_dashboards.return_value = [{"id": "d1", "name": "Main"}]
    _call(s, "list_dashboards", {"service_id": "svc-1", "correlation_id": "c2"})
    db.list_dashboards.assert_called_once_with("svc-1")
    [resp] = _responses(s)
    assert resp["payload"]["dashboards"][0]["id"] == "d1"


# ── create_dashboard ──────────────────────────────────────────────────────────

def test_create_dashboard(svc):
    s, db = svc
    db.create_dashboard.return_value = {"id": "d-new", "name": "New"}
    _call(s, "create_dashboard", {
        "service_id": "svc-1",
        "name": "New",
        "description": "desc",
        "correlation_id": "c3",
    })
    db.create_dashboard.assert_called_once_with("svc-1", "New", "desc")
    [resp] = _responses(s)
    assert resp["payload"]["dashboard"]["id"] == "d-new"


def test_create_dashboard_db_error(svc):
    s, db = svc
    db.create_dashboard.side_effect = ValueError("Service not found")
    _call(s, "create_dashboard", {"service_id": "x", "name": "y", "correlation_id": "c4"})
    [resp] = _responses(s)
    assert "Service not found" in resp["payload"]["error"]


# ── create_widget ─────────────────────────────────────────────────────────────

def test_create_widget(svc):
    s, db = svc
    db.create_widget.return_value = {"id": "w-1", "title": "My Widget"}
    _call(s, "create_widget", {
        "dashboard_id": "d-1",
        "component_key": "TimeSeriesPanel",
        "title": "My Widget",
        "correlation_id": "c5",
    })
    db.create_widget.assert_called_once()
    [resp] = _responses(s)
    assert resp["payload"]["widget"]["id"] == "w-1"


# ── delete_widget ─────────────────────────────────────────────────────────────

def test_delete_widget(svc):
    s, db = svc
    db.delete_widget.return_value = 1
    _call(s, "delete_widget", {"widget_id": "w-1", "correlation_id": "c6"})
    db.delete_widget.assert_called_once_with("w-1")
    [resp] = _responses(s)
    assert resp["payload"]["deleted"] == 1


# ── list_visual_components ────────────────────────────────────────────────────

def test_list_visual_components(svc):
    s, db = svc
    db.list_visual_components.return_value = [{"id": "vc-1", "component_key": "TimeSeriesPanel"}]
    _call(s, "list_visual_components", {"correlation_id": "c7"})
    db.list_visual_components.assert_called_once()


# ── list_terms ────────────────────────────────────────────────────────────────

def test_list_terms(svc):
    s, db = svc
    db.list_terms.return_value = [{"code": "14749-6"}]
    _call(s, "list_terms", {"system_name": "EDES", "correlation_id": "c8"})
    db.list_terms.assert_called_once_with("EDES")


# ── query_executable_runs ──────────────────────────────────────────────────────────

def test_query_executable_runs(svc):
    s, db = svc
    db.query_executable_runs.return_value = [{"run_id": "r1"}]
    _call(s, "query_executable_runs", {"limit": 10, "correlation_id": "c9"})
    db.query_executable_runs.assert_called_once_with(10)
    [resp] = _responses(s)
    assert resp["payload"]["runs"][0]["run_id"] == "r1"


def test_query_executable_runs_db_error_propagates(svc):
    s, db = svc
    db.query_executable_runs.side_effect = Exception("DB error")
    _call(s, "query_executable_runs", {"limit": 50, "correlation_id": "c10"})
    [resp] = _responses(s)
    # A DB failure must surface as an error, not a silent empty list. Previously
    # this handler swallowed the exception and returned runs=[], so a broken DB
    # was indistinguishable from "no runs yet" at the UI.
    assert resp["message"] == "error"
    assert "runs" not in resp["payload"]
    assert resp["payload"]["correlation_id"] == "c10"
    assert "DB error" in resp["payload"]["error"]


# ── platform_stats ────────────────────────────────────────────────────────────

def test_platform_stats(svc):
    s, db = svc
    db.platform_stats.return_value = {"executable_runs": {"total": 3}, "active_users": 1}
    _call(s, "platform_stats", {"correlation_id": "cs1"})
    db.platform_stats.assert_called_once()
    [resp] = _responses(s)
    assert resp["payload"]["stats"]["executable_runs"]["total"] == 3
    assert resp["payload"]["correlation_id"] == "cs1"


def test_platform_stats_db_error(svc):
    s, db = svc
    db.platform_stats.side_effect = Exception("DB down")
    _call(s, "platform_stats", {"correlation_id": "cs2"})
    [resp] = _responses(s)
    assert "DB down" in resp["payload"]["error"]


# ── handle_model_runner_status ────────────────────────────────────────────────

def test_handle_model_runner_status(svc):
    s, db = svc
    s.handle_model_runner_status({"message": "status", "payload": {
        "runner_id": "runner-1", "status": "busy",
    }})
    db.log_runner_status.assert_called_once()


def test_handle_model_runner_status_db_error_no_crash(svc):
    s, db = svc
    db.log_runner_status.side_effect = Exception("DB write failed")
    # Should not raise
    s.handle_model_runner_status({"message": "status", "payload": {}})


# ── Unknown message falls through to ack ─────────────────────────────────────

def test_unknown_message_ack(svc):
    s, db = svc
    _call(s, "some_unknown_message", {"correlation_id": "c11"})
    [resp] = _responses(s)
    assert resp["payload"]["status"] == "ok"
