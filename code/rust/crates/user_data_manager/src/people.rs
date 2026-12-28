//! User profiles, enrollments, nudges and notification settings.

use hdt_shared::db::{self, uuid, Client, Row, Uuid};
use hdt_shared::time::iso_opt;
use hdt_shared::{anyhow, json, Result, Value};

use crate::observations::{ensure_user, find_service, find_user};

pub async fn list(c: &Client) -> Result<Value> {
    let sql = "SELECT external_identity_id, display_name, created_at FROM app_user ORDER BY created_at";
    let rows = db::rows(c, sql, &[]).await?;
    Ok(rows
        .iter()
        .map(|r| {
            json!({"user_id": r.get::<_, String>(0), "display_name": r.get::<_, Option<String>>(1),
                "created_at": iso_opt(r.get(2))})
        })
        .collect())
}

fn profile(r: &Row) -> Value {
    json!({"id": r.get::<_, Uuid>(0), "user_id": r.get::<_, String>(1), "display_name": r.get::<_, Option<String>>(2),
        "date_of_birth": r.get::<_, Option<String>>(3), "biological_sex": r.get::<_, Option<String>>(4),
        "created_at": iso_opt(r.get(5)), "updated_at": iso_opt(r.get(6))})
}

/// The profile fields a client may set.
pub struct Fields<'a> {
    pub display_name: Option<&'a str>,
    pub date_of_birth: Option<&'a str>,
    pub biological_sex: Option<&'a str>,
}

pub async fn create(c: &Client, user: &str, f: &Fields<'_>) -> Result<Value> {
    let sql = "INSERT INTO app_user (external_identity_id, display_name, date_of_birth, biological_sex)
        VALUES ($1, $2, $3::text::date, $4) ON CONFLICT (external_identity_id) DO NOTHING
        RETURNING id, external_identity_id, display_name, date_of_birth::text, biological_sex, created_at, updated_at";
    let row = db::opt(c, sql, &[&user, &f.display_name, &f.date_of_birth, &f.biological_sex]).await?;
    Ok(row.as_ref().map_or_else(|| json!({"user_id": user, "status": "already_exists"}), profile))
}

pub async fn get(c: &Client, user: &str) -> Result<Option<Value>> {
    let sql = "SELECT id, external_identity_id, display_name, date_of_birth::text, biological_sex, created_at, updated_at
        FROM app_user WHERE external_identity_id = $1";
    Ok(db::opt(c, sql, &[&user]).await?.as_ref().map(profile))
}

pub async fn update(c: &Client, user: &str, f: &Fields<'_>) -> Result<Value> {
    if f.display_name.is_none() && f.date_of_birth.is_none() && f.biological_sex.is_none() {
        return Ok(json!({"status": "no_changes"}));
    }
    let id = ensure_user(c, user).await?;
    let sql = "UPDATE app_user SET display_name = coalesce($2, display_name), updated_at = now(),
            date_of_birth = coalesce($3::text::date, date_of_birth), biological_sex = coalesce($4, biological_sex)
        WHERE id = $1
        RETURNING id, external_identity_id, display_name, date_of_birth::text, biological_sex, created_at, updated_at";
    let rows = db::rows(c, sql, &[&id, &f.display_name, &f.date_of_birth, &f.biological_sex]).await?;
    Ok(profile(&rows[0]))
}

pub async fn enroll(c: &Client, user: &str, service: &str) -> Result<Value> {
    let user_id = ensure_user(c, user).await?;
    let id = find_service(c, service).await?;
    let id = id.ok_or_else(|| anyhow!("Service '{service}' not found — register the service first"))?;
    // One row per user and service: enrolling again revives it.
    let sql = "INSERT INTO service_enrollment (user_id, service_id) VALUES ($1, $2)
        ON CONFLICT (user_id, service_id) DO UPDATE SET time_deleted = NULL
        RETURNING id, enrolled_at, (SELECT count(*) FROM service_trigger t JOIN service_version v ON v.id = t.service_version_id
            WHERE v.service_id = $2 AND v.is_active AND t.condition_type = 'SINGLE_TERM')";
    let row = &db::rows(c, sql, &[&user_id, &id]).await?[0];
    Ok(json!({"id": row.get::<_, Uuid>(0), "user_id": user, "service_id": service, "status": "ACTIVE",
        "enrolled_at": iso_opt(row.get(1)), "triggers": row.get::<_, i64>(2)}))
}

pub async fn unenroll(c: &Client, user: &str, service: &str) -> Result<u64> {
    let sql = "UPDATE service_enrollment SET time_deleted = now() WHERE user_id = $1 AND service_id = $2 AND time_deleted IS NULL";
    match (find_user(c, user).await?, find_service(c, service).await?) {
        (Some(user), Some(service)) => db::exec(c, sql, &[&user, &service]).await,
        _ => Ok(0),
    }
}

pub async fn enrollments(c: &Client, user: &str) -> Result<Value> {
    let sql = "SELECT e.id, s.id, s.name, e.enrolled_at FROM service_enrollment e
        JOIN app_user u ON u.id = e.user_id JOIN service s ON s.id = e.service_id
        WHERE u.external_identity_id = $1 AND e.time_deleted IS NULL ORDER BY e.enrolled_at DESC";
    let rows = db::rows(c, sql, &[&user]).await?;
    Ok(rows
        .iter()
        .map(|r| {
            json!({"id": r.get::<_, Uuid>(0), "user_id": user, "service_id": r.get::<_, Uuid>(1),
                "executable_id": r.get::<_, String>(2), "status": "ACTIVE", "enrolled_at": iso_opt(r.get(3))})
        })
        .collect())
}

pub async fn nudges(c: &Client, user: &str, limit: i64) -> Result<Value> {
    let sql = "SELECT n.id, n.term_code, n.message, n.sent_at FROM nudge n JOIN app_user u ON u.id = n.user_id
        WHERE u.external_identity_id = $1 ORDER BY n.sent_at DESC LIMIT $2";
    let rows = db::rows(c, sql, &[&user, &limit]).await?;
    Ok(rows
        .iter()
        .map(|r| {
            json!({"id": r.get::<_, Uuid>(0), "action_id": r.get::<_, String>(1), "message": r.get::<_, String>(2),
                "sent_at": iso_opt(r.get(3))})
        })
        .collect())
}

/// Everything a user can be notified about, with their own on/off choice where they made one.
pub async fn notifiables(c: &Client, user: &str, service: Option<&str>) -> Result<Value> {
    let id = match service {
        Some(s) => find_service(c, s).await?,
        None => None,
    };
    let sql = "SELECT n.id, t.code, coalesce(nullif(n.display_name, ''), nullif(t.display_name, ''), t.code), n.message,
            n.condition_type::text, n.threshold, coalesce(un.enabled, n.enabled_by_default)
        FROM notifiable n JOIN term t ON t.id = n.term_id
        LEFT JOIN user_notifiable un ON un.notifiable_id = n.id
            AND un.user_id = (SELECT id FROM app_user WHERE external_identity_id = $1)
        WHERE $2 OR n.service_id IS NOT DISTINCT FROM $3 ORDER BY t.code";
    let rows = db::rows(c, sql, &[&user, &service.is_none(), &id]).await?;
    Ok(rows
        .iter()
        .map(|r| {
            json!({"id": r.get::<_, Uuid>(0), "term_code": r.get::<_, String>(1), "label": r.get::<_, String>(2),
                "message": r.get::<_, String>(3), "condition_type": r.get::<_, String>(4),
                "threshold": r.get::<_, Option<f64>>(5), "enabled": r.get::<_, bool>(6)})
        })
        .collect())
}

pub async fn set_notifiable(c: &Client, user: &str, notifiable: &str, enabled: bool) -> Result<Value> {
    let Some(user) = find_user(c, user).await? else { return Ok(json!({"status": "user_not_found"})) };
    let Ok(id) = uuid(notifiable) else { return Ok(json!({"status": "invalid_notifiable_id"})) };
    let sql = "INSERT INTO user_notifiable (user_id, notifiable_id, enabled) VALUES ($1, $2, $3)
        ON CONFLICT (user_id, notifiable_id) DO UPDATE SET enabled = excluded.enabled, updated_at = now()";
    db::exec(c, sql, &[&user, &id, &enabled]).await?;
    Ok(json!({"status": "ok", "notifiable_id": notifiable, "enabled": enabled}))
}
