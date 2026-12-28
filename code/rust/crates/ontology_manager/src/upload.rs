//! Adding terms and relations.
//!
//! A term is at most one operational kind: a value that observations can be stored under, a
//! panel of values, a unit, or a structural (body-map) node. Each kind has its own table, and
//! a database trigger enforces the "at most one". A term of no kind is purely conceptual.

use std::collections::HashMap;

use hdt_shared::db::{self, Client, Json, Transaction, Uuid};
use hdt_shared::json::{Get, Obj};
use hdt_shared::time::Ts;
use hdt_shared::{anyhow, json, Result, Value};

#[derive(Debug, PartialEq)]
enum Kind {
    Value,
    Panel,
    Unit,
    Structural,
    Concept,
}

/// The kind comes from the declared `type`, else from having a data type values can take.
fn classify(t: &Value) -> Kind {
    match t.text("type").unwrap_or_default().to_uppercase().as_str() {
        "UNIT" => Kind::Unit,
        "STRUCTURAL" => Kind::Structural,
        "PANEL" => Kind::Panel,
        _ => match data_type(t.text("data_type")).as_str() {
            "SCALAR" | "TIME_SERIES" | "CATEGORICAL" | "BOOLEAN" | "BUNDLE" => Kind::Value,
            _ => Kind::Concept,
        },
    }
}

/// Input/output roles sometimes appear where a data type belongs; they mean no data type.
fn data_type(name: Option<&str>) -> String {
    match name.unwrap_or("CONCEPT").to_uppercase().as_str() {
        "INPUT" | "OUTPUT" | "DIAGNOSIS" | "ADVICE" => "CONCEPT".into(),
        other => other.into(),
    }
}

/// Everything about the term that has no column of its own.
fn attributes(t: &Value) -> Option<Obj> {
    let mut a = t.obj("attributes").cloned().unwrap_or_default();
    if t.truthy("unit") {
        a.insert("unit".into(), t["unit"].clone());
    }
    if t.truthy("description") && !a.contains_key("description") {
        a.insert("description".into(), t["description"].clone());
    }
    for key in ["format", "required"] {
        if let Some(v) = t.val(key) {
            a.insert(key.into(), v.clone());
        }
    }
    if t.truthy("type") {
        a.insert("io_type".into(), t["type"].clone());
    }
    (!a.is_empty()).then_some(a)
}

/// Record the operational kind of terms that already exist (panels only as empty panels).
async fn store_kinds(tx: &Transaction<'_>, terms: &[(Uuid, String, &Value)]) -> Result<()> {
    // The last definition of a term wins, and one statement may touch a row only once.
    let last: HashMap<Uuid, (&str, &Value)> = terms.iter().map(|(id, code, t)| (*id, (code.as_str(), *t))).collect();
    let (mut values, mut units, mut nodes, mut panels) = (vec![], vec![], vec![], vec![]);
    for (id, (code, t)) in last {
        match classify(t) {
            Kind::Value => values.push((id, data_type(t.text("data_type")))),
            Kind::Unit => units.push((id, t.text("unit").unwrap_or(code).to_owned())),
            Kind::Structural => nodes.push((id, t.text("render_key").unwrap_or(code).to_owned())),
            Kind::Panel => panels.push(id),
            Kind::Concept => {}
        }
    }
    for (rows, sql) in [
        (values, "INSERT INTO value_term (term_id, data_type_id)
            SELECT i, d.id FROM unnest($1::uuid[], $2::text[]) x(i, n) JOIN data_type d ON d.name = n
            ON CONFLICT (term_id) DO UPDATE SET data_type_id = excluded.data_type_id"),
        (units, "INSERT INTO unit_term (term_id, canonical_symbol) SELECT * FROM unnest($1::uuid[], $2::text[])
            ON CONFLICT (term_id) DO UPDATE SET canonical_symbol = excluded.canonical_symbol"),
        (nodes, "INSERT INTO structural_term (term_id, render_key) SELECT * FROM unnest($1::uuid[], $2::text[])
            ON CONFLICT (term_id) DO UPDATE SET render_key = excluded.render_key"),
    ] {
        if !rows.is_empty() {
            let (ids, texts): (Vec<Uuid>, Vec<String>) = rows.into_iter().unzip();
            db::exec(tx, sql, &[&ids, &texts]).await?;
        }
    }
    if !panels.is_empty() {
        let sql = "INSERT INTO panel_term (term_id) SELECT unnest($1::uuid[]) ON CONFLICT DO NOTHING";
        db::exec(tx, sql, &[&panels]).await?;
    }
    Ok(())
}

pub async fn create_term(
    c: &mut Client,
    system: Uuid,
    code: &str,
    data_type: &str,
    term_class: &str,
    display_name: &str,
) -> Result<Value> {
    let tx = c.transaction().await?;
    let name = if display_name.is_empty() { code } else { display_name };
    let sql = "INSERT INTO term (system_id, code, display_name, term_class)
        VALUES ($1, $2, $3, $4::text::term_class) RETURNING id";
    let id: Uuid = db::rows(&tx, sql, &[&system, &code, &name, &term_class]).await?[0].get(0);
    store_kinds(&tx, &[(id, code.to_owned(), &json!({"data_type": data_type}))]).await?;
    tx.commit().await?;
    Ok(json!({"id": id, "ontology_version_id": system, "code": code, "display_name": name,
        "data_type": data_type, "term_class": term_class}))
}

pub async fn upload(
    c: &mut Client,
    system_name: &str,
    version: &str,
    terms: &[Value],
    relations: &[Value],
) -> Result<Value> {
    let tx = c.transaction().await?;
    let ontology: Uuid = db::opt(&tx, "SELECT id FROM ontology WHERE name = 'Canonical Ontology'", &[])
        .await?
        .ok_or_else(|| anyhow!("Canonical Ontology not found — ensure the schema migration has run"))?
        .get(0);
    let sql = "INSERT INTO system (ontology_id, name, version) VALUES ($1, $2, $3)
        ON CONFLICT (name, version) DO UPDATE SET name = excluded.name RETURNING id";
    let system: Uuid = db::rows(&tx, sql, &[&ontology, &system_name, &version]).await?[0].get(0);

    let codes: Vec<&str> =
        terms.iter().map(|t| t.text("ontology_term_code").or(t.text("code")).unwrap_or_default()).collect();
    let names: Vec<&str> =
        terms.iter().zip(&codes).map(|(t, code)| t.text("name").or(t.text("display_name")).unwrap_or(code)).collect();
    let attrs: Vec<Option<Json<Obj>>> = terms.iter().map(|t| attributes(t).map(Json)).collect();
    let classes: Vec<String> = terms.iter().map(|t| t.text("term_class").unwrap_or("OBSERVABLE").to_uppercase()).collect();
    // Terms are immutable once uploaded: an existing code keeps its row.
    let inserted = db::exec(
        &tx,
        "INSERT INTO term (system_id, code, display_name, attributes, term_class)
         SELECT $1, c, n, a, k::term_class
         FROM unnest($2::text[], $3::text[], $4::jsonb[], $5::text[]) WITH ORDINALITY x(c, n, a, k, i) ORDER BY i
         ON CONFLICT (system_id, code) DO NOTHING",
        &[&system, &codes, &names, &attrs, &classes],
    )
    .await?;
    let sql = "SELECT code, id FROM term WHERE system_id = $1 AND code = ANY($2)";
    let ids: HashMap<String, Uuid> =
        db::rows(&tx, sql, &[&system, &codes]).await?.iter().map(|r| (r.get(0), r.get(1))).collect();
    let stored: Vec<(Uuid, String, &Value)> = terms
        .iter()
        .zip(&codes)
        .filter_map(|(t, code)| Some((*ids.get(*code)?, (*code).to_owned(), t)))
        .collect();
    store_kinds(&tx, &stored).await?;
    add_panel_members(&tx, &stored).await?;
    let (relations_inserted, relations_skipped) = add_relations(&tx, system, relations).await?;
    tx.commit().await?;
    Ok(json!({"ontology_id": ontology, "version_id": system, "terms_inserted": inserted,
        "relations_inserted": relations_inserted, "relations_skipped": relations_skipped}))
}

/// Members are value terms of any system, including ones uploaded earlier (LOINC analytes).
async fn add_panel_members(tx: &Transaction<'_>, terms: &[(Uuid, String, &Value)]) -> Result<()> {
    let (mut panels, mut codes, mut points) = (vec![], vec![], vec![]);
    for (id, _, t) in terms.iter().filter(|(_, _, t)| classify(t) == Kind::Panel) {
        let required = t.obj("attributes").and_then(|a| a.obj("completeness")).map_or(&[][..], |c| c.arr("required_members"));
        for m in required {
            if let Some(code) = m.text("code") {
                panels.push(*id);
                codes.push(code);
                points.push(m.num("min_points").filter(|n| *n != 0.0).unwrap_or(1.0) as i32);
            }
        }
    }
    if panels.is_empty() {
        return Ok(());
    }
    let sql = "INSERT INTO panel_member (panel_term_id, member_term_id, min_points)
        SELECT p, m.id, n FROM unnest($1::uuid[], $2::text[], $3::int[]) x(p, c, n)
        JOIN LATERAL (SELECT t.id FROM term t JOIN value_term v ON v.term_id = t.id
                      WHERE t.code = c ORDER BY t.created_at, t.id LIMIT 1) m ON true
        ON CONFLICT (panel_term_id, member_term_id) DO NOTHING";
    db::exec(tx, sql, &[&panels, &codes, &points]).await?;
    Ok(())
}

struct Known {
    id: Uuid,
    system: Uuid,
    system_name: String,
    uploaded: Ts,
}

/// Insert relations. One whose ends cannot be found is reported, never fatal.
async fn add_relations(tx: &Transaction<'_>, system: Uuid, relations: &[Value]) -> Result<(u64, Vec<Value>)> {
    let codes: Vec<&str> =
        relations.iter().flat_map(|r| [r.text("source_code"), r.text("target_code")]).flatten().collect();
    let sql = "SELECT t.code, t.id, s.id AS system, s.name, s.created_at FROM term t JOIN system s ON s.id = t.system_id
        WHERE t.code = ANY($1)";
    let mut known: HashMap<String, Vec<Known>> = HashMap::new();
    for r in db::rows(tx, sql, &[&codes]).await? {
        known.entry(r.get("code")).or_default().push(Known {
            id: r.get("id"),
            system: r.get("system"),
            system_name: r.get("name"),
            uploaded: r.get("created_at"),
        });
    }
    // Without a system name the term is one of this upload; with one, the latest release.
    let find = |code: &str, system_name: Option<&str>| -> Option<Uuid> {
        let options = known.get(code)?.iter();
        match system_name {
            None => options.filter(|k| k.system == system).map(|k| k.id).next(),
            Some(n) => options.filter(|k| k.system_name == n).max_by_key(|k| k.uploaded).map(|k| k.id),
        }
    };
    let (mut sources, mut targets, mut types, mut skipped) = (vec![], vec![], vec![], vec![]);
    for r in relations {
        let (Some(from), Some(to), Some(kind)) = (r.text("source_code"), r.text("target_code"), r.text("type")) else {
            let mut r = r.clone();
            r["reason"] = "missing source_code/target_code/type".into();
            skipped.push(r);
            continue;
        };
        match (find(from, r.text("source_system")), find(to, r.text("target_system"))) {
            (Some(s), Some(t)) => {
                sources.push(s);
                targets.push(t);
                types.push(kind);
            }
            (s, t) => {
                let missing = [(s, format!("source {from}")), (t, format!("target {to}"))];
                let missing: Vec<String> = missing.into_iter().filter(|m| m.0.is_none()).map(|m| m.1).collect();
                skipped.push(json!({"source_code": from, "target_code": to, "type": kind,
                    "reason": format!("unresolved {}", missing.join(", "))}));
            }
        }
    }
    let sql = "INSERT INTO relation (source_term_id, target_term_id, relationship_type)
        SELECT * FROM unnest($1::uuid[], $2::uuid[], $3::text[])
        ON CONFLICT (source_term_id, target_term_id, relationship_type) DO NOTHING";
    Ok((db::exec(tx, sql, &[&sources, &targets, &types]).await?, skipped))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn kinds() {
        for (t, kind) in [
            (json!({"type": "unit", "data_type": "SCALAR"}), Kind::Unit),
            (json!({"type": "PANEL"}), Kind::Panel),
            (json!({"type": "STRUCTURAL"}), Kind::Structural),
            (json!({"type": "INPUT", "data_type": "scalar"}), Kind::Value),
            (json!({"type": "OUTPUT", "data_type": "DIAGNOSIS"}), Kind::Concept),
            (json!({"type": "OUTPUT"}), Kind::Concept),
        ] {
            assert_eq!(classify(&t), kind, "{t}");
        }
    }

    #[test]
    fn attributes_collect_the_undeclared_fields() {
        let t = json!({"type": "INPUT", "unit": "kg", "description": "outer", "required": false, "format": null,
                       "attributes": {"description": "inner", "min": 1}});
        assert_eq!(
            Value::from(attributes(&t).unwrap()),
            json!({"description": "inner", "min": 1, "unit": "kg", "required": false, "io_type": "INPUT"})
        );
        assert!(attributes(&json!({"code": "x"})).is_none());
    }
}
