from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Any, Dict

from shared.schemas import ExecutableManifest
import management_api.messaging_bridge as _bridge
from management_api.state import RequestBody
import management_api.state as _state

router = APIRouter()


class ExecutableUploadBody(BaseModel):
    manifest: Dict[str, Any]


@router.post("/executable/request")
def post_model_request(body: RequestBody):
    _state._service_instance.produce_management_executable_request(body.message, body.payload)
    return {"queued": "management.executable.request"}


@router.post("/executable/upload")
def post_model_upload(body: ExecutableUploadBody):
    try:
        manifest = ExecutableManifest(**body.manifest)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Manifest validation failed: {exc}")

    ont_result = _bridge._ontology_request("get_version_by_tag", {"version_tag": manifest.ontology_version_tag})
    version_data = ont_result.get("data")
    if not version_data or not version_data.get("id"):
        raise HTTPException(
            status_code=422,
            detail=(
                f"Ontology version '{manifest.ontology_version_tag}' does not exist. "
                "Upload the ontology via Ontology Management before registering a model."
            ),
        )

    # Terms are unique to one system, so a manifest legitimately spans the foundation
    # (LOINC/SNOMED/...) plus its own domain system. Validate definitions against the
    # union of all registered term codes rather than a single system's terms.
    graph_result = _bridge._ontology_request("get_graph", {})
    graph_data = graph_result.get("data") or {}
    known_codes = {n["code"] for n in graph_data.get("nodes", [])}
    if known_codes:
        unknown = [
            d.ontology_term_code for d in manifest.definitions
            if d.ontology_term_code not in known_codes
        ]
        if unknown:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Unknown ontology term codes: {unknown}. "
                    "Register these terms (in the foundation or the model's domain system) "
                    "before uploading the model."
                ),
            )

    payload = {**body.manifest, "ontology_version_id": version_data["id"]}
    _state._service_instance.produce_management_executable_upload(payload)
    return {"queued": "management.executable.upload", "executable_id": manifest.executable_id}


@router.get("/executable/list")
def get_model_list():
    return _bridge._executable_manager_request("list_executables", {})


@router.get("/executable/registry-status")
def get_registry_status():
    return _bridge._executable_manager_request("registry_check", {})
