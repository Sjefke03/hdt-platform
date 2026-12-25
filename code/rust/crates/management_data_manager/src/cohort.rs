//! Prediction accuracy across all patients, from the verdicts user_data_manager has stored.
//! Nothing is scored again except the pooled figure.

use std::collections::BTreeSet;

use hdt_shared::db::{self, Client, Row, Uuid};
use hdt_shared::evaluator::{self, Mode, Series};
use hdt_shared::json::{round, Get};
use hdt_shared::time::{iso, Ts};
use hdt_shared::{json, Map, Result, Value};

/// Each patient's series is shifted onto its own stretch of the time axis, so that pooling
/// never interpolates from one patient to another. Far larger than any real series.
const PATIENT_STRIDE: f64 = 1e12;

/// A current, real (not what-if) verdict.
const LIVE: &str = "jsonb_typeof(p.score) = 'object' AND NOT p.is_hypothetical AND p.time_deleted IS NULL";

async fn term_label(c: &Client, code: &str) -> Result<(String, String)> {
    let sql = "SELECT display_name, attributes->>'unit' FROM term WHERE code = $1 ORDER BY created_at, id LIMIT 1";
    Ok(match db::opt(c, sql, &[&code]).await? {
        Some(r) => (r.get(0), r.get::<_, Option<String>>(1).unwrap_or_default()),
        None => (code.to_owned(), String::new()),
    })
}

/// Terms with at least one scored prediction, and which methods competed on each.
pub async fn terms(c: &Client) -> Result<Value> {
    let sql = format!(
        "SELECT p.predicted_term_code AS code, array_agg(DISTINCT p.method) AS methods, count(DISTINCT p.user_id) AS patients
         FROM prediction p WHERE {LIVE} GROUP BY 1"
    );
    let mut out = Vec::new();
    for r in db::rows(c, &sql, &[]).await? {
        let code: String = r.get("code");
        let methods: BTreeSet<String> = r.get::<_, Vec<String>>("methods").into_iter().filter(|m| !m.is_empty()).collect();
        if code.is_empty() || methods.is_empty() {
            continue;
        }
        let (display, unit) = term_label(c, &code).await?;
        // A forecast is stored on the measured term itself, so the two codes are the same.
        out.push(json!({"predicted_term": code, "measured_term": code, "display": display, "unit": unit,
            "methods": methods, "n_patients": r.get::<_, i64>("patients")}));
    }
    out.sort_by(|a, b| a["display"].as_str().cmp(&b["display"].as_str()));
    Ok(out.into())
}

/// The verdicts of each patient's latest tournament, best first; patients with the most
/// recent tournament first.
async fn latest(c: &Client, term: &str, user: Option<&str>) -> Result<Vec<Row>> {
    let sql = format!(
        "WITH newest AS (
            SELECT DISTINCT ON (p.user_id) p.user_id, p.tournament_run_id, p.grouped_at,
                u.external_identity_id, u.display_name
            FROM prediction p JOIN app_user u ON u.id = p.user_id
            WHERE p.predicted_term_code = $1 AND {LIVE} AND ($2::text IS NULL OR u.external_identity_id = $2)
            ORDER BY p.user_id, p.grouped_at DESC)
         SELECT n.external_identity_id AS patient, n.display_name, p.tournament_run_id, p.method, p.rank, p.score,
            p.predicted_series, p.measured_series, p.day_iso, p.basal, p.grouped_at
         FROM newest n JOIN prediction p ON p.user_id = n.user_id
            AND p.tournament_run_id IS NOT DISTINCT FROM n.tournament_run_id
         WHERE p.predicted_term_code = $1 AND {LIVE}
         ORDER BY n.grouped_at DESC, n.user_id, p.rank NULLS LAST, p.method COLLATE \"C\""
    );
    db::rows(c, &sql, &[&term, &user]).await
}

#[derive(Default)]
struct Method {
    patients: usize,
    ranked: usize,
    wins: usize,
    rmse: Vec<f64>,
    margin: Vec<f64>,
    mard: Vec<f64>,
    mae: Vec<f64>,
    measured: Vec<(f64, f64)>,
    predicted: Vec<(f64, f64)>,
}

fn mean(v: &[f64]) -> Option<f64> {
    (!v.is_empty()).then(|| v.iter().sum::<f64>() / v.len() as f64)
}

fn median(v: &[f64]) -> Option<f64> {
    let mut s = v.to_vec();
    s.sort_by(f64::total_cmp);
    let (last, mid) = (s.len().checked_sub(1)?, s.len() / 2);
    Some(if last % 2 == 0 { s[mid] } else { (s[mid - 1] + s[mid]) / 2.0 })
}

/// Population standard deviation.
fn deviation(v: &[f64]) -> Option<f64> {
    let m = mean(v)?;
    Some((v.iter().map(|x| (x - m) * (x - m)).sum::<f64>() / v.len() as f64).sqrt())
}

/// Nearest-rank 90th percentile.
fn p90(v: &[f64]) -> Option<f64> {
    let mut s = v.to_vec();
    s.sort_by(f64::total_cmp);
    let rank = (0.9 * s.len() as f64).ceil() as usize;
    s.get(rank.max(1) - 1).copied()
}

/// A stored series moved to this patient's stretch of the axis. None if it has no values or
/// its two arrays do not match.
fn shifted(series: &Value, offset: f64) -> Option<Vec<(f64, f64)>> {
    let s = Series::from_json(series).ok().filter(|s| !s.v.is_empty())?;
    Some(s.t.iter().map(|t| t + offset).zip(s.v.iter().copied()).collect())
}

/// Every method's accuracy on one term: the spread over patients, how often it won, and the
/// error over all patients' points pooled together.
pub async fn leaderboard(c: &Client, term: &str, min_points: usize) -> Result<Value> {
    let rows = latest(c, term, None).await?;
    let (display, unit) = term_label(c, term).await?;
    let mut methods: Vec<(String, Method)> = Vec::new();
    let mut patients: Vec<Value> = Vec::new();
    for (i, own) in rows.chunk_by(|a, b| a.get::<_, &str>("patient") == b.get::<_, &str>("patient")).enumerate() {
        let id: &str = own[0].get("patient");
        let (mut standings, mut winner) = (Vec::new(), None);
        for r in own {
            let name: String = r.get("method");
            let (rank, score): (Option<i32>, Value) = (r.get("rank"), r.get("score"));
            let at = methods.iter().position(|m| m.0 == name).unwrap_or_else(|| {
                methods.push((name.clone(), Method::default()));
                methods.len() - 1
            });
            let m = &mut methods[at].1;
            m.patients += 1;
            m.ranked += usize::from(rank.is_some());
            if rank == Some(1) {
                m.wins += 1;
                winner = Some(name.clone());
            }
            m.rmse.extend(score.num("rmse"));
            m.margin.extend(score.num("margin_of_error"));
            m.mard.extend(score.num("mard_pct"));
            m.mae.extend(score.num("mae"));
            standings.push(json!({"method": name, "rank": rank, "rmse": score.num("rmse"),
                "margin_of_error": score.num("margin_of_error"), "coverage_ratio": score.num("coverage_ratio")}));
            let offset = i as f64 * PATIENT_STRIDE;
            let series = |col: &str| r.get::<_, Option<Value>>(col).and_then(|s| shifted(&s, offset));
            if let (Some(p), Some(q)) = (series("predicted_series"), series("measured_series")) {
                m.predicted.extend(p);
                m.measured.extend(q);
            }
        }
        let name = own[0].get::<_, Option<&str>>("display_name").filter(|n| !n.is_empty()).unwrap_or(id);
        patients.push(json!({"user_id": id, "display_name": name, "winner": winner, "methods": standings}));
    }

    let win_rate = |m: &Method| (m.ranked > 0).then(|| m.wins as f64 / m.ranked as f64);
    methods.sort_by(|(a_name, a), (b_name, b)| {
        let key = |m: &Method| (-win_rate(m).unwrap_or(-1.0), mean(&m.rmse).unwrap_or(1e9));
        let ((aw, ar), (bw, br)) = (key(a), key(b));
        aw.total_cmp(&bw).then(ar.total_cmp(&br)).then_with(|| a_name.cmp(b_name))
    });
    let mut board = Vec::new();
    for (name, mut m) in methods {
        let win_rate = win_rate(&m);
        let pooled = (!m.measured.is_empty()).then(|| {
            let measured = Series::from_pairs(std::mem::take(&mut m.measured), "");
            let predicted = Series::from_pairs(std::mem::take(&mut m.predicted), "");
            evaluator::score(&measured, &predicted, &name, Mode::Absolute, min_points)
        });
        board.push(json!({
            "method": name, "n_patients": m.patients, "wins": m.wins, "ranked_patients": m.ranked, "win_rate": win_rate,
            "rmse_mean": mean(&m.rmse), "rmse_median": median(&m.rmse), "rmse_sd": deviation(&m.rmse), "rmse_p90": p90(&m.rmse),
            "margin_of_error_mean": mean(&m.margin), "mard_pct_mean": mean(&m.mard), "mae_mean": mean(&m.mae),
            "pooled_rmse": pooled.as_ref().map(|s| round(s.rmse, 4)),
            "pooled_points": pooled.as_ref().map(|s| s.n_points),
            "pooled_margin_of_error": pooled.as_ref().map(|s| round(s.margin_of_error, 4)),
        }));
    }
    Ok(json!({"predicted_term": term, "measured_term": term, "display": display, "unit": unit,
        "n_patients": patients.len(), "leaderboard": board, "patients": patients}))
}

/// One patient's latest standings, with the series each verdict was based on.
pub async fn patient(c: &Client, term: &str, user: &str) -> Result<Value> {
    let rows = latest(c, term, Some(user)).await?;
    let (display, unit) = term_label(c, term).await?;
    let mut out = json!({"predicted_term": term, "measured_term": term, "display": display, "unit": unit,
        "user_id": user, "display_name": user, "tournament_run_id": null, "standings": [], "winner": null,
        "series_by_method": {}});
    let Some(first) = rows.first() else { return Ok(out) };
    if let Some(name) = first.get::<_, Option<String>>("display_name").filter(|n| !n.is_empty()) {
        out["display_name"] = name.into();
    }
    out["tournament_run_id"] = json!(first.get::<_, Option<Uuid>>("tournament_run_id"));
    let (mut standings, mut series) = (Vec::new(), Map::new());
    for r in &rows {
        let (method, rank, score): (String, Option<i32>, Value) = (r.get("method"), r.get("rank"), r.get("score"));
        if rank == Some(1) {
            out["winner"] = method.as_str().into();
        }
        standings.push(json!({
            "method": method, "rank": rank, "accumulated_error": score["rmse"], "margin_of_error": score["margin_of_error"],
            "window_start_min": score["window_start_min"], "window_end_min": score["window_end_min"], "metrics": score,
            "computed_at": iso(r.get::<_, Ts>("grouped_at")),
        }));
        series.insert(method, json!({
            "predicted": r.get::<_, Option<Value>>("predicted_series"), "measured": r.get::<_, Option<Value>>("measured_series"),
            "score": score, "day_iso": r.get::<_, Option<String>>("day_iso"), "basal": r.get::<_, Option<f64>>("basal"),
        }));
    }
    out["standings"] = standings.into();
    out["series_by_method"] = series.into();
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn spread() {
        let v = [4.0, 1.0, 3.0, 2.0];
        assert_eq!((mean(&v), median(&v), p90(&v)), (Some(2.5), Some(2.5), Some(4.0)));
        assert_eq!(median(&v[..3]), Some(3.0));
        assert_eq!(deviation(&[2.0, 4.0]), Some(1.0));
        assert_eq!(deviation(&[2.0]), Some(0.0));
        assert_eq!((mean(&[]), median(&[]), deviation(&[]), p90(&[])), (None, None, None, None));
    }
}
