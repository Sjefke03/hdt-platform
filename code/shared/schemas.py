from pydantic import BaseModel, ConfigDict, Field, model_validator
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

# ── SBML executable format (documentation/v4/executable-formats.md) ──────────
#
# An `sbml` executable is a *document*, not an image: the SBML model plus a
# declarative binding that says how to simulate it, which request inputs feed
# which model targets, and what to read back out. The runner compiles the
# document once per process and caches it, so a run costs an integration instead
# of a container lifecycle. Everything above the runner (ontology-coded I/O,
# workflows, the queue protocol) is format-blind.

class SbmlSimulation(BaseModel):
    """How to integrate the model. Times are in the model's own time unit;
    `time_scale` converts that unit to MINUTES for the emitted series, which is
    the time base every other HDT model already speaks."""
    start: float = 0.0
    end: float = 1.0
    steps: int = 100                       # output points - 1
    integrator: str = "cvode"              # cvode | gillespie — recorded, cvode is what runs
    absolute_tolerance: Optional[float] = None
    relative_tolerance: Optional[float] = None
    steady_state: bool = False             # solve to steady state instead of a time course
    time_scale: float = 1.0
    max_wall_ms: int = 10000               # per-run integration budget


class SbmlParameter(BaseModel):
    """Binds one model target (a parameter, a species initial value, a compartment)
    to a request input, a constant, or just a default. Exactly one *source* may be
    named: `input` or `const`; with neither, `default` is the value.

    `apply` says *when* the value is written. `"direct"` (the default) writes the
    current value, which is what a rate constant or an activity factor needs.
    `"initial"` writes the model's **initial** value and re-initialises, which is
    the only thing that works for a target the document's `InitialAssignment`s
    read — body weight in a PBPK model feeds body surface area, organ volumes and
    blood flows, all computed once at initialisation. Written directly, such a
    target changes nothing at all and the run silently answers for the model's
    default patient (see executable-formats.md §3.3)."""
    target: str
    input: Optional[str] = None            # input key, ontology term code, or dotted path
    const: Optional[float] = None
    default: Optional[float] = None
    unit: Optional[str] = None
    min: Optional[float] = None
    max: Optional[float] = None
    apply: str = "direct"                  # direct | initial

    @model_validator(mode="after")
    def _one_source(self):
        if self.apply not in ("direct", "initial"):
            raise ValueError(
                f"sbml parameter '{self.target}': apply must be 'direct' or 'initial', "
                f"got {self.apply!r}"
            )
        if self.input is not None and self.const is not None:
            raise ValueError(
                f"sbml parameter '{self.target}': declare either `input` or `const`, not both"
            )
        if self.input is None and self.const is None and self.default is None:
            raise ValueError(
                f"sbml parameter '{self.target}': needs one of `input`, `const` or `default`"
            )
        return self


class SbmlDerived(BaseModel):
    """A covariate → parameter formula, evaluated against the resolved inputs
    before the run (e.g. a genotype pair → an enzyme activity factor)."""
    target: str
    formula: str


class SbmlOutput(BaseModel):
    """One declared output. `selection` reads the time course directly (use the
    bracketed form `[S]` for a concentration — `S` is the amount and silently
    differs); `expr` computes a scalar from the finished course in the sandboxed
    evaluator. Exactly one of the two."""
    name: str
    kind: str = "series"                   # series | scalar
    selection: Optional[str] = None
    expr: Optional[str] = None
    unit: Optional[str] = None
    scale: float = 1.0

    @model_validator(mode="after")
    def _selection_or_expr(self):
        if bool(self.selection) == bool(self.expr):
            raise ValueError(
                f"sbml output '{self.name}': declare exactly one of `selection` or `expr`"
            )
        if self.kind not in ("series", "scalar"):
            raise ValueError(f"sbml output '{self.name}': kind must be 'series' or 'scalar'")
        if self.expr and self.kind != "scalar":
            raise ValueError(f"sbml output '{self.name}': an `expr` output is always a scalar")
        return self


class SbmlInputRange(BaseModel):
    """The validated domain of an input — a credibility guardrail, carried so the
    platform can say *where* a model's predictions were shown to hold."""
    input: str
    min: Optional[float] = None
    max: Optional[float] = None
    context: Optional[str] = None


class SbmlProvenance(BaseModel):
    """Where the document came from. Required for an sbml executable: the model
    travels inside the platform, so its licence has to travel with it (§8)."""
    model_config = ConfigDict(extra='allow')

    source_repository: Optional[str] = None
    source_commit: Optional[str] = None
    source_path: Optional[str] = None
    license: Optional[str] = None
    attribution: Optional[str] = None
    doi: Optional[str] = None


def refuse_rust_only(spec: Dict[str, Any]) -> None:
    """Refuse the parts of the format only the Rust runner has. Ignoring one would be worse:
    without its meals or its fit, a model runs and answers a different question."""
    simulation = spec.get("simulation")
    simulation = simulation if isinstance(simulation, dict) else {}
    parameters = [p for p in spec.get("parameters") or [] if isinstance(p, dict)]
    found = [k for k in ("schedule", "fit") if spec.get(k) is not None]
    found += [k for k in ("interval", "end_input", "end_after_schedule") if simulation.get(k) is not None]
    found += ["fallback_inputs"] if any(p.get("fallback_inputs") for p in parameters) else []
    if found:
        raise ValueError(f"sbml `{found[0]}` runs on the Rust services only")


class SbmlSpec(BaseModel):
    """The `sbml` format's artifact: the document plus its simulation/parameter/
    output binding. The document arrives inline, base64-encoded, or as a path the
    uploader resolves — exactly one of the three."""
    document: Optional[str] = None
    document_base64: Optional[str] = None
    document_path: Optional[str] = None
    checksum: Optional[str] = None         # "sha256:…", verified when present

    simulation: SbmlSimulation = Field(default_factory=SbmlSimulation)
    parameters: List[SbmlParameter] = []
    derived: List[SbmlDerived] = []
    outputs: List[SbmlOutput] = []
    input_ranges: List[SbmlInputRange] = []
    provenance: Optional[SbmlProvenance] = None

    @model_validator(mode="before")
    @classmethod
    def _runs_on_these_services(cls, spec):
        if isinstance(spec, dict):
            refuse_rust_only(spec)
        return spec

    @model_validator(mode="after")
    def _exactly_one_document_source(self):
        sources = [s for s in ("document", "document_base64", "document_path")
                   if getattr(self, s)]
        if len(sources) != 1:
            raise ValueError(
                "sbml spec must declare exactly one of document, document_base64 "
                f"or document_path (found {len(sources)})"
            )
        if not self.outputs:
            raise ValueError("sbml spec must declare at least one output")
        return self


class ExecutableSpec(BaseModel):
    """The runnable artifact of an executable. The executable is the uploaded
    implementation; its ontology-coded I/O contract is carried by `definitions`,
    and this spec says how to run it: a Docker image (`format: "docker"`, the
    default, so every pre-format manifest stays valid) or an SBML document
    (`format: "sbml"`)."""
    format: str = "docker"
    image_uri: Optional[str] = None                 # Docker image URI, e.g. "edes-cgm:1.0.0"
    execution_command: List[str] = []
    env_vars: Optional[Dict[str, str]] = None
    sbml: Optional[SbmlSpec] = None

    @model_validator(mode="after")
    def _format_fields_match(self):
        # Both directions, so neither format can carry the other's fields and have
        # them silently ignored by a runner that dispatches on `format`.
        if self.format == "docker":
            if not self.image_uri:
                raise ValueError("executable.image_uri is required for format 'docker'")
            if self.sbml is not None:
                raise ValueError("executable.sbml must be absent for format 'docker'")
        elif self.format == "sbml":
            if self.sbml is None:
                raise ValueError("executable.sbml is required for format 'sbml'")
            if self.image_uri:
                raise ValueError("executable.image_uri must be absent for format 'sbml'")
        else:
            raise ValueError(
                f"unknown executable format '{self.format}' (expected 'docker' or 'sbml')"
            )
        return self


class ExecutableManifest(BaseModel):
    # An executable = the uploaded implementation. It declares its own I/O contract
    # (`definitions`, ontology term codes) and carries its runnable artifact in the
    # nested `executable` spec (preferred) or, for the docker format, via the legacy
    # top-level image_uri/execution_command/env_vars (still accepted). For docker the
    # validator normalizes so BOTH representations are always populated; the sbml
    # format exists only in the nested spec, as it has no image to mirror.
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
        # An sbml executable has no image at all, and the legacy flat fields never
        # applied to it — leave the spec exactly as declared.
        if self.executable is not None and self.executable.format != "docker":
            if self.image_uri or self.execution_command or self.env_vars:
                raise ValueError(
                    f"manifest declares format '{self.executable.format}' but also carries "
                    "the legacy top-level docker fields (image_uri/execution_command/env_vars)"
                )
            return self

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
