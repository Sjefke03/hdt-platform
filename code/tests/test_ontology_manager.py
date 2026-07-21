"""
Tests for ontology_manager/service.py — OntologyManagerService.
PostgreSQL is replaced with a MagicMock _db.
"""
import pytest
from unittest.mock import MagicMock
import ontology_manager.service as svc_mod
from ontology_manager.service import OntologyManagerService


@pytest.fixture
def svc(mocker):
    mock_db = MagicMock()
    mocker.patch.object(svc_mod, "_db", mock_db)
    s = OntologyManagerService(host="localhost")
    mocker.patch.object(s, "_publish")
    return s, mock_db


def _call_handler(svc, message, payload=None):
    svc.handle_request({"message": message, "payload": payload or {}})


def _response_payloads(svc):
    return [call[0][1] for call in svc._publish.call_args_list
            if call[0][0] == "management.ontology.response"]


# ── list_ontologies ───────────────────────────────────────────────────────────

def test_list_ontologies(svc):
    s, db = svc
    db.list_ontologies.return_value = [{"id": "1", "name": "EDES"}]
    _call_handler(s, "list_ontologies", {"correlation_id": "c1"})
    db.list_ontologies.assert_called_once()
    [resp] = _response_payloads(s)
    assert resp["payload"]["data"] == [{"id": "1", "name": "EDES"}]
    assert resp["payload"]["correlation_id"] == "c1"


# ── create_ontology ───────────────────────────────────────────────────────────

def test_create_ontology(svc):
    s, db = svc
    db.create_ontology.return_value = {"id": "2", "name": "NEW"}
    _call_handler(s, "create_ontology", {"name": "NEW", "correlation_id": "c2"})
    db.create_ontology.assert_called_once_with("NEW")
    [resp] = _response_payloads(s)
    assert resp["payload"]["data"]["name"] == "NEW"


# ── list_versions ─────────────────────────────────────────────────────────────

def test_list_versions(svc):
    s, db = svc
    db.list_versions.return_value = [{"id": "v1", "version_tag": "EDES-1.0.0"}]
    _call_handler(s, "list_versions", {"ontology_id": "ont-1", "correlation_id": "c3"})
    db.list_versions.assert_called_once_with("ont-1")
    [resp] = _response_payloads(s)
    assert len(resp["payload"]["data"]) == 1


# ── create_version ────────────────────────────────────────────────────────────

def test_create_version(svc):
    s, db = svc
    db.create_version.return_value = {"id": "v2", "version_tag": "EDES-2.0.0"}
    _call_handler(s, "create_version", {
        "ontology_id": "ont-1",
        "version_tag": "EDES-2.0.0",
        "schema_payload": None,
        "correlation_id": "c4",
    })
    db.create_version.assert_called_once_with("ont-1", "EDES-2.0.0", None)


# ── list_terms ────────────────────────────────────────────────────────────────

def test_list_terms(svc):
    s, db = svc
    db.list_terms.return_value = [{"code": "14749-6"}]
    _call_handler(s, "list_terms", {"ontology_version_id": "v-1", "correlation_id": "c5"})
    db.list_terms.assert_called_once_with("v-1")
    [resp] = _response_payloads(s)
    assert resp["payload"]["data"][0]["code"] == "14749-6"


# ── upload_ontology ───────────────────────────────────────────────────────────

def test_upload_ontology(svc):
    s, db = svc
    db.upload_ontology.return_value = {"ontology_id": "o1", "version_id": "v1", "terms_inserted": 5}
    _call_handler(s, "upload_ontology", {
        "ontology_id": "TEST",
        "version_tag": "TEST-1.0.0",
        "description": "",
        "terms": [],
        "correlation_id": "c6",
    })
    db.upload_ontology.assert_called_once_with("TEST", "TEST-1.0.0", "", [], [])
    [resp] = _response_payloads(s)
    assert resp["payload"]["data"]["terms_inserted"] == 5


def test_upload_ontology_forwards_relations(svc):
    s, db = svc
    db.upload_ontology.return_value = {"terms_inserted": 1, "relations_inserted": 1}
    rels = [{"source_code": "A", "target_code": "B", "type": "AFFECTS"}]
    _call_handler(s, "upload_ontology", {
        "ontology_id": "TEST",
        "version_tag": "TEST-1.0.0",
        "description": "d",
        "terms": [{"ontology_term_code": "A"}],
        "relations": rels,
        "correlation_id": "c6b",
    })
    db.upload_ontology.assert_called_once_with(
        "TEST", "TEST-1.0.0", "d", [{"ontology_term_code": "A"}], rels
    )


# ── get_graph ─────────────────────────────────────────────────────────────────

def test_get_graph(svc):
    s, db = svc
    db.get_graph.return_value = {"nodes": [{"id": "n1"}], "edges": []}
    _call_handler(s, "get_graph", {"correlation_id": "cg"})
    db.get_graph.assert_called_once()
    [resp] = _response_payloads(s)
    assert resp["payload"]["data"]["nodes"][0]["id"] == "n1"
    assert resp["payload"]["correlation_id"] == "cg"


# ── get_version_by_tag: found ─────────────────────────────────────────────────

def test_get_version_by_tag_found(svc):
    s, db = svc
    db.get_version_by_tag.return_value = {"id": "sys-1", "version_tag": "EDES-1.0.0"}
    _call_handler(s, "get_version_by_tag", {"version_tag": "EDES-1.0.0", "correlation_id": "c7"})
    [resp] = _response_payloads(s)
    assert resp["payload"]["data"]["id"] == "sys-1"


# ── get_version_by_tag: not found ─────────────────────────────────────────────

def test_get_version_by_tag_not_found(svc):
    s, db = svc
    db.get_version_by_tag.return_value = None
    _call_handler(s, "get_version_by_tag", {"version_tag": "MISSING", "correlation_id": "c8"})
    [resp] = _response_payloads(s)
    assert resp["payload"]["data"] is None
    assert "not found" in resp["payload"]["error"]


# ── Unknown message → error response ─────────────────────────────────────────

def test_unknown_message(svc):
    s, db = svc
    _call_handler(s, "totally_unknown", {"correlation_id": "c9"})
    [resp] = _response_payloads(s)
    assert "Unknown message" in resp["payload"]["error"]


# ── DB exception → error response ────────────────────────────────────────────

def test_db_exception_returns_error(svc):
    s, db = svc
    db.list_ontologies.side_effect = RuntimeError("DB is down")
    _call_handler(s, "list_ontologies", {"correlation_id": "c10"})
    [resp] = _response_payloads(s)
    assert "DB is down" in resp["payload"]["error"]
