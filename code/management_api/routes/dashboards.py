from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from typing import Any, Dict, Optional

from shared.schemas import (
    CreateDashboardBody, UpdateDashboardBody,
    CreateWidgetBody, UpdateWidgetBody, AddBindingBody,
)
import management_api.messaging_bridge as _bridge

router = APIRouter()


class DashboardUploadBody(BaseModel):
    dashboard: Dict[str, Any]


@router.get("/visual-components")
def get_visual_components():
    return _bridge._mgmt_request("list_visual_components", {})


@router.get("/terms")
def get_terms(system: Optional[str] = None):
    return _bridge._mgmt_request("list_terms", {"system_name": system})


@router.get("/service/{service_id}/terms")
def get_service_terms(service_id: str):
    return _bridge._mgmt_request("list_service_terms", {"service_id": service_id})


@router.get("/service/{service_id}/dashboards")
def get_service_dashboards_mgmt(service_id: str):
    return _bridge._mgmt_request("list_dashboards", {"service_id": service_id})


@router.post("/dashboard")
def post_dashboard(body: CreateDashboardBody):
    return _bridge._mgmt_request("create_dashboard", body.model_dump())


@router.put("/dashboard/{dashboard_id}")
def put_dashboard(dashboard_id: str, body: UpdateDashboardBody):
    return _bridge._mgmt_request("update_dashboard", {"dashboard_id": dashboard_id, **body.model_dump(exclude_none=True)})


@router.post("/dashboard/{dashboard_id}/widget")
def post_widget(dashboard_id: str, body: CreateWidgetBody):
    return _bridge._mgmt_request("create_widget", {"dashboard_id": dashboard_id, **body.model_dump()})


@router.put("/widget/{widget_id}")
def put_widget(widget_id: str, body: UpdateWidgetBody):
    return _bridge._mgmt_request("update_widget", {"widget_id": widget_id, **body.model_dump(exclude_none=True)})


@router.delete("/widget/{widget_id}")
def delete_widget_route(widget_id: str):
    return _bridge._mgmt_request("delete_widget", {"widget_id": widget_id})


@router.post("/widget/{widget_id}/binding")
def post_widget_binding(widget_id: str, body: AddBindingBody):
    return _bridge._mgmt_request("add_widget_binding", {"widget_id": widget_id, **body.model_dump()})


@router.post("/dashboard/upload")
def post_dashboard_upload(body: DashboardUploadBody):
    result = _bridge._mgmt_request("upload_dashboard", {"definition": body.dashboard})
    if result.get("error"):
        raise HTTPException(status_code=400, detail=result["error"])
    return result
