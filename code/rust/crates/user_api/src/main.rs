//! user_api: the HTTP gateway for patients. Each route turns a request into a message, waits
//! for the correlated answer and passes that on.

use std::sync::Arc;
use std::time::Duration;

use axum::body::Bytes;
use axum::extract::{Path, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post, put};
use axum::{Json, Router};
use hdt_shared::bus::Bus;
use hdt_shared::http::{ApiError, Fields, Gateway, Params};
use hdt_shared::json::Get;
use hdt_shared::{json, Result, Value};
use uuid::Uuid;

const DATA: &str = "user.api.request";
const EXECUTABLES: &str = "user.executable.request";
const TIMEOUT: Duration = Duration::from_secs(5);
const DEFAULT_USER: &str = "user-001";

type Api = State<Arc<Gateway>>;
type Reply = Result<Response, ApiError>;

/// Send a request and answer with whatever comes back. A service's error keeps its body but
/// gets an honest status.
async fn ask(g: &Gateway, queue: &str, message: &str, mut payload: Value) -> Reply {
    let id = Uuid::new_v4().to_string();
    payload["correlation_id"] = json!(id);
    let Some(answer) = g.ask(&id, TIMEOUT, queue, &json!({"message": message, "payload": payload})).await? else {
        let body = json!({"error": "timeout", "correlation_id": id});
        return Ok((StatusCode::GATEWAY_TIMEOUT, Json(body)).into_response());
    };
    let status = match answer.get("error").filter(|_| answer.truthy("error")) {
        None => StatusCode::OK,
        Some(e) if e.to_string().to_lowercase().contains("not found") => StatusCode::NOT_FOUND,
        Some(_) => StatusCode::INTERNAL_SERVER_ERROR,
    };
    Ok((status, Json(&*answer)).into_response())
}

/// A GET whose only parameter is the user.
fn of_user(message: &'static str) -> axum::routing::MethodRouter<Arc<Gateway>> {
    get(move |State(g): Api, q: Params| async move { ask(&g, DATA, message, json!({"user_id": user(&q)})).await })
}

/// A GET for a user's latest entries of some kind.
fn history(message: &'static str) -> axum::routing::MethodRouter<Arc<Gateway>> {
    get(move |State(g): Api, q: Params| async move {
        ask(&g, DATA, message, json!({"user_id": user(&q), "limit": q.int("limit", 50)?})).await
    })
}

fn of_service(message: &'static str) -> axum::routing::MethodRouter<Arc<Gateway>> {
    get(move |State(g): Api, Path(id): Path<String>| async move { ask(&g, DATA, message, json!({"service_id": id})).await })
}

fn catalogue(message: &'static str) -> axum::routing::MethodRouter<Arc<Gateway>> {
    get(move |State(g): Api| async move { ask(&g, EXECUTABLES, message, json!({})).await })
}

/// Queue a message as given, without waiting for an answer.
fn relay(queue: &'static str) -> axum::routing::MethodRouter<Arc<Gateway>> {
    post(move |State(g): Api, body: Bytes| async move {
        let mut f = Fields::body(&body)?;
        let (message, payload) = (f.str_or("message", "default"), f.opt_obj("payload"));
        f.finish()?;
        let payload = if hdt_shared::json::truthy(&payload) { payload } else { json!({"status": "ok"}) };
        g.bus.publish(queue, &message, payload).await?;
        Ok::<_, ApiError>(Json(json!({"queued": queue})))
    })
}

fn user(q: &Params) -> String {
    q.str("user_id", DEFAULT_USER)
}

async fn enroll(State(g): Api, body: Bytes) -> Reply {
    let mut f = Fields::body(&body)?;
    let payload = json!({"user_id": f.str("user_id"), "service_id": f.str("service_id"),
        "trigger_codes": f.strings_or_empty("trigger_codes")});
    f.finish()?;
    ask(&g, DATA, "enroll", payload).await
}

async fn unenroll(State(g): Api, q: Params) -> Reply {
    ask(&g, DATA, "unenroll", json!({"user_id": user(&q), "service_id": q.str("service_id", "")})).await
}

async fn list_users(State(g): Api) -> Reply {
    ask(&g, DATA, "list_users", json!({})).await
}

async fn params(State(g): Api, q: Params) -> Reply {
    ask(&g, DATA, "get_params", json!({"user_id": user(&q), "executable_id": q.str("executable_id", "")})).await
}

async fn run(State(g): Api, Path(id): Path<String>, q: Params) -> Reply {
    ask(&g, DATA, "get_run", json!({"user_id": user(&q), "run_id": id})).await
}

async fn submit_data(State(g): Api, body: Bytes) -> Reply {
    let mut f = Fields::body(&body)?;
    let (unit, mut entries) = (f.opt_str("unit"), f.dicts("entries"));
    let payload = json!({"user_id": f.str_or("user_id", DEFAULT_USER), "loinc_code": f.str("loinc_code")});
    f.finish()?;
    for entry in entries.iter_mut().filter_map(Value::as_object_mut) {
        entry.entry("unit").or_insert_with(|| unit.clone());
    }
    let mut payload = payload;
    payload["entries"] = entries.into();
    ask(&g, DATA, "submit_data", payload).await
}

async fn data(State(g): Api, q: Params) -> Reply {
    let codes = q.opt("loinc_code").filter(|c| !c.is_empty()).map(|c| [c]);
    ask(&g, DATA, "get_data", json!({"user_id": user(&q), "loinc_codes": codes, "limit": q.int("limit", 20)?})).await
}

async fn data_of_term(State(g): Api, Path(code): Path<String>, q: Params) -> Reply {
    ask(&g, DATA, "get_data", json!({"user_id": user(&q), "loinc_codes": [code], "limit": q.int("limit", 20)?})).await
}

async fn delete_data(State(g): Api, body: Bytes) -> Reply {
    let mut f = Fields::body(&body)?;
    let payload = json!({"user_id": f.str_or("user_id", DEFAULT_USER), "loinc_code": f.opt_str("loinc_code"),
        "before_ts": f.opt_str("before_ts")});
    f.finish()?;
    ask(&g, DATA, "delete_data", payload).await
}

async fn submit_group(State(g): Api, body: Bytes) -> Reply {
    let mut f = Fields::body(&body)?;
    let payload = json!({"user_id": f.str_or("user_id", DEFAULT_USER), "panel_term_code": f.str("panel_term_code"),
        "group_type": f.str_or("group_type", "OGTT"), "members": f.dicts("members")});
    f.finish()?;
    ask(&g, DATA, "submit_observation_group", payload).await
}

async fn latest_group(State(g): Api, q: Params) -> Reply {
    ask(&g, DATA, "get_latest_group", json!({"user_id": user(&q), "group_type": q.str("group_type", "OGTT")})).await
}

async fn save_profile(g: &Gateway, message: &str, body: &Bytes) -> Reply {
    let mut f = Fields::body(body)?;
    let payload = json!({"user_id": f.str_or("user_id", DEFAULT_USER), "display_name": f.opt_str("display_name"),
        "date_of_birth": f.opt_str("date_of_birth"), "biological_sex": f.opt_str("biological_sex")});
    f.finish()?;
    ask(g, DATA, message, payload).await
}

async fn create_profile(State(g): Api, body: Bytes) -> Reply {
    save_profile(&g, "create_profile", &body).await
}

async fn update_profile(State(g): Api, body: Bytes) -> Reply {
    save_profile(&g, "update_profile", &body).await
}

async fn submit_food(State(g): Api, body: Bytes) -> Reply {
    let mut f = Fields::body(&body)?;
    let payload = json!({"user_id": f.str_or("user_id", DEFAULT_USER), "name": f.str_or("name", ""),
        "grams": f.float("grams"), "meal_type": f.str_or("meal_type", ""), "meal_time": f.str_or("meal_time", ""),
        "recorded_at": f.opt_str("recorded_at"), "dose_term_code": f.opt_str("dose_term_code")});
    f.finish()?;
    ask(&g, DATA, "submit_foodlog", payload).await
}

async fn notifiables(State(g): Api, q: Params) -> Reply {
    ask(&g, DATA, "get_notifiables", json!({"user_id": user(&q), "service_id": q.opt("service_id")})).await
}

async fn set_notifiable(State(g): Api, body: Bytes) -> Reply {
    let mut f = Fields::body(&body)?;
    let payload = json!({"user_id": f.str_or("user_id", DEFAULT_USER), "notifiable_id": f.str("notifiable_id"),
        "enabled": f.bool("enabled")});
    f.finish()?;
    ask(&g, DATA, "set_notifiable", payload).await
}

async fn submit_cgm(State(g): Api, body: Bytes) -> Reply {
    let mut f = Fields::body(&body)?;
    let payload = json!({"user_id": f.str_or("user_id", DEFAULT_USER), "samples": f.dicts("samples"),
        "cgm_term_code": f.str_or("cgm_term_code", "14749-6"), "session_window_min": f.int_or("session_window_min", 240)});
    f.finish()?;
    ask(&g, DATA, "submit_cgm_batch", payload).await
}

async fn tournament(State(g): Api, q: Params) -> Reply {
    ask(&g, DATA, "get_prediction_tournament", json!({"user_id": user(&q), "term": q.opt("term")})).await
}

async fn overlay(State(g): Api, q: Params) -> Reply {
    let payload = json!({"user_id": user(&q), "term": q.str("term", ""), "method": q.str("method", ""),
        "day": q.opt("day"), "mode": q.str("mode", "absolute")});
    ask(&g, DATA, "get_prediction_vs_measured", payload).await
}

/// Start a run and return at once. The result shows up in `/responses` under the returned id.
async fn start_run(State(g): Api, body: Bytes) -> Result<Json<Value>, ApiError> {
    let mut f = Fields::body(&body)?;
    let id = Uuid::new_v4().to_string()[..8].to_owned();
    let payload = json!({"executable_id": f.str("executable_id"), "user_id": f.str_or("user_id", DEFAULT_USER),
        "run_type": f.str_or("run_type", "simulation"), "inputs": f.obj("inputs"), "run_id": id, "correlation_id": id});
    f.finish()?;
    g.bus.publish(DATA, "executable_run", payload).await?;
    Ok(Json(json!({"queued": DATA, "run_id": id})))
}

#[tokio::main]
async fn main() -> Result<()> {
    let gateway = Gateway::new(Bus::connect("user_api").await?, 50);
    let app = Router::new()
        .route("/health", get(|| async { Json(json!({"status": "ok"})) }))
        .route("/responses", get(|State(g): Api| async move { Json(g.responses()) }))
        .route("/users", get(list_users))
        .route("/user/enroll", post(enroll))
        .route("/user/enrollments", of_user("get_enrollments"))
        .route("/user/enrollment", axum::routing::delete(unenroll))
        .route("/service/{id}/dashboards", of_service("get_service_dashboards"))
        .route("/service/{id}/terms", of_service("get_service_terms"))
        .route("/user/params", get(params))
        .route("/user/runs", of_user("get_runs"))
        .route("/user/runs/{id}", get(run))
        .route("/user/data", get(data).post(submit_data).delete(delete_data))
        .route("/user/data/{code}", get(data_of_term))
        .route("/user/observation-group", post(submit_group))
        .route("/user/observation-group/latest", get(latest_group))
        .route("/user/profile", of_user("get_profile").post(create_profile).put(update_profile))
        .route("/user/foodlog", post(submit_food))
        .route("/user/foodlogs", history("get_foodlogs"))
        .route("/user/nudges", history("get_nudges"))
        .route("/user/notifiables", get(notifiables))
        .route("/user/notifiable", put(set_notifiable))
        .route("/user/cgm-batch", post(submit_cgm))
        .route("/user/prediction-terms", of_user("get_prediction_terms"))
        .route("/user/prediction-tournament", get(tournament))
        .route("/user/prediction-vs-measured", get(overlay))
        .route("/executables", catalogue("list_executables"))
        .route("/services", catalogue("list_services"))
        .route("/executable/run", post(start_run))
        .route("/api/request", relay(DATA))
        .route("/executable/request", relay(EXECUTABLES))
        .with_state(gateway.clone());
    gateway.run(app, &["user.api.response", "user.executable.response"], 8000).await
}
