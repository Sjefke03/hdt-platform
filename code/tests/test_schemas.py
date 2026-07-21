import pytest
from pydantic import ValidationError
from shared.schemas import (
    OntologyTermUpload, OntologyUpload, OntologyRelationUpload,
    ExecutableDefinitionEntry, ExecutableManifest,
    ServiceManifest,
    UserApiRequest, ManagementApiRequest, ExecutableRunnerRequest,
    DashboardSchema, WidgetSchema, WidgetRuleSchema,
    CreateDashboardBody, AddBindingBody,
)


# ── OntologyTermUpload ────────────────────────────────────────────────────────

def test_ontology_term_upload_valid():
    t = OntologyTermUpload(
        type="INPUT",
        ontology_term_code="14749-6",
        name="Plasma Glucose",
        description="Fasting plasma glucose",
    )
    assert t.ontology_term_code == "14749-6"


def test_ontology_term_upload_missing_name():
    with pytest.raises(ValidationError):
        OntologyTermUpload(
            type="INPUT",
            ontology_term_code="14749-6",
            description="No name provided",
        )


def test_ontology_term_upload_extra_fields_allowed():
    t = OntologyTermUpload(
        type="OUTPUT",
        ontology_term_code="X",
        name="X",
        description="X",
        unit="mmol/L",
        data_type="SCALAR",
    )
    assert t.unit == "mmol/L"  # extra fields stored via extra='allow'


# ── OntologyUpload ────────────────────────────────────────────────────────────

def test_ontology_upload_empty_terms():
    o = OntologyUpload(ontology_id="HDT-TEST", version_tag="HDT-TEST-1.0.0", terms=[])
    assert o.terms == []


def test_ontology_upload_with_description():
    o = OntologyUpload(
        ontology_id="HDT-TEST",
        version_tag="HDT-TEST-1.0.0",
        description="Test ontology",
        terms=[
            OntologyTermUpload(type="INPUT", ontology_term_code="X", name="X", description="X"),
        ],
    )
    assert o.description == "Test ontology"
    assert len(o.terms) == 1


def test_ontology_upload_relations_default_empty():
    o = OntologyUpload(ontology_id="HDT-TEST", version_tag="HDT-TEST-1.0.0", terms=[])
    assert o.relations == []


def test_ontology_upload_with_relations():
    o = OntologyUpload(
        ontology_id="HDT-TEST",
        version_tag="HDT-TEST-1.0.0",
        terms=[],
        relations=[{"source_code": "A", "target_code": "B", "type": "AFFECTS"}],
    )
    assert len(o.relations) == 1
    assert o.relations[0].type == "AFFECTS"


def test_ontology_relation_upload_missing_type():
    with pytest.raises(ValidationError):
        OntologyRelationUpload(source_code="A", target_code="B")


# ── ExecutableManifest ─────────────────────────────────────────────────────────────

VALID_MANIFEST = {
    "executable_id": "edes-cgm",
    "name": "EDES CGM",
    "version": "1.0.0",
    "description": "CGM model",
    "image_uri": "localhost:8005/edes-cgm:1.0.0",
    "ontology_version_tag": "EDES-HDT-1.0.0",
    "execution_command": ["julia", "run.jl"],
    "definitions": [],
}


def test_model_manifest_valid():
    m = ExecutableManifest(**VALID_MANIFEST)
    assert m.executable_id == "edes-cgm"


def test_model_manifest_missing_image_uri():
    bad = {k: v for k, v in VALID_MANIFEST.items() if k != "image_uri"}
    with pytest.raises(ValidationError):
        ExecutableManifest(**bad)


def test_model_manifest_env_vars_none():
    m = ExecutableManifest(**{**VALID_MANIFEST, "env_vars": None})
    assert m.env_vars is None


def test_model_manifest_nested_executable():
    # The image may be declared via the nested `executable` object (preferred vocabulary).
    nested = {k: v for k, v in VALID_MANIFEST.items()
              if k not in ("image_uri", "execution_command")}
    nested["executable"] = {
        "image_uri": "localhost:8005/edes-cgm:1.0.0",
        "execution_command": ["julia", "run.jl"],
    }
    m = ExecutableManifest(**nested)
    assert m.executable.image_uri == "localhost:8005/edes-cgm:1.0.0"
    # flat fields are mirrored for backward-compatible readers
    assert m.image_uri == "localhost:8005/edes-cgm:1.0.0"
    assert m.execution_command == ["julia", "run.jl"]


def test_model_manifest_flat_image_uri_populates_executable():
    # Legacy flat manifest still validates AND the nested executable is auto-populated.
    m = ExecutableManifest(**VALID_MANIFEST)
    assert m.executable is not None
    assert m.executable.image_uri == VALID_MANIFEST["image_uri"]


def test_manifest_accepts_legacy_model_id():
    # Legacy manifests name the slug field model_id; the alias
    # validator maps it onto executable_id so old manifests still upload.
    legacy = {k: v for k, v in VALID_MANIFEST.items() if k != "executable_id"}
    legacy["model_id"] = "edes-cgm"
    m = ExecutableManifest(**legacy)
    assert m.executable_id == "edes-cgm"


def test_model_manifest_missing_image_everywhere():
    bad = {k: v for k, v in VALID_MANIFEST.items() if k != "image_uri"}
    with pytest.raises(ValidationError):
        ExecutableManifest(**bad)   # no top-level image_uri and no executable → invalid


def test_model_manifest_with_definitions():
    m = ExecutableManifest(**{
        **VALID_MANIFEST,
        "definitions": [
            {"type": "INPUT", "ontology_term_code": "14749-6",
             "name": "Glucose", "description": "Plasma glucose", "required": True}
        ],
    })
    assert len(m.definitions) == 1
    assert m.definitions[0].ontology_term_code == "14749-6"


# ── ServiceManifest ───────────────────────────────────────────────────────────

def test_service_manifest_valid():
    s = ServiceManifest(
        service_id="cardiorespiratory",
        name="Cardiorespiratory",
        version="1.0.0",
        workflow_definition={"steps": {}, "inputs": {}, "outputs": {}},
    )
    assert s.service_id == "cardiorespiratory"


def test_service_manifest_missing_service_id():
    with pytest.raises(ValidationError):
        ServiceManifest(
            name="X",
            version="1.0.0",
            workflow_definition={},
        )


# ── Queue message schemas ─────────────────────────────────────────────────────

def test_user_api_request_defaults():
    m = UserApiRequest()
    assert m.message == "default"
    assert m.payload is None


def test_management_api_request_with_payload():
    m = ManagementApiRequest(message="list_executables", payload={"limit": 10})
    assert m.payload["limit"] == 10


def test_model_runner_request_empty():
    m = ExecutableRunnerRequest()
    assert m.message == "default"


# ── Dashboard schemas ─────────────────────────────────────────────────────────

def test_dashboard_schema_with_nested_widgets():
    d = DashboardSchema(
        id="d-001",
        service_id="s-001",
        name="My Dashboard",
        widgets=[
            WidgetSchema(
                id="w-001",
                component_key="TimeSeriesPanel",
                bindings=[],
                rules=[],
            )
        ],
    )
    assert len(d.widgets) == 1
    assert d.widgets[0].component_key == "TimeSeriesPanel"


def test_widget_rule_schema_any_dict_condition():
    r = WidgetRuleSchema(
        id="r-001",
        source_term_code="HDT-DIAG-IR",
        condition={"op": "gt", "value": 2.5},
        visual_state={"color": "red"},
        priority=1,
    )
    assert r.condition["op"] == "gt"


# ── Dashboard CRUD bodies ─────────────────────────────────────────────────────

def test_create_dashboard_body_valid():
    b = CreateDashboardBody(service_id="svc-1", name="Main")
    assert b.name == "Main"
    assert b.description is None


def test_create_dashboard_body_missing_name():
    with pytest.raises(ValidationError):
        CreateDashboardBody(service_id="svc-1")


def test_add_binding_body():
    b = AddBindingBody(term_code="14749-6", term_system="EDES-HDT-1.0.0")
    assert b.term_code == "14749-6"
