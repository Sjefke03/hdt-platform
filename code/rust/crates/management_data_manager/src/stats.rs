//! Counts, run statistics and the live view of orchestrators, runners and queues.

use hdt_shared::db::{self, Client, Row, Uuid};
use hdt_shared::json::round;
use hdt_shared::time::{iso, iso_opt, ms_between, now, Ts};
use hdt_shared::{json, Map, Result, Value};

/// An instance counts as active if it was heard from in the last minute, and is listed at
/// all if it was heard from in the last hour.
const ACTIVE_S: f64 = 60.0;
const REGISTERED_S: f64 = 3600.0;
/// Timings cover the most recent finished runs.
const RECENT: i64 = 500;

fn counts(rows: &[Row]) -> Map<String, Value> {
    rows.iter().map(|r| (r.get(0), r.get::<_, i64>(1).into())).collect()
}

pub async fn platform(c: &Client) -> Result<Value> {
    let by_status = "SELECT status::text, count(*) FROM executable_request GROUP BY status";
    let totals = "SELECT (SELECT count(DISTINCT user_id) FROM service_enrollment WHERE time_deleted IS NULL),
        (SELECT count(*) FROM app_user), (SELECT count(*) FROM service), (SELECT count(*) FROM executable),
        (SELECT count(*) FROM system), (SELECT count(*) FROM term), (SELECT count(*) FROM relation)";
    let (by_status, totals) = tokio::try_join!(db::rows(c, by_status, &[]), db::rows(c, totals, &[]))?;
    let total: i64 = by_status.iter().map(|r| r.get::<_, i64>(1)).sum();
    let n = |i: usize| totals[0].get::<_, i64>(i);
    Ok(json!({
        "executable_runs": {"total": total, "by_status": counts(&by_status)},
        "active_users": n(0), "total_users": n(1), "services": n(2), "executables": n(3),
        "ontology_systems": n(4), "terms": n(5), "relations": n(6),
    }))
}

pub async fn recent_runs(c: &Client, limit: i64) -> Result<Value> {
    // Left joins: a run is listed even if its service is gone.
    let sql = "SELECT r.id, e.name AS executable, s.name AS service, r.status::text AS status, r.input_payload,
            r.output_payload, r.execution_ms, r.started_at, r.completed_at, r.error_log
        FROM executable_request r
        JOIN executable_version ev ON ev.id = r.executable_version_id
        JOIN executable e ON e.id = ev.executable_id
        LEFT JOIN service_request sr ON sr.id = r.service_request_id
        LEFT JOIN service_version sv ON sv.id = sr.service_version_id
        LEFT JOIN service s ON s.id = sv.service_id
        ORDER BY r.started_at DESC NULLS LAST LIMIT $1";
    let run = |r: &Row| {
        json!({
            "run_id": r.get::<_, Uuid>("id"),
            "executable_id": r.get::<_, String>("executable"),
            "service": r.get::<_, Option<String>>("service"),
            "status": r.get::<_, String>("status"),
            "inputs": r.get::<_, Option<Value>>("input_payload"),
            "outputs": r.get::<_, Option<Value>>("output_payload"),
            "execution_ms": r.get::<_, Option<i32>>("execution_ms"),
            "run_at": iso_opt(r.get("started_at")),
            "completed_at": iso_opt(r.get("completed_at")),
            "error_msg": r.get::<_, Option<String>>("error_log"),
        })
    };
    Ok(db::rows(c, sql, &[&limit]).await?.iter().map(run).collect())
}

/// Aggregates every grouping of runs shares.
const RUN_AGGREGATES: &str = "count(r.id) AS runs, count(*) FILTER (WHERE r.status = 'COMPLETED') AS completed,
    count(*) FILTER (WHERE r.status = 'FAILED') AS failed, avg(r.execution_ms)::float8 AS avg_ms,
    coalesce(sum(r.execution_ms), 0) AS total_ms, min(r.execution_ms) AS min_ms, max(r.execution_ms) AS max_ms,
    min(r.started_at) AS first_run, max(r.started_at) AS last_run";
const TO_MODEL: &str = "JOIN executable_version ev ON ev.id = r.executable_version_id
    JOIN executable e ON e.id = ev.executable_id";
const TO_SERVICE: &str = "JOIN service_request sr ON sr.id = r.service_request_id
    JOIN service_version sv ON sv.id = sr.service_version_id JOIN service s ON s.id = sv.service_id";

fn success_rate(r: &Row) -> Option<f64> {
    let runs: i64 = r.get("runs");
    (runs > 0).then(|| r.get::<_, i64>("completed") as f64 / runs as f64)
}

/// Statistics over all runs: overall, per model, and per service with its models.
pub async fn runs(c: &Client) -> Result<Value> {
    let overall = format!("SELECT {RUN_AGGREGATES} FROM executable_request r");
    let by_status = "SELECT status::text, count(*) FROM executable_request GROUP BY status";
    let models = format!(
        "SELECT e.id, e.name, {RUN_AGGREGATES} FROM executable_request r {TO_MODEL}
         GROUP BY e.id ORDER BY runs DESC, e.name"
    );
    let services = format!(
        "SELECT s.id, s.name, count(DISTINCT e.id) AS models, {RUN_AGGREGATES}
         FROM executable_request r {TO_MODEL} {TO_SERVICE} GROUP BY s.id ORDER BY runs DESC, s.name"
    );
    let pairs = format!(
        "SELECT s.id AS service, e.id, e.name, {RUN_AGGREGATES}
         FROM executable_request r {TO_MODEL} {TO_SERVICE} GROUP BY s.id, e.id ORDER BY runs DESC, e.name"
    );
    let (overall, by_status, models, services, pairs) = tokio::try_join!(
        db::rows(c, &overall, &[]),
        db::rows(c, by_status, &[]),
        db::rows(c, &models, &[]),
        db::rows(c, &services, &[]),
        db::rows(c, &pairs, &[]),
    )?;
    let int = |r: &Row, col: &str| r.get::<_, i64>(col);
    let small = |r: &Row, col: &str| r.get::<_, Option<i32>>(col);
    let avg = |r: &Row| r.get::<_, Option<f64>>("avg_ms");
    let model = |r: &Row| {
        json!({
            "executable_id": r.get::<_, Uuid>("id"), "executable_name": r.get::<_, String>("name"),
            "runs": int(r, "runs"), "completed": int(r, "completed"), "failed": int(r, "failed"),
            "success_rate": success_rate(r), "avg_ms": avg(r), "total_ms": int(r, "total_ms"),
            "min_ms": small(r, "min_ms"), "max_ms": small(r, "max_ms"), "last_run": iso_opt(r.get("last_run")),
        })
    };
    let pair = |r: &Row| {
        json!({
            "executable_id": r.get::<_, Uuid>("id"), "executable_name": r.get::<_, String>("name"),
            "runs": int(r, "runs"), "completed": int(r, "completed"), "failed": int(r, "failed"),
            "avg_ms": avg(r), "last_run": iso_opt(r.get("last_run")),
        })
    };
    let service = |r: &Row| {
        let id: Uuid = r.get("id");
        let models: Value = pairs.iter().filter(|p| p.get::<_, Uuid>("service") == id).map(pair).collect();
        json!({
            "service_id": id, "service_name": r.get::<_, String>("name"),
            "runs": int(r, "runs"), "completed": int(r, "completed"), "failed": int(r, "failed"),
            "success_rate": success_rate(r), "avg_ms": avg(r), "total_ms": int(r, "total_ms"),
            "distinct_models": int(r, "models"), "last_run": iso_opt(r.get("last_run")), "executables": models,
        })
    };
    let o = &overall[0];
    Ok(json!({
        "overall": {
            "total": int(o, "runs"), "by_status": counts(&by_status), "completed": int(o, "completed"),
            "failed": int(o, "failed"), "avg_ms": avg(o), "total_ms": int(o, "total_ms"),
            "min_ms": small(o, "min_ms"), "max_ms": small(o, "max_ms"), "first_run": iso_opt(o.get("first_run")),
            "last_run": iso_opt(o.get("last_run")), "success_rate": success_rate(o),
        },
        "services": services.iter().map(service).collect::<Value>(),
        "executables": models.iter().map(model).collect::<Value>(),
    }))
}

/// Average, range and percentiles (linearly interpolated), because a latency target is about
/// the tail and not the mean.
fn summary(mut v: Vec<i64>) -> Value {
    if v.is_empty() {
        return json!({"avg": null, "min": null, "max": null, "n": 0, "p50": null, "p90": null, "p95": null, "p99": null});
    }
    v.sort_unstable();
    let n = v.len();
    let percentile = |p: f64| {
        let k = (n - 1) as f64 * (p / 100.0);
        let f = k as usize;
        if f + 1 >= n {
            return v[n - 1] as f64;
        }
        v[f] as f64 + (v[f + 1] - v[f]) as f64 * (k - f as f64)
    };
    json!({"avg": v.iter().sum::<i64>() as f64 / n as f64, "min": v[0], "max": v[n - 1], "n": n,
        "p50": percentile(50.0), "p90": percentile(90.0), "p95": percentile(95.0), "p99": percentile(99.0)})
}

/// Who is alive among the orchestrators or runners, freshest first.
fn instances(rows: &[Row], at: Ts) -> Value {
    let (mut registered, mut active) = (Map::new(), Map::new());
    let (mut n_registered, mut n_active) = (0, 0);
    let bump = |m: &mut Map<String, Value>, k: &str| {
        let n = m.get(k).and_then(Value::as_i64).unwrap_or(0);
        m.insert(k.to_owned(), (n + 1).into());
    };
    let mut items = Vec::new();
    for r in rows {
        let (id, status, heard): (String, String, Ts) = (r.get(0), r.get(1), r.get(2));
        let age = (at - heard).num_microseconds().unwrap_or(i64::MAX) as f64 / 1e6;
        if age > REGISTERED_S {
            continue;
        }
        let is_active = age <= ACTIVE_S;
        n_registered += 1;
        bump(&mut registered, &status);
        if is_active {
            n_active += 1;
            bump(&mut active, &status);
        }
        items.push(json!({"id": id, "status": status, "last_heartbeat": iso(heard), "age_s": round(age, 1), "active": is_active}));
    }
    json!({"registered": n_registered, "active": n_active, "by_status": registered, "active_by_status": active, "instances": items})
}

pub async fn system(c: &Client) -> Result<Value> {
    let recent: db::Params = &[&RECENT];
    let (orchestrators, runners, by_status, finished, in_flight, runs) = tokio::try_join!(
        db::rows(c, "SELECT instance_id, status::text, last_heartbeat FROM orchestrator_state ORDER BY 3 DESC", &[]),
        db::rows(c, "SELECT runner_id, status::text, last_heartbeat FROM runner_state ORDER BY 3 DESC", &[]),
        db::rows(c, "SELECT status::text, count(*) FROM workflow_execution GROUP BY status", &[]),
        db::rows(
            c,
            "SELECT created_at, finished_at FROM workflow_execution
             WHERE status = 'COMPLETE' AND finished_at IS NOT NULL ORDER BY finished_at DESC LIMIT $1",
            recent,
        ),
        db::rows(c, "SELECT count(*) FROM workflow_run WHERE finished_at IS NULL", &[]),
        db::rows(
            c,
            "SELECT dispatched_at, finished_at, execution_ms FROM workflow_run
             WHERE finished_at IS NOT NULL ORDER BY finished_at DESC LIMIT $1",
            recent,
        ),
    )?;
    let at = now();
    let runners = instances(&runners, at);
    let by_status = counts(&by_status);
    let status = |s: &str| by_status.get(s).and_then(Value::as_i64).unwrap_or(0);
    let latency = finished.iter().map(|r| ms_between(r.get(0), r.get(1))).collect();
    // Time in the system that was not spent running the model.
    let waits = runs
        .iter()
        .map(|r| {
            let total = ms_between(r.get(0), r.get(1));
            r.get::<_, Option<i32>>(2).map_or(total, |e| (total - i64::from(e)).max(0))
        })
        .collect();
    // A dispatched run is either on a runner or still in the queue, and no more can be on
    // runners than there are live ones.
    let in_flight: i64 = in_flight[0].get(0);
    let executing = in_flight.min(runners["active"].as_i64().unwrap_or(0));
    Ok(json!({
        "instances": {"orchestrators": instances(&orchestrators, at), "runners": runners},
        "workflows": {
            "by_status": by_status, "total": by_status.values().filter_map(Value::as_i64).sum::<i64>(),
            "in_flight": status("RUNNING"), "completed": status("COMPLETE"), "failed": status("FAILED"),
            "latency_ms": summary(latency), "latency_window": {"requested": RECENT, "used": finished.len()},
        },
        "queue": {
            "in_flight_runs": in_flight, "executing": executing, "queued": in_flight - executing,
            "running_workflows": status("RUNNING"), "queue_wait_ms": summary(waits),
            "timing_window": {"requested": RECENT, "used": runs.len()},
        },
        "active_ttl_s": ACTIVE_S as i64,
        "generated_at": iso(at),
    }))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn summaries() {
        let s = summary(vec![30, 10, 20, 40]);
        assert_eq!((s["avg"].as_f64(), s["min"].as_i64(), s["max"].as_i64()), (Some(25.0), Some(10), Some(40)));
        assert_eq!((s["p50"].as_f64(), s["p90"].as_f64()), (Some(25.0), Some(37.0)));
        assert_eq!(summary(vec![7])["p99"], json!(7.0));
        assert_eq!(summary(vec![])["n"], 0);
    }
}
