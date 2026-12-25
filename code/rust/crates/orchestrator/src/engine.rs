//! HDT-CWL-1.0/1.1 workflows: which steps can run, what they receive, what the workflow
//! returns. Pure functions over [`State`]; persistence and publishing belong to the caller.
//!
//! In a step, `run:` names a registered executable as `slug:version` (the version is
//! informational). A step input comes from a workflow input (`"patient_weight"`), another
//! step's output (`"lung_model/o2_saturation"`), or `{coalesce: [a, b]}`, the first that is
//! not null. A step whose `when:` condition is false is skipped and counts as done with no
//! outputs.

use std::collections::{BTreeMap, BTreeSet};

use hdt_shared::db::Uuid;
use hdt_shared::json::{Get, Obj};
use serde_json::Value;

use crate::when;

/// One workflow in progress, as stored in `workflow_execution` and `workflow_run`.
#[derive(Debug, Default, Clone)]
pub struct State {
    pub cwl: Value,
    pub inputs: Obj,
    /// step id -> its outputs; `{}` for a skipped step
    pub step_outputs: Obj,
    pub completed: BTreeSet<String>,
    /// Dispatched and not yet returned: run id -> step id.
    pub in_flight: BTreeMap<Uuid, String>,
    /// run id -> the inputs that run received
    pub run_inputs: Obj,
    pub step_counter: i32,
}

/// One step to send to a runner.
#[derive(Debug, Clone, PartialEq)]
pub struct Fire {
    pub run_id: Uuid,
    pub step_id: String,
    pub executable_id: String,
    pub inputs: Obj,
    pub step_order: i32,
}

#[derive(Debug, PartialEq)]
pub enum Plan {
    /// Steps to dispatch. Empty means the workflow waits for runs in flight or is stuck.
    Fire(Vec<Fire>),
    /// Every remaining step was skipped: the workflow is complete, with these outputs.
    Done(Obj),
}

fn steps(cwl: &Value) -> impl Iterator<Item = (&String, &Value)> {
    cwl.obj("steps").into_iter().flatten()
}

fn inputs_of(step: &Value) -> impl Iterator<Item = (&String, &Value)> {
    step.obj("in").into_iter().flatten()
}

/// The `step/output` or `input` references in a source definition.
fn references(source: &Value) -> Vec<&str> {
    match source {
        Value::String(s) => vec![s],
        Value::Object(o) if o.contains_key("coalesce") => source.arr("coalesce").iter().filter_map(Value::as_str).collect(),
        Value::Object(_) => source.text("source").into_iter().collect(),
        _ => vec![],
    }
}

fn resolve(source: &Value, inputs: &Obj, outputs: &Obj) -> Value {
    if let Some(Value::Array(options)) = source.get("coalesce") {
        return options.iter().map(|s| resolve(s, inputs, outputs)).find(|v| !v.is_null()).unwrap_or_default();
    }
    let Some(name) = source.as_str().or_else(|| source.text("source")) else { return Value::Null };
    let found = match name.split_once('/') {
        Some((step, output)) => outputs.get(step).and_then(|o| o.get(output)),
        None => inputs.get(name),
    };
    found.cloned().unwrap_or_default()
}

impl State {
    pub fn all_done(&self) -> bool {
        self.completed.len() == self.cwl.obj("steps").map_or(0, Obj::len)
            && steps(&self.cwl).all(|(id, _)| self.completed.contains(id))
    }

    /// Steps not yet done or dispatched whose upstream steps are all done.
    fn ready(&self) -> Vec<String> {
        let known = self.cwl.obj("steps");
        steps(&self.cwl)
            .filter(|(id, step)| {
                !self.completed.contains(*id)
                    && !self.in_flight.values().any(|s| s == *id)
                    && inputs_of(step).flat_map(|(_, src)| references(src)).all(|r| match r.split_once('/') {
                        Some((dep, _)) => !known.is_some_and(|k| k.contains_key(dep)) || self.completed.contains(dep),
                        None => true,
                    })
            })
            .map(|(id, _)| id.clone())
            .collect()
    }

    /// The declared workflow outputs, keyed by ontology code where one is declared, plus
    /// every step output not already covered (so an observation can be stored for each term).
    pub fn outputs(&self) -> Obj {
        let mut out = Obj::new();
        let none = Obj::new();
        for (name, def) in self.cwl.obj("outputs").into_iter().flatten() {
            let source = if def.is_string() {
                def
            } else if def.truthy("outputSource") {
                &def["outputSource"]
            } else {
                &def["source"]
            };
            let key = def.text("ontologyTermCode").unwrap_or(name);
            out.insert(key.to_owned(), resolve(source, &none, &self.step_outputs));
        }
        for (key, value) in self.step_outputs.values().filter_map(Value::as_object).flatten() {
            if !out.contains_key(key) {
                out.insert(key.clone(), value.clone());
            }
        }
        out
    }

    /// Skip what must be skipped and decide what to dispatch next, updating the state to
    /// match. Fails when a `when:` condition cannot be evaluated.
    pub fn plan(&mut self) -> Result<Plan, String> {
        let ready = loop {
            let ready = self.ready();
            let mut skipped = false;
            for id in &ready {
                let run = match self.cwl["steps"][id].val("when") {
                    None => true,
                    Some(Value::String(w)) => when::eval(w, &self.inputs, &self.step_outputs)?,
                    Some(other) => return Err(format!("condition of step '{id}' is not a string: {other}")),
                };
                if !run {
                    self.step_outputs.insert(id.clone(), Obj::new().into());
                    self.completed.insert(id.clone());
                    skipped = true;
                }
            }
            if !skipped {
                break ready;
            }
            if self.all_done() {
                return Ok(Plan::Done(self.outputs()));
            }
            // Skipping a step can make others ready.
        };
        let mut fires = Vec::with_capacity(ready.len());
        for step_id in ready {
            let step = &self.cwl["steps"][&step_id];
            let inputs: Obj = inputs_of(step)
                .map(|(name, src)| (name.clone(), resolve(src, &self.inputs, &self.step_outputs)))
                .filter(|(_, v)| !v.is_null())
                .collect();
            let run_id = Uuid::new_v4();
            self.in_flight.insert(run_id, step_id.clone());
            self.run_inputs.insert(run_id.to_string(), inputs.into());
            fires.push(self.fired(run_id, step_id, self.step_counter));
            self.step_counter += 1;
        }
        Ok(Plan::Fire(fires))
    }

    /// A step as it was dispatched under `run_id`.
    pub fn fired(&self, run_id: Uuid, step_id: String, step_order: i32) -> Fire {
        let run = self.cwl["steps"][&step_id].text("run").unwrap_or_default();
        let executable_id = run.rsplit_once(':').map_or(run, |(slug, _)| slug).to_owned();
        let inputs = self.run_inputs.get(&run_id.to_string()).and_then(Value::as_object).cloned();
        Fire { run_id, step_id, executable_id, inputs: inputs.unwrap_or_default(), step_order }
    }

    /// Record a finished step.
    pub fn complete(&mut self, step_id: &str, outputs: Value) {
        self.step_outputs.insert(step_id.to_owned(), outputs);
        self.completed.insert(step_id.to_owned());
    }
}

/// Rename inputs submitted under an ontology code to the workflow's own input names.
pub fn name_inputs(cwl: &Value, raw: Obj) -> Obj {
    let defs = cwl.obj("inputs");
    raw.into_iter()
        .map(|(key, value)| {
            // The last input declaring a code wins, as it did in the Python dict.
            let name = defs
                .into_iter()
                .flatten()
                .rfind(|(_, d)| d.text("ontologyTermCode") == Some(&key))
                .map(|(n, _)| n.clone());
            (name.unwrap_or(key), value)
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn obj(v: Value) -> Obj {
        v.as_object().unwrap().clone()
    }
    fn state(cwl: Value, inputs: Value) -> State {
        State { cwl, inputs: obj(inputs), ..Default::default() }
    }
    fn fired(p: Plan) -> Vec<Fire> {
        match p {
            Plan::Fire(f) => f,
            Plan::Done(o) => panic!("done: {o:?}"),
        }
    }
    fn cardio() -> Value {
        json!({
            "inputs": {"weight": {"ontologyTermCode": "29463-7"}, "hr": {"ontologyTermCode": "8867-4"}},
            "steps": {
                "light": {"run": "light-model:1.0.0", "when": "inputs.weight < 75", "in": {"w": "weight"}},
                "heavy": {"run": "heavy-model:1.0.0", "when": "inputs.weight >= 75", "in": {"w": "weight"}},
                "cardio": {"run": "cardio", "in": {"hr": {"source": "hr"}, "missing": "nope",
                           "o2": {"coalesce": ["light/o2", "heavy/o2"]}}}
            },
            "outputs": {"o2": {"outputSource": {"coalesce": ["light/o2", "heavy/o2"]}, "ontologyTermCode": "59408-5"},
                        "risk": "cardio/risk"}
        })
    }

    #[test]
    fn branches_skip_and_coalesce() {
        let mut s = state(cardio(), json!({"weight": 80, "hr": 60}));
        let f = fired(s.plan().unwrap());
        assert_eq!((f.len(), f[0].step_id.as_str(), f[0].executable_id.as_str()), (1, "heavy", "heavy-model"));
        assert_eq!(s.step_outputs["light"], json!({}));
        assert_eq!(fired(s.plan().unwrap()), vec![], "nothing new while heavy is in flight");

        s.in_flight.clear();
        s.complete("heavy", json!({"o2": 97, "extra": 1}));
        let f = fired(s.plan().unwrap());
        assert_eq!((f[0].step_id.as_str(), f[0].step_order), ("cardio", 1));
        assert_eq!(f[0].inputs, obj(json!({"hr": 60, "o2": 97})), "null inputs are left out");

        s.complete("cardio", json!({"risk": "LOW"}));
        assert!(s.all_done());
        assert_eq!(Value::from(s.outputs()), json!({"59408-5": 97, "risk": "LOW", "o2": 97, "extra": 1}));
    }

    #[test]
    fn independent_steps_fire_together() {
        let mut s = state(json!({"steps": {"a": {"run": "m"}, "b": {"run": "n"}, "c": {"in": {"x": "a/y"}}}}), json!({}));
        let f = fired(s.plan().unwrap());
        assert_eq!(f.iter().map(|f| (f.step_id.as_str(), f.step_order)).collect::<Vec<_>>(), [("a", 0), ("b", 1)]);
        assert_eq!(s.in_flight.len(), 2);
    }

    #[test]
    fn everything_skipped_is_done() {
        let cwl = json!({"steps": {"a": {"when": "inputs.x != null"}, "b": {"when": "steps.a.y != null", "in": {"y": "a/y"}}},
                         "outputs": {"y": "b/y"}});
        let mut s = state(cwl, json!({}));
        assert_eq!(s.plan(), Ok(Plan::Done(obj(json!({"y": null})))));
        assert!(s.all_done());
    }

    #[test]
    fn a_condition_that_cannot_be_evaluated_is_an_error() {
        let mut s = state(cardio(), json!({"weight": {"value": 82}}));
        assert!(s.plan().unwrap_err().contains("not supported between an object and a number"));
    }

    #[test]
    fn a_dependency_cycle_fires_nothing() {
        let mut s = state(json!({"steps": {"a": {"in": {"x": "b/x"}}, "b": {"in": {"x": "a/x"}}}}), json!({}));
        assert_eq!(s.plan(), Ok(Plan::Fire(vec![])));
        assert!(!s.all_done());
    }

    #[test]
    fn inputs_can_be_keyed_by_code_or_name() {
        let named = name_inputs(&cardio(), obj(json!({"29463-7": 80, "hr": 60, "other": 1})));
        assert_eq!(Value::from(named), json!({"weight": 80, "hr": 60, "other": 1}));
    }
}
