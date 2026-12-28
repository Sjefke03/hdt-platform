//! Executables (models) and services (workflows) in Postgres.

use std::collections::{HashMap, HashSet};

use hdt_shared::db::{self, Client, Row, Transaction, Uuid};
use hdt_shared::json::{truthy, Get, Obj};
use hdt_shared::{anyhow, bail, json, log, Result, Value};

const ACTIVE_EXECUTABLES: &str = "SELECT e.id, e.name, e.description, v.image_uri, v.execution_command, v.env_vars,
        v.format, v.artifact, v.artifact_document, v.artifact_checksum
    FROM executable e JOIN executable_version v ON v.executable_id = e.id AND v.is_active";

/// Keys of an `executable.sbml` spec that carry the document itself: they are split off on
/// upload, the document to its own column and the rest of the spec to `artifact`.
const DOCUMENT_KEYS: [&str; 3] = ["document", "document_base64", "document_path"];

/// `sha256:<hex>` of a document, the runner's cache key.
fn checksum(document: &str) -> String {
    use sha2::{Digest, Sha256};
    format!("sha256:{:x}", Sha256::new_with_prefix(document.as_bytes()).finalize())
}

/// Split an `executable.sbml` spec into the spec without the document, the document, and its
/// checksum. A declared checksum is verified rather than trusted: an upload whose bytes do not
/// match what the manifest claims would otherwise serve a different model than it documents.
fn sbml_artifact(spec: &Obj) -> Result<(Value, String, String)> {
    if spec.is_empty() {
        bail!("manifest declares format 'sbml' but carries no executable.sbml spec");
    }
    let inline = spec.text("document").filter(|d| !d.is_empty());
    let encoded = spec.text("document_base64").filter(|d| !d.is_empty());
    let document = match (inline, encoded) {
        (Some(_), Some(_)) => bail!("executable.sbml declares both document and document_base64"),
        (Some(document), None) => document.to_owned(),
        (None, Some(encoded)) => {
            use base64::Engine;
            let bytes = base64::engine::general_purpose::STANDARD
                .decode(encoded.trim())
                .map_err(|e| anyhow!("executable.sbml.document_base64 is not valid base64: {e}"))?;
            String::from_utf8(bytes)
                .map_err(|e| anyhow!("executable.sbml.document_base64 is not valid UTF-8: {e}"))?
        }
        (None, None) if spec.text("document_path").is_some() => bail!(
            "executable.sbml.document_path must be resolved to an inline document before upload              — the runners have no filesystem to resolve it against"
        ),
        (None, None) => bail!("executable.sbml declares no document"),
    };
    if document.trim().is_empty() {
        bail!("executable.sbml document is empty");
    }
    // The model document travels inside the platform, so its licence travels with it.
    if spec.obj("provenance").and_then(|p| p.text("license")).is_none_or(str::is_empty) {
        bail!(
            "format 'sbml' requires provenance.license — the model document is distributed with              the platform and its licence travels with it"
        );
    }
    let digest = checksum(&document);
    if let Some(declared) = spec.text("checksum").filter(|c| !c.is_empty()) {
        if declared != digest {
            bail!("executable.sbml.checksum mismatch: manifest declares {declared}, document hashes to {digest}");
        }
    }
    let artifact: Obj = spec
        .iter()
        .filter(|(k, _)| !DOCUMENT_KEYS.contains(&k.as_str()) && k.as_str() != "checksum")
        .map(|(k, v)| (k.clone(), v.clone()))
        .collect();
    Ok((Value::Object(artifact), document, digest))
}

/// An executable as the API and the runners see it. The image is nested under `executable`;
/// the flat keys repeat it for older readers.
fn executable(row: &Row, definitions: Vec<Value>) -> Value {
    let (image, command, env): (Option<String>, Option<Value>, Option<Value>) =
        (row.get("image_uri"), row.get("execution_command"), row.get("env_vars"));
    let command = command.filter(truthy).unwrap_or_else(|| json!([]));
    let format: Option<String> = row.get("format");
    let format = format.filter(|f| !f.is_empty()).unwrap_or_else(|| "docker".to_owned());
    let mut spec = json!({"image_uri": image, "execution_command": command, "env_vars": env, "format": format});
    if format != "docker" {
        // The document is inlined: a runner replica has no second channel to fetch it
        // through, so one RPC hands it everything it needs to compile and run.
        let mut sbml = row.get::<_, Option<Value>>("artifact").unwrap_or_else(|| json!({}));
        if !sbml.is_object() {
            sbml = json!({});
        }
        sbml["document"] = row.get::<_, Option<String>>("artifact_document").into();
        sbml["checksum"] = row.get::<_, Option<String>>("artifact_checksum").into();
        spec["sbml"] = sbml;
    }
    json!({
        "executable_id": row.get::<_, String>("name"),
        "description": row.get::<_, Option<String>>("description"),
        "executable": spec,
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
    let mut image = either("image_uri").and_then(|v| v.as_str().map(str::to_owned));
    let command = either("execution_command").filter(truthy);
    let env = nested.val("env_vars").or_else(|| m.val("env_vars"));

    // The format decides what the version row has to carry: an image for `docker`, a document
    // for `sbml`. A database check constraint holds the same rule, so getting this wrong is a
    // rejected insert rather than a row no runner can run.
    let format = nested.text("format").filter(|f| !f.is_empty()).unwrap_or("docker").to_owned();
    let (mut artifact, mut document, mut digest) = (None, None, None);
    match format.as_str() {
        "docker" => {
            if image.as_deref().is_none_or(str::is_empty) {
                bail!("format 'docker' requires an image_uri");
            }
        }
        "sbml" => {
            let spec = nested.obj("sbml").cloned().unwrap_or_default();
            let (a, d, c) = sbml_artifact(&spec)?;
            (artifact, document, digest) = (Some(a), Some(d), Some(c));
            // An sbml executable has no image at all; a stale flat `image_uri` in the manifest
            // would otherwise satisfy the docker half of the check constraint.
            image = None;
        }
        other => bail!("unknown executable format '{other}' (expected 'docker' or 'sbml')"),
    }

    let tx = c.transaction().await?;
    let sql = "INSERT INTO executable (name, description) VALUES ($1, $2)
        ON CONFLICT (name) DO UPDATE SET description = excluded.description RETURNING id";
    let id: Uuid = db::rows(&tx, sql, &[&name, &m.val("description").and_then(Value::as_str).unwrap_or("")]).await?[0].get(0);
    db::exec(&tx, "UPDATE executable_version SET is_active = false WHERE executable_id = $1 AND is_active", &[&id]).await?;
    let sql = "INSERT INTO executable_version (executable_id, image_uri, is_active, execution_command, env_vars,
            format, artifact, artifact_document, artifact_checksum)
        VALUES ($1, $2, true, $3, $4, $5, $6, $7, $8) RETURNING id";
    let version: Uuid = db::rows(
        &tx,
        sql,
        &[&id, &image, &command, &env, &format, &artifact, &document, &digest],
    )
    .await?[0]
        .get(0);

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

#[cfg(test)]
mod tests {
    use super::*;

    fn spec(value: Value) -> Obj {
        value.as_object().unwrap().clone()
    }

    fn sbml() -> Value {
        json!({
            "document": "<?xml version=\"1.0\"?><sbml/>",
            "simulation": {"end": 10.0},
            "provenance": {"license": "CC BY-SA 4.0", "attribution": "M. König"},
            "outputs": [{"name": "c", "selection": "[S]"}]
        })
    }

    #[test]
    fn the_document_is_split_off_and_hashed() {
        let (artifact, document, digest) = sbml_artifact(&spec(sbml())).unwrap();
        assert_eq!(document, "<?xml version=\"1.0\"?><sbml/>");
        assert_eq!(digest, checksum(&document));
        assert!(digest.starts_with("sha256:") && digest.len() == 71, "{digest}");
        // The spec is stored without the document: the runner reads it from its own column.
        assert!(artifact.get("document").is_none());
        assert_eq!(artifact.val("simulation").and_then(|s| s.num("end")), Some(10.0));
        assert!(artifact.val("outputs").is_some());
    }

    #[test]
    fn a_base64_document_is_decoded_and_a_path_is_refused() {
        let mut encoded = sbml();
        encoded["document"] = Value::Null;
        encoded["document_base64"] = json!("PHNibWwvPg==");
        let (_, document, _) = sbml_artifact(&spec(encoded.clone())).unwrap();
        assert_eq!(document, "<sbml/>");

        encoded["document_base64"] = json!("not base64 at all!");
        assert!(sbml_artifact(&spec(encoded)).unwrap_err().to_string().contains("not valid base64"));

        let mut path = sbml();
        path["document"] = Value::Null;
        path["document_path"] = json!("models/icg.xml");
        assert!(sbml_artifact(&spec(path)).unwrap_err().to_string().contains("must be resolved to an inline document"));
    }

    #[test]
    fn a_declared_checksum_is_verified_and_a_licence_is_required() {
        let mut claimed = sbml();
        claimed["checksum"] = json!("sha256:0000000000000000000000000000000000000000000000000000000000000000");
        let err = sbml_artifact(&spec(claimed.clone())).unwrap_err().to_string();
        assert!(err.contains("checksum mismatch"), "{err}");

        claimed["checksum"] = json!(checksum(claimed["document"].as_str().unwrap()));
        let (artifact, _, _) = sbml_artifact(&spec(claimed)).unwrap();
        assert!(artifact.get("checksum").is_none(), "the checksum has a column of its own");

        let mut unlicensed = sbml();
        unlicensed["provenance"] = json!({"source_repository": "github.com/matthiaskoenig/icg-model"});
        assert!(sbml_artifact(&spec(unlicensed)).unwrap_err().to_string().contains("requires provenance.license"));

        let mut empty = sbml();
        empty["document"] = json!("   \n");
        assert!(sbml_artifact(&spec(empty)).unwrap_err().to_string().contains("document is empty"));
    }
}
