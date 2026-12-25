//! What a service is made of: its workflow, its terms and its dashboards.

use hdt_shared::db::{self, Client, GenericClient, Row, Uuid};
use hdt_shared::json::{truthy, Get};
use hdt_shared::{json, Result, Value};

/// The active version of a service, ready to run.
pub struct Runnable {
    pub name: String,
    pub version: Uuid,
    pub workflow: Value,
}

impl Runnable {
    /// Read columns `name`, `version` and `workflow`. None when the service has no workflow.
    pub fn from_row(r: &Row) -> Option<Runnable> {
        let workflow: Value = r.get::<_, Option<Value>>("workflow").filter(truthy)?;
        Some(Runnable { name: r.get("name"), version: r.get("version"), workflow })
    }
}

pub async fn runnable(c: &impl GenericClient, name: &str) -> Result<Option<Runnable>> {
    let sql = "SELECT s.name, v.id AS version, v.workflow_definition AS workflow
        FROM service s JOIN service_version v ON v.service_id = s.id WHERE s.name = $1 AND v.is_active LIMIT 1";
    Ok(db::opt(c, sql, &[&name]).await?.as_ref().and_then(Runnable::from_row))
}

/// An input that a service's models declare.
pub struct Input {
    pub code: String,
    pub attributes: Value,
    pub required: bool,
    /// Upper case; SCALAR unless the ontology says otherwise.
    pub data_type: String,
    pub is_panel: bool,
    /// Parameters or state that another model produced, handed over whole.
    pub is_bundle: bool,
}

pub async fn inputs(c: &impl GenericClient, version: Uuid) -> Result<Vec<Input>> {
    let sql = "SELECT t.code, t.attributes, et.is_required, upper(coalesce(nullif(dt.name, ''), 'SCALAR')), op.operational_type
        FROM service_executable se JOIN executable_version ev ON ev.id = se.executable_version_id
        JOIN executable_term et ON et.executable_id = ev.executable_id AND et.io_type = 'INPUT'
        JOIN term t ON t.id = et.term_id LEFT JOIN vw_operational_terms op ON op.term_id = t.id
        LEFT JOIN value_term vt ON vt.term_id = t.id LEFT JOIN data_type dt ON dt.id = vt.data_type_id
        WHERE se.service_version_id = $1 ORDER BY se.step_order, t.code";
    let rows = db::rows(c, sql, &[&version]).await?;
    Ok(rows
        .iter()
        .map(|r| {
            let (data_type, kind): (String, Option<String>) = (r.get(3), r.get(4));
            Input {
                code: r.get(0),
                attributes: r.get::<_, Option<Value>>(1).unwrap_or_default(),
                required: r.get(2),
                is_panel: kind.as_deref() == Some("PANEL"),
                is_bundle: kind.is_none() || data_type == "BUNDLE",
                data_type,
            }
        })
        .collect())
}

pub async fn terms(c: &Client, service: Uuid) -> Result<Value> {
    let sql = "SELECT term_id, code, name, io_type, system_name, data_type, attributes FROM service_effective_terms
        WHERE service_id = $1 ORDER BY io_type, system_name, code";
    let rows = db::rows(c, sql, &[&service]).await?;
    Ok(rows
        .iter()
        .map(|r| {
            json!({"id": r.get::<_, Uuid>(0), "code": r.get::<_, String>(1), "name": r.get::<_, String>(2),
                "io_type": r.get::<_, String>(3), "system": r.get::<_, String>(4),
                "data_type": r.get::<_, Option<String>>(5), "attributes": r.get::<_, Option<Value>>(6)})
        })
        .collect())
}

/// The service's dashboards, with everything the browser needs to draw them.
pub async fn dashboards(c: &Client, service: Uuid) -> Result<Value> {
    let widgets = "SELECT d.id AS dashboard, d.name, d.description, w.id AS widget, vc.component_key, w.title,
            w.layout_config, w.display_config
        FROM dashboard d JOIN widget w ON w.dashboard_id = d.id JOIN visual_component vc ON vc.id = w.visual_component_id
        WHERE d.service_id = $1 ORDER BY d.id, w.id";
    // The unit belongs to the bound term, not to the widget's own settings.
    let bindings = "SELECT b.widget_id, b.id, b.term_id, t.code, t.display_name, t.attributes->'unit'
        FROM widget_data_binding b JOIN widget w ON w.id = b.widget_id JOIN dashboard d ON d.id = w.dashboard_id
        JOIN term t ON t.id = b.term_id WHERE d.service_id = $1 ORDER BY b.widget_id, b.id";
    // A rule recolours a body region, known to the drawing by its render key. `target_key` is
    // where rules older than structural terms keep it.
    let rules = "SELECT r.widget_id, r.id, src.code, target.code, coalesce(nullif(st.render_key, ''), r.target_key),
            r.condition, r.visual_state, r.priority
        FROM widget_rule r JOIN widget w ON w.id = r.widget_id JOIN dashboard d ON d.id = w.dashboard_id
        JOIN term src ON src.id = r.source_term_id LEFT JOIN term target ON target.id = r.target_term_id
        LEFT JOIN structural_term st ON st.term_id = r.target_term_id
        WHERE d.service_id = $1 ORDER BY r.widget_id, r.priority, r.id";
    let params: db::Params = &[&service];
    let (widgets, bindings, rules) =
        tokio::try_join!(db::rows(c, widgets, params), db::rows(c, bindings, params), db::rows(c, rules, params))?;

    let binding = |r: &Row| {
        json!({"id": r.get::<_, Uuid>(1), "term_id": r.get::<_, Uuid>(2), "term_code": r.get::<_, String>(3),
            "term_name": r.get::<_, String>(4), "unit": r.get::<_, Option<Value>>(5)})
    };
    let rule = |r: &Row| {
        json!({"id": r.get::<_, Uuid>(1), "source_term_code": r.get::<_, String>(2),
            "target_term_code": r.get::<_, Option<String>>(3), "target_render_key": r.get::<_, Option<String>>(4),
            "condition": r.get::<_, Value>(5), "visual_state": r.get::<_, Value>(6), "priority": r.get::<_, i32>(7)})
    };
    let of = |rows: &[Row], widget: Uuid, item: &dyn Fn(&Row) -> Value| -> Value {
        rows.iter().filter(|r| r.get::<_, Uuid>(0) == widget).map(item).collect()
    };
    let widget = |r: &Row| {
        let id: Uuid = r.get("widget");
        json!({"id": id, "component_key": r.get::<_, String>("component_key"), "title": r.get::<_, Option<String>>("title"),
            "layout_config": r.get::<_, Option<Value>>("layout_config"),
            "display_config": r.get::<_, Option<Value>>("display_config"),
            "bindings": of(&bindings, id, &binding), "rules": of(&rules, id, &rule)})
    };
    Ok(widgets
        .chunk_by(|a, b| a.get::<_, Uuid>(0) == b.get::<_, Uuid>(0))
        .map(|same| {
            let d = &same[0];
            json!({"id": d.get::<_, Uuid>("dashboard"), "service_id": service, "name": d.get::<_, String>("name"),
                "description": d.get::<_, Option<String>>("description"),
                "widgets": same.iter().map(widget).collect::<Value>()})
        })
        .collect())
}

/// `value * attributes.scale`, keeping whole numbers whole.
pub fn scaled(value: Value, attributes: &Value) -> Value {
    match attributes.val("scale").filter(|s| truthy(s)) {
        None => value,
        Some(scale) => match (value.as_i64(), scale.as_i64(), value.as_f64(), scale.as_f64()) {
            (Some(a), Some(b), ..) => json!(a * b),
            (_, _, Some(a), Some(b)) => json!(a * b),
            _ => value,
        },
    }
}
