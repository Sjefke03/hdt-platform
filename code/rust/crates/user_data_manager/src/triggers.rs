//! Starting a service: assembling its inputs from what is known about the user, and deciding
//! which enrolled services new data should start.

use std::collections::HashMap;

use hdt_shared::db::{self, Client, GenericClient, Uuid};
use hdt_shared::json::{Get, Obj};
use hdt_shared::time::{self, Ts};
use hdt_shared::{json, log, Result, Value};

use crate::observations::{consume_group, group_curves, latest, minutes, Curve};
use crate::services::{inputs, scaled, Input, Runnable};
use crate::{vvuq, Pending, Service};

/// The latest parameter set a model produced under `code`. A what-if run's parameters are
/// left out unless asked for: they must never feed a real run.
pub async fn bundle(c: &impl GenericClient, user: Uuid, code: &str, what_if: bool) -> Result<Option<Value>> {
    let sql = "SELECT o.value FROM observation o JOIN term t ON t.id = o.term_id
        WHERE o.user_id = $1 AND t.code = $2 AND o.executable_request_id IS NOT NULL AND (NOT o.is_hypothetical OR $3)
        ORDER BY o.measured_at DESC LIMIT 1";
    if let Some(v) = db::opt(c, sql, &[&user, &code, &what_if]).await?.map(|r| r.get::<_, Value>(0)) {
        if v.is_object() {
            return Ok(Some(v));
        }
    }
    // Parameters under a concept term cannot be observations; they are kept on a group.
    let sql = "SELECT metadata->'params' FROM observation_group
        WHERE user_id = $1 AND group_type = 'MODEL_BUNDLE' AND metadata->>'output_term_code' = $2
            AND (coalesce(metadata->>'is_hypothetical', 'false') <> 'true' OR $3)
        ORDER BY started_at DESC LIMIT 1";
    let row = db::opt(c, sql, &[&user, &code, &what_if]).await?;
    Ok(row.and_then(|r| r.get::<_, Option<Value>>(0)).filter(|v| !v.is_null()))
}

/// The parameter sets to show in a service's sliders: those of its first bundle input that has any.
pub async fn params_for_display(c: &Client, user: Uuid, version: Uuid) -> Result<Option<Value>> {
    for input in inputs(c, version).await?.iter().filter(|i| i.is_bundle) {
        if let Some(b) = bundle(c, user, &input.code, true).await? {
            return Ok(Some(b));
        }
    }
    Ok(None)
}

/// Every parameter set the inputs need, and whether all the required ones exist.
pub async fn bundles(c: &impl GenericClient, user: Uuid, inputs: &[Input]) -> Result<(Obj, bool)> {
    let (mut found, mut complete) = (Obj::new(), true);
    for input in inputs.iter().filter(|i| i.is_bundle) {
        match bundle(c, user, &input.code, false).await? {
            Some(b) => {
                found.insert(input.code.clone(), b);
            }
            None => complete &= !input.required,
        }
    }
    Ok((found, complete))
}

/// Build a model's inputs, keyed by term code. How a value is found and shaped depends on
/// what the ontology says about the term, never on which model or term it is.
pub fn assemble(inputs: &[Input], mut bundles: Obj, group: &[(String, Curve)], latest: &HashMap<String, f64>) -> Obj {
    let curve = |c: &Curve| json!({"timestamps_min": c.t, "values": c.v});
    let mut out = Obj::new();
    for input in inputs {
        let code = &input.code;
        let grouped = group.iter().find(|(c, _)| c == code).map(|(_, c)| c);
        let value = if input.is_panel {
            // A model that takes a panel gets all of it, keyed by member.
            let members: Obj = group.iter().map(|(c, s)| (c.clone(), curve(s))).collect();
            (!members.is_empty()).then(|| members.into())
        } else if input.is_bundle {
            bundles.remove(code)
        } else if input.data_type == "TIME_SERIES" {
            // Never made up from a lone reading.
            grouped.map(curve)
        } else if let Some(c) = grouped.filter(|c| c.v.len() > 1) {
            // Repeated draws of a scalar are a curve.
            Some(curve(c))
        } else {
            let reading = grouped.and_then(|c| c.v.last()).or_else(|| latest.get(code)).map(|v| json!(v));
            let value = reading.or_else(|| input.attributes.val("default").cloned());
            value.map(|v| {
                if input.data_type == "SCALAR" { json!({"value": scaled(v, &input.attributes)}) } else { v }
            })
        };
        if let Some(value) = value {
            out.insert(code.clone(), value);
        }
    }
    out
}

/// The latest reading of every input that is a plain value.
pub async fn latest_for(c: &impl GenericClient, user: Uuid, inputs: &[Input]) -> Result<HashMap<String, f64>> {
    let plain = |i: &&Input| !i.is_panel && !i.is_bundle && i.data_type != "TIME_SERIES";
    let codes: Vec<&str> = inputs.iter().filter(plain).map(|i| i.code.as_str()).collect();
    if codes.is_empty() { Ok(HashMap::new()) } else { latest(c, user, &codes).await }
}

/// Why a service cannot start with these inputs, if it cannot.
fn blocked(declared: &[Input], given: &Obj) -> Option<String> {
    let missing: Vec<&str> = declared
        .iter()
        .filter(|i| i.required && !i.is_bundle && !given.contains_key(&i.code))
        .map(|i| i.code.as_str())
        .collect();
    if !missing.is_empty() {
        Some(format!("missing required {}", missing.join(",")))
    } else if given.is_empty() {
        Some("no input data".into())
    } else {
        None
    }
}

/// One user's services that new data may start.
pub struct Trigger<'a> {
    pub service: &'a Service,
    pub user_name: &'a str,
    pub user: Uuid,
}

const FIRES_ON: &str = "SELECT DISTINCT ON (e.enrolled_at, e.id) s.name, v.id AS version, v.workflow_definition AS workflow
    FROM service_enrollment e JOIN service s ON s.id = e.service_id
    JOIN service_version v ON v.service_id = s.id AND v.is_active
    JOIN service_trigger tr ON tr.service_version_id = v.id
    JOIN term t ON t.id = CASE tr.condition_type WHEN 'SINGLE_TERM' THEN tr.term_id ELSE tr.panel_term_id END
    WHERE e.user_id = $1 AND e.time_deleted IS NULL AND t.code = $2 AND tr.condition_type = $3::text::trigger_condition_type
    ORDER BY e.enrolled_at, e.id";

impl Trigger<'_> {
    /// Create the request and hand it to the orchestrator.
    async fn fire(&self, c: &Client, service: Runnable, inputs: Obj, reason: &str, t0: Option<Ts>) -> Result<Uuid> {
        let pending = Pending { t0, ..Default::default() };
        let run = self.service.start(c, self.user_name, self.user, &service, inputs, pending).await?;
        log!("INFO", "started {} as {run} because of {reason}", service.name);
        Ok(run)
    }

    fn skipped(&self, service: &str, why: &str) {
        log!("INFO", "not starting {service} for {}: {why}", self.user_name);
    }

    async fn subscribers(&self, c: &Client, code: &str, condition: &str) -> Result<Vec<Runnable>> {
        let rows = db::rows(c, FIRES_ON, &[&self.user, &code, &condition]).await?;
        let runnable = |r| {
            let found = Runnable::from_row(r);
            if found.is_none() {
                self.skipped(r.get("name"), "it has no active workflow_definition");
            }
            found
        };
        Ok(rows.iter().filter_map(runnable).collect())
    }

    /// Start the services that listen for a reading of `code`.
    pub async fn on_reading(&self, c: &Client, code: &str) -> Result<Value> {
        let services = self.subscribers(c, code, "SINGLE_TERM").await?;
        if services.is_empty() {
            return Ok(json!({"triggered": false, "trigger_reason": "no_trigger_subscription"}));
        }
        let mut first = None;
        for s in services {
            let declared = inputs(c, s.version).await?;
            let ((bundles, complete), latest) =
                tokio::try_join!(bundles(c, self.user, &declared), latest_for(c, self.user, &declared))?;
            if !complete {
                self.skipped(&s.name, "a model it depends on has not produced its parameters yet");
                continue;
            }
            let given = assemble(&declared, bundles, &[], &latest);
            if let Some(why) = blocked(&declared, &given) {
                self.skipped(&s.name, &why);
                continue;
            }
            let name = s.name.clone();
            let run = self.fire(c, s, given, code, None).await?;
            first.get_or_insert_with(|| json!({"triggered": true, "run_id": run, "trigger_model": name}));
        }
        Ok(first.unwrap_or_else(|| json!({"triggered": false, "trigger_reason": "no_params"})))
    }

    /// Start the services that listen for a complete panel, on the panel's own curves.
    pub async fn on_group(&self, c: &Client, group: Uuid, panel: &str) -> Result<Value> {
        let services = self.subscribers(c, panel, "GROUP_COMPLETE").await?;
        if services.is_empty() {
            return Ok(json!({"triggered": false, "trigger_reason": "no_group_subscription"}));
        }
        let curves = group_curves(c, group).await?;
        let mut first = None;
        for s in services {
            let declared = inputs(c, s.version).await?;
            // No bundles: a calibration fits its parameters from this data.
            let latest = latest_for(c, self.user, &declared).await?;
            let given = assemble(&declared, Obj::new(), &curves, &latest);
            if let Some(why) = blocked(&declared, &given) {
                self.skipped(&s.name, &why);
                continue;
            }
            let name = s.name.clone();
            let run = self.fire(c, s, given, &format!("group_complete:{panel}"), None).await?;
            first.get_or_insert_with(|| json!({"triggered": true, "run_id": run, "trigger_model": name}));
        }
        consume_group(c, group).await?;
        Ok(first.unwrap_or_else(|| json!({"triggered": false, "trigger_reason": "no_group_model"})))
    }

    /// Rerun the enrolled services that predict from a sequence of `code` readings (the meals
    /// of a day, say): those with an input that the ontology derives from it.
    pub async fn on_sequence(&self, c: &Client, code: &str) -> Result<Value> {
        let none = |reason: &str| Ok(json!({"triggered": false, "trigger_reason": reason}));
        let sql = "SELECT s.name, v.id AS version, v.workflow_definition AS workflow, min(seq.code COLLATE \"C\") AS sequence
            FROM service_enrollment e JOIN service s ON s.id = e.service_id
            JOIN service_version v ON v.service_id = s.id AND v.is_active
            JOIN service_executable se ON se.service_version_id = v.id
            JOIN executable_version ev ON ev.id = se.executable_version_id
            JOIN executable_term et ON et.executable_id = ev.executable_id AND et.io_type = 'INPUT'
            JOIN relation r ON r.source_term_id = et.term_id AND r.relationship_type = 'DERIVED_FROM'
            JOIN term src ON src.id = r.target_term_id JOIN term seq ON seq.id = r.source_term_id
            WHERE e.user_id = $1 AND e.time_deleted IS NULL AND src.code = $2
            GROUP BY e.id, s.id, v.id ORDER BY e.enrolled_at DESC";
        let rows = db::rows(c, sql, &[&self.user, &code]).await?;
        let predictors: Vec<(String, Runnable)> =
            rows.iter().filter_map(|r| Some((r.get("sequence"), Runnable::from_row(r)?))).collect();
        if predictors.is_empty() {
            return none("no_sequence_predictor");
        }
        let Some((t0, sequence)) = self.meal_sequence(c, code).await? else { return none("no_verified_source_data") };
        let mut runs = vec![];
        for (term, s) in predictors {
            let declared = inputs(c, s.version).await?;
            let ((bundles, complete), latest) =
                tokio::try_join!(bundles(c, self.user, &declared), latest_for(c, self.user, &declared))?;
            if !complete {
                self.skipped(&s.name, "it has not been calibrated yet");
                continue;
            }
            let mut given = assemble(&declared, bundles, &[], &latest);
            given.insert(term, sequence.clone());
            if let Some(why) = blocked(&declared, &given) {
                self.skipped(&s.name, &why);
                continue;
            }
            runs.push(self.fire(c, s, given, &format!("sequence_predictor:{code}"), Some(t0)).await?);
        }
        if runs.is_empty() { none("no_predictor_fired") } else { Ok(json!({"triggered": true, "predictor_runs": runs})) }
    }

    /// The current meal episode, clocked from its first meal, with the user's resting levels
    /// that day. After four hours without food the previous meals no longer matter, so that is
    /// where one episode ends and the next begins. Loads taken as part of a test panel are not
    /// meals.
    async fn meal_sequence(&self, c: &Client, code: &str) -> Result<Option<(Ts, Value)>> {
        const FASTING_MIN: f64 = 240.0;
        let sql = "WITH meal AS (
                SELECT o.measured_at AS at, (o.value->>'v')::float8 AS dose, lag(o.measured_at) OVER (ORDER BY o.measured_at) AS prev
                FROM observation o JOIN term t ON t.id = o.term_id
                WHERE o.user_id = $1 AND t.code = $2 AND o.executable_request_id IS NULL AND NOT o.is_hypothetical
                    AND o.group_id IS NULL AND jsonb_typeof(o.value->'v') = 'number')
            SELECT at, dose FROM meal
            WHERE at >= (SELECT max(at) FROM meal WHERE prev IS NULL OR at - prev >= interval '4 hours') ORDER BY at";
        let rows = db::rows(c, sql, &[&self.user, &code]).await?;
        let Some(t0) = rows.first().map(|r| r.get::<_, Ts>(0)) else { return Ok(None) };
        let meals: Vec<Value> = rows
            .iter()
            .map(|r| json!({"clock_min": minutes(t0, r.get(0)), "dose": r.get::<_, f64>(1)}))
            .collect();
        let now_min = minutes(t0, rows[rows.len() - 1].get(0)) + FASTING_MIN;
        let mut sequence = json!({"meals": meals, "now_min": now_min});
        let basal = vvuq::resting_levels(c, self.user, t0).await?;
        if !basal.is_empty() {
            sequence["basal"] = basal.into();
        }
        Ok(Some((t0, sequence)))
    }
}

impl Service {
    /// Create a service request, remember what it is for, and hand it to the orchestrator.
    pub async fn start(
        &self,
        c: &Client,
        user_name: &str,
        user: Uuid,
        service: &Runnable,
        inputs: Obj,
        pending: Pending,
    ) -> Result<Uuid> {
        let sql = "INSERT INTO service_request (service_version_id, user_id, status, is_hypothetical)
            VALUES ($1, $2, 'RUNNING', $3) RETURNING id";
        // Runs a user starts by hand are what-ifs; only new data starts a real one.
        let what_if = pending.correlation_id.is_some();
        let id: Uuid = db::rows(c, sql, &[&service.version, &user, &what_if]).await?[0].get(0);
        self.pending.lock().unwrap().insert(id, pending);
        let body = json!({"service_request_id": id, "service_version_id": service.version, "user_id": user_name,
            "workflow_definition": service.workflow, "inputs": inputs, "enqueued_at": time::iso(time::now())});
        let sent = self.bus.publish("executable.orchestrator.pickup", "run", body).await;
        if sent.is_err() {
            self.pending.lock().unwrap().remove(&id);
        }
        sent.map(|()| id)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn input(code: &str, data_type: &str, attributes: Value) -> Input {
        Input { code: code.into(), attributes, required: true, data_type: data_type.into(), is_panel: false, is_bundle: false }
    }

    #[test]
    fn inputs_are_shaped_by_what_the_ontology_says() {
        let declared = [
            input("weight", "SCALAR", json!({})),
            input("height", "SCALAR", json!({"scale": 0.01})),
            input("age", "SCALAR", json!({"default": 40})),
            input("sex", "CATEGORICAL", json!({"default": "F"})),
            input("cgm", "TIME_SERIES", json!({})),
            input("glucose", "SCALAR", json!({})),
            input("dose", "SCALAR", json!({})),
            input("unknown", "SCALAR", Value::Null),
            Input { is_panel: true, ..input("ogtt", "SCALAR", json!({})) },
            Input { is_bundle: true, ..input("params", "BUNDLE", json!({})) },
        ];
        let latest = HashMap::from([("weight".into(), 82.0), ("height".into(), 180.0), ("cgm".into(), 5.0), ("glucose".into(), 1.0)]);
        let bundles = json!({"params": {"k1": 1}}).as_object().unwrap().clone();
        let got = assemble(&declared, bundles, &[], &latest);
        assert_eq!(
            Value::from(got.clone()),
            json!({"weight": {"value": 82.0}, "height": {"value": 180.0 * 0.01}, "age": {"value": 40}, "sex": "F",
                "glucose": {"value": 1.0}, "params": {"k1": 1}})
        );
        assert_eq!(blocked(&declared, &got).unwrap(), "missing required cgm,dose,unknown,ogtt");

        let group = [
            ("glucose".to_owned(), Curve { t: vec![0.0, 30.0], v: vec![5.0, 8.0], unit: String::new() }),
            ("dose".to_owned(), Curve { t: vec![0.0], v: vec![75.0], unit: String::new() }),
        ];
        let got = assemble(&declared, Obj::new(), &group, &latest);
        assert_eq!(got["glucose"], json!({"timestamps_min": [0.0, 30.0], "values": [5.0, 8.0]}));
        assert_eq!(got["dose"], json!({"value": 75.0}));
        assert_eq!(got["ogtt"]["dose"], json!({"timestamps_min": [0.0], "values": [75.0]}));
        assert_eq!(blocked(&[], &Obj::new()).unwrap(), "no input data");
    }
}
