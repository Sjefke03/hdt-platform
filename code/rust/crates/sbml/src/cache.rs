//! The per-process compiled-model cache, and the format's entry point.
//!
//! Compiling a document is the one cost a warm run must not pay again, so a document is kept
//! under `(executable id, document checksum)` — the checksum, never the id alone, because a
//! re-uploaded model is a different model and must never be served from a stale compile.
//!
//! One instance per document is enough here. libroadrunner needs a second compiled instance
//! per patient because writing an initial value there is an LLVM re-JIT; in this engine the
//! same write is an arithmetic pass over the initialisation plan, so there is nothing to
//! amortise and nothing to evict.

use std::collections::HashMap;
use std::sync::{Mutex, OnceLock};
use std::time::Instant;

use anyhow::Result;
use serde_json::{Map, Value};

use crate::instance::Instance;
use crate::run::{self, Spec, Stages};

struct Entry {
    instance: Instance,
    /// Initial-value targets this instance has been written through, so that a later run of
    /// a differently-declared spec can put them back as the document had them.
    written: Vec<String>,
    /// For eviction: which run last used it.
    used: u64,
}

#[derive(Default)]
struct Cache {
    entries: HashMap<(String, String), Entry>,
    clock: u64,
}

fn cache() -> &'static Mutex<Cache> {
    static CACHE: OnceLock<Mutex<Cache>> = OnceLock::new();
    CACHE.get_or_init(Mutex::default)
}

/// How many documents one process keeps compiled.
fn capacity() -> usize {
    hdt_shared_num("SBML_CACHE_SIZE", 8)
}

fn hdt_shared_num(name: &str, default: usize) -> usize {
    std::env::var(name).ok().and_then(|v| v.trim().parse().ok()).filter(|n| *n > 0).unwrap_or(default)
}

/// Drop every compiled document. Used when a runner is asked to free memory, and by tests.
pub fn clear() {
    let mut cache = cache().lock().expect("the model cache is not poisoned");
    cache.entries.clear();
}

/// How many documents are compiled right now.
pub fn len() -> usize {
    cache().lock().expect("the model cache is not poisoned").entries.len()
}

/// Run one sbml executable. Blocking and CPU-bound: a service calls it off its event loop.
pub fn run_sbml(
    spec: &Value,
    inputs: &Value,
    executable_id: &str,
    artifact_fetch_ms: i64,
) -> Result<(Map<String, Value>, Map<String, Value>)> {
    let spec = Spec::read(spec)?;
    let key = (executable_id.to_owned(), spec.checksum.clone());

    let mut cache = cache().lock().expect("the model cache is not poisoned");
    cache.clock += 1;
    let clock = cache.clock;
    let mut stages = Stages::default();
    if !cache.entries.contains_key(&key) {
        let started = Instant::now();
        let model = crate::load(spec.document)?;
        let instance = Instance::from_model(model)?;
        stages.compile_ms = started.elapsed().as_millis() as i64;
        // Make room before inserting, so the cache never holds more than its capacity.
        while cache.entries.len() + 1 > capacity() {
            let Some(oldest) =
                cache.entries.iter().min_by_key(|(_, e)| e.used).map(|(k, _)| k.clone())
            else {
                break;
            };
            cache.entries.remove(&oldest);
        }
        cache.entries.insert(key.clone(), Entry { instance, written: Vec::new(), used: clock });
    } else {
        stages.cache_hit = true;
    }
    let entry = cache.entries.get_mut(&key).expect("just inserted or found");
    entry.used = clock;
    let (instance, written) = (&mut entry.instance, &mut entry.written);

    let (outputs, stages) = run::run(instance, &spec, inputs, written, stages)?;
    Ok((outputs, stages.to_json(artifact_fetch_ms)))
}
