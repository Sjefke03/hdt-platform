//! Answering the user API's requests.

use hdt_shared::db::{self, uuid, Client, Uuid};
use hdt_shared::json::{Get, Obj};
use hdt_shared::{anyhow, json, log, Result, Value};

use crate::observations::{self, ensure_user, find_user, number, Reading};
use crate::people::Fields;
use crate::triggers::{assemble, bundles, latest_for, params_for_display, Trigger};
use crate::{people, runs, services, vvuq, Pending, Service};

/// Requests that change something, and so must be handled in the order they were sent.
pub fn is_write(message: &str) -> bool {
    matches!(
        message,
        "executable_run" | "enroll" | "unenroll" | "submit_data" | "submit_observation_group" | "submit_foodlog"
            | "submit_cgm_batch" | "delete_data" | "create_profile" | "update_profile" | "set_notifiable"
    )
}

pub fn user_of(p: &Obj) -> &str {
    p.get("user_id").and_then(Value::as_str).unwrap_or("user-001")
}

type Answer = (&'static str, Value);

/// Python's `{**a, **b}`.
fn merge(mut a: Value, b: Value) -> Value {
    if let (Value::Object(a), Value::Object(b)) = (&mut a, b) {
        a.extend(b);
    }
    a
}

/// The outcome of a follow-up to data that has been stored. If it fails, that is logged and the
/// data still counts as submitted.
fn follow_up(what: &str, user: &str, result: Result<Value>) -> Value {
    result.unwrap_or_else(|e| {
        log!("ERROR", "{what} for {user}: {e:#}");
        json!({})
    })
}

fn limit(p: &Obj, default: i64) -> i64 {
    p.val("limit").and_then(number).map_or(default, |n| n as i64)
}

fn profile_fields(p: &Obj) -> Fields<'_> {
    let field = |key: &str| p.val(key).and_then(Value::as_str);
    Fields {
        display_name: field("display_name"),
        date_of_birth: field("date_of_birth"),
        biological_sex: field("biological_sex"),
    }
}

impl Service {
    /// The answer to a request: its message type and body. None when the answer comes later.
    pub async fn answer(&self, message: &str, p: &Obj) -> Result<Option<Answer>> {
        let mut c = self.db.get().await?;
        let user = user_of(p);
        let text = |key: &str| p.text(key).unwrap_or_default();
        let term = p.text("term").or(p.text("predicted_term"));
        Ok(Some(match message {
            "executable_run" => return self.run(&c, user, p).await,
            "list_users" => ("users", json!({"users": people::list(&c).await?})),
            "enroll" => {
                ("enroll", json!({"status": "ok", "enrollment": people::enroll(&c, user, text("service_id")).await?}))
            }
            "unenroll" => {
                ("unenroll", json!({"status": "ok", "deleted": people::unenroll(&c, user, text("service_id")).await?}))
            }
            "get_enrollments" => ("enrollments", json!({"enrollments": people::enrollments(&c, user).await?})),
            "get_service_dashboards" => {
                let dashboards = services::dashboards(&c, uuid(text("service_id"))?).await?;
                ("service_dashboards", json!({"dashboards": dashboards}))
            }
            "get_service_terms" => {
                ("service_terms", json!({"terms": services::terms(&c, uuid(text("service_id"))?).await?}))
            }
            "get_params" => {
                let (user, service) = (find_user(&c, user).await?, services::runnable(&c, text("executable_id")).await?);
                let params = match (user, service) {
                    (Some(user), Some(s)) => params_for_display(&c, user, s.version).await?,
                    _ => None,
                };
                ("params", json!({"params": params}))
            }
            "get_runs" => ("runs", json!({"runs": runs::list(&c, user).await?})),
            "get_run" => match runs::get(&c, user, text("run_id")).await? {
                Some(run) => ("run", json!({"status": "ok", "run": run})),
                None => ("run", json!({"status": "not_found"})),
            },
            "submit_data" => ("submit_data", self.submit_data(&mut c, user, p).await?),
            "submit_observation_group" => ("submit_observation_group", self.submit_panel(&mut c, user, p).await?),
            "submit_foodlog" => ("submit_foodlog", self.submit_food(&mut c, user, p).await?),
            "submit_cgm_batch" => ("submit_cgm_batch", self.submit_cgm(&mut c, user, p).await?),
            "get_latest_group" => {
                let kind = p.text("group_type").unwrap_or("OGTT");
                ("latest_group", json!({"series": observations::latest_group(&c, user, kind).await?}))
            }
            "get_data" => {
                let codes: Vec<&str> = p.arr("loinc_codes").iter().filter_map(Value::as_str).collect();
                ("telemetry", json!({"rows": observations::telemetry(&c, user, &codes, limit(p, 20)).await?}))
            }
            "get_foodlogs" => {
                ("foodlogs", json!({"rows": observations::telemetry(&c, user, &["HDT-FOOD-LOG"], limit(p, 50)).await?}))
            }
            "delete_data" => {
                let deleted = observations::delete(&c, user, p.text("loinc_code"), p.text("before_ts")).await?;
                ("delete_data", json!({"status": "ok", "deleted": deleted}))
            }
            "get_profile" => match people::get(&c, user).await? {
                Some(profile) => ("profile", json!({"status": "ok", "profile": profile})),
                None => ("profile", json!({"status": "not_found"})),
            },
            "create_profile" => {
                ("profile", json!({"status": "ok", "profile": people::create(&c, user, &profile_fields(p)).await?}))
            }
            "update_profile" => {
                ("profile", json!({"status": "ok", "profile": people::update(&c, user, &profile_fields(p)).await?}))
            }
            "get_nudges" => ("nudges", json!({"nudges": people::nudges(&c, user, limit(p, 50)).await?})),
            "get_notifiables" => {
                ("notifiables", json!({"notifiables": people::notifiables(&c, user, p.text("service_id")).await?}))
            }
            "set_notifiable" => {
                let enabled = !p.contains_key("enabled") || p.truthy("enabled");
                ("notifiable_updated", people::set_notifiable(&c, user, text("notifiable_id"), enabled).await?)
            }
            "get_prediction_terms" => {
                ("prediction_terms", json!({"status": "ok", "terms": vvuq::scored_terms(&c, user).await?}))
            }
            "get_prediction_tournament" => {
                ("prediction_tournament", json!({"status": "ok", "tournament": vvuq::standings(&c, user, term).await?}))
            }
            "get_prediction_vs_measured" => {
                let user = find_user(&c, user).await?.unwrap_or_default();
                let mode = p.val("mode").and_then(Value::as_str).unwrap_or("absolute");
                let result = vvuq::overlay(&c, user, term.unwrap_or_default(), text("method"), p.text("day"), mode).await?;
                ("prediction_vs_measured", json!({"status": "ok", "result": result}))
            }
            _ => {
                log!("WARNING", "unknown message '{message}', acknowledged");
                ("ack", json!({"status": "ok"}))
            }
        }))
    }

    /// Start a what-if run. What is known about the user fills in the inputs the browser did not
    /// send; which steps then run is up to the workflow's `when` conditions.
    async fn run(&self, c: &Client, user: &str, p: &Obj) -> Result<Option<Answer>> {
        let name = p.text("executable_id").unwrap_or_default();
        let service = services::runnable(c, name).await?;
        let service = service.ok_or_else(|| anyhow!("'{name}' is not a runnable service (no active workflow_definition)"))?;
        let id = ensure_user(c, user).await?;
        let declared = services::inputs(c, service.version).await?;
        let ((bundles, _), latest) = tokio::try_join!(bundles(c, id, &declared), latest_for(c, id, &declared))?;
        let mut inputs = assemble(&declared, bundles, &[], &latest);
        inputs.extend(p.obj("inputs").cloned().unwrap_or_default());
        let pending = Pending {
            correlation_id: Some(p.get("correlation_id").cloned().unwrap_or_default()),
            client_run_id: p.text("run_id").map(str::to_owned),
            ..Default::default()
        };
        self.start(c, user, id, &service, inputs, pending).await?;
        Ok(None)
    }

    async fn submit_data(&self, c: &mut Client, user: &str, p: &Obj) -> Result<Value> {
        let (code, entries) = (p.text("loinc_code").unwrap_or_default(), p.arr("entries"));
        let mut answer = json!({"status": "ok", "saved": entries.len()});
        if entries.is_empty() {
            return Ok(answer);
        }
        let id = ensure_user(c, user).await?;
        let readings: Vec<Reading> =
            entries.iter().map(|e| Reading::new(code, e, e.text("recorded_at"))).collect::<Result<_>>()?;
        observations::record(c, id, None, &readings).await?;

        let trigger = Trigger { service: self, user_name: user, user: id };
        answer = merge(answer, follow_up("auto-trigger", user, trigger.on_reading(c, code).await));
        let predictors = follow_up("predictor trigger", user, trigger.on_sequence(c, code).await);
        if predictors.truthy("triggered") {
            answer["predictors"] = predictors;
        }
        let vvuq = follow_up("settlement", user, vvuq::settle_measurement(c, id, user, code).await);
        if vvuq.truthy("scored") {
            answer["vvuq"] = vvuq;
        }
        Ok(answer)
    }

    async fn submit_panel(&self, c: &mut Client, user: &str, p: &Obj) -> Result<Value> {
        let (panel, kind) = (p.text("panel_term_code").unwrap_or_default(), p.text("group_type").unwrap_or("OGTT"));
        let (group, saved) = observations::submit_panel(c, user, panel, kind, p.arr("members")).await?;
        let answer = json!({"status": "ok", "group_id": group, "saved": saved});
        let started = async {
            let id = ensure_user(c, user).await?;
            Trigger { service: self, user_name: user, user: id }.on_group(c, group, panel).await
        };
        let mut started = follow_up("group trigger", user, started.await);
        if !started.truthy("trigger_reason") && !started.truthy("triggered") {
            started = json!({"triggered": false, "trigger_reason": "group_trigger_error"});
        }
        // The group's own status is what the client sees.
        Ok(merge(merge(answer, json!({"status": "COMPLETE"})), started))
    }

    /// Log a meal, and also record it as the intake term a model listens to if one is named.
    async fn submit_food(&self, c: &mut Client, user: &str, p: &Obj) -> Result<Value> {
        const FOOD_LOG: &str = "HDT-FOOD-LOG";
        let field = |key: &str| p.get(key).cloned().unwrap_or_else(|| "".into());
        let grams = p.get("grams").map_or(Some(0.0), number).ok_or_else(|| anyhow!("grams must be a number"))?;
        let meal_time = p.text("meal_time");
        let entry = json!({"value": grams, "unit": "g", "metadata": {"name": field("name"), "grams": grams,
            "meal_type": field("meal_type"), "meal_time": meal_time}});
        let dose_entry = json!({"value": grams, "unit": "g",
            "metadata": {"name": field("name"), "meal_type": field("meal_type"), "source": "food_log"}});
        let at = p.text("recorded_at").or(meal_time);
        let dose = p.text("dose_term_code");

        let id = ensure_user(c, user).await?;
        let mut readings = vec![Reading::new(FOOD_LOG, &entry, at)?];
        if let Some(code) = dose {
            readings.push(Reading::new(code, &dose_entry, at)?);
        }
        observations::record(c, id, None, &readings).await?;

        let trigger = Trigger { service: self, user_name: user, user: id };
        let started = follow_up("auto-trigger", user, trigger.on_reading(c, dose.unwrap_or(FOOD_LOG)).await);
        let predictors = match dose {
            Some(code) => follow_up("predictor trigger", user, trigger.on_sequence(c, code).await),
            None => json!({}),
        };
        Ok(merge(merge(json!({"status": "ok"}), started), json!({"predictors": predictors})))
    }

    /// Store measured samples in the user's CGM session, then score the predictions of that term.
    async fn submit_cgm(&self, c: &mut Client, user: &str, p: &Obj) -> Result<Value> {
        let (code, samples) = (p.text("cgm_term_code").unwrap_or("14749-6"), p.arr("samples"));
        let window = p.val("session_window_min").and_then(number).unwrap_or(240.0) as i64;
        let group: Option<Uuid> = observations::append_cgm(c, user, code, window, samples).await?;
        let scored = async {
            let id = find_user(c, user).await?.unwrap_or_default();
            vvuq::settle_measurement(c, id, user, code).await
        };
        let scored = follow_up("settlement", user, scored.await);
        Ok(merge(json!({"status": "ok", "group_id": group, "ingested": samples.len()}), scored))
    }

    /// Handle one request from the user API.
    pub async fn request(&self, message: &str, p: &Obj) -> Result<()> {
        let (message, mut body) = match self.answer(message, p).await {
            Ok(Some(answer)) => answer,
            Ok(None) => return Ok(()),
            Err(e) if db::is_transient(&e) => return Err(e),
            Err(e) => {
                log!("ERROR", "{message}: {e:#}");
                (if message == "enroll" { "enroll_error" } else { "error" }, json!({"error": db::message(&e)}))
            }
        };
        if message != "ack" {
            body["correlation_id"] = p.get("correlation_id").cloned().unwrap_or_else(|| "".into());
        }
        self.bus.publish("user.api.response", message, body).await
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn defaults_match_the_python_service() {
        let p = json!({"limit": "7"}).as_object().unwrap().clone();
        assert_eq!((user_of(&p), limit(&p, 20), limit(&Obj::new(), 20)), ("user-001", 7, 20));
        assert_eq!(merge(json!({"a": 1, "b": 1}), json!({"b": 2})), json!({"a": 1, "b": 2}));
    }
}
