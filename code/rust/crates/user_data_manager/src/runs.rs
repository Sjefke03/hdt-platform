//! Recording what the orchestrator reports, and listing a user's runs.

use std::collections::HashMap;

use hdt_shared::db::{self, Client, GenericClient, Json, Uuid};
use hdt_shared::json::{truthy, Get, Obj};
use hdt_shared::time::{self, iso_opt, Ts};
use hdt_shared::{json, log, Result, Value};

use crate::observations::{number, terms, wrap, NewObservations, Origin, Term};

/// One finished step, as the orchestrator reports it.
pub struct Step {
    pub request: Uuid,
    /// The orchestrator's id for this run of the step, which becomes the id it is stored under.
    pub run: Uuid,
    pub order: i32,
    pub executable: String,
    pub inputs: Value,
    pub outputs: Obj,
    pub failed: bool,
    pub error: Option<String>,
    pub execution_ms: Option<i32>,
}

/// Is this a series with samples in it? A scalar term cannot hold one; its samples are stored
/// one by one, dated, when the workflow completes.
fn is_series(v: &Value) -> bool {
    v.as_object().is_some_and(|o| o.contains_key("values"))
}

/// Store a step, failed ones included so that they can be diagnosed, and what it produced.
/// A step that has been stored already is left alone.
pub async fn save_step(c: &mut Client, s: &Step) -> Result<()> {
    let now = time::now();
    let tx = c.transaction().await?;
    let sql = "INSERT INTO executable_request (service_request_id, executable_version_id, step_order, status,
            input_payload, output_payload, started_at, completed_at, execution_ms, error_log, id)
        SELECT $1, (SELECT v.id FROM executable_version v JOIN executable e ON e.id = v.executable_id
                WHERE e.name = $2 AND v.is_active LIMIT 1), $3, $4::text::run_status, $5, $6, $7, $7, $8, $9, $10
        ON CONFLICT (id) DO NOTHING RETURNING executable_version_id";
    let status = if s.failed { "FAILED" } else { "COMPLETED" };
    let params: db::Params = &[&s.request, &s.executable, &s.order, &status, &s.inputs, &Json(&s.outputs), &now,
        &s.execution_ms, &s.error, &s.run];
    let Some(row) = db::opt(&tx, sql, params).await? else { return Ok(()) };
    let version: Uuid = row.get(0);

    if !s.outputs.is_empty() {
        let sql = "SELECT user_id, is_hypothetical FROM service_request WHERE id = $1";
        let request = &db::rows(&tx, sql, &[&s.request]).await?[0];
        // A model names its outputs by term code or by the output name in its manifest.
        let sql = "SELECT et.output_name, t.code FROM executable_term et JOIN term t ON t.id = et.term_id
            JOIN executable_version v ON v.executable_id = et.executable_id
            WHERE v.id = $1 AND et.io_type = 'OUTPUT' AND et.output_name IS NOT NULL";
        let named: HashMap<String, String> =
            db::rows(&tx, sql, &[&version]).await?.iter().map(|r| (r.get(0), r.get(1))).collect();
        let codes: Vec<&str> =
            s.outputs.keys().flat_map(|k| [Some(k), named.get(k)]).flatten().map(String::as_str).collect();
        let terms = terms(&tx, &codes).await?;
        let mut new = NewObservations::default();
        for (key, value) in &s.outputs {
            let Some(term) = terms.get(key).or_else(|| terms.get(named.get(key)?)) else { continue };
            let Some(data_type) = &term.data_type else { continue };
            if data_type == "SCALAR" && is_series(value) {
                continue;
            }
            let Some(mut value) = wrap(value, data_type) else { continue };
            if let (Some(unit), false) = (&term.unit, value.truthy("unit")) {
                value["unit"] = json!(unit);
            }
            new.push(term.id, value, term.unit_term, now);
        }
        let origin = Origin { user: request.get(0), run: Some(s.run), hypothetical: request.get(1), group: None };
        new.insert(&tx, &origin).await?;
    }
    tx.commit().await?;
    Ok(())
}

pub async fn steps_stored(c: &impl GenericClient, request: Uuid) -> Result<usize> {
    let sql = "SELECT count(*) FROM executable_request WHERE service_request_id = $1";
    Ok(db::rows(c, sql, &[&request]).await?[0].get::<_, i64>(0) as usize)
}

/// Python's `timedelta(minutes=m)`.
fn after(t0: Ts, m: f64) -> Ts {
    let seconds = m * 60.0;
    let micros = (seconds.fract() * 1e6).round_ties_even() as i64;
    t0 + chrono::Duration::seconds(seconds.trunc() as i64) + chrono::Duration::microseconds(micros)
}

/// The dated points of a forecast: every output that is a series on a scalar term becomes
/// observations like any other, set apart only by the run that produced them.
fn forecast(outputs: &Obj, terms: &HashMap<String, Term>, t0: Ts) -> NewObservations {
    let mut new = NewObservations::default();
    for (code, series) in outputs {
        let Some(term) = terms.get(code).filter(|t| t.data_type.as_deref() == Some("SCALAR")) else { continue };
        let emitted = series.text("unit").unwrap_or_default();
        let unit = term.unit.as_deref().unwrap_or(emitted);
        if !emitted.is_empty() && emitted != unit {
            log!("WARNING", "'{code}' predicted in '{emitted}' != canonical '{unit}'; storing canonical");
        }
        for (t, v) in series.arr("timestamps_min").iter().zip(series.arr("values")) {
            if let (Some(t), Some(v)) = (number(t), number(v)) {
                new.push(term.id, json!({"v": v, "unit": unit}), term.unit_term, after(t0, t));
            }
        }
    }
    new
}

/// Record the end of a run, with the parameter sets and predictions it produced. `t0` is the
/// moment its forecast starts; a run without one predicts nothing. A run that has already
/// ended is left alone, so a redelivered message changes nothing.
pub async fn complete(c: &mut Client, request: Uuid, ok: bool, outputs: &Obj, t0: Option<Ts>) -> Result<()> {
    let tx = c.transaction().await?;
    let sql = "UPDATE service_request SET status = $2::text::request_status, output_payload = $3, completed_at = $4
        WHERE id = $1 AND completed_at IS NULL RETURNING user_id, is_hypothetical";
    let status = if ok { "COMPLETED" } else { "FAILED" };
    let Some(row) = db::opt(&tx, sql, &[&request, &status, &Json(outputs), &time::now()]).await? else { return Ok(()) };
    let (user, hypothetical): (Uuid, bool) = (row.get(0), row.get(1));
    if ok && !outputs.is_empty() {
        let codes: Vec<&str> = outputs.keys().map(String::as_str).collect();
        let terms = terms(&tx, &codes).await?;
        // A step that was skipped leaves its output null, which must not replace the
        // parameters of an earlier run.
        for (code, params) in outputs.iter().filter(|(_, v)| truthy(v)) {
            if terms.get(code).is_some_and(|t| t.is_bundle) {
                let sql = "INSERT INTO observation_group (user_id, group_type, status, metadata)
                    VALUES ($1, 'MODEL_BUNDLE', 'COMPLETE', $2)";
                let metadata = json!({"output_term_code": code, "params": params, "service_request_id": request,
                    "is_hypothetical": hypothetical});
                db::exec(&tx, sql, &[&user, &metadata]).await?;
            }
        }
        if let Some(t0) = t0 {
            // The step that produced a forecast is the last one.
            let sql = "SELECT id FROM executable_request WHERE service_request_id = $1 ORDER BY step_order DESC LIMIT 1";
            if let Some(run) = db::opt(&tx, sql, &[&request]).await? {
                let origin = Origin { user, run: Some(run.get(0)), hypothetical, group: None };
                forecast(outputs, &terms, t0).insert(&tx, &origin).await?;
            }
        }
    }
    tx.commit().await?;
    Ok(())
}

pub async fn list(c: &Client, user: &str) -> Result<Value> {
    // The inputs a user gave are on the steps, so the steps' inputs are merged.
    let sql = "SELECT r.id, s.name, r.status::text, r.requested_at, r.output_payload, r.is_hypothetical, i.inputs
        FROM (SELECT * FROM service_request WHERE user_id = (SELECT id FROM app_user WHERE external_identity_id = $1)
            ORDER BY requested_at DESC LIMIT 50) r
        JOIN service_version v ON v.id = r.service_version_id JOIN service s ON s.id = v.service_id
        LEFT JOIN LATERAL (SELECT array_agg(x.input_payload ORDER BY x.step_order) AS inputs FROM executable_request x
            WHERE x.service_request_id = r.id AND jsonb_typeof(x.input_payload) = 'object') i ON TRUE
        ORDER BY r.requested_at DESC";
    let rows = db::rows(c, sql, &[&user]).await?;
    Ok(rows
        .iter()
        .map(|r| {
            let status: String = r.get(2);
            let outputs = r.get::<_, Option<Value>>(4).filter(|v| !v.is_null());
            let mut inputs = Obj::new();
            for step in r.get::<_, Option<Vec<Value>>>(6).into_iter().flatten() {
                if let Value::Object(o) = step {
                    inputs.extend(o);
                }
            }
            // Every declared output of a workflow whose steps were all skipped is null.
            let empty = !outputs.iter().filter_map(Value::as_object).any(|o| o.values().any(|v| !v.is_null()));
            json!({"run_id": r.get::<_, Uuid>(0), "executable_id": r.get::<_, String>(1), "noop": status == "COMPLETED" && empty,
                "status": status, "run_at": iso_opt(r.get(3)), "outputs": outputs,
                "run_type": if r.get(5) { "simulation" } else { "auto_trigger" },
                "input_payload": (!inputs.is_empty()).then_some(inputs)})
        })
        .collect())
}

pub async fn get(c: &Client, user: &str, id: &str) -> Result<Option<Value>> {
    let Ok(id) = db::uuid(id) else { return Ok(None) };
    let sql = "SELECT s.name, r.status::text, r.requested_at, r.output_payload
        FROM service_request r JOIN app_user u ON u.id = r.user_id
        JOIN service_version v ON v.id = r.service_version_id JOIN service s ON s.id = v.service_id
        WHERE u.external_identity_id = $1 AND r.id = $2";
    let row = db::opt(c, sql, &[&user, &id]).await?;
    Ok(row.map(|r| {
        json!({"run_id": id, "executable_id": r.get::<_, String>(0), "status": r.get::<_, String>(1),
            "run_at": iso_opt(r.get(2)), "outputs": r.get::<_, Option<Value>>(3)})
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn forecast_points_are_dated_from_the_epoch() {
        let t0 = time::parse_iso("2026-05-01T08:00:00Z").unwrap();
        let at = |m| time::iso(after(t0, m));
        assert_eq!(at(0.0), "2026-05-01T08:00:00+00:00");
        assert_eq!(at(1.5), "2026-05-01T08:01:30+00:00");
        assert_eq!(at(1.0 / 3.0), "2026-05-01T08:00:20+00:00");
        assert_eq!(at(0.001), "2026-05-01T08:00:00.060000+00:00");
    }

    #[test]
    fn only_series_on_scalar_terms_are_forecasts() {
        let term = |dt: &str| Term {
            id: Uuid::nil(), data_type: Some(dt.into()), unit: Some("mmol/L".into()), unit_term: None, is_bundle: false,
        };
        let terms = HashMap::from([("glucose".to_owned(), term("SCALAR")), ("gut".to_owned(), term("TIME_SERIES"))]);
        let series = json!({"timestamps_min": [0, 5, 10], "values": [5, null, 7], "unit": "mg/dL"});
        let outputs = json!({"glucose": series, "gut": series, "other": series});
        let new = forecast(outputs.as_object().unwrap(), &terms, time::now());
        assert_eq!(new.len(), 2, "null samples are skipped");
    }
}
