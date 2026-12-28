//! Workflow state in Postgres. The orchestrator itself is stateless: replicas compete for
//! messages, and a row lock on `workflow_execution` serialises concurrent results of one
//! workflow. Decisions are made under the lock and returned; the caller publishes them after
//! the commit.

use hdt_shared::db::{self, Db, Json, Row, Transaction, Uuid};
use hdt_shared::json::Obj;
use hdt_shared::time::{ms_between, now, Ts};
use hdt_shared::{Result, Value};

use crate::engine::{Fire, Plan, State};

/// What the caller must tell the rest of the platform about one workflow.
#[derive(Debug)]
pub enum Next {
    Fire(Vec<Fire>),
    Complete { outputs: Obj, step_outputs: Obj },
    Failed { error: String, step_outputs: Obj },
}

pub struct Pickup {
    pub id: Uuid,
    pub user_id: String,
    pub enqueued_at: Option<Ts>,
    pub received_at: Ts,
}

/// A step result, as a runner reported it.
pub struct StepResult {
    pub run_id: Uuid,
    pub outputs: Value,
    pub failed: bool,
    pub error: Option<String>,
    pub execution_ms: Option<i32>,
    pub stage_timings: Option<Value>,
}

pub struct Advance {
    pub workflow: Uuid,
    pub user_id: String,
    pub step_id: String,
    pub step_inputs: Value,
    /// Why this step failed. `next` does not say when the workflow had failed already.
    pub error: Option<String>,
    pub next: Next,
    pub queue_wait_ms: i32,
    pub total_ms: i32,
    pub workflow_ms: i64,
}

pub struct Swept {
    pub workflow: Uuid,
    pub user_id: String,
    pub next: Next,
    /// The run that never came back, when that is why the workflow failed.
    pub lost: Option<(Uuid, String)>,
}

fn clamp(ms: i64) -> i32 {
    ms.clamp(0, i32::MAX.into()) as i32
}

const STATE_COLUMNS: &str = "w.service_request_id, w.user_id, w.cwl, w.workflow_inputs, w.step_outputs,
    w.completed_steps, w.run_to_inputs, w.step_order_counter, w.created_at, w.updated_at, w.finished_at,
    w.status::text AS status";

fn state(row: &Row) -> Result<State> {
    let object = |col: &str| -> Result<Obj> { Ok(row.try_get::<_, Json<Obj>>(col)?.0) };
    Ok(State {
        cwl: row.try_get("cwl")?,
        inputs: object("workflow_inputs")?,
        step_outputs: object("step_outputs")?,
        completed: row.try_get::<_, Json<_>>("completed_steps")?.0,
        run_inputs: object("run_to_inputs")?,
        step_counter: row.try_get("step_order_counter")?,
        ..Default::default()
    })
}

/// Turn the engine's plan into what to publish and the workflow's new status.
fn decide(state: &mut State) -> (Next, &'static str) {
    if state.all_done() {
        let next = Next::Complete { outputs: state.outputs(), step_outputs: state.step_outputs.clone() };
        return (next, "COMPLETE");
    }
    match state.plan() {
        Ok(Plan::Fire(fires)) => (Next::Fire(fires), "RUNNING"),
        Ok(Plan::Done(outputs)) => (Next::Complete { outputs, step_outputs: state.step_outputs.clone() }, "COMPLETE"),
        Err(error) => (Next::Failed { error, step_outputs: state.step_outputs.clone() }, "FAILED"),
    }
}

/// Write the workflow row and a `workflow_run` row for every step about to be dispatched.
async fn save(tx: &Transaction<'_>, id: Uuid, s: &State, next: &Next, status: &str, at: Ts) -> Result<()> {
    let finished = (status != "RUNNING").then_some(at);
    let (outputs, completed, inputs) = (Json(&s.step_outputs), Json(&s.completed), Json(&s.run_inputs));
    let update_params: db::Params = &[&id, &outputs, &completed, &inputs, &s.step_counter, &status, &finished, &at];
    let update = db::exec(
        tx,
        "UPDATE workflow_execution SET step_outputs = $2, completed_steps = $3, run_to_inputs = $4,
            step_order_counter = $5, status = $6::text::workflow_execution_status, finished_at = $7,
            updated_at = $8
         WHERE service_request_id = $1",
        update_params,
    );
    let Next::Fire(fires) = next else {
        update.await?;
        return Ok(());
    };
    let runs: Vec<Uuid> = fires.iter().map(|f| f.run_id).collect();
    let steps: Vec<&str> = fires.iter().map(|f| f.step_id.as_str()).collect();
    let run_params: db::Params = &[&id, &runs, &steps, &at];
    // Both statements go out in one round trip.
    tokio::try_join!(
        update,
        db::exec(
            tx,
            "INSERT INTO workflow_run (run_id, service_request_id, step_id, dispatched_at, status)
             SELECT r, $1, s, $4, 'RUNNING' FROM unnest($2::uuid[], $3::text[]) AS f(r, s)",
            run_params,
        )
    )?;
    Ok(())
}

/// The decision that was committed at `at`, once more. The message that led to it was delivered
/// again, so the orchestrator that took the decision may have died before publishing it.
/// Receivers ignore what they already have.
async fn replay(tx: &Transaction<'_>, row: &Row, mut state: State, at: Ts, failure: Option<&str>) -> Result<Next> {
    if row.get::<_, Option<Ts>>("finished_at") == Some(at) {
        let step_outputs = state.step_outputs.clone();
        return Ok(if row.get::<_, &str>("status") == "COMPLETE" {
            Next::Complete { outputs: state.outputs(), step_outputs }
        } else {
            let error = failure.map(str::to_owned).or_else(|| state.plan().err());
            Next::Failed { error: error.unwrap_or_else(|| "the workflow failed".into()), step_outputs }
        });
    }
    let sql = "SELECT run_id, step_id, (row_number() OVER (ORDER BY dispatched_at, run_id) - 1)::int4 AS step_order,
            dispatched_at = $2 AND finished_at IS NULL AS unanswered
        FROM workflow_run WHERE service_request_id = $1";
    let runs = db::rows(tx, sql, &[&row.get::<_, Uuid>("service_request_id"), &at]).await?;
    let unanswered = runs.iter().filter(|r| r.get("unanswered"));
    Ok(Next::Fire(unanswered.map(|r| state.fired(r.get("run_id"), r.get("step_id"), r.get("step_order"))).collect()))
}

#[derive(Clone)]
pub struct Store(pub Db);

impl Store {
    pub async fn heartbeat(&self, instance: &str) -> Result<()> {
        let sql = "INSERT INTO orchestrator_state (instance_id, status, last_heartbeat) VALUES ($1, 'ACTIVE', now())
                   ON CONFLICT (instance_id) DO UPDATE SET status = 'ACTIVE', last_heartbeat = now()";
        db::exec(&self.0.get().await?, sql, &[&instance]).await?;
        Ok(())
    }

    /// Start a workflow and say what to do first. A pickup that is delivered again gets the
    /// same answer again.
    pub async fn start(&self, p: &Pickup, mut state: State) -> Result<Next> {
        let mut client = self.0.get().await?;
        let tx = client.transaction().await?;
        let latency = p.enqueued_at.map(|e| ms_between(e, p.received_at) as i32);
        let created = db::exec(
            &tx,
            "INSERT INTO workflow_execution (service_request_id, user_id, cwl, workflow_inputs,
                pickup_enqueued_at, orch_received_at, ingress_latency_ms)
             VALUES ($1, $2, $3, $4, $5, $6, $7) ON CONFLICT (service_request_id) DO NOTHING",
            &[&p.id, &p.user_id, &state.cwl, &Json(&state.inputs), &p.enqueued_at, &p.received_at, &latency],
        )
        .await?;
        if created == 0 {
            let sql = format!(
                "SELECT {STATE_COLUMNS}, coalesce((SELECT min(r.dispatched_at) FROM workflow_run r
                     WHERE r.service_request_id = w.service_request_id), w.finished_at) AS decided_at
                 FROM workflow_execution w WHERE w.service_request_id = $1 FOR UPDATE"
            );
            let row = &db::rows(&tx, &sql, &[&p.id]).await?[0];
            let decided_at = row.get::<_, Option<Ts>>("decided_at").unwrap_or_else(now);
            return replay(&tx, row, self::state(row)?, decided_at, None).await;
        }
        let (next, status) = decide(&mut state);
        save(&tx, p.id, &state, &next, status, now()).await?;
        tx.commit().await?;
        Ok(next)
    }

    /// Record a step result and work out what follows. A result that is delivered again gets
    /// the same answer again. None when the run is unknown.
    pub async fn advance(&self, r: &StepResult) -> Result<Option<Advance>> {
        let mut client = self.0.get().await?;
        let tx = client.transaction().await?;
        let sql = format!(
            "SELECT r.step_id, r.dispatched_at, r.finished_at AS recorded_at, {STATE_COLUMNS}
             FROM workflow_run r JOIN workflow_execution w USING (service_request_id)
             WHERE r.run_id = $1 FOR UPDATE OF w"
        );
        let Some(row) = db::opt(&tx, &sql, &[&r.run_id]).await? else { return Ok(None) };
        let mut state = state(&row)?;
        let (step_id, id): (String, Uuid) = (row.get("step_id"), row.get("service_request_id"));
        let recorded_at: Option<Ts> = row.get("recorded_at");
        let at = recorded_at.unwrap_or_else(now);
        let total_ms = clamp(ms_between(row.get("dispatched_at"), at));
        let queue_wait_ms = r.execution_ms.map_or(total_ms, |e| (total_ms - e).max(0));
        let failure = r.failed.then(|| r.error.clone().unwrap_or_else(|| format!("step '{step_id}' failed")));
        let step_inputs = state.run_inputs.get(&r.run_id.to_string()).cloned().unwrap_or_else(|| Obj::new().into());

        let next = if recorded_at.is_some() {
            replay(&tx, &row, state, at, failure.as_deref()).await?
        } else {
            let run_status = if r.failed { "error" } else { "COMPLETE" };
            let run_params: db::Params =
                &[&r.run_id, &at, &r.execution_ms, &run_status, &total_ms, &queue_wait_ms, &r.stage_timings];
            let others: db::Params = &[&id, &r.run_id];
            let (_, in_flight) = tokio::try_join!(
                db::exec(
                    &tx,
                    "UPDATE workflow_run SET finished_at = $2, execution_ms = $3, status = $4, step_total_ms = $5,
                        step_queue_wait_ms = $6, stage_timings = $7 WHERE run_id = $1",
                    run_params,
                ),
                db::rows(
                    &tx,
                    "SELECT run_id, step_id FROM workflow_run
                     WHERE service_request_id = $1 AND finished_at IS NULL AND run_id <> $2",
                    others,
                )
            )?;
            state.in_flight = in_flight.iter().map(|r| (r.get(0), r.get(1))).collect();
            if row.get::<_, &str>("status") != "RUNNING" {
                // A parallel step has failed the workflow already. There is nothing to follow.
                Next::Fire(vec![])
            } else {
                let (next, status) = if let Some(error) = failure.clone() {
                    (Next::Failed { error, step_outputs: state.step_outputs.clone() }, "FAILED")
                } else {
                    state.complete(&step_id, r.outputs.clone());
                    decide(&mut state)
                };
                save(&tx, id, &state, &next, status, at).await?;
                next
            }
        };
        tx.commit().await?;
        Ok(Some(Advance {
            workflow: id,
            user_id: row.get("user_id"),
            step_id,
            step_inputs,
            error: failure,
            next,
            queue_wait_ms,
            total_ms,
            workflow_ms: ms_between(row.get("created_at"), at),
        }))
    }

    /// Workflows marked RUNNING that are not going anywhere on their own.
    ///
    /// The SQL finds candidates; `sweep` decides under the row lock.
    pub async fn stalled(&self, grace_s: i32, timeout_s: i32) -> Result<Vec<Uuid>> {
        let sql = "SELECT w.service_request_id FROM workflow_execution w
             LEFT JOIN workflow_run r USING (service_request_id)
             WHERE w.status = 'RUNNING'
             GROUP BY w.service_request_id
             HAVING min(r.dispatched_at) FILTER (WHERE r.finished_at IS NULL) < now() - make_interval(secs => $2)
                 OR (count(r.run_id) FILTER (WHERE r.finished_at IS NULL) = 0
                     AND greatest(max(r.finished_at), w.updated_at, w.created_at) <= now() - make_interval(secs => $1))";
        let rows = db::rows(&self.0.get().await?, sql, &[&f64::from(grace_s), &f64::from(timeout_s)]).await?;
        Ok(rows.iter().map(|r| r.get(0)).collect())
    }

    /// Fail a workflow whose run was lost, or resume one whose next step was never sent
    /// (a crash between commit and publish). None when it is healthy after all, or when a
    /// result or another replica holds its lock.
    pub async fn sweep(&self, id: Uuid, grace_s: i32, timeout_s: i32) -> Result<Option<Swept>> {
        let mut client = self.0.get().await?;
        let tx = client.transaction().await?;
        let sql = format!(
            "SELECT {STATE_COLUMNS} FROM workflow_execution w
             WHERE w.service_request_id = $1 AND w.status = 'RUNNING' FOR UPDATE SKIP LOCKED"
        );
        let Some(row) = db::opt(&tx, &sql, &[&id]).await? else { return Ok(None) };
        let runs = db::rows(
            &tx,
            "SELECT run_id, step_id, dispatched_at, finished_at FROM workflow_run
             WHERE service_request_id = $1 ORDER BY dispatched_at",
            &[&id],
        )
        .await?;
        let at = now();
        let idle_ms = |since: Ts| ms_between(since, at);
        let mut state = state(&row)?;
        let user_id = row.get("user_id");
        let running: Vec<&Row> = runs.iter().filter(|r| r.get::<_, Option<Ts>>("finished_at").is_none()).collect();
        let lost: Vec<(Uuid, String)> = running
            .iter()
            .filter(|r| idle_ms(r.get("dispatched_at")) > i64::from(timeout_s) * 1000)
            .map(|r| (r.get("run_id"), r.get("step_id")))
            .collect();

        if let Some(first) = lost.first().cloned() {
            let ids: Vec<Uuid> = lost.iter().map(|l| l.0).collect();
            let sql = "UPDATE workflow_run SET finished_at = $2, status = 'error' WHERE run_id = ANY($1)";
            db::exec(&tx, sql, &[&ids, &at]).await?;
            let error = format!("run '{}' did not return within {timeout_s}s (lost runner/model)", first.1);
            let next = Next::Failed { error, step_outputs: state.step_outputs.clone() };
            save(&tx, id, &state, &next, "FAILED", at).await?;
            tx.commit().await?;
            return Ok(Some(Swept { workflow: id, user_id, next, lost: Some(first) }));
        }
        let last_activity = runs
            .iter()
            .filter_map(|r| r.get("finished_at"))
            .chain([row.get("created_at"), row.get("updated_at")])
            .max()
            .unwrap_or(at);
        // The grace period keeps this clear of a result being handled right now.
        if !running.is_empty() || idle_ms(last_activity) < i64::from(grace_s) * 1000 {
            return Ok(None);
        }
        let (mut next, mut status) = decide(&mut state);
        if matches!(&next, Next::Fire(f) if f.is_empty()) {
            let error = "workflow stalled with no ready steps (broken dependency)".to_owned();
            (next, status) = (Next::Failed { error, step_outputs: state.step_outputs.clone() }, "FAILED");
        }
        save(&tx, id, &state, &next, status, at).await?;
        tx.commit().await?;
        Ok(Some(Swept { workflow: id, user_id, next, lost: None }))
    }
}
