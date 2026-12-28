//! Checking uploaded manifests before they are sent on, with the messages the Python schemas gave.

use hdt_shared::http::Fields;
use hdt_shared::json::{truthy, Get, Obj};
use hdt_shared::Value;

type Checked<T> = Result<T, String>;

/// Check every item of the list at `key`, reporting problems as `key.index.field`.
fn each(f: &mut Fields, key: &'static str, check: fn(&mut Fields)) {
    for (i, item) in f.dicts(key).into_iter().enumerate() {
        if let Value::Object(item) = item {
            f.within(key, Some(i), item, check);
        }
    }
}

pub fn ontology(o: &Obj) -> Checked<()> {
    let mut f = Fields::nested(o.clone());
    f.str("ontology_id");
    f.str("version_tag");
    f.opt_str("description");
    each(&mut f, "terms", |t| {
        for key in ["type", "ontology_term_code", "name", "description"] {
            t.str(key);
        }
    });
    if f.has("relations") {
        each(&mut f, "relations", |r| {
            for key in ["source_code", "target_code", "type"] {
                r.str(key);
            }
            r.opt_str("source_system");
            r.opt_str("target_system");
        });
    }
    f.problems("OntologyUpload").map_or(Ok(()), Err)
}

pub fn service(m: &Obj) -> Checked<()> {
    let mut f = Fields::nested(m.clone());
    for key in ["service_id", "name", "version"] {
        f.str(key);
    }
    f.str_or("description", "");
    f.str_or("ontology_version_tag", "");
    f.obj("workflow_definition");
    f.problems("ServiceManifest").map_or(Ok(()), Err)
}

/// What the upload route needs from an executable's manifest.
#[derive(Debug)]
pub struct Executable {
    pub id: String,
    pub ontology_version_tag: String,
    pub term_codes: Vec<String>,
}

fn runtime(f: &mut Fields) {
    if f.has_value("execution_command") {
        f.strings_or_empty("execution_command");
    }
    if let Value::Object(env) = f.opt_obj("env_vars") {
        let names: Vec<String> = env.keys().cloned().collect();
        f.within("env_vars", None, env, move |e| {
            for name in &names {
                e.str(name);
            }
        });
    }
}

/// One pydantic-shaped complaint, so an uploader sees the same text either stack serves it.
fn invalid(message: impl std::fmt::Display) -> String {
    format!("1 validation error for ExecutableManifest\n  Value error, {message}")
}

/// The rules that depend on `executable.format` (`documentation/v4/executable-formats.md` §3).
/// Both directions are checked, so neither format can carry the other's fields and have them
/// silently ignored by a runner that dispatches on the format.
fn format_rules(m: &Obj) -> Checked<()> {
    let nested = m.obj("executable");
    let format = nested.and_then(|e| e.text("format")).unwrap_or("docker");
    let has_image = nested.and_then(|e| e.text("image_uri")).or(m.text("image_uri")).is_some();
    let sbml = nested.and_then(|e| e.obj("sbml"));
    match format {
        "docker" => {
            if !has_image {
                return Err(invalid(
                    "manifest must declare the executable image (executable.image_uri or top-level image_uri)",
                ));
            }
            if sbml.is_some() {
                return Err(invalid("executable.sbml must be absent for format 'docker'"));
            }
        }
        "sbml" => {
            let Some(sbml) = sbml else {
                return Err(invalid("executable.sbml is required for format 'sbml'"));
            };
            if has_image {
                return Err(invalid("executable.image_uri must be absent for format 'sbml'"));
            }
            let sources = ["document", "document_base64", "document_path"]
                .iter()
                .filter(|key| sbml.text(key).is_some_and(|v| !v.is_empty()))
                .count();
            if sources != 1 {
                return Err(invalid(format!(
                    "sbml spec must declare exactly one of document, document_base64 or document_path                      (found {sources})"
                )));
            }
            let outputs = sbml.arr("outputs");
            if outputs.is_empty() {
                return Err(invalid("sbml spec must declare at least one output"));
            }
            schedule_and_fit_rules(sbml)?;
            for p in sbml.arr("parameters") {
                let target = p.text("target").unwrap_or_default();
                let apply = p.text("apply").unwrap_or("direct");
                if !matches!(apply, "direct" | "initial") {
                    return Err(invalid(format!(
                        "sbml parameter '{target}': apply must be 'direct' or 'initial', got '{apply}'"
                    )));
                }
                let (input, konst) = (p.val("input").is_some_and(truthy), p.val("const").is_some());
                if input && konst {
                    return Err(invalid(format!(
                        "sbml parameter '{target}': declare either `input` or `const`, not both"
                    )));
                }
                if !input && !konst && p.val("default").is_none() {
                    return Err(invalid(format!(
                        "sbml parameter '{target}': needs one of `input`, `const` or `default`"
                    )));
                }
            }
            for o in outputs {
                let name = o.text("name").unwrap_or_default();
                let kind = o.text("kind").unwrap_or("series");
                match kind {
                    "fitted" if sbml.obj("fit").is_none() => {
                        return Err(invalid(format!("sbml output '{name}': kind 'fitted' needs a `fit`")));
                    }
                    "fitted" => continue,
                    "finding" => {
                        if ["present", "ontology_term_code", "label"].iter().any(|k| o.text(k).is_none_or(str::is_empty)) {
                            return Err(invalid(format!(
                                "sbml output '{name}': a finding needs `present`, `ontology_term_code` and `label`"
                            )));
                        }
                        continue;
                    }
                    _ => {}
                }
                let (selection, expr) =
                    (o.text("selection").is_some_and(|s| !s.is_empty()), o.text("expr").is_some_and(|e| !e.is_empty()));
                if selection == expr {
                    return Err(invalid(format!(
                        "sbml output '{name}': declare exactly one of `selection` or `expr`"
                    )));
                }
                if !matches!(kind, "series" | "scalar") {
                    return Err(invalid(format!("sbml output '{name}': kind must be 'series', 'scalar', 'fitted' or 'finding'")));
                }
                if expr && kind != "scalar" {
                    return Err(invalid(format!("sbml output '{name}': an `expr` output is always a scalar")));
                }
            }
        }
        other => {
            return Err(invalid(format!("unknown executable format '{other}' (expected 'docker' or 'sbml')")))
        }
    }
    Ok(())
}

/// The two optional blocks of an `sbml` spec: a list input spread over numbered slots, and
/// parameters fitted to measurements before the run.
fn schedule_and_fit_rules(sbml: &Obj) -> Checked<()> {
    if let Some(schedule) = sbml.obj("schedule") {
        for key in ["input", "time", "amount", "time_target", "amount_target"] {
            if schedule.text(key).is_none_or(str::is_empty) {
                return Err(invalid(format!("sbml schedule: `{key}` is required")));
            }
        }
        if schedule.val("slots").and_then(Value::as_u64).is_none_or(|n| n == 0) {
            return Err(invalid("sbml schedule: `slots` must be a whole number above 0"));
        }
    }
    let Some(fit) = sbml.obj("fit") else { return Ok(()) };
    if sbml.obj("schedule").is_some() || !sbml.arr("derived").is_empty() {
        return Err(invalid("sbml fit cannot be combined with a schedule or with derived values"));
    }
    let (parameters, observations) = (fit.arr("parameters"), fit.arr("observations"));
    if parameters.is_empty() || observations.is_empty() {
        return Err(invalid("sbml fit must declare at least one parameter and one observation"));
    }
    for p in parameters {
        let name = p.text("name").unwrap_or_default();
        let bound = |key: &str| p.val(key).and_then(Value::as_f64);
        if name.is_empty() || !bound("min").zip(bound("max")).is_some_and(|(low, high)| low < high) {
            return Err(invalid(format!("sbml fit parameter '{name}': needs a `name`, and a `min` below its `max`")));
        }
    }
    for o in observations {
        let input = o.text("input").unwrap_or_default();
        let noise = o.text("noise").unwrap_or_default();
        if input.is_empty() || o.text("selection").is_none_or(str::is_empty) {
            return Err(invalid(format!("sbml fit observation '{input}': needs an `input` and a `selection`")));
        }
        if !parameters.iter().any(|p| p.text("name") == Some(noise) && p.text("target").is_none()) {
            return Err(invalid(format!(
                "sbml fit observation '{input}': `noise` must name a fitted parameter without a target, got '{noise}'"
            )));
        }
    }
    Ok(())
}

pub fn executable(m: &Obj) -> Checked<Executable> {
    let mut m = m.clone();
    if !m.contains_key("executable_id") {
        // Older manifests call it model_id.
        if let Some(id) = m.remove("model_id") {
            m.insert("executable_id".into(), id);
        }
    }
    let term_codes =
        m.arr("definitions").iter().filter_map(|d| d.text("ontology_term_code")).map(str::to_owned).collect();
    format_rules(&m)?;
    let mut f = Fields::nested(m);
    let id = f.str("executable_id");
    for key in ["name", "version", "description"] {
        f.str(key);
    }
    let ontology_version_tag = f.str("ontology_version_tag");
    if let Value::Object(spec) = f.opt_obj("executable") {
        let docker = spec.text("format").unwrap_or("docker") == "docker";
        f.within("executable", None, spec, move |s| {
            if docker {
                s.str("image_uri");
            }
            runtime(s);
        });
    }
    f.opt_str("image_uri");
    runtime(&mut f);
    each(&mut f, "definitions", |d| {
        for key in ["type", "ontology_term_code", "name", "description"] {
            d.str(key);
        }
        if d.has("required") {
            d.bool("required");
        }
        d.opt_str("unit");
    });
    if let Some(problems) = f.problems("ExecutableManifest") {
        return Err(problems);
    }
    Ok(Executable { id, ontology_version_tag, term_codes })
}

#[cfg(test)]
mod tests {
    use super::*;
    use hdt_shared::json;

    fn obj(v: Value) -> Obj {
        v.as_object().unwrap().clone()
    }

    fn manifest() -> Value {
        json!({"model_id": "m", "name": "M", "version": "1.0.0", "description": "", "ontology_version_tag": "T-1",
            "executable": {"image_uri": "m:1", "execution_command": ["run"], "env_vars": {"A": "1"}},
            "definitions": [{"type": "INPUT", "ontology_term_code": "x", "name": "X", "description": ""}]})
    }

    #[test]
    fn a_manifest_may_use_the_old_field_names() {
        let e = executable(&obj(manifest())).unwrap();
        assert_eq!((e.id.as_str(), e.ontology_version_tag.as_str(), e.term_codes), ("m", "T-1", vec!["x".to_owned()]));
        let mut old = manifest();
        old["executable"] = Value::Null;
        assert!(executable(&obj(old.clone())).err().unwrap().contains("must declare the executable image"));
        old["image_uri"] = json!("m:1");
        assert!(executable(&obj(old)).is_ok());
    }

    fn sbml_manifest() -> Value {
        let mut m = manifest();
        m["executable"] = json!({"format": "sbml", "sbml": {
            "document": "<?xml version=\"1.0\"?><sbml/>",
            "provenance": {"license": "CC BY-SA 4.0"},
            "parameters": [{"target": "BW", "input": "body_weight", "apply": "initial"}],
            "outputs": [{"name": "c", "selection": "[S]"}]}});
        m
    }

    #[test]
    fn an_sbml_manifest_needs_a_document_and_no_image() {
        assert!(executable(&obj(sbml_manifest())).is_ok());

        let mut no_document = sbml_manifest();
        no_document["executable"]["sbml"]["document"] = json!("");
        assert!(executable(&obj(no_document)).unwrap_err().contains("exactly one of document"));

        let mut two_documents = sbml_manifest();
        two_documents["executable"]["sbml"]["document_base64"] = json!("PHNibWwvPg==");
        assert!(executable(&obj(two_documents)).unwrap_err().contains("exactly one of document"));

        let mut with_image = sbml_manifest();
        with_image["executable"]["image_uri"] = json!("m:1");
        assert!(executable(&obj(with_image)).unwrap_err().contains("image_uri must be absent for format 'sbml'"));

        let mut no_outputs = sbml_manifest();
        no_outputs["executable"]["sbml"]["outputs"] = json!([]);
        assert!(executable(&obj(no_outputs)).unwrap_err().contains("at least one output"));
    }

    #[test]
    fn a_fit_and_a_schedule_are_checked_before_they_are_stored() {
        let sbml = |mut m: Value, patch: &dyn Fn(&mut Value)| {
            patch(&mut m["executable"]["sbml"]);
            executable(&obj(m)).err().unwrap_or_default()
        };
        let fitting = |patch: &dyn Fn(&mut Value)| {
            let mut m = sbml_manifest();
            m["executable"]["sbml"]["fit"] = json!({
                "parameters": [{"name": "k", "target": "k", "min": 0, "max": 1}, {"name": "s", "min": 0.1, "max": 2}],
                "observations": [{"input": "x", "selection": "[S]", "noise": "s"}]});
            m["executable"]["sbml"]["outputs"] = json!([{"name": "p", "kind": "fitted"},
                {"name": "dx", "kind": "finding", "present": "k > 1", "ontology_term_code": "1", "label": "D"}]);
            sbml(m, patch)
        };
        assert_eq!(fitting(&|_| ()), "");
        assert!(fitting(&|s| s["fit"]["parameters"][0]["max"] = json!(0)).contains("below its `max`"));
        assert!(fitting(&|s| s["fit"]["observations"][0]["noise"] = json!("k")).contains("without a target"));
        assert!(fitting(&|s| s["fit"]["observations"] = json!([])).contains("at least one parameter and one observation"));
        assert!(fitting(&|s| s["outputs"][1]["present"] = json!("")).contains("a finding needs"));
        assert!(fitting(&|s| s["derived"] = json!([{"target": "j", "formula": "2 * k"}])).contains("cannot be combined"));
        assert!(fitting(&|s| s["fit"] = Value::Null).contains("needs a `fit`"));

        let day = json!({"input": "meals", "time": "t", "amount": "g", "slots": 3, "time_target": "t_{i}", "amount_target": "d_{i}"});
        let scheduled = |patch: &dyn Fn(&mut Value)| {
            let mut m = sbml_manifest();
            m["executable"]["sbml"]["schedule"] = day.clone();
            sbml(m, patch)
        };
        assert_eq!(scheduled(&|_| ()), "");
        assert!(scheduled(&|s| s["schedule"]["slots"] = json!(0)).contains("above 0"));
        assert!(scheduled(&|s| s["schedule"]["time"] = Value::Null).contains("`time` is required"));
    }

    #[test]
    fn the_sbml_binding_is_checked_field_by_field() {
        let case = |patch: fn(&mut Value)| {
            let mut m = sbml_manifest();
            patch(&mut m);
            executable(&obj(m)).unwrap_err()
        };
        assert!(case(|m| m["executable"]["sbml"]["parameters"][0]["apply"] = json!("current"))
            .contains("apply must be 'direct' or 'initial'"));
        assert!(case(|m| m["executable"]["sbml"]["parameters"][0]["const"] = json!(70.0))
            .contains("either `input` or `const`, not both"));
        assert!(case(|m| m["executable"]["sbml"]["parameters"] = json!([{"target": "BW"}]))
            .contains("needs one of `input`, `const` or `default`"));
        assert!(case(|m| m["executable"]["sbml"]["outputs"][0]["expr"] = json!("maximum('[S]')"))
            .contains("exactly one of `selection` or `expr`"));
        assert!(case(|m| m["executable"]["sbml"]["outputs"] = json!([{"name": "c", "expr": "maximum('[S]')"}]))
            .contains("an `expr` output is always a scalar"));
        assert!(case(|m| m["executable"]["sbml"]["outputs"][0]["kind"] = json!("table"))
            .contains("kind must be 'series', 'scalar', 'fitted' or 'finding'"));
        // Neither format may carry the other's fields and have them quietly ignored.
        assert!(case(|m| {
            m["executable"]["format"] = json!("docker");
            m["executable"]["image_uri"] = json!("m:1");
        })
        .contains("executable.sbml must be absent for format 'docker'"));
        assert!(case(|m| m["executable"]["format"] = json!("fmu")).contains("unknown executable format 'fmu'"));
        let mut without_spec = sbml_manifest();
        without_spec["executable"] = json!({"format": "sbml"});
        assert!(executable(&obj(without_spec)).unwrap_err().contains("executable.sbml is required"));
    }

    #[test]
    fn problems_name_the_field() {
        let mut m = manifest();
        m["definitions"][0].as_object_mut().unwrap().remove("name");
        m["executable"]["env_vars"]["A"] = json!(1);
        m.as_object_mut().unwrap().remove("version");
        let e = executable(&obj(m)).err().unwrap();
        assert!(e.starts_with("3 validation errors for ExecutableManifest\n"), "{e}");
        for at in ["\nversion\n", "\ndefinitions.0.name\n", "\nexecutable.env_vars.A\n"] {
            assert!(e.contains(at), "{at} in {e}");
        }
        assert!(service(&obj(json!({"service_id": "s", "name": "S", "version": "1"}))).unwrap_err().contains("workflow_definition"));
        assert!(ontology(&obj(json!({"ontology_id": "O", "version_tag": "1", "terms": [{}]}))).unwrap_err().contains("terms.0.type"));
    }
}
