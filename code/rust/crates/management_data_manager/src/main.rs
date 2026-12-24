//! management_data_manager: dashboards, run statistics, system health and cohort accuracy for
//! the management API.

mod cohort;
mod dashboards;
mod stats;

use hdt_shared::bus::{Bus, Msg};
use hdt_shared::db::{self, uuid, Client, Db, Row, Uuid};
use hdt_shared::json::{need, Get, Obj};
use hdt_shared::{json, log, Result, Value};

async fn list(c: &Client, sql: &str, params: db::Params<'_>, item: fn(&Row) -> Value) -> Result<Value> {
    Ok(db::rows(c, sql, params).await?.iter().map(item).collect())
}

async fn terms(c: &Client, system: Option<&str>) -> Result<Value> {
    let sql = "SELECT t.id, t.code, t.display_name, s.name FROM term t JOIN system s ON s.id = t.system_id
        WHERE $1::text IS NULL OR s.name = $1 ORDER BY s.name, t.code";
    list(c, sql, &[&system], |r| {
        json!({"id": r.get::<_, Uuid>(0), "code": r.get::<_, String>(1), "name": r.get::<_, String>(2),
               "system": r.get::<_, String>(3)})
    })
    .await
}

async fn service_terms(c: &Client, service: Uuid) -> Result<Value> {
    let sql = "SELECT term_id, code, name, io_type, system_name, data_type, attributes FROM service_effective_terms
        WHERE service_id = $1 ORDER BY system_name, code";
    list(c, sql, &[&service], |r| {
        json!({"id": r.get::<_, Uuid>(0), "code": r.get::<_, String>(1), "name": r.get::<_, String>(2),
               "io_type": r.get::<_, String>(3), "system": r.get::<_, String>(4),
               "data_type": r.get::<_, Option<String>>(5), "attributes": r.get::<_, Option<Value>>(6)})
    })
    .await
}

async fn services(c: &Client) -> Result<Value> {
    list(c, "SELECT id, name, description FROM service ORDER BY name", &[], |r| {
        json!({"id": r.get::<_, Uuid>(0), "name": r.get::<_, String>(1), "description": r.get::<_, Option<String>>(2)})
    })
    .await
}

async fn visual_components(c: &Client) -> Result<Value> {
    list(c, "SELECT id, name, component_key, description FROM visual_component ORDER BY name", &[], |r| {
        json!({"id": r.get::<_, Uuid>(0), "name": r.get::<_, String>(1), "component_key": r.get::<_, String>(2),
               "description": r.get::<_, Option<String>>(3)})
    })
    .await
}

/// The answer to one request: its message type and body. None for an unknown request.
async fn answer(db: &Db, message: &str, p: &Obj) -> Result<Option<(&'static str, Value)>> {
    let mut c = db.get().await?;
    let text = |key: &str| p.text(key).unwrap_or_default();
    let term = || p.text("predicted_term_code").or(p.text("term")).unwrap_or_default();
    Ok(Some(match message {
        "platform_stats" => ("platform_stats", json!({"stats": stats::platform(&c).await?})),
        "query_executable_runs" => {
            let limit = p.num("limit").unwrap_or(50.0) as i64;
            ("model_runs", json!({"runs": stats::recent_runs(&c, limit).await?}))
        }
        "executable_run_stats" => ("executable_run_stats", json!({"stats": stats::runs(&c).await?})),
        "system_performance" => ("system_performance", json!({"stats": stats::system(&c).await?})),
        "cohort_comparable_terms" => ("cohort_terms", json!({"terms": cohort::terms(&c).await?})),
        "cohort_leaderboard" => {
            let min_points = p.num("min_points").unwrap_or(3.0).max(0.0) as usize;
            ("cohort_leaderboard", json!({"result": cohort::leaderboard(&c, term(), min_points).await?}))
        }
        "cohort_patient_detail" => {
            ("cohort_patient_detail", json!({"result": cohort::patient(&c, term(), text("user_id")).await?}))
        }
        "list_services" => ("services", json!({"services": services(&c).await?})),
        "list_visual_components" => ("visual_components", json!({"components": visual_components(&c).await?})),
        "list_terms" => ("terms", json!({"terms": terms(&c, p.text("system_name")).await?})),
        "list_service_terms" => ("terms", json!({"terms": service_terms(&c, uuid(text("service_id"))?).await?})),
        "list_dashboards" => {
            ("dashboards", json!({"dashboards": dashboards::list(&c, uuid(text("service_id"))?).await?}))
        }
        "create_dashboard" => {
            let d = dashboards::create(&c, need(p, "service_id")?, need(p, "name")?, p.text("description")).await?;
            ("dashboard_created", json!({"dashboard": d}))
        }
        "update_dashboard" => ("dashboard_updated", json!({"dashboard": dashboards::update(&c, text("dashboard_id"), p).await?})),
        "create_widget" => {
            let w = dashboards::create_widget(&c, need(p, "dashboard_id")?, need(p, "component_key")?, p).await?;
            ("widget_created", json!({"widget": w}))
        }
        "update_widget" => ("widget_updated", json!({"widget": dashboards::update_widget(&c, text("widget_id"), p).await?})),
        "delete_widget" => {
            let n = db::exec(&c, "DELETE FROM widget WHERE id = $1", &[&uuid(text("widget_id"))?]).await?;
            ("widget_deleted", json!({"deleted": n}))
        }
        "add_widget_binding" => {
            let b = dashboards::bind(&c, need(p, "widget_id")?, need(p, "term_code")?, need(p, "term_system")?).await?;
            ("binding_added", json!({"binding": b}))
        }
        "upload_dashboard" => {
            let empty = Obj::new();
            ("dashboard_uploaded", dashboards::upload(&mut c, p.obj("definition").unwrap_or(&empty)).await?)
        }
        _ => return Ok(None),
    }))
}

/// A runner says "busy" or "free"; the management plane stores ACTIVE or IDLE.
async fn runner_status(db: &Db, p: &Obj) -> Result<()> {
    let status = match p.text("status").unwrap_or_default().trim().to_uppercase().as_str() {
        "BUSY" | "ACTIVE" => "ACTIVE",
        "FREE" | "IDLE" => "IDLE",
        _ => "UNAVAILABLE",
    };
    let sql = "INSERT INTO runner_state (runner_id, status, last_heartbeat) VALUES ($1, $2::text::runner_status, now())
        ON CONFLICT (runner_id) DO UPDATE SET status = excluded.status, last_heartbeat = now()";
    db::exec(&db.get().await?, sql, &[&p.text("runner_id").unwrap_or("unknown"), &status]).await?;
    Ok(())
}

async fn handle(bus: Bus, db: Db, mut msg: Msg) -> Result<()> {
    let p = msg.take_payload();
    let (message, mut body) = match answer(&db, &msg.message, &p).await {
        Ok(Some(answer)) => answer,
        Ok(None) => {
            log!("WARNING", "unknown message '{}', acknowledged", msg.message);
            return bus.publish("management.api.response", "ack", json!({"status": "ok"})).await;
        }
        Err(e) if db::is_transient(&e) => return Err(e),
        Err(e) => {
            log!("ERROR", "{}: {e:#}", msg.message);
            ("error", json!({"error": db::message(&e)}))
        }
    };
    body["correlation_id"] = p.get("correlation_id").cloned().unwrap_or_else(|| "".into());
    bus.publish("management.api.response", message, body).await
}

#[tokio::main]
async fn main() -> Result<()> {
    let bus = Bus::connect("management_data_manager").await?;
    let db = Db::from_env()?;
    // Status messages of one runner must be stored in the order it sent them ("busy", then
    // "free"), so they are consumed one at a time, apart from the requests.
    let status_db = db.clone();
    let statuses = bus.serve(&["executable.runner.status"], 1, move |mut msg| {
        let db = status_db.clone();
        async move { runner_status(&db, &msg.take_payload()).await }
    });
    let sender = bus.clone();
    let requests =
        bus.serve(&["management.api.request"], 32, move |msg| handle(sender.clone(), db.clone(), msg));
    tokio::try_join!(statuses, requests)?;
    Ok(())
}
