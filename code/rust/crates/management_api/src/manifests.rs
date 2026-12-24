//! Checking uploaded manifests before they are sent on, with the messages the Python schemas gave.

use hdt_shared::http::Fields;
use hdt_shared::json::{Get, Obj};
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
    let image = m.val("executable").and_then(|e| e.text("image_uri")).or(m.text("image_uri")).is_some();
    let mut f = Fields::nested(m);
    let id = f.str("executable_id");
    for key in ["name", "version", "description"] {
        f.str(key);
    }
    let ontology_version_tag = f.str("ontology_version_tag");
    if let Value::Object(spec) = f.opt_obj("executable") {
        f.within("executable", None, spec, |s| {
            s.str("image_uri");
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
    if !image {
        return Err("1 validation error for ExecutableManifest\n  Value error, manifest must declare the executable image \
            (executable.image_uri or top-level image_uri)".into());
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
