//! Dashboards: widgets, the terms they show, and rules that restyle them.

use hdt_shared::db::{self, uuid, Client, GenericClient, Row, Uuid};
use hdt_shared::json::{need, Get, Obj};
use hdt_shared::{anyhow, json, log, Result, Value};

fn dashboard(r: &Row) -> Value {
    json!({"id": r.get::<_, Uuid>("id"), "service_id": r.get::<_, Uuid>("service_id"),
        "name": r.get::<_, String>("name"), "description": r.get::<_, Option<String>>("description")})
}

pub async fn list(c: &Client, service: Uuid) -> Result<Value> {
    let dashboards = "SELECT id, service_id, name, description FROM dashboard WHERE service_id = $1 ORDER BY name";
    // The unit belongs to the bound term, not to the widget's own settings.
    let widgets = "SELECT w.id, w.dashboard_id, v.component_key, w.title, w.layout_config, w.display_config,
            b.id AS binding, t.code, t.display_name, t.attributes->'unit' AS unit
        FROM dashboard d JOIN widget w ON w.dashboard_id = d.id
        JOIN visual_component v ON v.id = w.visual_component_id
        LEFT JOIN widget_data_binding b ON b.widget_id = w.id LEFT JOIN term t ON t.id = b.term_id
        WHERE d.service_id = $1 ORDER BY w.id, b.id";
    let params: db::Params = &[&service];
    let (dashboards, rows) = tokio::try_join!(db::rows(c, dashboards, params), db::rows(c, widgets, params))?;
    let binding = |r: &Row| {
        let id = r.get::<_, Option<Uuid>>("binding")?;
        Some(json!({"id": id, "term_code": r.get::<_, String>("code"), "term_name": r.get::<_, String>("display_name"),
            "unit": r.get::<_, Option<Value>>("unit")}))
    };
    let widgets: Vec<(Uuid, Value)> = rows
        .chunk_by(|a, b| a.get::<_, Uuid>("id") == b.get::<_, Uuid>("id"))
        .map(|same| {
            let w = &same[0];
            let bindings: Value = same.iter().filter_map(binding).collect();
            (w.get("dashboard_id"), json!({
                "id": w.get::<_, Uuid>("id"), "component_key": w.get::<_, String>("component_key"),
                "title": w.get::<_, Option<String>>("title"), "layout_config": w.get::<_, Option<Value>>("layout_config"),
                "display_config": w.get::<_, Option<Value>>("display_config"), "bindings": bindings,
            }))
        })
        .collect();
    Ok(dashboards
        .iter()
        .map(|r| {
            let id: Uuid = r.get("id");
            let mut d = dashboard(r);
            d["widgets"] = widgets.iter().filter(|w| w.0 == id).map(|w| w.1.clone()).collect();
            d
        })
        .collect())
}

/// `service` is an id or a slug.
pub async fn create(c: &Client, service: &str, name: &str, description: Option<&str>) -> Result<Value> {
    let id = match Uuid::parse_str(service) {
        Ok(id) => id,
        Err(_) => service_id(c, service).await?,
    };
    let sql = "INSERT INTO dashboard (service_id, name, description) VALUES ($1, $2, $3)
        RETURNING id, service_id, name, description";
    Ok(dashboard(&db::rows(c, sql, &[&id, &name, &description]).await?[0]))
}

async fn service_id(c: &impl GenericClient, slug: &str) -> Result<Uuid> {
    let row = db::opt(c, "SELECT id FROM service WHERE name = $1", &[&slug]).await?;
    Ok(row.ok_or_else(|| anyhow!("Service not found: {slug}"))?.get(0))
}

pub async fn update(c: &Client, id: &str, p: &Obj) -> Result<Value> {
    let text = |key: &str| p.val(key).and_then(Value::as_str);
    let (name, description) = (text("name"), text("description"));
    if name.is_none() && description.is_none() {
        return Ok(json!({"status": "no_changes"}));
    }
    let sql = "UPDATE dashboard SET name = coalesce($2, name), description = coalesce($3, description)
        WHERE id = $1 RETURNING id, service_id, name, description";
    let row = db::opt(c, sql, &[&uuid(id)?, &name, &description]).await?;
    Ok(row.as_ref().map_or_else(|| json!({"status": "not_found"}), dashboard))
}

async fn component_id(c: &impl GenericClient, key: &str) -> Result<Uuid> {
    let row = db::opt(c, "SELECT id FROM visual_component WHERE component_key = $1 LIMIT 1", &[&key]).await?;
    Ok(row.ok_or_else(|| anyhow!("Unknown component_key: {key}"))?.get(0))
}

async fn insert_widget(c: &impl GenericClient, dashboard: Uuid, component: &str, p: &Obj) -> Result<Row> {
    let component = component_id(c, component).await?;
    let sql = "INSERT INTO widget (dashboard_id, visual_component_id, title, layout_config, display_config)
        VALUES ($1, $2, $3, $4, $5) RETURNING id, dashboard_id, title, layout_config, display_config";
    let title = p.val("title").and_then(Value::as_str);
    let params: db::Params = &[&dashboard, &component, &title, &p.val("layout_config"), &p.val("display_config")];
    Ok(db::rows(c, sql, params).await?.remove(0))
}

fn widget(r: &Row) -> Value {
    json!({"id": r.get::<_, Uuid>("id"), "title": r.get::<_, Option<String>>("title"),
        "layout_config": r.get::<_, Option<Value>>("layout_config"),
        "display_config": r.get::<_, Option<Value>>("display_config")})
}

pub async fn create_widget(c: &Client, dashboard: &str, component: &str, p: &Obj) -> Result<Value> {
    let row = insert_widget(c, uuid(dashboard)?, component, p).await?;
    let mut w = widget(&row);
    w["dashboard_id"] = json!(row.get::<_, Uuid>("dashboard_id"));
    Ok(w)
}

pub async fn update_widget(c: &Client, id: &str, p: &Obj) -> Result<Value> {
    let title = p.val("title").and_then(Value::as_str);
    let (layout, display) = (p.val("layout_config"), p.val("display_config"));
    if title.is_none() && layout.is_none() && display.is_none() {
        return Ok(json!({"status": "no_changes"}));
    }
    let sql = "UPDATE widget SET title = coalesce($2, title), layout_config = coalesce($3, layout_config),
            display_config = coalesce($4, display_config)
        WHERE id = $1 RETURNING id, title, layout_config, display_config";
    let row = db::opt(c, sql, &[&uuid(id)?, &title, &layout, &display]).await?;
    Ok(row.as_ref().map_or_else(|| json!({"status": "not_found"}), widget))
}

async fn term_id(c: &impl GenericClient, code: &str, system: &str) -> Result<Option<Uuid>> {
    // Warn, not reject: calibration dashboards bind parameter bundles, which are concepts.
    let sql = "SELECT t.id, EXISTS (SELECT 1 FROM vw_observable o WHERE o.term_id = t.id) FROM term t
        JOIN system s ON s.id = t.system_id WHERE t.code = $1 AND s.name = $2 ORDER BY s.created_at LIMIT 1";
    let Some(row) = db::opt(c, sql, &[&code, &system]).await? else { return Ok(None) };
    if !row.get::<_, bool>(1) {
        log!("WARNING", "term '{code}' used in a widget is not observable (neither a value nor a panel)");
    }
    Ok(Some(row.get(0)))
}

const BIND: &str = "INSERT INTO widget_data_binding (widget_id, term_id) VALUES ($1, $2)
    ON CONFLICT DO NOTHING RETURNING id, widget_id, term_id";

pub async fn bind(c: &Client, widget: &str, code: &str, system: &str) -> Result<Value> {
    let term = term_id(c, code, system).await?.ok_or_else(|| anyhow!("Term {code} in system {system} not found"))?;
    Ok(match db::opt(c, BIND, &[&uuid(widget)?, &term]).await? {
        Some(r) => json!({"id": r.get::<_, Uuid>(0), "widget_id": r.get::<_, Uuid>(1), "term_id": r.get::<_, Uuid>(2)}),
        None => json!({"status": "already_exists"}),
    })
}

/// Create a whole dashboard from its definition file, or nothing if any part is invalid.
pub async fn upload(c: &mut Client, def: &Obj) -> Result<Value> {
    let (slug, name) = (need(def, "service_id")?, need(def, "name")?);
    let tx = c.transaction().await?;
    let service = service_id(&tx, slug).await?;
    let sql = "SELECT 1 FROM dashboard WHERE service_id = $1 AND name = $2";
    if db::opt(&tx, sql, &[&service, &name]).await?.is_some() {
        return Ok(json!({"status": "already_exists"}));
    }
    let description = def.val("description").and_then(Value::as_str).unwrap_or_default();
    let sql = "INSERT INTO dashboard (service_id, name, description) VALUES ($1, $2, $3) RETURNING id";
    let id: Uuid = db::rows(&tx, sql, &[&service, &name, &description]).await?[0].get(0);
    let (mut widgets, mut bindings, mut rules) = (0, 0, 0);
    let empty = Obj::new();
    for w in def.arr("widgets") {
        let w = w.as_object().unwrap_or(&empty);
        let widget: Uuid = insert_widget(&tx, id, need(w, "component_key")?, w).await?.get("id");
        widgets += 1;
        for b in w.arr("bindings") {
            let b = b.as_object().unwrap_or(&empty);
            let (code, system) = (need(b, "term_code")?, need(b, "term_system")?);
            let term = term_id(&tx, code, system).await?.ok_or_else(|| anyhow!("Term {code} ({system}) not found"))?;
            db::exec(&tx, BIND, &[&widget, &term]).await?;
            bindings += 1;
        }
        for r in w.arr("rules") {
            let r = r.as_object().unwrap_or(&empty);
            let (code, system) = (need(r, "source_term_code")?, need(r, "source_term_system")?);
            let source =
                term_id(&tx, code, system).await?.ok_or_else(|| anyhow!("Rule source term {code} ({system}) not found"))?;
            // What the rule recolours, if it recolours a body region.
            let mut target: (Option<Uuid>, Option<String>) = (None, None);
            if let Some(code) = r.text("target_term_code") {
                let sql = "SELECT t.id, st.render_key FROM term t JOIN structural_term st ON st.term_id = t.id
                    WHERE t.code = $1 ORDER BY t.created_at LIMIT 1";
                let row = db::opt(&tx, sql, &[&code]).await?;
                let row = row.ok_or_else(|| anyhow!("Rule target '{code}' is not a structural term"))?;
                target = (Some(row.get(0)), Some(row.get(1)));
            }
            let field = |key: &str| r.get(key).ok_or_else(|| anyhow!("'{key}'"));
            let priority = r.num("priority").unwrap_or(0.0) as i32;
            let sql = "INSERT INTO widget_rule (widget_id, source_term_id, target_term_id, target_key, condition, visual_state, priority)
                VALUES ($1, $2, $3, $4, $5, $6, $7)";
            let params: db::Params =
                &[&widget, &source, &target.0, &target.1, field("condition")?, field("visual_state")?, &priority];
            db::exec(&tx, sql, params).await?;
            rules += 1;
        }
    }
    tx.commit().await?;
    Ok(json!({"status": "created", "dashboard_id": id, "widgets": widgets, "bindings": bindings, "rules": rules}))
}
