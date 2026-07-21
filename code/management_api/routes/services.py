from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Any, Dict

from shared.schemas import ServiceManifest
import management_api.messaging_bridge as _bridge
import management_api.state as _state

router = APIRouter()


class ServiceUploadBody(BaseModel):
    service_manifest: Dict[str, Any]


@router.get("/service/list")
def get_service_list():
    return _bridge._executable_manager_request("list_services", {})


@router.post("/service/upload")
def post_service_upload(body: ServiceUploadBody):
    try:
        manifest = ServiceManifest(**body.service_manifest)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=f"Manifest validation failed: {exc}")

    result = _bridge._service_upload_request(body.service_manifest)
    if result.get("status") == "ok":
        return {"status": "ok", "service_id": manifest.service_id,
                "version_id": result.get("version_id")}

    error = result.get("error") or "unknown error"
    if error == "timeout":
        raise HTTPException(status_code=504, detail="executable_manager timeout")
    if "already has version" in error:
        raise HTTPException(status_code=409, detail=error)
    raise HTTPException(status_code=422, detail=error)


@router.get("/services")
def get_services():
    return _bridge._mgmt_request("list_services", {})
