//! management_api: the HTTP gateway for administrators. Unlike user_api, it passes a service's
//! error on with status 200, because the admin UI reads it from the body.

mod manifests;

use std::sync::Arc;
use std::time::Duration;

use axum::body::Bytes;
use axum::extract::{Path, State};
use axum::routing::{delete, get, post, put, MethodRouter};
use axum::{Json, Router};
use hdt_shared::bus::Bus;
use hdt_shared::http::{ApiError, Fields, Gateway, Params};
use hdt_shared::json::{truthy, Get, Obj};
use hdt_shared::{json, Result, Value};
use uuid::Uuid;

const DATA: &str = "management.api.request";
const EXECUTABLES: &str = "management.executable.request";
const ORCHESTRATOR: &str = "management.orchestrator.request";
const ONTOLOGY: &str = "management.ontology.request";

type Api = State<Arc<Gateway>>;
type Reply = Result<Json<Value>, ApiError>;

/// Send a body built around a correlation id and wait for the answer to it.
async fn send(g: &Gateway, queue: &str, seconds: u64, on_timeout: Value, body: impl FnOnce(&str) -> Value) -> Result<Value, ApiError> {
    let id = &Uuid::new_v4().to_string()[..8];
    let answer = g.ask(id, Duration::from_secs(seconds), queue, &body(id)).await?;
    Ok(answer.map_or(on_timeout, Arc::unwrap_or_clone))
}

async fn ask(g: &Gateway, queue: &str, message: &str, mut payload: Value) -> Result<Value, ApiError> {
    let (seconds, on_timeout) = match queue {
        ONTOLOGY => (3, json!({"data": [], "error": "timeout"})),
        EXECUTABLES => (3, json!({"data": null, "error": "timeout"})),
        _ => (5, json!({"error": "timeout"})),
    };
    let body = |id: &str| {
        payload["correlation_id"] = json!(id);
        json!({"message": message, "payload": payload})
    };
    send(g, queue, seconds, on_timeout, body).await
}

/// A GET without parameters.
fn query(queue: &'static str, message: &'static str) -> MethodRouter<Arc<Gateway>> {
    get(move |State(g): Api| async move { ask(&g, queue, message, json!({})).await.map(Json) })
}

/// A route whose only parameter is the id in its path.
fn by_id(queue: &'static str, message: &'static str, key: &'static str) -> MethodRouter<Arc<Gateway>> {
    get(move |g: Api, id: Path<String>| one(g, id, queue, message, key))
}

async fn one(State(g): Api, Path(id): Path<String>, queue: &str, message: &str, key: &str) -> Reply {
    ask(&g, queue, message, json!({key: id})).await.map(Json)
}

fn message_body(body: &Bytes) -> Result<(String, Value), ApiError> {
    let mut f = Fields::body(body)?;
    let parts = (f.str_or("message", "default"), f.opt_obj("payload"));
    f.finish()?;
    Ok(parts)
}

/// Queue a message as given, without waiting for an answer.
fn relay(queue: &'static str) -> MethodRouter<Arc<Gateway>> {
    post(move |State(g): Api, body: Bytes| async move {
        let (message, payload) = message_body(&body)?;
        let payload = if truthy(&payload) { payload } else { json!({"status": "ok"}) };
        g.bus.publish(queue, &message, payload).await?;
        Ok::<_, ApiError>(Json(json!({"queued": queue})))
    })
}

/// The object at `key` of a request body.
fn upload(body: &Bytes, key: &str) -> Result<Obj, ApiError> {
    let mut f = Fields::body(body)?;
    let value = f.obj(key);
    f.finish()?;
    Ok(value.as_object().cloned().unwrap_or_default())
}

/// Leave out fields that were not given, for updates.
fn given(mut payload: Value) -> Value {
    if let Value::Object(o) = &mut payload {
        o.retain(|_, v| !v.is_null());
    }
    payload
}

async fn executable_runs(State(g): Api) -> Reply {
    let body = |id: &str| json!({"message": "query_executable_runs", "payload": {"correlation_id": id, "limit": 50}});
    send(&g, DATA, 3, json!({"runs": []}), body).await.map(Json)
}

async fn terms(State(g): Api, q: Params) -> Reply {
    ask(&g, DATA, "list_terms", json!({"system_name": q.opt("system")})).await.map(Json)
}

async fn leaderboard(State(g): Api, q: Params) -> Reply {
    let payload = json!({"predicted_term_code": q.required("term")?, "min_points": q.int("min_points", 3)?});
    ask(&g, DATA, "cohort_leaderboard", payload).await.map(Json)
}

async fn patient(State(g): Api, q: Params) -> Reply {
    let payload = json!({"predicted_term_code": q.required("term")?, "user_id": q.required("user_id")?});
    ask(&g, DATA, "cohort_patient_detail", payload).await.map(Json)
}

async fn create_dashboard(State(g): Api, body: Bytes) -> Reply {
    let mut f = Fields::body(&body)?;
    let payload = json!({"service_id": f.str("service_id"), "name": f.str("name"), "description": f.opt_str("description")});
    f.finish()?;
    ask(&g, DATA, "create_dashboard", payload).await.map(Json)
}

async fn update_dashboard(State(g): Api, Path(id): Path<String>, body: Bytes) -> Reply {
    let mut f = Fields::body(&body)?;
    let payload = json!({"dashboard_id": id, "name": f.opt_str("name"), "description": f.opt_str("description")});
    f.finish()?;
    ask(&g, DATA, "update_dashboard", given(payload)).await.map(Json)
}

async fn upload_dashboard(State(g): Api, body: Bytes) -> Reply {
    let definition = upload(&body, "dashboard")?;
    let answer = ask(&g, DATA, "upload_dashboard", json!({"definition": definition})).await?;
    match answer.get("error").filter(|e| truthy(e)) {
        Some(e) => Err(ApiError::new(400, e.clone())),
        None => Ok(Json(answer)),
    }
}

async fn create_widget(State(g): Api, Path(id): Path<String>, body: Bytes) -> Reply {
    let mut f = Fields::body(&body)?;
    let payload = json!({"dashboard_id": id, "component_key": f.str("component_key"), "title": f.opt_str("title"),
        "layout_config": f.opt_obj("layout_config"), "display_config": f.opt_obj("display_config")});
    f.finish()?;
    ask(&g, DATA, "create_widget", payload).await.map(Json)
}

async fn update_widget(State(g): Api, Path(id): Path<String>, body: Bytes) -> Reply {
    let mut f = Fields::body(&body)?;
    let payload = json!({"widget_id": id, "title": f.opt_str("title"), "layout_config": f.opt_obj("layout_config"),
        "display_config": f.opt_obj("display_config")});
    f.finish()?;
    ask(&g, DATA, "update_widget", given(payload)).await.map(Json)
}

async fn delete_widget(g: Api, id: Path<String>) -> Reply {
    one(g, id, DATA, "delete_widget", "widget_id").await
}

async fn bind_widget(State(g): Api, Path(id): Path<String>, body: Bytes) -> Reply {
    let mut f = Fields::body(&body)?;
    let payload = json!({"widget_id": id, "term_code": f.str("term_code"), "term_system": f.str("term_system")});
    f.finish()?;
    ask(&g, DATA, "add_widget_binding", payload).await.map(Json)
}

async fn upload_executable(State(g): Api, body: Bytes) -> Reply {
    let mut manifest = upload(&body, "manifest")?;
    let reject = |why: String| ApiError::new(422, why);
    let checked = manifests::executable(&manifest).map_err(|e| reject(format!("Manifest validation failed: {e}")))?;

    let tag = &checked.ontology_version_tag;
    let version = ask(&g, ONTOLOGY, "get_version_by_tag", json!({"version_tag": tag}));
    // A manifest may use terms of every registered system, not just its own.
    let graph = ask(&g, ONTOLOGY, "get_graph", json!({}));
    let (version, graph) = tokio::try_join!(version, graph)?;
    let Some(version_id) = version["data"].val("id") else {
        return Err(reject(format!(
            "Ontology version '{tag}' does not exist. Upload the ontology via Ontology Management before registering a model."
        )));
    };
    let known: Vec<&str> = graph["data"].arr("nodes").iter().filter_map(|n| n.text("code")).collect();
    let unknown: Vec<String> =
        checked.term_codes.iter().filter(|c| !known.contains(&c.as_str())).map(|c| format!("'{c}'")).collect();
    if !known.is_empty() && !unknown.is_empty() {
        return Err(reject(format!(
            "Unknown ontology term codes: [{}]. Register these terms (in the foundation or the model's domain system) \
             before uploading the model.",
            unknown.join(", ")
        )));
    }
    let queue = "management.executable.upload";
    manifest.insert("ontology_version_id".into(), version_id.clone());
    g.bus.publish_body(queue, &json!({"message": "model_upload", "manifest": manifest})).await?;
    Ok(Json(json!({"queued": queue, "executable_id": checked.id})))
}

async fn upload_service(State(g): Api, body: Bytes) -> Reply {
    let manifest = upload(&body, "service_manifest")?;
    manifests::service(&manifest).map_err(|e| ApiError::new(422, format!("Manifest validation failed: {e}")))?;
    let service_id = manifest["service_id"].clone();
    let body = |id: &str| json!({"message": "service_upload", "service_manifest": manifest, "correlation_id": id});
    let on_timeout = json!({"status": "error", "error": "timeout"});
    let answer = send(&g, "management.service.upload", 10, on_timeout, body).await?;
    if answer["status"] == "ok" {
        return Ok(Json(json!({"status": "ok", "service_id": service_id, "version_id": answer["version_id"]})));
    }
    Err(match answer.text("error").unwrap_or("unknown error") {
        "timeout" => ApiError::new(504, "executable_manager timeout"),
        // Versions are immutable.
        e if e.contains("already has version") => ApiError::new(409, e),
        e => ApiError::new(422, e),
    })
}

async fn create_ontology(State(g): Api, body: Bytes) -> Reply {
    let (message, payload) = message_body(&body)?;
    let name = payload.get("name").filter(|n| truthy(n)).cloned().unwrap_or(message.into());
    ask(&g, ONTOLOGY, "create_ontology", json!({"name": name})).await.map(Json)
}

async fn upload_ontology(State(g): Api, body: Bytes) -> Reply {
    let o = upload(&body, "ontology")?;
    manifests::ontology(&o).map_err(|e| ApiError::new(422, format!("Ontology validation failed: {e}")))?;
    let or = |key: &str, default: Value| o.get(key).cloned().unwrap_or(default);
    let payload = json!({"ontology_id": o["ontology_id"], "version_tag": o["version_tag"], "description": or("description", json!("")),
        "terms": or("terms", json!([])), "relations": or("relations", json!([]))});
    let answer = ask(&g, ONTOLOGY, "upload_ontology", payload).await?;
    match answer.get("error").filter(|e| truthy(e) && !answer.truthy("data")) {
        Some(e) => Err(ApiError::new(400, e.clone())),
        None => Ok(Json(answer)),
    }
}

async fn system_terms(State(g): Api, Path(id): Path<String>, q: Params) -> Reply {
    let payload = json!({"system_id": id, "search": q.str("search", ""), "limit": q.int("limit", 50)?, "offset": q.int("offset", 0)?});
    ask(&g, ONTOLOGY, "list_terms_for_system", payload).await.map(Json)
}

async fn create_version(State(g): Api, Path(id): Path<String>, body: Bytes) -> Reply {
    let (_, p) = message_body(&body)?;
    let tag = p.get("version_tag").cloned().unwrap_or_else(|| "".into());
    let payload = json!({"ontology_id": id, "version_tag": tag, "schema_payload": p.get("schema_payload")});
    ask(&g, ONTOLOGY, "create_version", payload).await.map(Json)
}

async fn create_term(State(g): Api, Path(id): Path<String>, body: Bytes) -> Reply {
    let (_, p) = message_body(&body)?;
    let or = |key: &str, default: &str| p.get(key).cloned().unwrap_or_else(|| default.into());
    let payload = json!({"ontology_version_id": id, "code": or("code", ""), "data_type": or("data_type", ""),
        "display_name": or("display_name", ""), "term_class": or("term_class", "OBSERVABLE")});
    ask(&g, ONTOLOGY, "create_term", payload).await.map(Json)
}

#[tokio::main]
async fn main() -> Result<()> {
    let gateway = Gateway::new(Bus::connect("management_api").await?, 20);
    let app = Router::new()
        .route("/health", get(|| async { Json(json!({"status": "ok"})) }))
        .route("/responses", get(|State(g): Api| async move { Json(g.responses()) }))
        .route("/stats", query(DATA, "platform_stats"))
        .route("/api/request", relay(DATA))
        .route("/orchestrator/request", relay(ORCHESTRATOR))
        .route("/executable-runs", get(executable_runs))
        .route("/executable-run-stats", query(DATA, "executable_run_stats"))
        .route("/system-performance", query(DATA, "system_performance"))
        .route("/vvuq/cohort/terms", query(DATA, "cohort_comparable_terms"))
        .route("/vvuq/cohort/leaderboard", get(leaderboard))
        .route("/vvuq/cohort/patient", get(patient))
        .route("/visual-components", query(DATA, "list_visual_components"))
        .route("/terms", get(terms))
        .route("/services", query(DATA, "list_services"))
        .route("/service/{id}/terms", by_id(DATA, "list_service_terms", "service_id"))
        .route("/service/{id}/dashboards", by_id(DATA, "list_dashboards", "service_id"))
        .route("/dashboard", post(create_dashboard))
        .route("/dashboard/upload", post(upload_dashboard))
        .route("/dashboard/{id}", put(update_dashboard))
        .route("/dashboard/{id}/widget", post(create_widget))
        .route("/widget/{id}", put(update_widget).merge(delete(delete_widget)))
        .route("/widget/{id}/binding", post(bind_widget))
        .route("/executable/request", relay(EXECUTABLES))
        .route("/executable/upload", post(upload_executable))
        .route("/executable/list", query(EXECUTABLES, "list_executables"))
        .route("/executable/registry-status", query(EXECUTABLES, "registry_check"))
        .route("/service/list", query(EXECUTABLES, "list_services"))
        .route("/service/upload", post(upload_service))
        .route("/ontology", query(ONTOLOGY, "list_ontologies").post(create_ontology))
        .route("/ontology/graph", query(ONTOLOGY, "get_graph"))
        .route("/ontology/systems", query(ONTOLOGY, "list_systems"))
        .route("/ontology/upload", post(upload_ontology))
        .route("/ontology/system/{id}/terms", get(system_terms))
        .route("/ontology/term/{id}/relations", by_id(ONTOLOGY, "get_term_relations", "term_id"))
        .route("/ontology/{id}/versions", by_id(ONTOLOGY, "list_versions", "ontology_id").post(create_version))
        .route("/ontology/version/{id}/terms", by_id(ONTOLOGY, "list_terms", "ontology_version_id").post(create_term))
        .with_state(gateway.clone());
    let queues = [
        "management.api.response",
        "management.executable.response",
        "management.service.response",
        "management.orchestrator.response",
        "management.ontology.response",
    ];
    gateway.run(app, &queues, 8001).await
}
