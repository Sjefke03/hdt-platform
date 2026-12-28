//! The reference-fixture harness: every case of every model in
//! `hdt-test-models/sbml_models/reference`, run through the format's own path and compared
//! with the fixtures' own tolerances. `tests/reference_fixtures.rs` is what runs it.

use anyhow::{bail, Context, Result};
use serde_json::{json, Map, Value};

fn read(path: &std::path::Path) -> Result<Value> {
    Ok(serde_json::from_str(&std::fs::read_to_string(path).with_context(|| format!("{path:?}"))?)?)
}


/// Run every case of every model in `root` (a checkout of `hdt-test-models/sbml_models`, or
/// this repository's `services/edes_service/sbml`) and
/// compare it with that model's reference fixture, within the fixture's own tolerances.
/// Returns `(cases, checks, failures)`; `report` is called with one line per case.
pub fn check(root: &std::path::Path, report: &mut dyn FnMut(String)) -> Result<(usize, usize, Vec<String>)> {

    let root = root.to_path_buf();
    let mut failures: Vec<String> = Vec::new();
    let mut cases = 0;
    let mut checks = 0;
    for entry in std::fs::read_dir(root.join("reference"))? {
        let path = entry?.path();
        if path.extension().and_then(|e| e.to_str()) != Some("json") {
            continue;
        }
        let slug = path.file_stem().unwrap().to_string_lossy().to_string();
        let fixture = read(&path)?;
        let manifest = read(&root.join(&slug).join("manifest.json"))?;
        let mut spec = manifest["executable"]["sbml"].clone();
        // The path is relative to the manifest: the EDES predictors share one document.
        let document = spec["document_path"].as_str().unwrap_or("model.xml");
        let document = std::fs::read_to_string(root.join(&slug).join(document))?;
        spec["document"] = json!(document);
        let tolerance = &fixture["tolerance"];
        let (srel, sabs) = (
            tolerance["scalar_relative"].as_f64().unwrap_or(1e-4),
            tolerance["scalar_absolute"].as_f64().unwrap_or(1e-12),
        );
        let (vrel, vabs) = (
            tolerance["series_relative"].as_f64().unwrap_or(1e-4),
            tolerance["series_absolute"].as_f64().unwrap_or(1e-12),
        );
        for case in fixture["cases"].as_array().cloned().unwrap_or_default() {
            cases += 1;
            let name = case["name"].as_str().unwrap_or("?");
            let started = std::time::Instant::now();
            let (outputs, stages) =
                crate::run_sbml(&spec, &case["inputs"], &slug, 0).with_context(|| {
                    format!("running {slug}/{name}")
                })?;
            let took = started.elapsed().as_secs_f64() * 1e3;
            let mut worst: f64 = 0.0;
            let mut check = |got: f64, want: f64, rel: f64, abs: f64, what: String| {
                checks += 1;
                let allowed = abs + rel * want.abs();
                let off = (got - want).abs();
                worst = worst.max(off / (abs + rel * want.abs()).max(f64::MIN_POSITIVE));
                if off > allowed {
                    failures.push(format!(
                        "{slug}/{name} {what}: {got} but the fixture says {want} (off by {off:.3e}, \
                         allowed {allowed:.3e})"
                    ));
                }
            };
            for (key, want) in case["scalars"].as_object().cloned().unwrap_or_default() {
                let got = outputs
                    .get(&key)
                    .and_then(Value::as_f64)
                    .ok_or_else(|| anyhow::anyhow!("output '{key}' is missing from {slug}/{name}"))?;
                check(got, want.as_f64().unwrap_or(f64::NAN), srel, sabs, key);
            }
            for (key, want) in case["series"].as_object().cloned().unwrap_or_default() {
                let Some(series) = outputs.get(&key).and_then(Value::as_object) else {
                    bail!("output '{key}' is missing from {slug}/{name}");
                };
                let numbers = |v: Option<&Value>| -> Vec<f64> {
                    v.and_then(Value::as_array)
                        .map(|a| a.iter().filter_map(Value::as_f64).collect())
                        .unwrap_or_default()
                };
                let times = numbers(series.get("timestamps_min"));
                let values = numbers(series.get("values"));
                let digest: &Map<String, Value> = want.as_object().expect("a series digest");
                let number = |k: &str| digest.get(k).and_then(Value::as_f64).unwrap_or(f64::NAN);
                check(values.len() as f64, number("point_count"), 0.0, 0.0, format!("{key}.point_count"));
                check(times[0], number("t_first"), vrel, vabs, format!("{key}.t_first"));
                check(times[times.len() - 1], number("t_last"), vrel, vabs, format!("{key}.t_last"));
                check(
                    values.iter().copied().fold(f64::INFINITY, f64::min),
                    number("value_min"), vrel, vabs, format!("{key}.value_min"),
                );
                check(
                    values.iter().copied().fold(f64::NEG_INFINITY, f64::max),
                    number("value_max"), vrel, vabs, format!("{key}.value_max"),
                );
                check(values.iter().sum::<f64>(), number("value_sum"), vrel, vabs, format!("{key}.value_sum"));
                for sample in digest.get("samples").and_then(Value::as_array).cloned().unwrap_or_default() {
                    let i = sample["index"].as_u64().unwrap_or(0) as usize;
                    check(times[i], sample["t_min"].as_f64().unwrap_or(f64::NAN), vrel, vabs,
                          format!("{key}[{i}].t_min"));
                    check(values[i], sample["value"].as_f64().unwrap_or(f64::NAN), vrel, vabs,
                          format!("{key}[{i}]"));
                }
            }
            let stage = |k: &str| stages.get(k).and_then(Value::as_i64).unwrap_or(-1);
            report(format!(
                "{slug}/{name:32} {took:7.1} ms  compile {:4} ms  warm {}  init writes {}/{} \
                 worst {:.2} of the allowed difference",
                stage("compile_ms"),
                stage("cache_hit"),
                stage("init_writes"),
                stage("init_writes") + stage("init_writes_skipped"),
                worst,
            ));
        }
    }
    Ok((cases, checks, failures))
}
