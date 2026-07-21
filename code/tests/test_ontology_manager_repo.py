"""
Tests for ontology_manager/repository.py — OntologyRepository.
Uses SQLite in-memory DB via db_session_factory fixture from conftest.
"""
import uuid
import pytest
from tests.conftest import seed_data_type, seed_ontology, seed_ontology_system
from ontology_manager.repository import OntologyRepository


# ── _classify (operational kind) ──────────────────────────────────────────────

def test_classify_bundle_is_value():
    """A BUNDLE-typed term is operational VALUE (gets a value_term row), so the fitted-
    parameter bundle is an addressable observable — not a CONCEPT."""
    assert OntologyRepository._classify({"data_type": "BUNDLE"}) == "VALUE"
    assert OntologyRepository._classify({"data_type": "SCALAR"}) == "VALUE"
    assert OntologyRepository._classify({"type": "PANEL"}) == "PANEL"
    assert OntologyRepository._classify({"data_type": "CONCEPT"}) == "CONCEPT"
    assert OntologyRepository._classify({}) == "CONCEPT"


# ── create_ontology ───────────────────────────────────────────────────────────

def test_create_ontology(ontology_repo):
    result = ontology_repo.create_ontology("LOINC")
    assert result["name"] == "LOINC"
    assert result["id"]


def test_create_ontology_idempotent(ontology_repo):
    first = ontology_repo.create_ontology("SNOMED")
    second = ontology_repo.create_ontology("SNOMED")
    assert first["id"] == second["id"]


# ── list_ontologies ───────────────────────────────────────────────────────────

def test_list_ontologies_empty(ontology_repo):
    assert ontology_repo.list_ontologies() == []


def test_list_ontologies_populated(ontology_repo):
    ontology_repo.create_ontology("LOINC")
    ontology_repo.create_ontology("EDES")
    result = ontology_repo.list_ontologies()
    names = [r["name"] for r in result]
    assert "LOINC" in names
    assert "EDES" in names


# ── create_version / list_versions ───────────────────────────────────────────

def test_create_version(ontology_repo):
    ont = ontology_repo.create_ontology("LOINC-V")
    result = ontology_repo.create_version(ont["id"], "1.0.0", {})
    assert result["version_tag"] == "1.0.0"
    assert result["ontology_id"] == ont["id"]


def test_list_versions(ontology_repo):
    ont = ontology_repo.create_ontology("LOINC-LIST")
    ontology_repo.create_version(ont["id"], "1.0.0", {})
    ontology_repo.create_version(ont["id"], "2.0.0", {})
    versions = ontology_repo.list_versions(ont["id"])
    tags = [v["version_tag"] for v in versions]
    assert "1.0.0" in tags
    assert "2.0.0" in tags


# ── upload_ontology ───────────────────────────────────────────────────────────

def _seed_prerequisites(db_session_factory):
    """Seed Canonical Ontology + CONCEPT DataType needed by upload_ontology."""
    with db_session_factory() as s:
        seed_data_type(s, "CONCEPT")
        seed_data_type(s, "SCALAR")
        seed_ontology(s, "Canonical Ontology")
        s.commit()


def test_upload_ontology_inserts_terms(ontology_repo, db_session_factory):
    _seed_prerequisites(db_session_factory)
    terms = [
        {"ontology_term_code": "8867-4", "name": "Heart Rate", "data_type": "SCALAR"},
        {"ontology_term_code": "14749-6", "name": "Glucose", "data_type": "SCALAR"},
    ]
    result = ontology_repo.upload_ontology("LOINC", "1.0.0", "LOINC codes", terms)
    assert result["terms_inserted"] == 2
    assert result["version_id"]


def test_upload_ontology_idempotent_terms(ontology_repo, db_session_factory):
    _seed_prerequisites(db_session_factory)
    terms = [{"ontology_term_code": "8867-4", "name": "Heart Rate", "data_type": "SCALAR"}]
    ontology_repo.upload_ontology("LOINC", "1.0.0", "", terms)
    result2 = ontology_repo.upload_ontology("LOINC", "1.0.0", "", terms)
    assert result2["terms_inserted"] == 0


def test_upload_ontology_no_canonical_raises(ontology_repo):
    with pytest.raises(RuntimeError, match="Canonical Ontology not found"):
        ontology_repo.upload_ontology("X", "1.0.0", "", [])


# ── list_terms ────────────────────────────────────────────────────────────────

def test_list_terms(ontology_repo, db_session_factory):
    _seed_prerequisites(db_session_factory)
    terms = [
        {"ontology_term_code": "8867-4", "name": "Heart Rate", "data_type": "SCALAR"},
    ]
    result = ontology_repo.upload_ontology("LOINC-T", "1.0.0", "", terms)
    listed = ontology_repo.list_terms(result["version_id"])
    assert len(listed) == 1
    assert listed[0]["code"] == "8867-4"
    assert listed[0]["data_type"] == "SCALAR"


def test_list_terms_empty_version(ontology_repo, db_session_factory):
    with db_session_factory() as s:
        ont = seed_ontology(s, "Empty-Ont")
        sys_ = seed_ontology_system(s, ont.id, "EMPTY", "1.0.0")
        s.commit()
        sys_id = str(sys_.id)
    result = ontology_repo.list_terms(sys_id)
    assert result == []


# ── get_version_by_tag ────────────────────────────────────────────────────────

def test_get_version_by_tag_found(ontology_repo, db_session_factory):
    _seed_prerequisites(db_session_factory)
    ontology_repo.upload_ontology("LOINC-TAG", "2.5.0", "", [])
    result = ontology_repo.get_version_by_tag("2.5.0")
    assert result is not None
    assert result["version_tag"] == "2.5.0"


def test_get_version_by_tag_not_found(ontology_repo):
    result = ontology_repo.get_version_by_tag("99.99.99")
    assert result is None


# ── relations ─────────────────────────────────────────────────────────────────

def test_upload_ontology_inserts_relations(ontology_repo, db_session_factory):
    _seed_prerequisites(db_session_factory)
    terms = [
        {"ontology_term_code": "A", "name": "Term A", "data_type": "SCALAR"},
        {"ontology_term_code": "B", "name": "Term B", "data_type": "SCALAR"},
    ]
    relations = [{"source_code": "A", "target_code": "B", "type": "AFFECTS"}]
    result = ontology_repo.upload_ontology("REL", "1.0.0", "", terms, relations)
    assert result["relations_inserted"] == 1
    assert result["relations_skipped"] == []


def test_upload_ontology_unresolved_relation_skipped(ontology_repo, db_session_factory):
    _seed_prerequisites(db_session_factory)
    terms = [{"ontology_term_code": "A", "name": "Term A", "data_type": "SCALAR"}]
    relations = [{"source_code": "A", "target_code": "MISSING", "type": "AFFECTS"}]
    result = ontology_repo.upload_ontology("REL2", "1.0.0", "", terms, relations)
    assert result["terms_inserted"] == 1
    assert result["relations_inserted"] == 0
    assert len(result["relations_skipped"]) == 1
    assert "MISSING" in result["relations_skipped"][0]["reason"]


def test_upload_ontology_cross_system_relation(ontology_repo, db_session_factory):
    _seed_prerequisites(db_session_factory)
    # Upload the target system first, then a system referencing it by target_system.
    ontology_repo.upload_ontology(
        "LOINC", "L1", "", [{"ontology_term_code": "X", "name": "X", "data_type": "SCALAR"}]
    )
    terms = [{"ontology_term_code": "X", "name": "Local X", "data_type": "SCALAR"}]
    relations = [{"source_code": "X", "target_code": "X",
                  "target_system": "LOINC", "type": "SAME_AS"}]
    result = ontology_repo.upload_ontology("EDES", "E1", "", terms, relations)
    assert result["relations_inserted"] == 1
    assert result["relations_skipped"] == []


def test_upload_ontology_relations_idempotent(ontology_repo, db_session_factory):
    _seed_prerequisites(db_session_factory)
    terms = [
        {"ontology_term_code": "A", "name": "A", "data_type": "SCALAR"},
        {"ontology_term_code": "B", "name": "B", "data_type": "SCALAR"},
    ]
    relations = [{"source_code": "A", "target_code": "B", "type": "AFFECTS"}]
    ontology_repo.upload_ontology("REL3", "1.0.0", "", terms, relations)
    result2 = ontology_repo.upload_ontology("REL3", "1.0.0", "", terms, relations)
    assert result2["relations_inserted"] == 0


# ── get_graph ─────────────────────────────────────────────────────────────────

def test_get_graph_empty(ontology_repo):
    graph = ontology_repo.get_graph()
    assert graph == {"nodes": [], "edges": []}


def test_get_graph_populated(ontology_repo, db_session_factory):
    _seed_prerequisites(db_session_factory)
    terms = [
        {"ontology_term_code": "A", "name": "Term A", "data_type": "SCALAR"},
        {"ontology_term_code": "B", "name": "Term B", "data_type": "SCALAR"},
    ]
    relations = [{"source_code": "A", "target_code": "B", "type": "AFFECTS"}]
    ontology_repo.upload_ontology("GRAPH", "1.0.0", "", terms, relations)
    graph = ontology_repo.get_graph()
    assert len(graph["nodes"]) == 2
    assert len(graph["edges"]) == 1
    node = graph["nodes"][0]
    for field in ("id", "code", "name", "system", "system_id", "data_type"):
        assert field in node
    assert graph["nodes"][0]["system"] == "GRAPH"
    edge = graph["edges"][0]
    assert edge["type"] == "AFFECTS"
    assert edge["source"] and edge["target"]


def test_cross_foundation_relation_chain(ontology_repo, db_session_factory):
    """A relation chain spanning three systems (LOINC -> QUDT -> UCUM) resolves
    when each target system is uploaded before the file that references it."""
    _seed_prerequisites(db_session_factory)
    ontology_repo.upload_ontology(
        "UCUM", "UCUM-2024", "",
        [{"ontology_term_code": "mmol/L", "name": "millimole per litre", "data_type": "CONCEPT"}],
    )
    r_qudt = ontology_repo.upload_ontology(
        "QUDT", "QUDT-2.1", "",
        [{"ontology_term_code": "MilliMOL-PER-L", "name": "Millimole per Litre", "data_type": "CONCEPT"}],
        [{"source_code": "MilliMOL-PER-L", "target_code": "mmol/L",
          "target_system": "UCUM", "type": "HAS_UCUM_CODE"}],
    )
    r_loinc = ontology_repo.upload_ontology(
        "LOINC", "LOINC-2024", "",
        [{"ontology_term_code": "14749-6", "name": "Plasma Glucose", "data_type": "TIME_SERIES"}],
        [{"source_code": "14749-6", "target_code": "MilliMOL-PER-L",
          "target_system": "QUDT", "type": "HAS_QUANTITY_KIND"}],
    )
    assert r_qudt["relations_inserted"] == 1 and r_qudt["relations_skipped"] == []
    assert r_loinc["relations_inserted"] == 1 and r_loinc["relations_skipped"] == []
    graph = ontology_repo.get_graph()
    assert len(graph["nodes"]) == 3
    assert {e["type"] for e in graph["edges"]} == {"HAS_UCUM_CODE", "HAS_QUANTITY_KIND"}
    ids = {n["id"] for n in graph["nodes"]}
    assert all(e["source"] in ids and e["target"] in ids for e in graph["edges"])
