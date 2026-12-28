//! Runs a model packaged as an SBML document: no container, no registry, no filesystem. The
//! document arrives inlined in `executable.sbml` over the same RPC the Docker path uses, and
//! the engine keeps it compiled between runs (`hdt_sbml::cache`).

use std::time::Instant;

use hdt_shared::json::Obj;
use hdt_shared::{bail, log, Result, Value};

#[derive(Clone, Default)]
pub struct SbmlRuntime;

impl SbmlRuntime {
    pub async fn run(&self, id: &str, spec: &Obj, inputs: &Value) -> Result<(Value, Obj)> {
        let Some(sbml) = spec.get("sbml").filter(|s| s.is_object()) else {
            bail!("Model '{id}' is an sbml executable but carries no sbml spec");
        };
        if sbml.get("document").and_then(Value::as_str).is_none_or(str::is_empty) {
            bail!(
                "Model '{id}' carries no sbml document — executable_manager answers with the \
                 document inlined, so an empty one means the stored version has none"
            );
        }
        let checksum = sbml.get("checksum").and_then(Value::as_str).unwrap_or("none");
        log!("INFO", "executable_id={id} -> sbml document={checksum}");
        // Integration is CPU-bound and synchronous, and a runner replica runs one step at a
        // time; off the event loop so a heartbeat still goes out while a model integrates.
        let (sbml, inputs, name) = (sbml.clone(), inputs.clone(), id.to_owned());
        let started = Instant::now();
        let outcome = tokio::task::spawn_blocking(move || {
            // The fetch is part of the RPC the caller already made; what is measured here is
            // the handover of the document to the engine.
            hdt_sbml::run_sbml(&sbml, &inputs, &name, 0)
        })
        .await;
        let (outputs, mut stages) = match outcome {
            Ok(result) => result?,
            Err(e) if e.is_panic() => bail!("the sbml engine panicked while running '{id}'"),
            Err(e) => bail!("the sbml run of '{id}' was cancelled: {e}"),
        };
        // `artifact_fetch_ms` is the document's trip to this process; the engine cannot see it.
        let engine_ms: i64 = ["compile_ms", "io_put_ms", "exec_ms", "io_get_ms"]
            .iter()
            .filter_map(|k| stages.get(*k).and_then(Value::as_i64))
            .sum();
        let fetch = (started.elapsed().as_millis() as i64 - engine_ms).max(0);
        stages.insert("artifact_fetch_ms".to_owned(), fetch.into());
        Ok((Value::Object(outputs), stages))
    }
}
