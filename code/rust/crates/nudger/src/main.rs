//! nudger: turns the outputs of a finished run into notifications the user has not opted out of.

use hdt_shared::bus::{Bus, Msg};
use hdt_shared::db::{self, Db, Uuid};
use hdt_shared::json::{truthy, Get, Obj};
use hdt_shared::{log, Result, Value};

/// A bare number or `{"v": number}`; anything else cannot be compared with a threshold.
fn scalar(v: &Value) -> Option<f64> {
    v.as_f64().or_else(|| v.get("v")?.as_f64())
}

fn is_met(condition: &str, threshold: Option<f64>, value: &Value) -> bool {
    match (condition, threshold, scalar(value)) {
        // Advice and diagnoses are objects with a `present` flag.
        ("PRESENT", ..) => match value {
            Value::Object(o) => o.get("present").is_none_or(truthy),
            v => truthy(v),
        },
        ("THRESHOLD_GT", Some(limit), Some(x)) => x > limit,
        ("THRESHOLD_LT", Some(limit), Some(x)) => x < limit,
        _ => false,
    }
}

/// Store a nudge for each notifiable of the service that produced this run whose condition its
/// outputs meet. Running twice for the same run adds nothing.
async fn generate(db: &Db, user: &str, outputs: &Obj, run: Uuid) -> Result<u64> {
    let mut c = db.get().await?;
    let candidates = db::rows(
        &c,
        "SELECT u.id AS user_id, n.id, t.code, n.condition_type::text AS condition, n.threshold, n.message
         FROM app_user u
         JOIN service_request r ON r.id = $2
         JOIN service_version v ON v.id = r.service_version_id
         JOIN notifiable n ON n.service_id = v.service_id
         JOIN term t ON t.id = n.term_id
         LEFT JOIN user_notifiable o ON o.user_id = u.id AND o.notifiable_id = n.id
         WHERE u.external_identity_id = $1 AND coalesce(o.enabled, n.enabled_by_default)",
        &[&user, &run],
    )
    .await?;
    let met: Vec<_> = candidates
        .iter()
        .filter(|r| {
            let value = outputs.val(r.get("code"));
            value.is_some_and(|v| is_met(r.get("condition"), r.get("threshold"), v))
        })
        .collect();
    let Some(first) = met.first() else { return Ok(0) };
    let ids: Vec<Uuid> = met.iter().map(|r| r.get("id")).collect();
    let codes: Vec<&str> = met.iter().map(|r| r.get("code")).collect();
    let messages: Vec<&str> = met.iter().map(|r| r.get("message")).collect();
    let user_id: Uuid = first.get("user_id");
    let tx = c.transaction().await?;
    // Two deliveries of one update must not both find "no nudge yet".
    db::exec(&tx, "SELECT pg_advisory_xact_lock(hashtextextended($1::text, 0))", &[&run.to_string()]).await?;
    let written = db::exec(
        &tx,
        "INSERT INTO nudge (user_id, notifiable_id, term_code, message, service_request_id)
         SELECT $1, i, c, m, $2 FROM unnest($3::uuid[], $4::text[], $5::text[]) x(i, c, m)
         WHERE NOT EXISTS (SELECT 1 FROM nudge WHERE user_id = $1 AND notifiable_id = i AND service_request_id = $2)",
        &[&user_id, &run, &ids, &codes, &messages],
    )
    .await?;
    tx.commit().await?;
    Ok(written)
}

async fn handle(db: Db, mut msg: Msg) -> Result<()> {
    if msg.queue != "user.nudger.update" {
        return Ok(()); // user.nudger.response has no use yet
    }
    let p = msg.take_payload();
    let user = p.text("user_id").unwrap_or("user-001");
    let (Some(outputs), Some(run)) = (p.obj("outputs"), p.text("run_id").and_then(|r| Uuid::parse_str(r).ok())) else {
        return Ok(()); // no outputs, or no run to tell which service's notifiables apply
    };
    let n = generate(&db, user, outputs, run).await?;
    if n > 0 {
        log!("INFO", "wrote {n} nudge(s) for {user} (run {run})");
    }
    Ok(())
}

#[tokio::main]
async fn main() -> Result<()> {
    let bus = Bus::connect("nudger").await?;
    let db = Db::from_env()?;
    bus.serve(&["user.nudger.response", "user.nudger.update"], 16, move |msg| handle(db.clone(), msg)).await
}

#[cfg(test)]
mod tests {
    use super::*;
    use hdt_shared::json;

    #[test]
    fn conditions() {
        for (condition, threshold, value, met) in [
            ("PRESENT", None, json!({"present": true}), true),
            ("PRESENT", None, json!({"present": false}), false),
            ("PRESENT", None, json!({"label": "x"}), true),
            ("PRESENT", None, json!(0), false),
            ("PRESENT", None, json!("text"), true),
            ("THRESHOLD_GT", Some(7.0), json!(7.1), true),
            ("THRESHOLD_GT", Some(7.0), json!({"v": 7.0}), false),
            ("THRESHOLD_LT", Some(7.0), json!({"v": 6}), true),
            ("THRESHOLD_LT", Some(7.0), json!(true), false),
            ("THRESHOLD_LT", None, json!(1), false),
            ("THRESHOLD_GT", Some(1.0), json!({"values": [9]}), false),
        ] {
            assert_eq!(is_met(condition, threshold, &value), met, "{condition} {threshold:?} {value}");
        }
    }
}
