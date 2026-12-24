//! orchestrator: runs HDT-CWL workflows step by step.
//!
//! A pickup starts a workflow, a runner's result advances it, and a periodic sweep makes sure
//! each one ends as COMPLETE or FAILED whatever went missing along the way.

mod engine;
mod store;
mod when;

use std::time::Duration;

use hdt_shared::bus::{Bus, Msg};
use hdt_shared::db::{Db, Uuid};
use hdt_shared::json::{Get, Obj};
use hdt_shared::{config, json, log, time, Result, Value};

use engine::{name_inputs, Fire, State};
use store::{Next, Pickup, StepResult, Store};

const STEP_DONE: &str = "executable.orchestrator.step.complete";
const WORKFLOW_DONE: &str = "executable.orchestrator.workflow.complete";

#[derive(Clone)]
struct Orchestrator {
    bus: Bus,
    store: Store,
}

impl Orchestrator {
    async fn handle(self, mut msg: Msg) -> Result<()> {
        let payload = msg.take_payload();
        match msg.queue.as_str() {
            "executable.orchestrator.pickup" => self.pickup(payload).await,
            "executable.runner.results" => self.result(payload).await,
            _ => {
                let queue = "management.orchestrator.response";
                self.bus.publish(queue, "orchestrator status response", json!({"status": "ok"})).await
            }
        }
    }

    async fn pickup(&self, mut p: Obj) -> Result<()> {
        let received_at = time::now();
        let id = p.text("service_request_id").and_then(|s| Uuid::parse_str(s).ok());
        let (Some(id), true) = (id, p.truthy("workflow_definition")) else {
            log!("ERROR", "dropping pickup without workflow_definition/service_request_id: {}", Value::from(p));
            return Ok(());
        };
        let cwl = p.remove("workflow_definition").unwrap_or_default();
        let raw = match p.remove("inputs") {
            Some(Value::Object(o)) => o,
            _ => Obj::new(),
        };
        let pickup = Pickup {
            id,
            user_id: p.text("user_id").unwrap_or_default().to_owned(),
            enqueued_at: p.text("enqueued_at").and_then(|t| time::parse_iso(t).ok()),
            received_at,
        };
        let state = State { inputs: name_inputs(&cwl, raw), cwl, ..Default::default() };
        match self.store.start(&pickup, state).await? {
            Next::Complete { outputs, step_outputs } => {
                // Complete already: every step's `when` was false, so nothing ran. Say so,
                // or it looks like a success that happens to have no outputs.
                let body = json!({"service_request_id": id, "user_id": pickup.user_id, "outputs": outputs,
                    "all_step_outputs": step_outputs, "status": "ok", "noop": true});
                self.bus.publish(WORKFLOW_DONE, "workflow_complete", body).await
            }
            next => self.announce(id, &pickup.user_id, next).await,
        }
    }

    async fn result(&self, mut p: Obj) -> Result<()> {
        let Some(run_id) = p.text("run_id").and_then(|s| Uuid::parse_str(s).ok()) else {
            log!("ERROR", "result without a valid run_id: {:?}", p.get("run_id"));
            return Ok(());
        };
        let status = p.text("status").unwrap_or("ok").to_owned();
        let executable_id = p.remove("executable_id").unwrap_or_else(|| "".into());
        let r = StepResult {
            run_id,
            outputs: p.remove("outputs").filter(Value::is_object).unwrap_or_else(|| json!({})),
            failed: status == "error",
            error: p.text("error").map(str::to_owned),
            execution_ms: p.num("execution_ms").map(|n| n as i32),
            stage_timings: p.remove("stage_timings").filter(|v| !v.is_null()),
        };
        let Some(a) = self.store.advance(&r).await? else {
            log!("INFO", "result for unknown run {run_id}, ignoring");
            return Ok(());
        };
        log!(
            "INFO",
            "step '{}' run={run_id} status={status} queue_wait={}ms exec={:?}ms total={}ms",
            a.step_id, a.queue_wait_ms, r.execution_ms, a.total_ms
        );
        let mut step = json!({"service_request_id": a.workflow, "step_id": a.step_id, "run_id": run_id,
            "executable_id": executable_id, "inputs": a.step_inputs, "outputs": r.outputs, "status": status,
            "execution_ms": r.execution_ms});
        if let (true, Next::Failed { error, .. }) = (r.failed, &a.next) {
            step["outputs"] = json!({});
            step["error"] = error.as_str().into();
        }
        self.bus.publish(STEP_DONE, "step_complete", step).await?;
        if !matches!(a.next, Next::Fire(_)) {
            log!("INFO", "workflow {} finished after {}ms", a.workflow, a.workflow_ms);
        }
        self.announce(a.workflow, &a.user_id, a.next).await
    }

    /// Publish a decision that has been committed.
    async fn announce(&self, id: Uuid, user_id: &str, next: Next) -> Result<()> {
        let body = match next {
            Next::Fire(fires) => {
                for f in fires {
                    self.fire(id, f).await?;
                }
                return Ok(());
            }
            Next::Complete { outputs, step_outputs } => json!({"service_request_id": id, "user_id": user_id,
                "outputs": outputs, "all_step_outputs": step_outputs, "status": "ok"}),
            Next::Failed { error, step_outputs } => {
                log!("ERROR", "workflow {id} FAILED: {error}");
                json!({"service_request_id": id, "user_id": user_id, "outputs": {},
                    "all_step_outputs": step_outputs, "status": "error", "error": error})
            }
        };
        self.bus.publish(WORKFLOW_DONE, "workflow_complete", body).await
    }

    async fn fire(&self, id: Uuid, f: Fire) -> Result<()> {
        let body = json!({"run_id": f.run_id, "executable_id": f.executable_id, "inputs": f.inputs,
            "workflow_context": {"service_request_id": id, "step_id": f.step_id, "step_order": f.step_order}});
        self.bus.publish("executable.runner.request", "run", body).await
    }

    async fn sweep(&self, grace_s: i32, timeout_s: i32) -> Result<()> {
        for id in self.store.stalled(grace_s, timeout_s).await? {
            let Some(s) = self.store.sweep(id, grace_s, timeout_s).await? else { continue };
            log!("WARNING", "SWEEP {id}: {}", match &s.next {
                Next::Fire(f) => format!("dispatching {} step(s) that were never sent", f.len()),
                Next::Complete { .. } => "completing, its finish event was lost".into(),
                Next::Failed { error, .. } => error.clone(),
            });
            if let (Some((run_id, step_id)), Next::Failed { error, .. }) = (&s.lost, &s.next) {
                let body = json!({"service_request_id": id, "step_id": step_id, "run_id": run_id,
                    "executable_id": "", "inputs": {}, "outputs": {}, "status": "error", "error": error});
                self.bus.publish(STEP_DONE, "step_complete", body).await?;
            }
            self.announce(s.workflow, &s.user_id, s.next).await?;
        }
        Ok(())
    }
}

#[tokio::main]
async fn main() -> Result<()> {
    let instance = config::instance_id();
    let store = Store(Db::from_env()?);
    let bus = Bus::connect("orchestrator").await?;
    let me = Orchestrator { bus: bus.clone(), store: store.clone() };
    log!("INFO", "orchestrator instance_id={instance}");

    let beat = Duration::from_secs_f64(config::num("HEARTBEAT_INTERVAL_S", 10.0));
    tokio::spawn(async move {
        loop {
            if let Err(e) = store.heartbeat(&instance).await {
                log!("ERROR", "heartbeat: {e:#}");
            }
            tokio::time::sleep(beat).await;
        }
    });

    let every = Duration::from_secs_f64(config::num("SWEEP_INTERVAL_S", 30.0));
    let (grace_s, timeout_s) = (config::num("STALL_GRACE_S", 30), config::num("RUN_TIMEOUT_S", 600));
    let sweeper = me.clone();
    tokio::spawn(async move {
        loop {
            tokio::time::sleep(every).await;
            if let Err(e) = sweeper.sweep(grace_s, timeout_s).await {
                log!("ERROR", "sweep: {e:#}");
            }
        }
    });

    let queues = ["executable.orchestrator.pickup", "executable.runner.results", "management.orchestrator.request"];
    bus.serve(&queues, config::num("PREFETCH", 32), move |msg| me.clone().handle(msg)).await
}
