//! Executables (models) and services (workflows) in Postgres.

use std::collections::{HashMap, HashSet};

use hdt_shared::db::{self, Client, Row, Transaction, Uuid};
use hdt_shared::json::{truthy, Get, Obj};
use hdt_shared::{bail, json, log, Result, Value};

const ACTIVE_EXECUTABLES: &str = "SELECT e.id, e.name, e.description, v.image_uri, v.execution_command, v.env_vars
    FROM executable e JOIN executable_version v ON v.executable_id = e.id AND v.is_active";

/// An executable as the API and the runners see it. The image is nested under `executable`;
/// the flat keys repeat it for older readers.
fn executable(row: &Row, definitions: Vec<Value>) -> Value {
    let (image, command, env): (Option<String>, Option<Value>, Option<Value>) =
        (row.get("image_uri"), row.get("execution_command"), row.get("env_vars"));
    let command = command.filter(truthy).unwrap_or_else(|| json!([]));
    json!({
        "executable_id": row.get::<_, String>("name"),
        "description": row.get::<_, Option<String>>("description"),
        "executable": {"image_uri": image, "execution_command": command, "env_vars": env},
        "image_uri": image, "execution_command": command, "env_vars": env,
        "definitions": definitions,
    })
}

/// Input and output terms of each executable. A term without a data type (a parameter
/// bundle, for one) is still part of the contract.
async fn definitions(c: &Client, ids: &[Uuid]) -> Result<HashMap<Uuid, Vec<Value>>> {
    let sql = "SELECT et.executable_id, t.code, et.io_type, et.is_required, t.display_name, d.name AS data_type,
            t.attributes->'unit' AS unit
        FROM executable_term et JOIN term t ON t.id = et.term_id
        LEFT JOIN value_term v ON v.term_id = t.id LEFT JOIN data_type d ON d.id = v.data_type_id
        WHERE et.executable_id = ANY($1) ORDER BY et.io_type, t.code";
    let mut out: HashMap<Uuid, Vec<Value>> = HashMap::new();
    for r in db::rows(c, sql, &[&ids]).await? {
        let mut d = json!({
            "ontology_term_code": r.get::<_, String>("code"),
            "type": r.get::<_, String>("io_type"),
            "required": r.get::<_, bool>("is_required"),
            "name": r.get::<_, String>("display_name"),
            "data_type": r.get::<_, Option<String>>("data_type"),
        });
        if let Some(unit) = r.get::<_, Option<Value>>("unit").filter(truthy) {
            d["unit"] = unit;
        }
        out.entry(r.get("executable_id")).or_default().push(d);
    }
    Ok(out)
}

pub async fn get_executable(c: &Client, name: &str) -> Result<Option<Value>> {
    let sql = format!("{ACTIVE_EXECUTABLES} WHERE e.name = $1");
    let Some(row) = db::opt(c, &sql, &[&name]).await? else { return Ok(None) };
    let id: Uuid = row.get("id");
    let terms = definitions(c, &[id]).await?.remove(&id).unwrap_or_default();
    Ok(Some(executable(&row, terms)))
}

pub async fn list_executables(c: &Client) -> Result<Vec<Value>> {
    let rows = db::rows(c, &format!("{ACTIVE_EXECUTABLES} ORDER BY e.name"), &[]).await?;
    let ids: Vec<Uuid> = rows.iter().map(|r| r.get("id")).collect();
    let mut terms = definitions(c, &ids).await?;
    Ok(rows.iter().map(|r| executable(r, terms.remove(&r.get("id")).unwrap_or_default())).collect())
}

pub async fn list_services(c: &Client) -> Result<Vec<Value>> {
    let sql = "SELECT s.id, s.name, s.description, v.id AS version_id, v.version_tag, v.workflow_definition
        FROM service s JOIN service_version v ON v.service_id = s.id AND v.is_active ORDER BY s.name";
    let service = |r: &Row| {
        json!({
            "service_id": r.get::<_, Uuid>("id"),
            "name": r.get::<_, String>("name"),
            "description": r.get::<_, Option<String>>("description"),
            "version_id": r.get::<_, Uuid>("version_id"),
            "version_tag": r.get::<_, String>("version_tag"),
            "workflow_definition": r.get::<_, Option<Value>>("workflow_definition"),
        })
    };
    Ok(db::rows(c, sql, &[]).await?.iter().map(service).collect())
}

/// Term ids by code; a code that several systems define resolves to the oldest term.
async fn term_ids(tx: &Transaction<'_>, codes: &[&str]) -> Result<HashMap<String, Uuid>> {
    let sql = "SELECT DISTINCT ON (code) code, id FROM term WHERE code = ANY($1) ORDER BY code, created_at, id";
    Ok(db::rows(tx, sql, &[&codes]).await?.iter().map(|r| (r.get(0), r.get(1))).collect())
}

pub async fn upsert_executable(c: &mut Client, m: &Value) -> Result<Uuid> {
    let Some(name) = m.text("executable_id") else { bail!("'executable_id'") };
    let nested = m.obj("executable").cloned().unwrap_or_default();
    let either = |key: &str| nested.get(key).filter(|v| truthy(v)).or_else(|| m.val(key)).cloned();
    let image = either("image_uri").unwrap_or_default();
    let command = either("execution_command").filter(truthy);
    let env = nested.val("env_vars").or_else(|| m.val("env_vars"));

    let tx = c.transaction().await?;
    let sql = "INSERT INTO executable (name, description) VALUES ($1, $2)
        ON CONFLICT (name) DO UPDATE SET description = excluded.description RETURNING id";
    let id: Uuid = db::rows(&tx, sql, &[&name, &m.val("description").and_then(Value::as_str).unwrap_or("")]).await?[0].get(0);
    db::exec(&tx, "UPDATE executable_version SET is_active = false WHERE executable_id = $1 AND is_active", &[&id]).await?;
    let sql = "INSERT INTO executable_version (executable_id, image_uri, is_active, execution_command, env_vars)
        VALUES ($1, $2, true, $3, $4) RETURNING id";
    let version: Uuid =
        db::rows(&tx, sql, &[&id, &image.as_str().unwrap_or_default(), &command, &env]).await?[0].get(0);

    let definitions = m.arr("definitions");
    let code = |d: &Value| d.text("ontology_term_code").or(d.text("code")).unwrap_or_default().to_owned();
    let codes: Vec<String> = definitions.iter().map(code).collect();
    let terms = term_ids(&tx, &codes.iter().map(String::as_str).collect::<Vec<_>>()).await?;
    for (d, code) in definitions.iter().zip(&codes) {
        let Some(term) = terms.get(code) else {
            log!("WARNING", "term '{code}' not in ontology, skipping");
            continue;
        };
        // DIAGNOSIS and the like are outputs.
        let io = if d.text("type").is_none_or(|t| t.eq_ignore_ascii_case("INPUT")) { "INPUT" } else { "OUTPUT" };
        let required = d.get("required").is_none_or(truthy);
        let sql = "INSERT INTO executable_term (executable_id, term_id, io_type, is_required, output_name)
            VALUES ($1, $2, $3, $4, $5) ON CONFLICT (executable_id, term_id, io_type)
            DO UPDATE SET is_required = excluded.is_required, output_name = excluded.output_name";
        db::exec(&tx, sql, &[&id, term, &io, &required, &d.val("name").and_then(Value::as_str)]).await?;
    }
    tx.commit().await?;
    Ok(version)
}

fn entries<'a>(workflow: &'a Value, key: &str) -> impl Iterator<Item = (&'a String, &'a Obj)> {
    workflow.obj(key).into_iter().flatten().filter_map(|(k, v)| Some((k, v.as_object()?)))
}

/// Register a new version of a service: its steps, the observations that trigger it, and the
/// notifications its outputs declare.
pub async fn upsert_service(c: &mut Client, m: &Value) -> Result<Uuid> {
    let Some(name) = m.text("service_id") else { bail!("'service_id'") };
    let Some(tag) = m.text("version") else { bail!("'version'") };
    let workflow = m.val("workflow_definition").cloned().unwrap_or_default();

    let tx = c.transaction().await?;
    let sql = "SELECT 1 FROM service_version v JOIN service s ON s.id = v.service_id WHERE s.name = $1 AND v.version_tag = $2";
    if db::opt(&tx, sql, &[&name, &tag]).await?.is_some() {
        bail!("service '{name}' already has version '{tag}'; versions are immutable — bump the version instead");
    }
    let sql = "INSERT INTO service (name, description) VALUES ($1, $2)
        ON CONFLICT (name) DO UPDATE SET description = excluded.description RETURNING id";
    let service: Uuid = db::rows(&tx, sql, &[&name, &m.val("description").and_then(Value::as_str).unwrap_or("")]).await?[0].get(0);
    db::exec(&tx, "UPDATE service_version SET is_active = false WHERE service_id = $1 AND is_active", &[&service]).await?;
    let sql = "INSERT INTO service_version (service_id, version_tag, is_active, workflow_definition)
        VALUES ($1, $2, true, $3) RETURNING id";
    let version: Uuid = db::rows(&tx, sql, &[&service, &tag, &workflow]).await?[0].get(0);

    // Counted over every step, so a skipped one leaves a gap.
    for ((step, def), order) in workflow.obj("steps").into_iter().flatten().zip(0i32..) {
        let run = def.text("run").unwrap_or_default();
        let model = run.split(':').next().unwrap_or_default();
        if model.is_empty() {
            continue;
        }
        let sql = "SELECT e.id, v.id FROM executable e
            JOIN executable_version v ON v.executable_id = e.id AND v.is_active WHERE e.name = $1";
        let Some(row) = db::opt(&tx, sql, &[&model]).await? else {
            log!("WARNING", "service '{name}': model '{model}' not found, skipping step '{step}'");
            continue;
        };
        let (executable, executable_version): (Uuid, Uuid) = (row.get(0), row.get(1));
        // A database trigger requires the contract before the step.
        let sql = "INSERT INTO service_executable_contract (service_id, executable_id) VALUES ($1, $2) ON CONFLICT DO NOTHING";
        db::exec(&tx, sql, &[&service, &executable]).await?;
        let sql = "INSERT INTO service_executable (service_version_id, executable_version_id, step_order) VALUES ($1, $2, $3)";
        db::exec(&tx, sql, &[&version, &executable_version, &order]).await?;
    }

    // Workflow inputs marked `trigger` start the service when data arrives: `true` for a
    // reading of the input's own term, {"type": "group_complete", "panel": code} for a panel.
    let mut panels = HashSet::new();
    for (_, input) in entries(&workflow, "inputs").filter(|(_, i)| i.truthy("trigger")) {
        let own_code = input.text("ontologyTermCode");
        let trigger = &input["trigger"];
        let is_group = trigger.text("type").is_some_and(|t| t.eq_ignore_ascii_case("group_complete"));
        let Some(code) = (if is_group { trigger.text("panel").or(own_code) } else { own_code }) else { continue };
        if is_group && panels.contains(code) {
            continue;
        }
        let Some(term) = term_ids(&tx, &[code]).await?.remove(code) else {
            log!("WARNING", "service '{name}': trigger term '{code}' not in ontology, skipping");
            continue;
        };
        let sql = if is_group {
            panels.insert(code.to_owned());
            "INSERT INTO service_trigger (service_version_id, condition_type, panel_term_id) VALUES ($1, 'GROUP_COMPLETE', $2)"
        } else {
            "INSERT INTO service_trigger (service_version_id, condition_type, term_id) VALUES ($1, 'SINGLE_TERM', $2)
             ON CONFLICT (service_version_id, term_id) DO NOTHING"
        };
        db::exec(&tx, sql, &[&version, &term]).await?;
    }

    // Notifications belong to the service, not the version, and are updated in place: a
    // user's opt-in or opt-out points at the row and must survive a new version.
    let mut declared: Vec<Uuid> = Vec::new();
    for (_, output) in entries(&workflow, "outputs") {
        let (Some(n), Some(code)) = (output.obj("notification"), output.text("ontologyTermCode")) else { continue };
        let Some(term) = term_ids(&tx, &[code]).await?.remove(code) else {
            log!("WARNING", "service '{name}': notification term '{code}' not in ontology, skipping");
            continue;
        };
        let condition = n.text("condition_type").unwrap_or_default().to_uppercase();
        let condition = match condition.as_str() {
            c @ ("THRESHOLD_GT" | "THRESHOLD_LT") => c,
            _ => "PRESENT",
        };
        let threshold = n.num("threshold").filter(|_| condition != "PRESENT");
        let Some(message) = n.text("message") else {
            log!("WARNING", "service '{name}': notification for '{code}' has no message, skipping");
            continue;
        };
        let sql = "INSERT INTO notifiable (service_id, term_id, condition_type, threshold, message, display_name, enabled_by_default)
            VALUES ($1, $2, $3::text::notifiable_condition, $4, $5, $6, $7)
            ON CONFLICT (service_id, term_id, condition_type) DO UPDATE SET threshold = excluded.threshold,
                message = excluded.message, display_name = excluded.display_name,
                enabled_by_default = excluded.enabled_by_default
            RETURNING id";
        let display = n.val("display_name").and_then(Value::as_str);
        let enabled = n.get("enabled_by_default").is_none_or(truthy);
        let rows = db::rows(&tx, sql, &[&service, &term, &condition, &threshold, &message, &display, &enabled]).await?;
        declared.push(rows[0].get(0));
    }
    db::exec(&tx, "DELETE FROM notifiable WHERE service_id = $1 AND id <> ALL($2)", &[&service, &declared]).await?;
    tx.commit().await?;
    Ok(version)
}
