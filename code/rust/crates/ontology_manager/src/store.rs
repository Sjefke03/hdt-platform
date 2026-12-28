//! Reads of the ontology tables.

use hdt_shared::db::{self, Client, Row, Uuid};
use hdt_shared::{json, Result, Value};

const TERM: &str = "SELECT t.id, t.system_id, t.code, d.name AS data_type, t.display_name, t.attributes,
        t.term_class::text AS term_class
    FROM term t LEFT JOIN value_term v ON v.term_id = t.id LEFT JOIN data_type d ON d.id = v.data_type_id";

fn term(r: &Row) -> Value {
    json!({
        "id": r.get::<_, Uuid>("id"),
        "ontology_version_id": r.get::<_, Uuid>("system_id"),
        "code": r.get::<_, String>("code"),
        "data_type": r.get::<_, Option<String>>("data_type"),
        "display_name": r.get::<_, String>("display_name"),
        "attributes": r.get::<_, Option<Value>>("attributes"),
        "term_class": r.get::<_, String>("term_class"),
    })
}

fn version(r: &Row) -> Value {
    json!({
        "id": r.get::<_, Uuid>("id"),
        "ontology_id": r.get::<_, Uuid>("ontology_id"),
        "version_tag": r.get::<_, String>("version"),
    })
}

pub async fn list_ontologies(c: &Client) -> Result<Value> {
    let rows = db::rows(c, "SELECT id, name FROM ontology ORDER BY name", &[]).await?;
    Ok(rows.iter().map(|r| json!({"id": r.get::<_, Uuid>(0), "name": r.get::<_, String>(1)})).collect())
}

pub async fn create_ontology(c: &Client, name: &str) -> Result<Value> {
    let sql = "INSERT INTO ontology (name) VALUES ($1) ON CONFLICT (name) DO UPDATE SET name = excluded.name RETURNING id";
    let rows = db::rows(c, sql, &[&name]).await?;
    Ok(json!({"id": rows[0].get::<_, Uuid>(0), "name": name}))
}

pub async fn list_versions(c: &Client, ontology: Uuid) -> Result<Value> {
    let sql = "SELECT id, ontology_id, version FROM system WHERE ontology_id = $1 ORDER BY created_at DESC";
    Ok(db::rows(c, sql, &[&ontology]).await?.iter().map(version).collect())
}

pub async fn create_version(c: &Client, ontology: Uuid, tag: &str) -> Result<Value> {
    let sql = "INSERT INTO system (ontology_id, name, version) VALUES ($1, $2, $2)
        ON CONFLICT (name, version) DO UPDATE SET name = excluded.name RETURNING id, ontology_id, version";
    Ok(version(&db::rows(c, sql, &[&ontology, &tag]).await?[0]))
}

pub async fn version_by_tag(c: &Client, tag: &str) -> Result<Option<Value>> {
    let sql = "SELECT s.id, s.version, o.id AS ontology_id, o.name FROM system s
        JOIN ontology o ON o.id = s.ontology_id WHERE s.version = $1 ORDER BY s.created_at LIMIT 1";
    Ok(db::opt(c, sql, &[&tag]).await?.map(|r| {
        let mut v = version(&r);
        v["ontology_name"] = r.get::<_, String>("name").into();
        v
    }))
}

pub async fn list_terms(c: &Client, system: Uuid) -> Result<Value> {
    let sql = format!("{TERM} WHERE t.system_id = $1 ORDER BY t.code");
    Ok(db::rows(c, &sql, &[&system]).await?.iter().map(term).collect())
}

/// One page of a system's terms, optionally filtered by text in the code or name.
pub async fn search_terms(c: &Client, system: Uuid, search: &str, limit: i64, offset: i64) -> Result<Value> {
    let filter = "WHERE t.system_id = $1 AND ($2 = '' OR t.code ILIKE '%' || $2 || '%' OR t.display_name ILIKE '%' || $2 || '%')";
    let page = format!("{TERM} {filter} ORDER BY t.code LIMIT $3 OFFSET $4");
    let count = format!("SELECT count(*) FROM term t {filter}");
    let (page_params, count_params): (db::Params, db::Params) = (&[&system, &search, &limit, &offset], &[&system, &search]);
    let (terms, total) = tokio::try_join!(db::rows(c, &page, page_params), db::rows(c, &count, count_params))?;
    let terms: Value = terms.iter().map(term).collect();
    Ok(json!({"total": total[0].get::<_, i64>(0), "terms": terms, "limit": limit, "offset": offset}))
}

/// Every system with its number of terms.
pub async fn list_systems(c: &Client) -> Result<Value> {
    let sql = "SELECT s.id, s.name, s.version, count(t.id) AS n FROM system s LEFT JOIN term t ON t.system_id = s.id
        GROUP BY s.id ORDER BY s.name, s.created_at DESC";
    let system = |r: &Row| {
        json!({"id": r.get::<_, Uuid>("id"), "name": r.get::<_, String>("name"),
               "version": r.get::<_, String>("version"), "term_count": r.get::<_, i64>("n")})
    };
    Ok(db::rows(c, sql, &[]).await?.iter().map(system).collect())
}

/// Relations of one term with the other end resolved: "out" where it is the source, then "in".
pub async fn term_relations(c: &Client, id: Uuid) -> Result<Value> {
    let sql = "SELECT r.direction, r.relationship_type, t.id, t.code, t.display_name, s.name AS system
        FROM (SELECT 'out' AS direction, relationship_type, target_term_id AS other FROM relation WHERE source_term_id = $1
              UNION ALL
              SELECT 'in', relationship_type, source_term_id FROM relation WHERE target_term_id = $1) r
        JOIN term t ON t.id = r.other JOIN system s ON s.id = t.system_id
        ORDER BY r.direction DESC, r.relationship_type, t.code";
    let relation = |r: &Row| {
        json!({
            "direction": r.get::<_, String>("direction"),
            "type": r.get::<_, String>("relationship_type"),
            "term_id": r.get::<_, Uuid>("id"),
            "code": r.get::<_, String>("code"),
            "name": r.get::<_, String>("display_name"),
            "system": r.get::<_, String>("system"),
        })
    };
    let relations: Value = db::rows(c, sql, &[&id]).await?.iter().map(relation).collect();
    Ok(json!({"relations": relations}))
}

/// The whole network: every term as a node, every relation as an edge.
pub async fn graph(c: &Client) -> Result<Value> {
    let nodes = "SELECT t.id, t.code, t.display_name, s.name AS system, s.id AS system_id, d.name AS data_type,
            t.term_class::text AS term_class, t.attributes,
            CASE WHEN st.term_id IS NOT NULL THEN 'STRUCTURAL' WHEN u.term_id IS NOT NULL THEN 'UNIT'
                 WHEN p.term_id IS NOT NULL THEN 'PANEL' WHEN v.term_id IS NOT NULL THEN 'VALUE' END AS kind
        FROM term t JOIN system s ON s.id = t.system_id
        LEFT JOIN value_term v ON v.term_id = t.id LEFT JOIN data_type d ON d.id = v.data_type_id
        LEFT JOIN panel_term p ON p.term_id = t.id LEFT JOIN unit_term u ON u.term_id = t.id
        LEFT JOIN structural_term st ON st.term_id = t.id
        ORDER BY s.name, t.code";
    let edges = "SELECT source_term_id, target_term_id, relationship_type FROM relation";
    let (nodes, edges) = tokio::try_join!(db::rows(c, nodes, &[]), db::rows(c, edges, &[]))?;
    let node = |r: &Row| {
        json!({
            "id": r.get::<_, Uuid>("id"),
            "code": r.get::<_, String>("code"),
            "name": r.get::<_, String>("display_name"),
            "system": r.get::<_, String>("system"),
            "system_id": r.get::<_, Uuid>("system_id"),
            "data_type": r.get::<_, Option<String>>("data_type"),
            "term_class": r.get::<_, String>("term_class"),
            "operational_type": r.get::<_, Option<String>>("kind"),
            "attributes": r.get::<_, Option<Value>>("attributes").unwrap_or_else(|| json!({})),
        })
    };
    let edge = |r: &Row| {
        json!({"source": r.get::<_, Uuid>(0), "target": r.get::<_, Uuid>(1), "type": r.get::<_, String>(2)})
    };
    let (nodes, edges): (Value, Value) = (nodes.iter().map(node).collect(), edges.iter().map(edge).collect());
    Ok(json!({"nodes": nodes, "edges": edges}))
}
