from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Any, Dict

from shared.schemas import OntologyUpload
import management_api.messaging_bridge as _bridge
from management_api.state import RequestBody

router = APIRouter()


class OntologyUploadBody(BaseModel):
    ontology: Dict[str, Any]


@router.get("/ontology")
def get_ontologies():
    return _bridge._ontology_request("list_ontologies", {})


@router.get("/ontology/graph")
def get_ontology_graph():
    return _bridge._ontology_request("get_graph", {})


@router.get("/ontology/systems")
def get_ontology_systems():
    return _bridge._ontology_request("list_systems", {})


@router.get("/ontology/system/{system_id}/terms")
def get_ontology_system_terms(system_id: str, search: str = "", limit: int = 50, offset: int = 0):
    return _bridge._ontology_request("list_terms_for_system", {
        "system_id": system_id,
        "search": search,
        "limit": limit,
        "offset": offset,
    })


@router.get("/ontology/term/{term_id}/relations")
def get_ontology_term_relations(term_id: str):
    return _bridge._ontology_request("get_term_relations", {"term_id": term_id})


@router.post("/ontology")
def post_ontology(body: RequestBody):
    name = (body.payload or {}).get("name") or body.message
    return _bridge._ontology_request("create_ontology", {"name": name})


@router.post("/ontology/upload")
def post_ontology_upload(body: OntologyUploadBody):
    try:
        OntologyUpload(**body.ontology)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Ontology validation failed: {exc}")
    result = _bridge._ontology_request("upload_ontology", {
        "ontology_id": body.ontology["ontology_id"],
        "version_tag": body.ontology["version_tag"],
        "description": body.ontology.get("description", ""),
        "terms":       body.ontology.get("terms", []),
        "relations":   body.ontology.get("relations", []),
    })
    if result.get("error") and not result.get("data"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result


@router.get("/ontology/{ontology_id}/versions")
def get_ontology_versions(ontology_id: str):
    return _bridge._ontology_request("list_versions", {"ontology_id": ontology_id})


@router.post("/ontology/{ontology_id}/versions")
def post_ontology_version(ontology_id: str, body: RequestBody):
    payload = body.payload or {}
    return _bridge._ontology_request("create_version", {
        "ontology_id":    ontology_id,
        "version_tag":    payload.get("version_tag", ""),
        "schema_payload": payload.get("schema_payload"),
    })


@router.get("/ontology/version/{version_id}/terms")
def get_ontology_terms(version_id: str):
    return _bridge._ontology_request("list_terms", {"ontology_version_id": version_id})


@router.post("/ontology/version/{version_id}/terms")
def post_ontology_term(version_id: str, body: RequestBody):
    payload = body.payload or {}
    return _bridge._ontology_request("create_term", {
        "ontology_version_id": version_id,
        "code":         payload.get("code", ""),
        "data_type":    payload.get("data_type", ""),
        "display_name": payload.get("display_name", ""),
        "term_class":   payload.get("term_class", "OBSERVABLE"),
    })
