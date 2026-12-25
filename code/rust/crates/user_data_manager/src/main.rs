//! user_data_manager: everything about a user. It stores their measurements and runs, starts the
//! services they are enrolled in when new data arrives, and scores predictions against what was
//! measured.

mod api;
mod lanes;
mod observations;
mod people;
mod runs;
mod services;
mod triggers;
mod vvuq;

use std::collections::HashMap;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use hdt_shared::bus::Bus;
use hdt_shared::db::{Db, Uuid};
use hdt_shared::json::{truthy, Get, Obj};
use hdt_shared::time::Ts;
use hdt_shared::{db, json, log, time, Result, Value};

use lanes::Lanes;

const PICKUP: &str = "executable.orchestrator.pickup";
const STEP_DONE: &str = "executable.orchestrator.step.complete";
const WORKFLOW_DONE: &str = "executable.orchestrator.workflow.complete";

/// How long the end of a workflow waits for the steps reported before it to be stored.
const STEPS_WAIT: Duration = Duration::from_secs(3);

/// What to remember about a run until it completes.
#[derive(Default, Clone)]
pub struct Pending {
    /// Set for a run that someone started by hand, who is waiting for the result.
    pub correlation_id: Option<Value>,
    /// The id that the API gave the browser for this run.
    pub client_run_id: Option<String>,
    /// When the run's forecast starts, for a run that predicts.
    pub t0: Option<Ts>,
    /// Steps reported so far, and how many of those have been dealt with.
    pub steps: i32,
    pub steps_handled: usize,
}

pub struct Service {
    pub bus: Bus,
    pub db: Db,
    pub pending: Mutex<HashMap<Uuid, Pending>>,
}

fn id(p: &Obj) -> Option<Uuid> {
    p.text("service_request_id").and_then(|s| Uuid::parse_str(s).ok())
}

impl Service {
    /// The place of a step within its run, in the order the steps were reported.
    fn next_step(&self, request: Option<Uuid>) -> i32 {
        let mut pending = self.pending.lock().unwrap();
        let Some(run) = request.and_then(|r| pending.get_mut(&r)) else { return 0 };
        run.steps += 1;
        run.steps - 1
    }

    async fn step_done(&self, order: i32, mut p: Obj) -> Result<()> {
        let Some(request) = id(&p) else {
            log!("ERROR", "step.complete without a valid service_request_id");
            return Ok(());
        };
        let step = runs::Step {
            request,
            run: p.text("run_id").and_then(|r| Uuid::parse_str(r).ok()).unwrap_or_else(Uuid::new_v4),
            order,
            executable: p.text("executable_id").unwrap_or_default().to_owned(),
            failed: p.text("status") == Some("error"),
            error: p.text("error").map(str::to_owned),
            execution_ms: p.num("execution_ms").map(|n| n as i32),
            inputs: p.remove("inputs").filter(truthy).unwrap_or_else(|| json!({})),
            outputs: p.obj("outputs").cloned().unwrap_or_default(),
        };
        let saved = match self.db.get().await {
            Ok(mut c) => runs::save_step(&mut c, &step).await,
            Err(e) => Err(e),
        };
        match saved {
            Err(e) if db::is_transient(&e) => return Err(e),
            Err(e) => log!("ERROR", "could not store step {:?} of {request}: {e:#}", p.get("step_id")),
            Ok(()) => {}
        }
        if let Some(run) = self.pending.lock().unwrap().get_mut(&request) {
            run.steps_handled += 1;
        }
        Ok(())
    }

    /// Steps and workflows are reported on separate queues, so the last step of a workflow may
    /// still be on its way to the database.
    async fn wait_for_steps(&self, request: Uuid, p: &Obj) -> Result<()> {
        let expected = p.obj("all_step_outputs").map_or(0, |s| s.values().filter(|o| truthy(o)).count());
        let started = Instant::now();
        if expected == 0 {
            return Ok(());
        }
        loop {
            let handled = self.pending.lock().unwrap().get(&request).map_or(0, |run| run.steps_handled);
            if handled >= expected || runs::steps_stored(&self.db.get().await?, request).await? >= expected {
                break;
            }
            if started.elapsed() > STEPS_WAIT {
                log!("WARNING", "{request} completed but its steps have not all been stored");
                break;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        Ok(())
    }

    async fn workflow_done(&self, mut p: Obj) -> Result<()> {
        let user = api::user_of(&p).to_owned();
        let status = p.get("status").cloned().unwrap_or_else(|| "ok".into());
        let outputs = match p.remove("outputs") {
            Some(Value::Object(o)) => o,
            _ => Obj::new(),
        };
        let mut run = Pending::default();
        if let Some(request) = id(&p) {
            self.wait_for_steps(request, &p).await?;
            run = self.pending.lock().unwrap().get(&request).cloned().unwrap_or_default();
            let ok = status != "error" && status != "FAILED";
            let mut c = self.db.get().await?;
            match runs::complete(&mut c, request, ok, &outputs, run.t0).await {
                Err(e) if db::is_transient(&e) => return Err(e),
                Err(e) => log!("ERROR", "could not store the end of {request}: {e:#}"),
                Ok(()) if ok => {
                    if let Some(id) = observations::find_user(&c, &user).await? {
                        if let Err(e) = vvuq::settle_run(&mut c, id, &user, request).await {
                            log!("ERROR", "scoring after {request}: {e:#}");
                        }
                    }
                }
                Ok(()) => {}
            }
            self.pending.lock().unwrap().remove(&request);
        }
        let request = p.get("service_request_id");
        if let Some(correlation_id) = run.correlation_id.filter(truthy) {
            let run_id = run.client_run_id.map(Value::from).or_else(|| request.cloned());
            let body = json!({"run_id": run_id, "correlation_id": correlation_id, "user_id": user, "outputs": outputs,
                "status": status, "error": p.get("error"), "noop": p.truthy("noop")});
            self.bus.publish("user.api.response", "executable_run_result", body).await?;
        }
        let body = json!({"run_id": request, "user_id": user, "outputs": outputs, "status": status});
        self.bus.publish("user.nudger.update", "executable_run_result", body).await
    }
}

#[tokio::main]
async fn main() -> Result<()> {
    let bus = Bus::connect("user_data_manager").await?;
    let service = Arc::new(Service { bus: bus.clone(), db: Db::from_env()?, pending: Mutex::default() });
    let lanes = Lanes::default();
    let queues = ["user.api.request", "user.ingress.stream", "user.nudger.request", STEP_DONE, WORKFLOW_DONE];
    bus.serve(&queues, hdt_shared::config::num("PREFETCH", 32), move |mut msg| {
        let service = service.clone();
        let p = msg.take_payload();
        // Everything that depends on the order of messages happens here, before the first await.
        let (turn, order) = match msg.queue.as_str() {
            "user.api.request" => (Some(lanes.enter(api::user_of(&p), api::is_write(&msg.message))), 0),
            WORKFLOW_DONE => (Some(lanes.enter(api::user_of(&p), true)), 0),
            STEP_DONE => (None, service.next_step(id(&p))),
            _ => (None, 0),
        };
        async move {
            let _turn = match turn {
                Some(turn) => Some(turn.await),
                None => None,
            };
            match msg.queue.as_str() {
                "user.api.request" => service.request(&msg.message, &p).await,
                STEP_DONE => service.step_done(order, p).await,
                WORKFLOW_DONE => service.workflow_done(p).await,
                "user.nudger.request" => {
                    service.bus.publish("user.nudger.response", "nudge data response", json!({"status": "ok"})).await
                }
                _ => {
                    let body = json!({"status": "ok", "enqueued_at": time::iso(time::now())});
                    service.bus.publish(PICKUP, "run", body).await
                }
            }
        }
    })
    .await
}
