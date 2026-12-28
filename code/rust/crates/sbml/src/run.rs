//! The `sbml` format's run path: resolve a manifest's parameters against a step's inputs,
//! put the model in that state, integrate, and read the declared outputs.
//!
//! The binding order is part of the format, not an implementation detail
//! (`documentation/v4/executable-formats.md` §3.3): the targets a document reads in its
//! initial assignments are written as *initial* values and the model is re-initialised, and
//! only then are the plain parameters written. Written the other way round, a body weight
//! changes nothing at all and the run answers for the model's default patient while
//! reporting success.

use std::collections::HashMap;
use std::time::Instant;

use anyhow::{bail, Context, Result};
use serde_json::{json, Map, Value};

use crate::instance::{Instance, Settings, TimeCourse};
use crate::script::{self, Helpers};

/// Everything a run needs from the stored `executable.sbml` spec.
pub struct Spec<'a> {
    pub document: &'a str,
    pub checksum: String,
    pub simulation: &'a Map<String, Value>,
    pub parameters: Vec<&'a Map<String, Value>>,
    pub derived: Vec<&'a Map<String, Value>>,
    pub outputs: Vec<&'a Map<String, Value>>,
}

impl<'a> Spec<'a> {
    pub fn read(spec: &'a Value) -> Result<Spec<'a>> {
        let Some(spec) = spec.as_object() else {
            bail!("the executable carries no sbml spec");
        };
        let document = spec
            .get("document")
            .and_then(Value::as_str)
            .filter(|d| !d.trim().is_empty())
            .ok_or_else(|| anyhow::anyhow!("the sbml executable carries no document"))?;
        let objects = |key: &str| -> Vec<&Map<String, Value>> {
            spec.get(key)
                .and_then(Value::as_array)
                .map(|a| a.iter().filter_map(Value::as_object).collect())
                .unwrap_or_default()
        };
        let outputs = objects("outputs");
        if outputs.is_empty() {
            bail!("the sbml executable declares no outputs");
        }
        static EMPTY: std::sync::OnceLock<Map<String, Value>> = std::sync::OnceLock::new();
        Ok(Spec {
            document,
            checksum: spec
                .get("checksum")
                .and_then(Value::as_str)
                .map(str::to_owned)
                .unwrap_or_else(|| crate::checksum(document)),
            simulation: spec
                .get("simulation")
                .and_then(Value::as_object)
                .unwrap_or_else(|| EMPTY.get_or_init(Map::new)),
            parameters: objects("parameters"),
            derived: objects("derived"),
            outputs,
        })
    }

    fn settings(&self) -> Settings {
        let number = |key: &str, fallback: f64| {
            self.simulation.get(key).and_then(Value::as_f64).unwrap_or(fallback)
        };
        Settings {
            start: number("start", 0.0),
            end: number("end", 1.0),
            points: number("steps", 100.0).max(1.0) as usize + 1,
            atol: number("absolute_tolerance", 1e-12),
            rtol: number("relative_tolerance", 1e-6),
        }
    }
}

/// Where a parameter is written: `direct` is a current value, `initial` an initial one.
#[derive(Clone, Copy, PartialEq, Eq)]
pub enum Apply {
    Direct,
    Initial,
}

fn apply_of(entry: &Map<String, Value>) -> Result<Apply> {
    match entry.get("apply").and_then(Value::as_str).unwrap_or("direct") {
        "direct" => Ok(Apply::Direct),
        "initial" => Ok(Apply::Initial),
        other => bail!(
            "sbml parameter '{}': unknown apply '{other}' (expected 'direct' or 'initial')",
            target_of(entry).unwrap_or("?")
        ),
    }
}

fn target_of(entry: &Map<String, Value>) -> Option<&str> {
    entry.get("target").and_then(Value::as_str)
}

/// `{"value": x}` → `x`: how the platform hands over a stored scalar observation
/// (`user_data_manager` on a trigger, the frontends' input registry on a request), already in
/// the model's unit. Exactly that shape: an object that also names a unit or a time is a
/// structured value, and stays one.
fn unwrap_scalar(value: &Value) -> &Value {
    match value.as_object() {
        Some(object) if object.len() == 1 => object.get("value").unwrap_or(value),
        _ => value,
    }
}

/// Find an input by name: a plain key first, then a dotted path into a grouped observation.
/// A term code can itself contain dots, which is why the flat key is tried first.
fn lookup<'a>(inputs: &'a Value, name: &str) -> Option<&'a Value> {
    find(inputs, name).map(unwrap_scalar)
}

fn find<'a>(inputs: &'a Value, name: &str) -> Option<&'a Value> {
    if let Some(found) = inputs.get(name) {
        return Some(found);
    }
    if !name.contains('.') {
        return None;
    }
    let mut node = inputs;
    for part in name.split('.') {
        node = node.get(part)?;
    }
    Some(node)
}

fn as_number(value: &Value, what: &str) -> Result<f64> {
    match value {
        Value::Number(n) => {
            let v = n.as_f64().unwrap_or(f64::NAN);
            if v.is_finite() {
                Ok(v)
            } else {
                bail!("{what}: expected a finite number, got {v}")
            }
        }
        Value::String(s) => s
            .trim()
            .parse::<f64>()
            .map_err(|_| anyhow::anyhow!("{what}: expected a number, got the text '{s}'")),
        Value::Bool(_) => bail!("{what}: expected a number, got a true/false"),
        other => bail!(
            "{what}: expected a number, got {} — point `input` at a numeric member with a \
             dotted path if the input is a structured value",
            match other {
                Value::Null => "nothing",
                Value::Array(_) => "a list",
                _ => "an object",
            }
        ),
    }
}

/// Resolve the declared parameters to numbers, in the order the manifest lists them.
fn resolve(
    entries: &[&Map<String, Value>],
    inputs: &Value,
    only: Apply,
) -> Result<Vec<(String, f64)>> {
    let mut out = Vec::new();
    for entry in entries {
        if apply_of(entry)? != only {
            continue;
        }
        let target = target_of(entry)
            .ok_or_else(|| anyhow::anyhow!("an sbml parameter entry has no target"))?;
        let what = format!("sbml parameter '{target}'");
        let value = match entry.get("const") {
            Some(c) if !c.is_null() => as_number(c, &format!("{what} const"))?,
            _ => {
                let from = entry.get("input").and_then(Value::as_str);
                match from.and_then(|name| lookup(inputs, name)).filter(|v| !v.is_null()) {
                    Some(v) => as_number(v, &format!("{what} input '{}'", from.unwrap_or("")))?,
                    None => match entry.get("default").filter(|d| !d.is_null()) {
                        Some(d) => as_number(d, &format!("{what} default"))?,
                        None => bail!(
                            "{what}{} is absent and has no default",
                            from.map(|f| format!(" (input '{f}')")).unwrap_or_default()
                        ),
                    },
                }
            }
        };
        // A declared range is the model's validated domain, and it is enforced rather than
        // clamped: quietly pulling a request back into range answers a different question.
        if let Some(low) = entry.get("min").and_then(Value::as_f64) {
            if value < low {
                bail!("{what} = {value} is below the declared minimum {low}");
            }
        }
        if let Some(high) = entry.get("max").and_then(Value::as_f64) {
            if value > high {
                bail!("{what} = {value} is above the declared maximum {high}");
            }
        }
        out.push((target.to_owned(), value));
    }
    Ok(out)
}

/// The numbers a `derived` formula may read: the plainly numeric inputs, what an absent
/// input takes from a parameter's `default`, and the parameter targets already resolved.
fn formula_names(
    entries: &[&Map<String, Value>],
    inputs: &Value,
    resolved: &[(String, f64)],
) -> Result<HashMap<String, f64>> {
    let mut names = HashMap::new();
    for entry in entries {
        let (Some(key), Some(default)) = (
            entry.get("input").and_then(Value::as_str),
            entry.get("default").filter(|d| !d.is_null()),
        ) else {
            continue;
        };
        if !is_name(key) || lookup(inputs, key).is_some_and(|v| !v.is_null()) {
            continue;
        }
        names.insert(key.to_owned(), as_number(default, &format!("the default for '{key}'"))?);
    }
    if let Some(object) = inputs.as_object() {
        for (key, value) in object {
            if is_name(key) {
                if let Value::Number(n) = unwrap_scalar(value) {
                    if let Some(v) = n.as_f64().filter(|v| v.is_finite()) {
                        names.insert(key.clone(), v);
                    }
                }
            }
        }
    }
    names.extend(resolved.iter().map(|(k, v)| (k.clone(), *v)));
    Ok(names)
}

/// Only an identifier-like input is a name a formula can use; a dotted path or a term code
/// with dots in it is not one in the first place.
fn is_name(key: &str) -> bool {
    !key.is_empty()
        && key.chars().next().is_some_and(|c| c.is_alphabetic() || c == '_')
        && key.chars().all(|c| c.is_alphanumeric() || c == '_')
}

struct NoCourse;
impl Helpers for NoCourse {
    fn call(&self, name: &str, _args: &[script::Value]) -> Result<f64> {
        bail!("'{name}' reads a time course, which a derived formula does not have")
    }
}

/// The finished course, as the helper table sees it.
struct Course<'a> {
    course: &'a TimeCourse,
    columns: HashMap<&'a str, usize>,
}

impl Course<'_> {
    fn column(&self, selection: &str) -> Result<&Vec<f64>> {
        let &i = self.columns.get(selection).ok_or_else(|| {
            anyhow::anyhow!("selection '{selection}' was not read in this run")
        })?;
        Ok(&self.course.columns[i])
    }

    fn value_at(&self, selection: &str, t: f64) -> Result<f64> {
        let column = self.column(selection)?;
        let times = &self.course.times;
        if times.is_empty() {
            bail!("the time course is empty");
        }
        if t <= times[0] {
            return Ok(column[0]);
        }
        if t >= times[times.len() - 1] {
            return Ok(column[column.len() - 1]);
        }
        for i in 1..times.len() {
            if times[i] >= t {
                let (t0, t1) = (times[i - 1], times[i]);
                let (v0, v1) = (column[i - 1], column[i]);
                return Ok(if t1 == t0 { v1 } else { v0 + (v1 - v0) * (t - t0) / (t1 - t0) });
            }
        }
        Ok(column[column.len() - 1])
    }

    fn auc(&self, selection: &str) -> Result<f64> {
        let column = self.column(selection)?;
        let times = &self.course.times;
        Ok((1..times.len())
            .map(|i| 0.5 * (column[i] + column[i - 1]) * (times[i] - times[i - 1]))
            .sum())
    }

    /// Least squares of `ln(value)` against time over the points the integrator produced in
    /// `[t0, t1]`: a first-order elimination phase is a straight line there, which is what
    /// the log-linear readouts (a disappearance rate, a half-life) are.
    fn loglinear(&self, selection: &str, t0: f64, t1: f64) -> Result<(f64, f64)> {
        let column = self.column(selection)?;
        if t1 < t0 {
            bail!("the log-linear window [{t0}, {t1}] on '{selection}' ends before it starts");
        }
        let points: Vec<(f64, f64)> = self
            .course
            .times
            .iter()
            .zip(column)
            .filter(|(t, _)| **t >= t0 && **t <= t1)
            .map(|(t, v)| (*t, *v))
            .collect();
        if points.len() < 2 {
            bail!(
                "a log-linear fit of '{selection}' over [{t0}, {t1}] needs at least two sampled \
                 points, found {} — widen the window or raise `simulation.steps`",
                points.len()
            );
        }
        if let Some((t, v)) = points.iter().find(|(_, v)| *v <= 0.0) {
            bail!(
                "a log-linear fit of '{selection}' over [{t0}, {t1}] met a non-positive value \
                 ({v} at t = {t}): this window is not a log-linear phase of the course"
            );
        }
        let n = points.len() as f64;
        let mean_t = points.iter().map(|(t, _)| t).sum::<f64>() / n;
        let mean_y = points.iter().map(|(_, v)| v.ln()).sum::<f64>() / n;
        let sxx: f64 = points.iter().map(|(t, _)| (t - mean_t).powi(2)).sum();
        if sxx == 0.0 {
            bail!("a log-linear fit of '{selection}' over [{t0}, {t1}] has no spread in time");
        }
        let slope: f64 =
            points.iter().map(|(t, v)| (t - mean_t) * (v.ln() - mean_y)).sum::<f64>() / sxx;
        Ok((slope, mean_y - slope * mean_t))
    }
}

impl Helpers for Course<'_> {
    fn call(&self, name: &str, args: &[script::Value]) -> Result<f64> {
        let selection = |i: usize| -> Result<&str> {
            args.get(i)
                .ok_or_else(|| anyhow::anyhow!("'{name}' needs a selection"))?
                .text(name)
        };
        let number = |i: usize| -> Result<f64> {
            args.get(i)
                .ok_or_else(|| anyhow::anyhow!("'{name}' needs {} arguments", i + 1))?
                .number(name)
        };
        match name {
            "value" => self.value_at(selection(0)?, number(1)?),
            "maximum" => Ok(self.column(selection(0)?)?.iter().copied().fold(f64::NEG_INFINITY, f64::max)),
            "minimum" => Ok(self.column(selection(0)?)?.iter().copied().fold(f64::INFINITY, f64::min)),
            "final" => Ok(*self.column(selection(0)?)?.last().expect("a course has points")),
            "initial" => Ok(self.column(selection(0)?)?[0]),
            "auc" => self.auc(selection(0)?),
            "len" => Ok(self.column(selection(0)?)?.len() as f64),
            "t_of_max" => {
                let column = self.column(selection(0)?)?;
                let mut best = 0;
                for (i, v) in column.iter().enumerate() {
                    if v > &column[best] {
                        best = i;
                    }
                }
                Ok(self.course.times[best])
            }
            "loglinear_slope" => Ok(self.loglinear(selection(0)?, number(1)?, number(2)?)?.0),
            "loglinear_intercept" => Ok(self.loglinear(selection(0)?, number(1)?, number(2)?)?.1),
            other => bail!("'{other}' is not a helper this format has"),
        }
    }
}

/// What a run reports about its own cost, alongside the outputs.
#[derive(Default)]
pub struct Stages {
    pub compile_ms: i64,
    pub cache_hit: bool,
    pub bind_ms: i64,
    pub exec_ms: i64,
    pub read_ms: i64,
    pub init_writes: usize,
    pub init_writes_skipped: usize,
}

impl Stages {
    /// The same keys the docker path reports, so a benchmark can put them side by side.
    pub fn to_json(&self, artifact_fetch_ms: i64) -> Map<String, Value> {
        let mut out = Map::new();
        for (key, value) in [
            ("image_check_ms", json!(0)),
            ("image_pull_ms", json!(0)),
            ("artifact_fetch_ms", json!(artifact_fetch_ms)),
            ("compile_ms", json!(self.compile_ms)),
            ("cache_hit", json!(i64::from(self.cache_hit))),
            ("create_ms", json!(0)),
            ("start_ms", json!(0)),
            ("io_put_ms", json!(self.bind_ms)),
            ("exec_ms", json!(self.exec_ms)),
            ("io_get_ms", json!(self.read_ms)),
            ("init_writes", json!(self.init_writes)),
            ("init_writes_skipped", json!(self.init_writes_skipped)),
            ("format", json!("sbml")),
        ] {
            out.insert(key.to_owned(), value);
        }
        out
    }
}

/// Put the model in this run's state. The order is the format's, and it is load-bearing.
pub fn bind(
    instance: &mut Instance,
    initial: &[(String, f64)],
    direct: &[(String, f64)],
    derived: &[(String, f64)],
    written_before: &mut Vec<String>,
) -> Result<(usize, usize)> {
    let mut written = 0;
    let mut skipped = 0;
    // A write the model already satisfies is skipped: reading an initial value back is cheap
    // and the comparison is exact, so a skipped write leaves the model in the state a
    // performed one would. Rerunning the same patient therefore writes nothing at all.
    for (target, value) in initial {
        if instance.init(target)? == *value {
            skipped += 1;
            continue;
        }
        instance.set_init(target, *value)?;
        written += 1;
        if !written_before.contains(target) {
            written_before.push(target.clone());
        }
    }
    // A target a previous run of another spec wrote, and this one does not name, goes back to
    // the document's own value: an instance is shared, and a warm run has to be
    // indistinguishable from a cold one.
    let named: Vec<&str> = initial.iter().map(|(t, _)| t.as_str()).collect();
    let stale: Vec<String> =
        written_before.iter().filter(|t| !named.contains(&t.as_str())).cloned().collect();
    for target in stale {
        let document_value = instance.declared(&target)?;
        if instance.init(&target)? != document_value {
            instance.set_init(&target, document_value)?;
            written += 1;
        }
        written_before.retain(|t| t != &target);
    }

    // `reset` re-runs the initial assignments, so the volumes, flows and enzyme amounts a
    // document computes from the initial values follow from what was just written.
    instance.reset()?;
    for (target, value) in direct.iter().chain(derived) {
        instance
            .set_value(target, *value)
            .with_context(|| format!("setting '{target}'"))?;
    }
    Ok((written, skipped))
}

/// Run one sbml executable: `(outputs, stage timings)`.
pub fn run(
    instance: &mut Instance,
    spec: &Spec,
    inputs: &Value,
    written_before: &mut Vec<String>,
    mut stages: Stages,
) -> Result<(Map<String, Value>, Stages)> {
    let initial = resolve(&spec.parameters, inputs, Apply::Initial)?;
    let direct = resolve(&spec.parameters, inputs, Apply::Direct)?;

    // The derived formulas see the inputs and the parameters already resolved.
    let mut names = formula_names(
        &spec.parameters,
        inputs,
        &initial.iter().chain(&direct).cloned().collect::<Vec<_>>(),
    )?;
    let mut derived = Vec::new();
    for entry in &spec.derived {
        let (Some(target), Some(formula)) =
            (target_of(entry), entry.get("formula").and_then(Value::as_str))
        else {
            bail!("an sbml derived entry needs both a target and a formula");
        };
        let node = script::parse(formula)
            .with_context(|| format!("in the formula for '{target}'"))?;
        let value = script::eval(&node, &names, &NoCourse)
            .with_context(|| format!("in the formula for '{target}'"))?;
        // A later formula may build on an earlier one.
        names.insert(target.to_owned(), value);
        derived.push((target.to_owned(), value));
    }

    let t0 = Instant::now();
    let (written, skipped) = bind(instance, &initial, &direct, &derived, written_before)?;
    stages.init_writes = written;
    stages.init_writes_skipped = skipped;
    stages.bind_ms = t0.elapsed().as_millis() as i64;

    // Which columns the outputs need, in the order they are declared.
    let mut selections: Vec<String> = Vec::new();
    let mut scalars: Vec<Option<script::Node>> = Vec::new();
    for output in &spec.outputs {
        let name = output.get("name").and_then(Value::as_str).unwrap_or("?");
        match (output.get("selection").and_then(Value::as_str), output.get("expr").and_then(Value::as_str)) {
            (Some(selection), _) => {
                if !selections.contains(&selection.to_owned()) {
                    selections.push(selection.to_owned());
                }
                scalars.push(None);
            }
            (None, Some(expr)) => {
                let node = script::parse(expr)
                    .with_context(|| format!("in the expression of output '{name}'"))?;
                script::selections(&node, &mut selections)
                    .with_context(|| format!("in the expression of output '{name}'"))?;
                scalars.push(Some(node));
            }
            (None, None) => bail!("sbml output '{name}' declares neither a selection nor an expr"),
        }
    }

    let settings = spec.settings();
    let t0 = Instant::now();
    let course = if spec.simulation.get("steady_state").and_then(Value::as_bool).unwrap_or(false) {
        instance.steady_state(settings)?;
        instance.simulate(Settings { points: 2, ..settings }, &selections)?
    } else {
        instance.simulate(settings, &selections)?
    };
    let elapsed = t0.elapsed();
    stages.exec_ms = elapsed.as_millis() as i64;

    let t0 = Instant::now();
    let reader = Course {
        course: &course,
        columns: selections.iter().map(String::as_str).zip(0..).collect(),
    };
    let time_scale = spec.simulation.get("time_scale").and_then(Value::as_f64).unwrap_or(1.0);
    let empty = HashMap::new();
    let mut outputs = Map::new();
    for (output, scalar) in spec.outputs.iter().zip(&scalars) {
        let name = output
            .get("name")
            .and_then(Value::as_str)
            .ok_or_else(|| anyhow::anyhow!("an sbml output entry has no name"))?;
        let scale = output.get("scale").and_then(Value::as_f64).filter(|s| *s != 0.0).unwrap_or(1.0);
        let kind = output.get("kind").and_then(Value::as_str).unwrap_or("series");
        let value = match scalar {
            Some(node) => json!(
                script::eval(node, &empty, &reader)
                    .with_context(|| format!("in the expression of output '{name}'"))?
                    * scale
            ),
            None => {
                let selection = output["selection"].as_str().unwrap_or_default();
                let column = reader.column(selection)?;
                if kind == "scalar" {
                    // A scalar read of a selection is its value at the end of the window.
                    json!(column.last().copied().unwrap_or(f64::NAN) * scale)
                } else {
                    json!({
                        "timestamps_min": course.times.iter().map(|t| t * time_scale).collect::<Vec<_>>(),
                        "values": column.iter().map(|v| v * scale).collect::<Vec<_>>(),
                    })
                }
            }
        };
        outputs.insert(name.to_owned(), value);
    }
    stages.read_ms = t0.elapsed().as_millis() as i64;

    if let Some(budget) = spec.simulation.get("max_wall_ms").and_then(Value::as_f64) {
        if elapsed.as_secs_f64() * 1e3 > budget {
            // The integration cannot be interrupted from outside, so the budget is checked
            // afterwards: a run that blew through its declared envelope is a failure, not a
            // result to be used.
            bail!(
                "the integration took {} ms, over the declared max_wall_ms of {budget}",
                elapsed.as_millis()
            );
        }
    }
    Ok((outputs, stages))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_input_is_found_by_key_term_code_or_dotted_path() {
        let inputs = json!({"body_weight": 80, "113076002": {"29463-7": 72}, "profile": {"bw": 61}});
        assert_eq!(lookup(&inputs, "body_weight"), Some(&json!(80)));
        assert_eq!(lookup(&inputs, "113076002.29463-7"), Some(&json!(72)));
        assert_eq!(lookup(&inputs, "profile.bw"), Some(&json!(61)));
        assert_eq!(lookup(&inputs, "nothing"), None);
    }

    #[test]
    fn a_stored_scalar_arrives_wrapped_and_counts_as_its_number() {
        let spec = json!([{"input": "bw", "target": "BW", "default": 75}]);
        let entries = entries(&spec);
        let wrapped = json!({"bw": {"value": 60}});
        let resolved = resolve(&entries, &wrapped, Apply::Direct).unwrap();
        assert_eq!(resolved, [("BW".to_owned(), 60.0)]);
        assert_eq!(formula_names(&entries, &wrapped, &resolved).unwrap().get("bw"), Some(&60.0));
        let with_unit = json!({"bw": {"value": 60, "unit": "lb"}});
        let err = resolve(&entries, &with_unit, Apply::Direct).unwrap_err();
        assert!(err.to_string().contains("dotted path"), "{err}");
    }

    fn entries(value: &Value) -> Vec<&Map<String, Value>> {
        value.as_array().unwrap().iter().filter_map(Value::as_object).collect()
    }

    #[test]
    fn a_declared_range_is_enforced_rather_than_clamped() {
        let spec = json!([{"input": "bw", "target": "BW", "min": 30, "max": 140, "default": 75}]);
        let err = resolve(&entries(&spec), &json!({"bw": 300}), Apply::Direct).unwrap_err();
        assert!(err.to_string().contains("above the declared maximum"), "{err}");
        let resolved = resolve(&entries(&spec), &json!({}), Apply::Direct).unwrap();
        assert_eq!(resolved, [("BW".to_owned(), 75.0)], "an absent input takes its default");
    }

    #[test]
    fn an_absent_input_reaches_a_formula_through_its_default() {
        let spec = json!([{"input": "body_weight", "target": "BW", "default": 70}]);
        let entries = entries(&spec);
        let resolved = resolve(&entries, &json!({}), Apply::Direct).unwrap();
        let names = formula_names(&entries, &json!({}), &resolved).unwrap();
        assert_eq!(names.get("body_weight"), Some(&70.0));
        assert_eq!(names.get("BW"), Some(&70.0));
    }
}
