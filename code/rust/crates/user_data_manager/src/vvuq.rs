//! The credibility tournament. A forecast is stored as ordinary observations on the term it
//! forecasts, set apart by the run that produced it. So wherever a user has both predicted and
//! measured observations of one term, every service's predictions can be scored against what
//! really happened. Whichever of the two arrives last settles the score.

use std::collections::{BTreeMap, BTreeSet};
use std::time::Instant;

use chrono::NaiveTime;
use hdt_shared::db::{self, Client, GenericClient, Uuid};
use hdt_shared::evaluator::{self, Mode, Series};
use hdt_shared::json::Obj;
use hdt_shared::time::{iso, iso_opt, Ts};
use hdt_shared::{json, log, Result, Value};

use crate::observations::{lock, minutes, Curve};

/// Episodes are scored together on one time axis, this many minutes apart, so that no value is
/// ever interpolated between the end of one and the start of the next.
const STRIDE_MIN: f64 = 1_000_000.0;

/// Measured, as opposed to predicted, and part of a continuous record: draws of a test panel
/// are a model's input, not something to compare a forecast with.
const MEASURED: &str = "o.executable_request_id IS NULL AND NOT o.is_hypothetical
    AND (o.group_id IS NULL OR EXISTS (SELECT 1 FROM observation_group g WHERE g.id = o.group_id AND g.group_type = 'CGM_SESSION'))
    AND jsonb_typeof(o.value->'v') = 'number'";

/// One episode as one service predicted it.
struct Episode {
    run: Option<Uuid>,
    from: Ts,
    to: Ts,
    curve: Curve,
}

/// A user's predictions of a term, by service, oldest episode first. Where a service predicted
/// an episode more than once, its latest run counts.
async fn predicted(c: &impl GenericClient, user: Uuid, term: &str, service: Option<&str>) -> Result<BTreeMap<String, Vec<Episode>>> {
    let sql = "WITH point AS MATERIALIZED (
            SELECT o.executable_request_id AS run, o.measured_at AS at, (o.value->>'v')::float8 AS v, nullif(o.value->>'unit', '') AS unit
            FROM observation o JOIN term t ON t.id = o.term_id
            WHERE o.user_id = $1 AND t.code = $2 AND o.executable_request_id IS NOT NULL AND NOT o.is_hypothetical
                AND o.group_id IS NULL AND jsonb_typeof(o.value->'v') = 'number'),
        episode AS (SELECT run, min(at) AS t0 FROM point GROUP BY run),
        latest AS (SELECT DISTINCT ON (s.name, e.t0) s.name, e.t0, e.run, r.id AS request
            FROM episode e JOIN executable_request x ON x.id = e.run JOIN service_request r ON r.id = x.service_request_id
            JOIN service_version v ON v.id = r.service_version_id JOIN service s ON s.id = v.service_id
            WHERE $3::text IS NULL OR s.name = $3
            ORDER BY s.name, e.t0, x.completed_at DESC NULLS LAST)
        SELECT l.name, l.request, array_agg(p.at ORDER BY p.at), array_agg(p.v ORDER BY p.at),
            (array_agg(p.unit ORDER BY p.at) FILTER (WHERE p.unit IS NOT NULL))[1]
        FROM latest l JOIN point p ON p.run = l.run GROUP BY l.name, l.t0, l.request ORDER BY l.name, l.t0";
    let mut out: BTreeMap<String, Vec<Episode>> = BTreeMap::new();
    for r in db::rows(c, sql, &[&user, &term, &service]).await? {
        let times: Vec<Ts> = r.get(2);
        let (from, to) = (times[0], times[times.len() - 1]);
        let curve = Curve::new(from, &times, r.get(3), r.get(4));
        out.entry(r.get(0)).or_default().push(Episode { run: r.get(1), from, to, curve });
    }
    Ok(out)
}

/// What was measured in each window (both ends included), in minutes since the window's start.
async fn measured(c: &impl GenericClient, user: Uuid, term: &str, windows: &[(Ts, Ts)]) -> Result<Vec<Curve>> {
    let sql = format!(
        "SELECT w.i, array_agg(p.at ORDER BY p.at), array_agg(p.v ORDER BY p.at),
            (array_agg(p.unit ORDER BY p.at DESC) FILTER (WHERE p.unit IS NOT NULL))[1]
        FROM unnest($3::timestamptz[], $4::timestamptz[]) WITH ORDINALITY AS w(a, b, i)
        CROSS JOIN LATERAL (SELECT o.measured_at AS at, (o.value->>'v')::float8 AS v, nullif(o.value->>'unit', '') AS unit
            FROM observation o WHERE o.user_id = $1 AND o.term_id IN (SELECT id FROM term WHERE code = $2)
                AND o.measured_at BETWEEN w.a AND w.b AND {MEASURED}) p
        GROUP BY w.i"
    );
    let (from, to): (Vec<Ts>, Vec<Ts>) = windows.iter().copied().unzip();
    let mut out = vec![Curve::default(); windows.len()];
    for r in db::rows(c, &sql, &[&user, &term, &from, &to]).await? {
        let i = r.get::<_, i64>(0) as usize - 1;
        out[i] = Curve::new(from[i], &r.get::<_, Vec<Ts>>(1), r.get(2), r.get(3));
    }
    Ok(out)
}

/// Midnight before `t`, and the last instant before the next one.
fn day_of(t: Ts) -> (Ts, Ts) {
    let start = t.date_naive().and_time(NaiveTime::MIN).and_utc();
    (start, start + chrono::Duration::days(1) - chrono::Duration::microseconds(1))
}

/// The user's resting level, on the day of `t`, of every observable that some model estimates.
/// Models start a simulated day from it.
pub async fn resting_levels(c: &impl GenericClient, user: Uuid, t: Ts) -> Result<Obj> {
    let sql = "SELECT DISTINCT t.code FROM relation r JOIN term t ON t.id = r.target_term_id WHERE r.relationship_type = 'ESTIMATES'";
    let mut levels = Obj::new();
    for row in db::rows(c, sql, &[]).await? {
        let code: String = row.get(0);
        let day = measured(c, user, &code, &[day_of(t)]).await?;
        if let Some(level) = evaluator::resting_floor(&day[0].series()) {
            levels.insert(code, json!(level));
        }
    }
    Ok(levels)
}

/// New measurements of `term` arrived: score the predictions of it, if this user is enrolled in
/// a service that makes any.
pub async fn settle_measurement(c: &mut Client, user: Uuid, user_name: &str, term: &str) -> Result<Value> {
    let nothing = Ok(json!({"scored": false, "reason": "no_settleable_terms"}));
    // Most terms are never predicted, so look for predictions first.
    let compared = format!(
        "SELECT EXISTS (SELECT 1 FROM observation o WHERE o.user_id = $1 AND o.term_id IN (SELECT id FROM term WHERE code = $2)
                AND o.executable_request_id IS NOT NULL AND NOT o.is_hypothetical)
            AND EXISTS (SELECT 1 FROM observation o WHERE o.user_id = $1
                AND o.term_id IN (SELECT id FROM term WHERE code = $2) AND {MEASURED})"
    );
    if !db::rows(c, &compared, &[&user, &term]).await?[0].get::<_, bool>(0) {
        return nothing;
    }
    let enrolled = "SELECT EXISTS (SELECT 1 FROM service_enrollment e
            JOIN service_version v ON v.service_id = e.service_id AND v.is_active
            JOIN service_executable se ON se.service_version_id = v.id
            JOIN executable_version ev ON ev.id = se.executable_version_id
            JOIN executable_term et ON et.executable_id = ev.executable_id AND et.io_type = 'OUTPUT'
            JOIN value_term vt ON vt.term_id = et.term_id JOIN term t ON t.id = et.term_id
            WHERE e.user_id = $1 AND e.time_deleted IS NULL AND t.code = $2)";
    if !db::rows(c, enrolled, &[&user, &term]).await?[0].get::<_, bool>(0) {
        return nothing;
    }
    score(c, user, user_name, &[term.to_owned()]).await
}

/// A run completed: score the terms it predicted that the user also measures. For most runs
/// there are none.
pub async fn settle_run(c: &mut Client, user: Uuid, user_name: &str, request: Uuid) -> Result<()> {
    let sql = format!(
        "SELECT t.code FROM (SELECT DISTINCT p.term_id FROM executable_request x JOIN observation p ON p.executable_request_id = x.id
            WHERE x.service_request_id = $2 AND NOT p.is_hypothetical) made JOIN term t ON t.id = made.term_id
        WHERE EXISTS (SELECT 1 FROM observation o WHERE o.user_id = $1 AND o.term_id = t.id AND {MEASURED})"
    );
    let mut terms: Vec<String> = db::rows(c, &sql, &[&user, &request]).await?.iter().map(|r| r.get(0)).collect();
    terms.sort();
    if !terms.is_empty() {
        score(c, user, user_name, &terms).await?;
    }
    Ok(())
}

/// Rank every service that predicted each of `terms` against the measurements, over all
/// episodes together, and make the result the user's current standings.
async fn score(c: &mut Client, user: Uuid, user_name: &str, terms: &[String]) -> Result<Value> {
    let started = Instant::now();
    let elapsed_ms = || started.elapsed().as_millis() as u64;
    let tournament = Uuid::new_v4();
    let (mut verdicts, mut summary) = (vec![], vec![]);
    for term in terms {
        let by_service = predicted(c, user, term, None).await?;
        // Services that predicted the same episode share its window, which runs until the last
        // of their predictions.
        let mut episodes: BTreeMap<Ts, Ts> = BTreeMap::new();
        for e in by_service.values().flatten() {
            let to = episodes.entry(e.from).or_insert(e.to);
            *to = e.to.max(*to);
        }
        let windows: Vec<(Ts, Ts)> = episodes.into_iter().collect();
        let offset = |from: Ts| windows.partition_point(|w| w.0 < from) as f64 * STRIDE_MIN;
        let mut truth = Curve::default();
        let mut last_min = 0.0_f64;
        for (w, m) in windows.iter().zip(measured(c, user, term, &windows).await?) {
            truth.extend(&m, offset(w.0));
            last_min = m.t.last().map_or(last_min, |t| last_min.max(*t));
        }
        if truth.v.is_empty() {
            continue;
        }
        let pooled: BTreeMap<&String, Curve> = by_service
            .iter()
            .map(|(service, episodes)| {
                let mut all = Curve::default();
                for e in episodes {
                    all.extend(&e.curve, offset(e.from));
                }
                all.unit.clone_from(&truth.unit);
                (service, all)
            })
            .collect();
        let series: Vec<(String, Series)> = pooled.iter().map(|(s, c)| ((*s).clone(), c.series())).collect();
        let ranking = evaluator::rank(&series, &truth.series(), Mode::Absolute, 3);
        let ranked = ranking.iter().filter(|(rank, _)| rank.is_some()).count();
        summary.push(json!({"predicted_term": term, "n_methods_ranked": ranked, "n_days": windows.len(),
            "winner": ranking.first().filter(|_| ranked > 0).map(|(_, s)| &s.method)}));
        for (rank, s) in ranking {
            let mut verdict = s.to_json();
            verdict["predicted_term_code"] = json!(term);
            verdict["measured_term_code"] = json!(term);
            verdict["n_days"] = json!(windows.len());
            verdict["window_start_min"] = json!(0.0);
            verdict["window_end_min"] = json!(last_min);
            let run = by_service[&s.method].last().and_then(|e| e.run);
            let day = windows.last().map(|w| iso(w.0));
            // The curves are stored with the verdict, so it can be recomputed after more
            // measurements have come in.
            verdicts.push((term, rank, run, day, pooled[&s.method].to_json(), truth.to_json(), verdict, s.method));
        }
    }
    if verdicts.is_empty() {
        return Ok(json!({"scored": false, "reason": "no_measured_overlap", "elapsed_ms": elapsed_ms()}));
    }
    let tx = c.transaction().await?;
    // Another instance of this service may be settling the same term.
    lock(&tx, &format!("vvuq-settle:{user_name}")).await?;
    let (codes, methods): (Vec<&String>, Vec<&String>) = verdicts.iter().map(|v| (v.0, &v.7)).unzip();
    let sql = "UPDATE prediction SET time_deleted = now() WHERE user_id = $1 AND NOT is_hypothetical AND time_deleted IS NULL
        AND (predicted_term_code, method) IN (SELECT * FROM unnest($2::text[], $3::text[]))";
    db::exec(&tx, sql, &[&user, &codes, &methods]).await?;
    for (term, rank, run, day, predicted, measured, verdict, method) in &verdicts {
        let sql = "INSERT INTO prediction (user_id, method, predicted_term_code, measured_term_code, day_iso, source_run_id,
                predicted_series, measured_series, score, tournament_run_id, rank)
            VALUES ($1, $2, $3, $3, $4, $5, $6, $7, $8, $9, $10)";
        db::exec(&tx, sql, &[&user, method, term, day, run, predicted, measured, verdict, &tournament, rank]).await?;
    }
    tx.commit().await?;
    log!("INFO", "scored {} prediction(s) of {} term(s) for {user_name} in {}ms", verdicts.len(), summary.len(), elapsed_ms());
    Ok(json!({"scored": true, "tournament_run_id": tournament, "terms": summary, "elapsed_ms": elapsed_ms()}))
}

/// The terms this user has standings for.
pub async fn scored_terms(c: &Client, user: &str) -> Result<Value> {
    let sql = "SELECT p.code, p.measured, p.methods, coalesce(nullif(t.display_name, ''), p.code), coalesce(t.unit, '')
        FROM (SELECT predicted_term_code AS code, coalesce(min(measured_term_code), predicted_term_code) AS measured,
                array_agg(DISTINCT method) AS methods
            FROM prediction p JOIN app_user u ON u.id = p.user_id
            WHERE u.external_identity_id = $1 AND NOT p.is_hypothetical AND p.time_deleted IS NULL AND p.score IS NOT NULL
            GROUP BY predicted_term_code) p
        LEFT JOIN LATERAL (SELECT display_name, attributes->>'unit' AS unit FROM term WHERE code = p.code
            ORDER BY created_at LIMIT 1) t ON TRUE ORDER BY p.code";
    let rows = db::rows(c, sql, &[&user]).await?;
    Ok(rows
        .iter()
        .map(|r| {
            let mut methods: Vec<String> = r.get(2);
            methods.sort();
            json!({"predicted_term": r.get::<_, String>(0), "measured_term": r.get::<_, String>(1), "methods": methods,
                "display": r.get::<_, String>(3), "unit": r.get::<_, String>(4)})
        })
        .collect())
}

/// The user's current standings, for one term or for all of them together.
pub async fn standings(c: &Client, user: &str, term: Option<&str>) -> Result<Value> {
    let sql = "SELECT p.tournament_run_id, p.method, p.rank, p.score, p.grouped_at FROM prediction p JOIN app_user u ON u.id = p.user_id
        WHERE u.external_identity_id = $1 AND p.time_deleted IS NULL AND p.score IS NOT NULL
            AND ($2::text IS NULL OR p.predicted_term_code = $2) ORDER BY p.grouped_at DESC";
    let mut rows = db::rows(c, sql, &[&user, &term]).await?;
    let latest: Option<Uuid> = rows.first().and_then(|r| r.get(0));
    if term.is_some() {
        // Each term is scored on its own, so only within a term is there one latest pass.
        rows.retain(|r| r.get::<_, Option<Uuid>>(0) == latest);
    }
    rows.sort_by_cached_key(|r| (r.get::<_, Option<i32>>(2).unwrap_or(i32::MAX), r.get::<_, String>(1)));
    let standings: Vec<Value> = rows
        .iter()
        .map(|r| {
            let score: Value = r.get(3);
            json!({"method": r.get::<_, String>(1), "rank": r.get::<_, Option<i32>>(2), "accumulated_error": score["rmse"],
                "margin_of_error": score["margin_of_error"], "window_start_min": score["window_start_min"],
                "window_end_min": score["window_end_min"], "computed_at": iso_opt(r.get(4)), "metrics": score})
        })
        .collect();
    let winner = standings.iter().find(|s| s["rank"] == 1).map(|s| &s["method"]);
    Ok(json!({"tournament_run_id": latest, "predicted_term": term, "winner": winner,
        "computed_at": standings.first().map(|s| &s["computed_at"]), "standings": standings}))
}

/// One day of a service's predictions of a term over what was measured, for a chart. Each
/// episode is a line of its own at its real time of day; the measurements are one line.
pub async fn overlay(c: &Client, user: Uuid, term: &str, service: &str, day: Option<&str>, mode: &str) -> Result<Value> {
    let episodes = predicted(c, user, term, Some(service)).await?.remove(service).unwrap_or_default();
    let date = |e: &Episode| e.from.format("%Y-%m-%d").to_string();
    let days: Vec<String> = episodes.iter().map(date).collect::<BTreeSet<_>>().into_iter().collect();
    let Some(latest) = days.last() else {
        return Ok(json!({"status": "no_prediction", "predicted_term": term, "method": service, "available_days": []}));
    };
    let day = day.filter(|d| days.iter().any(|a| a == d)).unwrap_or(latest).to_owned();
    let episodes: Vec<Episode> = episodes.into_iter().filter(|e| date(e) == day).collect();

    let midnight = day_of(episodes[0].from).0;
    let mut windows = vec![(midnight, midnight + chrono::Duration::days(1))];
    windows.extend(episodes.iter().map(|e| (e.from, e.to)));
    let mut curves = measured(c, user, term, &windows).await?.into_iter();
    let whole_day = curves.next().unwrap_or_default();
    if whole_day.v.is_empty() {
        return Ok(json!({"status": "no_measured", "predicted_term": term, "measured_term": term, "method": service,
            "day_iso": day, "available_days": days}));
    }
    let (mut line, mut truth, mut pooled, mut segments) = (Curve::default(), Curve::default(), Curve::default(), vec![]);
    for ((i, e), m) in episodes.iter().enumerate().zip(curves) {
        let mut placed = Curve::default();
        placed.extend(&e.curve, minutes(midnight, e.from));
        segments.push(json!({"timestamps_min": placed.t, "values": placed.v, "t0_iso": iso(e.from), "source_run_id": e.run}));
        line.extend(&placed, 0.0);
        truth.extend(&m, i as f64 * STRIDE_MIN);
        pooled.extend(&e.curve, i as f64 * STRIDE_MIN);
    }
    let sql = "SELECT display_name, coalesce(attributes->>'unit', '') FROM term WHERE code = $1 ORDER BY created_at LIMIT 1";
    let (display, unit): (String, String) = db::opt(c, sql, &[&term]).await?.map_or_else(Default::default, |r| (r.get(0), r.get(1)));
    let first = |options: [&str; 3]| options.into_iter().find(|s| !s.is_empty()).unwrap_or_default().to_owned();
    let (truth, pooled, scoring) = (truth.series(), pooled.series(), Mode::parse(mode));
    let points: Vec<Value> = evaluator::align(&truth, &pooled, scoring)
        .iter()
        .map(|p| {
            json!({"t_min": p.t_min, "measured": p.measured, "pred": p.predicted, "residual": p.residual,
                "interpolated": p.interpolated})
        })
        .collect();
    Ok(json!({
        "status": "ok", "predicted_term": term, "measured_term": term, "method": service, "mode": mode, "day_iso": day,
        "available_days": days, "unit": first([&whole_day.unit, &line.unit, &unit]), "display": first([&display, term, ""]),
        "measured": {"timestamps_min": whole_day.t, "values": whole_day.v},
        "predicted": {"timestamps_min": line.t, "values": line.v},
        "predicted_segments": segments, "points": points,
        "score": evaluator::score(&truth, &pooled, service, scoring, 1).to_json(),
    }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use hdt_shared::time::parse_iso;

    #[test]
    fn a_day_runs_from_midnight_to_just_before_the_next() {
        let (a, b) = day_of(parse_iso("2026-05-01T22:15:30.5Z").unwrap());
        assert_eq!((iso(a), iso(b)), ("2026-05-01T00:00:00+00:00".into(), "2026-05-01T23:59:59.999999+00:00".into()));
    }
}
