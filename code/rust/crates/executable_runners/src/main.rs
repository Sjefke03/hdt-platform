//! executable_runners: runs one workflow step's model and reports its outputs.

mod docker;
mod sbml;

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

use hdt_shared::bus::{Bus, Msg};
use hdt_shared::json::{Get, Obj};
use hdt_shared::{bail, config, json, log, Result, Value};

use docker::DockerRuntime;

/// The model formats this runner can execute. An executable names its format in
/// `executable.format`; without one it is a Docker image. A new format is a new field here
/// and a new arm in `run`; nothing else in the platform looks inside a model.
#[derive(Clone)]
struct Runtimes {
    docker: DockerRuntime,
    sbml: sbml::SbmlRuntime,
}

impl Runtimes {
    async fn run(&self, id: &str, spec: &Obj, inputs: &Value) -> Result<(Value, Obj)> {
        match spec.text("format").unwrap_or("docker") {
            "docker" => self.docker.run(id, spec, inputs).await,
            "sbml" => self.sbml.run(id, spec, inputs).await,
            other => bail!("Model '{id}' has format '{other}', which this runner does not support"),
        }
    }
}

#[derive(Clone)]
struct Runner {
    bus: Bus,
    runtimes: Runtimes,
    id: Arc<str>,
    active: Arc<AtomicUsize>,
}

impl Runner {
    async fn handle(self, mut msg: Msg) -> Result<()> {
        let mut p = msg.take_payload();
        let id = p.text("executable_id").unwrap_or("unknown").to_owned();
        let run_id = p.remove("run_id").unwrap_or_default();
        let inputs = p.remove("inputs").unwrap_or_else(|| json!({}));

        self.active.fetch_add(1, Ordering::Relaxed);
        self.status(json!({"run_id": run_id, "executable_id": id})).await?;
        let started = Instant::now();
        let result = self.run(&id, &inputs).await;
        let execution_ms = started.elapsed().as_millis() as u64;
        self.active.fetch_sub(1, Ordering::Relaxed);

        let (outputs, status, error, stages) = match result {
            Ok((outputs, stages)) => (outputs, "ok", Value::Null, stages.into()),
            Err(e) => {
                log!("ERROR", "run {run_id} of {id}: {e:#}");
                (json!({}), "error", format!("{e:#}").into(), Value::Null)
            }
        };
        let body = json!({"run_id": run_id, "executable_id": id, "outputs": outputs, "status": status,
            "error": error, "execution_ms": execution_ms, "stage_timings": stages});
        self.bus.publish("executable.runner.results", "results", body).await?;
        self.status(json!({"run_id": run_id})).await
    }

    async fn run(&self, id: &str, inputs: &Value) -> Result<(Value, Obj)> {
        let request = json!({"executable_id": id});
        let timeout = Duration::from_secs(5);
        let mut reply = self.bus.request("executable.manager.request", "get_executable", request, timeout).await?;
        let Some(Value::Object(info)) = reply.get_mut("payload").map(Value::take) else {
            bail!("Model '{id}' not found in executable_manager");
        };
        if info.text("status") == Some("not_found") {
            bail!("Model '{id}' not found in executable_manager");
        }
        // Never run a container on an answer about a different model.
        if let Some(other) = info.text("executable_id").filter(|r| *r != id) {
            bail!("executable_manager returned info for '{other}' but '{id}' was requested");
        }
        // The spec is nested under `executable`; older registrations have it at the top level.
        let spec = info.obj("executable").filter(|e| !e.is_empty()).unwrap_or(&info);
        self.runtimes.run(id, spec, inputs).await
    }

    /// Announce whether this runner is working, which also marks it alive.
    async fn status(&self, detail: Value) -> Result<()> {
        let status = if self.active.load(Ordering::Relaxed) > 0 { "busy" } else { "free" };
        let mut body = json!({"runner_id": &*self.id, "status": status});
        if let (Value::Object(body), Value::Object(detail)) = (&mut body, detail) {
            body.extend(detail);
        }
        self.bus.publish("executable.runner.status", "status", body).await
    }
}

#[tokio::main]
async fn main() -> Result<()> {
    let runtimes = Runtimes { docker: DockerRuntime::from_env()?, sbml: sbml::SbmlRuntime };
    let bus = Bus::connect("executable_runners").await?;
    let me = Runner { bus: bus.clone(), runtimes, id: config::instance_id().into(), active: Arc::default() };

    let heart = me.clone();
    let beat = Duration::from_secs_f64(config::num("HEARTBEAT_INTERVAL_S", 10.0));
    tokio::spawn(async move {
        loop {
            // An idle runner says nothing else, and would be taken for dead.
            if let Err(e) = heart.status(json!({})).await {
                log!("ERROR", "heartbeat: {e:#}");
            }
            tokio::time::sleep(beat).await;
        }
    });

    // Models are CPU-bound, so one at a time per replica unless configured otherwise.
    let concurrency = config::num("RUNNER_CONCURRENCY", 1);
    let docker = me.runtimes.docker.clone();
    let result = bus.serve(&["executable.runner.request"], concurrency, move |msg| me.clone().handle(msg)).await;
    docker.finish().await;
    result
}
