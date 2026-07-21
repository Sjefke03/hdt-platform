from pydantic import BaseModel, ConfigDict, model_validator
from typing import Any, Dict, List, Optional


# ── Ontology upload schema (matches ontology.json) ───────────────────────────

class OntologyTermUpload(BaseModel):
    """A single term entry from an ontology.json file."""
    model_config = ConfigDict(extra='allow')  # allow system/data_type/unit/etc.

    type: str                # "INPUT" | "OUTPUT" | "DIAGNOSIS"
    ontology_term_code: str
    name: str
    description: str

class OntologyRelationUpload(BaseModel):
    """An edge between two ontology terms, from an ontology.json file."""
    source_code: str
    target_code: str
    type: str                            # AFFECTS, DERIVED_FROM, TRIGGERED_BY, ESTIMATES, SAME_AS, ...
    source_system: Optional[str] = None  # defaults to the system being uploaded
    target_system: Optional[str] = None

class OntologyUpload(BaseModel):
    """Validates the ontology.json file format used when seeding a new ontology."""
    ontology_id: str           # e.g. "HDT-EDES"
    version_tag: str           # e.g. "HDT-EDES-1.0.0"
    description: Optional[str] = None
    terms: List[OntologyTermUpload]
    relations: List[OntologyRelationUpload] = []


# ── Model manifest schema (matches manifest.json) ────────────────────────────

class ExecutableDefinitionEntry(BaseModel):
    type: str                # "INPUT" | "OUTPUT" | "DIAGNOSIS"
    ontology_term_code: str  # e.g. "14749-6" or "HDT-EDES-PLASMA-GLUCOSE"
    name: str
    description: str
    required: bool = True
    unit: Optional[str] = None

class ExecutableSpec(BaseModel):
    """The runnable artifact (the Docker image) of an executable. The executable
    is the uploaded implementation; its ontology-coded I/O contract is carried by
    `definitions`, and this spec names the image that runs it."""
    image_uri: str                                  # Docker image URI, e.g. "edes-cgm:1.0.0"
    execution_command: List[str] = []
    env_vars: Optional[Dict[str, str]] = None


class ExecutableManifest(BaseModel):
    # An executable = the uploaded implementation. It declares its own I/O contract
    # (`definitions`, ontology term codes) and carries its runnable image in the
    # nested `executable` spec (preferred) or via the legacy top-level
    # image_uri/execution_command/env_vars (still accepted). The validator
    # normalizes so BOTH representations are always populated.
    model_config = ConfigDict(protected_namespaces=())

    executable_id: str             # unique slug, e.g. "edes-cgm"
    name: str
    version: str              # semver
    description: str
    ontology_version_tag: str # must match an existing ontology version, e.g. "HDT-EDES-1.0.0"
    executable: Optional[ExecutableSpec] = None
    # legacy top-level executable fields (kept for backward compatibility)
    image_uri: Optional[str] = None
    execution_command: Optional[List[str]] = None
    env_vars: Optional[Dict[str, str]] = None
    definitions: List[ExecutableDefinitionEntry]

    @model_validator(mode="before")
    @classmethod
    def _accept_legacy_model_id(cls, data):
        # legacy manifests name the slug field model_id
        if isinstance(data, dict) and "executable_id" not in data and "model_id" in data:
            data = dict(data)
            data["executable_id"] = data.pop("model_id")
        return data

    @model_validator(mode="after")
    def _normalize_executable(self):
        image = (self.executable.image_uri if self.executable else None) or self.image_uri
        if not image:
            raise ValueError(
                "manifest must declare the executable image "
                "(executable.image_uri or top-level image_uri)"
            )
        if self.executable is None:
            self.executable = ExecutableSpec(
                image_uri=image,
                execution_command=self.execution_command or [],
                env_vars=self.env_vars,
            )
        # mirror onto the legacy flat fields so existing readers keep working
        self.image_uri = image
        if self.execution_command is None:
            self.execution_command = self.executable.execution_command
        if self.env_vars is None:
            self.env_vars = self.executable.env_vars
        return self


# ── Dashboard read schemas ────────────────────────────────────────────────────

class WidgetDataBindingSchema(BaseModel):
    id: str
    term_id: str
    term_code: str
    term_name: Optional[str] = None
    unit: Optional[str] = None       # the bound term's canonical (unit_term-backed) display unit

class WidgetRuleSchema(BaseModel):
    id: str
    source_term_code: str
    target_term_code: Optional[str] = None       # the structural render target's term code
    target_render_key: Optional[str] = None       # its render_key (SVG group id the body map resolves)
    condition: Dict[str, Any]
    visual_state: Dict[str, Any]
    priority: int

class WidgetSchema(BaseModel):
    id: str
    component_key: str
    title: Optional[str] = None
    layout_config: Optional[Dict[str, Any]] = None
    display_config: Optional[Dict[str, Any]] = None
    bindings: List[WidgetDataBindingSchema] = []
    rules: List[WidgetRuleSchema] = []

class DashboardSchema(BaseModel):
    id: str
    service_id: str
    name: str
    description: Optional[str] = None
    widgets: List[WidgetSchema] = []

class DashboardListResponse(BaseModel):
    dashboards: List[DashboardSchema]

# ── Dashboard CRUD request bodies ────────────────────────────────────────────

class CreateDashboardBody(BaseModel):
    service_id: str
    name: str
    description: Optional[str] = None

class UpdateDashboardBody(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None

class CreateWidgetBody(BaseModel):
    component_key: str
    title: Optional[str] = None
    layout_config: Optional[Dict[str, Any]] = None
    display_config: Optional[Dict[str, Any]] = None

class UpdateWidgetBody(BaseModel):
    title: Optional[str] = None
    layout_config: Optional[Dict[str, Any]] = None
    display_config: Optional[Dict[str, Any]] = None

class AddBindingBody(BaseModel):
    term_code: str
    term_system: str

# Notifiables are no longer authored via an admin CRUD API — they are declared
# per-service on a workflow output in the manifest and materialised on service upload.

class VisualComponentSchema(BaseModel):
    id: str
    name: str
    component_key: str
    description: Optional[str] = None


class ManagementApiRequest(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class ManagementApiResponse(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class ManagementExecutableRequest(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class ManagementExecutableResponse(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class ManagementExecutableUpload(BaseModel):
    message: str = 'model_upload'
    manifest: Dict[str, Any]

class ManagementOrchestratorRequest(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class ManagementOrchestratorResponse(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class ExecutableManagerRequest(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class ExecutableManagerResponse(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class ExecutableOrchestratorPickup(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class ExecutableRunnerRequest(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class ExecutableRunnerResults(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class ExecutableRunnerStatus(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class UserApiRequest(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class UserApiResponse(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class UserIngressStream(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class UserExecutableRequest(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class UserExecutableResponse(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class UserNudgerRequest(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class UserNudgerResponse(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class UserNudgerUpdate(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class ManagementOntologyRequest(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class ManagementOntologyResponse(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class ExecutableOrchestratorStepComplete(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class ExecutableOrchestratorWorkflowComplete(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

class ServiceManifest(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    service_id: str
    name: str
    version: str
    description: str = ''
    ontology_version_tag: str = ''
    workflow_definition: Dict[str, Any]

class ManagementServiceUpload(BaseModel):
    message: str = 'service_upload'
    service_manifest: Dict[str, Any]
    correlation_id: Optional[str] = None

class ManagementServiceResponse(BaseModel):
    message: str = 'default'
    payload: Optional[Dict[str, Any]] = None

SCHEMA_MAP = {
    "ManagementApiRequest": ManagementApiRequest,
    "ManagementApiResponse": ManagementApiResponse,
    "ManagementExecutableRequest": ManagementExecutableRequest,
    "ManagementExecutableResponse": ManagementExecutableResponse,
    "ManagementExecutableUpload": ManagementExecutableUpload,
    "ManagementOrchestratorRequest": ManagementOrchestratorRequest,
    "ManagementOrchestratorResponse": ManagementOrchestratorResponse,
    "ExecutableManagerRequest": ExecutableManagerRequest,
    "ExecutableManagerResponse": ExecutableManagerResponse,
    "ExecutableOrchestratorPickup": ExecutableOrchestratorPickup,
    "ExecutableRunnerRequest": ExecutableRunnerRequest,
    "ExecutableRunnerResults": ExecutableRunnerResults,
    "ExecutableRunnerStatus": ExecutableRunnerStatus,
    "UserApiRequest": UserApiRequest,
    "UserApiResponse": UserApiResponse,
    "UserIngressStream": UserIngressStream,
    "UserExecutableRequest": UserExecutableRequest,
    "UserExecutableResponse": UserExecutableResponse,
    "UserNudgerRequest": UserNudgerRequest,
    "UserNudgerResponse": UserNudgerResponse,
    "UserNudgerUpdate": UserNudgerUpdate,
    "ManagementOntologyRequest": ManagementOntologyRequest,
    "ManagementOntologyResponse": ManagementOntologyResponse,
    "ExecutableOrchestratorStepComplete": ExecutableOrchestratorStepComplete,
    "ExecutableOrchestratorWorkflowComplete": ExecutableOrchestratorWorkflowComplete,
    "ManagementServiceUpload": ManagementServiceUpload,
    "ManagementServiceResponse": ManagementServiceResponse,
}
