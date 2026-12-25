//! ontology_manager: the term catalogue and the relations between terms.

mod store;
mod upload;

use hdt_shared::bus::{Bus, Msg};
use hdt_shared::db::{self, uuid, Db};
use hdt_shared::json::{need, Get, Obj};
use hdt_shared::{bail, json, log, Result, Value};

/// The `data` (and possibly `error`) of one answer.
async fn answer(db: &Db, message: &str, p: &Obj) -> Result<Value> {
    let mut c = db.get().await?;
    let data = match message {
        "list_ontologies" => store::list_ontologies(&c).await?,
        "create_ontology" => store::create_ontology(&c, need(p, "name")?).await?,
        "list_versions" => store::list_versions(&c, uuid(need(p, "ontology_id")?)?).await?,
        "create_version" => {
            store::create_version(&c, uuid(need(p, "ontology_id")?)?, need(p, "version_tag")?).await?
        }
        "list_terms" => store::list_terms(&c, uuid(need(p, "ontology_version_id")?)?).await?,
        "create_term" => {
            let system = uuid(need(p, "ontology_version_id")?)?;
            let class = p.text("term_class").unwrap_or("OBSERVABLE");
            let name = p.text("display_name").unwrap_or_default();
            upload::create_term(&mut c, system, need(p, "code")?, need(p, "data_type")?, class, name).await?
        }
        "upload_ontology" => {
            upload::upload(&mut c, need(p, "ontology_id")?, need(p, "version_tag")?, p.arr("terms"), p.arr("relations"))
                .await?
        }
        "get_graph" => store::graph(&c).await?,
        "list_systems" => store::list_systems(&c).await?,
        "list_terms_for_system" => {
            let int = |key: &str, default: f64| p.num(key).unwrap_or(default) as i64;
            let search = p.text("search").unwrap_or_default().trim();
            store::search_terms(&c, uuid(need(p, "system_id")?)?, search, int("limit", 50.0), int("offset", 0.0)).await?
        }
        "get_term_relations" => store::term_relations(&c, uuid(need(p, "term_id")?)?).await?,
        "get_version_by_tag" => {
            let tag = need(p, "version_tag")?;
            match store::version_by_tag(&c, tag).await? {
                Some(v) => v,
                None => return Ok(json!({"data": null, "error": format!("Ontology version '{tag}' not found")})),
            }
        }
        other => bail!("Unknown message: {other}"),
    };
    Ok(json!({"data": data}))
}

async fn handle(bus: Bus, db: Db, mut msg: Msg) -> Result<()> {
    let payload = msg.take_payload();
    let (message, mut body) = match answer(&db, &msg.message, &payload).await {
        Ok(body) => (msg.message.as_str(), body),
        Err(e) if db::is_transient(&e) => return Err(e),
        Err(e) => {
            log!("ERROR", "{}: {e:#}", msg.message);
            ("error", json!({"error": db::message(&e)}))
        }
    };
    body["correlation_id"] = payload.get("correlation_id").cloned().unwrap_or_else(|| "".into());
    bus.publish("management.ontology.response", message, body).await
}

#[tokio::main]
async fn main() -> Result<()> {
    let bus = Bus::connect("ontology_manager").await?;
    let db = Db::from_env()?;
    let sender = bus.clone();
    bus.serve(&["management.ontology.request"], 16, move |msg| handle(sender.clone(), db.clone(), msg)).await
}
