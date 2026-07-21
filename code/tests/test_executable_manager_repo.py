"""
Tests for executable_manager/repository.py — ExecutableRepository.
Uses SQLite in-memory DB via db_session_factory fixture from conftest.
"""
import uuid
import pytest
from shared.orm_models import ExecutableVersion, Notifiable, Term
from tests.conftest import (seed_data_type, seed_ontology, seed_ontology_system, seed_service,
                            seed_value_term)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _seed_term_prerequisites(db_session_factory):
    """Seed SCALAR DataType + OntologySystem so models can register term definitions."""
    with db_session_factory() as s:
        dt = seed_data_type(s, "SCALAR")
        dt_c = seed_data_type(s, "CONCEPT")
        ont = seed_ontology(s, "Canonical Ontology")
        sys_ = seed_ontology_system(s, ont.id, "LOINC", "1.0.0")
        s.commit()
        return str(sys_.id)


def _simple_manifest(executable_id="edes-cgm", image="localhost:5000/edes-cgm:1.0.0"):
    return {
        "executable_id": executable_id,
        "description": "Test model",
        "image_uri": image,
        "execution_command": ["julia", "run.jl"],
        "definitions": [],
    }


# ── list_executables ───────────────────────────────────────────────────────────────

def test_list_executables_empty(executable_repo):
    assert executable_repo.list_executables() == []


# ── upsert_executable ──────────────────────────────────────────────────────────────

def test_upsert_model_creates_model(executable_repo):
    version_id = executable_repo.upsert_executable(_simple_manifest())
    assert version_id  # non-empty UUID string


def test_upsert_model_list_executables(executable_repo):
    executable_repo.upsert_executable(_simple_manifest("m1", "img1:1.0"))
    result = executable_repo.list_executables()
    assert len(result) == 1
    assert result[0]["executable_id"] == "m1"
    assert result[0]["image_uri"] == "img1:1.0"


def test_upsert_model_re_upsert_creates_new_active_version(executable_repo, db_session_factory):
    first_vid = executable_repo.upsert_executable(_simple_manifest("m2", "img2:1.0"))
    second_vid = executable_repo.upsert_executable(_simple_manifest("m2", "img2:2.0"))
    assert first_vid != second_vid
    # Old version deactivated
    with db_session_factory() as s:
        old = s.query(ExecutableVersion).filter_by(id=uuid.UUID(first_vid)).first()
        new_ = s.query(ExecutableVersion).filter_by(id=uuid.UUID(second_vid)).first()
    assert old.is_active is False
    assert new_.is_active is True
    # list_executables returns only active version
    models = executable_repo.list_executables()
    m2 = next(m for m in models if m["executable_id"] == "m2")
    assert m2["image_uri"] == "img2:2.0"


def test_upsert_model_with_term_definition(executable_repo, db_session_factory):
    sys_id = _seed_term_prerequisites(db_session_factory)
    # Seed a Term in the DB
    from shared.orm_models import Term, DataType
    with db_session_factory() as s:
        dt = s.query(DataType).filter_by(name="SCALAR").first()
        term = Term(
            id=uuid.uuid4(), system_id=uuid.UUID(sys_id),
            code="8867-4", display_name="Heart Rate", term_class="OBSERVABLE",
        )
        s.add(term)
        s.flush()
        seed_value_term(s, term.id, dt.id)  # SCALAR value → value_term (v2 §1 / C2)
        s.commit()
    manifest = {
        "executable_id": "m-terms",
        "image_uri": "img:1.0",
        "definitions": [
            {"ontology_term_code": "8867-4", "type": "INPUT", "required": True},
        ],
    }
    version_id = executable_repo.upsert_executable(manifest)
    assert version_id
    m = executable_repo.get_executable("m-terms")
    assert len(m["definitions"]) == 1
    assert m["definitions"][0]["ontology_term_code"] == "8867-4"


# ── get_executable ─────────────────────────────────────────────────────────────────

def test_get_model_found(executable_repo):
    executable_repo.upsert_executable(_simple_manifest("get-me"))
    result = executable_repo.get_executable("get-me")
    assert result is not None
    assert result["executable_id"] == "get-me"


def test_get_model_not_found(executable_repo):
    result = executable_repo.get_executable("nonexistent")
    assert result is None


def test_get_model_returns_executable_object(executable_repo):
    executable_repo.upsert_executable(_simple_manifest("exec-shape", "img:9.9"))
    m = executable_repo.get_executable("exec-shape")
    # executable (Docker image) surfaced as a clearly-named object; flat key kept for back-compat
    assert m["executable"]["image_uri"] == "img:9.9"
    assert m["image_uri"] == "img:9.9"


def test_upsert_model_accepts_nested_executable(executable_repo):
    manifest = {
        "executable_id": "nested-exec",
        "description": "Test model",
        "executable": {"image_uri": "nested:1.0", "execution_command": ["julia", "run.jl"]},
        "definitions": [],
    }
    executable_repo.upsert_executable(manifest)
    m = executable_repo.get_executable("nested-exec")
    assert m["executable"]["image_uri"] == "nested:1.0"
    assert m["executable"]["execution_command"] == ["julia", "run.jl"]


# ── list_services ─────────────────────────────────────────────────────────────

def test_list_services_empty(executable_repo):
    assert executable_repo.list_services() == []


# ── upsert_service ────────────────────────────────────────────────────────────

def test_upsert_service_no_workflow(executable_repo):
    manifest = {
        "service_id": "cardiorespiratory",
        "version": "1.0.0",
        "workflow_definition": {"steps": {}, "inputs": {}, "outputs": {}},
    }
    svc_version_id = executable_repo.upsert_service(manifest)
    assert svc_version_id
    services = executable_repo.list_services()
    assert len(services) == 1
    assert services[0]["name"] == "cardiorespiratory"


def test_upsert_service_with_model_step(executable_repo):
    # Register model first, then service with a step referencing that model
    executable_repo.upsert_executable(_simple_manifest("step-model"))
    manifest = {
        "service_id": "step-svc",
        "version": "1.0.0",
        "workflow_definition": {
            "steps": {"step1": {"run": "step-model:main"}},
            "inputs": {},
            "outputs": {},
        },
    }
    svc_version_id = executable_repo.upsert_service(manifest)
    assert svc_version_id
    services = executable_repo.list_services()
    assert any(s["name"] == "step-svc" for s in services)


def test_upsert_service_re_upsert_deactivates_old(executable_repo):
    manifest = {"service_id": "svc-re", "version": "1.0.0",
                "workflow_definition": {"steps": {}, "inputs": {}, "outputs": {}}}
    v1 = executable_repo.upsert_service(manifest)
    manifest["version"] = "2.0.0"
    v2 = executable_repo.upsert_service(manifest)
    assert v1 != v2
    services = executable_repo.list_services()
    svc = next(s for s in services if s["name"] == "svc-re")
    assert svc["version_tag"] == "2.0.0"


def test_upsert_service_duplicate_version_rejected(executable_repo):
    manifest = {"service_id": "svc-dup", "version": "1.0.0",
                "workflow_definition": {"steps": {}, "inputs": {}, "outputs": {}}}
    executable_repo.upsert_service(manifest)
    with pytest.raises(ValueError, match="already has version"):
        executable_repo.upsert_service(manifest)
    # original version remains active and untouched
    services = executable_repo.list_services()
    svc = next(s for s in services if s["name"] == "svc-dup")
    assert svc["version_tag"] == "1.0.0"


# ── Service-scoped notifiable materialisation ───────────────────────────

ADVICE_CODE = "HDT-ADVICE-REDUCE-CARBS"


def _seed_advice_term(db_session_factory, code=ADVICE_CODE):
    with db_session_factory() as s:
        dt = seed_data_type(s, "CONCEPT")
        ont = seed_ontology(s)
        sys_ = seed_ontology_system(s, ont.id, "HDT-EDES", "1.0.0")
        s.add(Term(id=uuid.uuid4(), system_id=sys_.id,
                   code=code, display_name="Reduce carbs", term_class="OBSERVABLE"))
        s.commit()


def _manifest_with_notification(version="1.0.0", enabled=True, include=True, message="cut carbs"):
    out = {"type": "object", "outputSource": "calibrate/adv", "ontologyTermCode": ADVICE_CODE}
    if include:
        out["notification"] = {"condition_type": "PRESENT", "message": message,
                               "display_name": "Reduce carbs", "enabled_by_default": enabled}
    return {"service_id": "notif-svc", "version": version,
            "workflow_definition": {"steps": {}, "inputs": {}, "outputs": {"adv": out}}}


def test_upsert_service_materialises_notifiable(executable_repo, db_session_factory):
    _seed_advice_term(db_session_factory)
    executable_repo.upsert_service(_manifest_with_notification(enabled=True))
    with db_session_factory() as s:
        rows = s.query(Notifiable).all()
        assert len(rows) == 1
        assert rows[0].message == "cut carbs"
        assert rows[0].enabled_by_default is True
        assert rows[0].service_id is not None


def test_upsert_service_skips_output_without_notification(executable_repo, db_session_factory):
    _seed_advice_term(db_session_factory)
    executable_repo.upsert_service(_manifest_with_notification(include=False))
    with db_session_factory() as s:
        assert s.query(Notifiable).count() == 0


def test_upsert_service_prunes_undeclared_notifiable(executable_repo, db_session_factory):
    _seed_advice_term(db_session_factory)
    executable_repo.upsert_service(_manifest_with_notification(version="1.0.0"))
    # A new version that no longer declares the notification → the row is pruned.
    executable_repo.upsert_service(_manifest_with_notification(version="2.0.0", include=False))
    with db_session_factory() as s:
        assert s.query(Notifiable).count() == 0


def test_upsert_service_upserts_notifiable_in_place(executable_repo, db_session_factory):
    _seed_advice_term(db_session_factory)
    executable_repo.upsert_service(_manifest_with_notification(version="1.0.0", enabled=True))
    with db_session_factory() as s:
        first_id = s.query(Notifiable).one().id
    # New version changes the copy + default; same (service, term, condition) row is updated,
    # preserving its id (and thus any user_notifiable opt-ins referencing it).
    executable_repo.upsert_service(
        _manifest_with_notification(version="2.0.0", enabled=False, message="changed"))
    with db_session_factory() as s:
        nf = s.query(Notifiable).one()
        assert nf.id == first_id
        assert nf.message == "changed"
        assert nf.enabled_by_default is False
