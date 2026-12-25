//! Observations and the groups (panels, CGM sessions) they belong to.

use std::collections::{BTreeSet, HashMap};

use hdt_shared::db::{self, uuid, Client, GenericClient, Transaction, Uuid};
use hdt_shared::evaluator::Series;
use hdt_shared::json::{truthy, Get, Obj};
use hdt_shared::time::{self, iso_opt, Ts};
use hdt_shared::{anyhow, bail, json, log, Result, Value};

/// A time series as stored: samples in time order, duplicates and all.
#[derive(Debug, Clone, Default)]
pub struct Curve {
    pub t: Vec<f64>,
    pub v: Vec<f64>,
    pub unit: String,
}

impl Curve {
    pub fn new(from: Ts, times: &[Ts], v: Vec<f64>, unit: Option<String>) -> Curve {
        Curve { t: times.iter().map(|t| minutes(from, *t)).collect(), v, unit: unit.unwrap_or_default() }
    }

    /// Append another curve, `offset` minutes later.
    pub fn extend(&mut self, other: &Curve, offset: f64) {
        self.t.extend(other.t.iter().map(|t| t + offset));
        self.v.extend(&other.v);
        if !other.unit.is_empty() {
            self.unit.clone_from(&other.unit);
        }
    }

    pub fn series(&self) -> Series {
        Series::from_pairs(self.t.iter().copied().zip(self.v.iter().copied()).collect(), &self.unit)
    }

    pub fn to_json(&self) -> Value {
        json!({"timestamps_min": self.t, "values": self.v, "unit": self.unit})
    }
}

pub fn minutes(from: Ts, to: Ts) -> f64 {
    (to - from).num_microseconds().unwrap_or(0) as f64 / 1e6 / 60.0
}

/// A number, or text or a boolean that Python's `float()` would take.
pub fn number(v: &Value) -> Option<f64> {
    match v {
        Value::Number(n) => n.as_f64(),
        Value::String(s) => s.trim().parse().ok(),
        Value::Bool(b) => Some(f64::from(u8::from(*b))),
        _ => None,
    }
}

pub async fn find_user(c: &impl GenericClient, user: &str) -> Result<Option<Uuid>> {
    let row = db::opt(c, "SELECT id FROM app_user WHERE external_identity_id = $1", &[&user]).await?;
    Ok(row.map(|r| r.get(0)))
}

/// The user's id, registering them on first sight.
pub async fn ensure_user(c: &impl GenericClient, user: &str) -> Result<Uuid> {
    if let Some(id) = find_user(c, user).await? {
        return Ok(id);
    }
    let sql = "INSERT INTO app_user (external_identity_id) VALUES ($1)
        ON CONFLICT (external_identity_id) DO UPDATE SET external_identity_id = excluded.external_identity_id
        RETURNING id";
    Ok(db::rows(c, sql, &[&user]).await?[0].get(0))
}

/// What storing an observation needs to know about its term.
#[derive(Debug, Clone)]
pub struct Term {
    pub id: Uuid,
    /// Set for value terms only; nothing else can be observed.
    pub data_type: Option<String>,
    /// The one unit the platform uses for this term, and its unit term if that is known.
    pub unit: Option<String>,
    pub unit_term: Option<Uuid>,
    /// A concept a model outputs: a set of parameters that another model can take as input.
    pub is_bundle: bool,
}

pub async fn terms(c: &impl GenericClient, codes: &[&str]) -> Result<HashMap<String, Term>> {
    let sql = "SELECT DISTINCT ON (t.code) t.code, t.id, dt.name, nullif(t.attributes->>'unit', ''),
            (SELECT u.term_id FROM unit_term u WHERE u.canonical_symbol = t.attributes->>'unit' LIMIT 1),
            t.term_class = 'CONCEPT' AND upper(coalesce(t.attributes->>'io_type', 'OUTPUT')) = 'OUTPUT'
        FROM term t LEFT JOIN value_term v ON v.term_id = t.id LEFT JOIN data_type dt ON dt.id = v.data_type_id
        WHERE t.code = ANY($1) ORDER BY t.code, t.created_at";
    let rows = db::rows(c, sql, &[&codes]).await?;
    Ok(rows
        .iter()
        .map(|r| {
            (r.get(0), Term { id: r.get(1), data_type: r.get(2), unit: r.get(3), unit_term: r.get(4), is_bundle: r.get(5) })
        })
        .collect())
}

/// Where a set of new observations belongs.
#[derive(Default)]
pub struct Origin {
    pub user: Uuid,
    pub group: Option<Uuid>,
    /// The run that produced them. None means they were measured.
    pub run: Option<Uuid>,
    pub hypothetical: bool,
}

#[derive(Default)]
pub struct NewObservations {
    terms: Vec<Uuid>,
    values: Vec<Value>,
    units: Vec<Option<Uuid>>,
    times: Vec<Ts>,
}

impl NewObservations {
    pub fn push(&mut self, term: Uuid, value: Value, unit: Option<Uuid>, at: Ts) {
        self.terms.push(term);
        self.values.push(value);
        self.units.push(unit);
        self.times.push(at);
    }

    pub fn len(&self) -> usize {
        self.terms.len()
    }

    pub async fn insert(&self, c: &impl GenericClient, o: &Origin) -> Result<()> {
        if self.len() == 0 {
            return Ok(());
        }
        let sql = "INSERT INTO observation
                (user_id, group_id, executable_request_id, is_hypothetical, term_id, value, unit_term_id, measured_at)
            SELECT $1, $2, $3, $4, * FROM unnest($5::uuid[], $6::jsonb[], $7::uuid[], $8::timestamptz[])";
        let params: db::Params =
            &[&o.user, &o.group, &o.run, &o.hypothetical, &self.terms, &self.values, &self.units, &self.times];
        db::exec(c, sql, params).await?;
        Ok(())
    }
}

/// One measurement as a client sends it.
pub struct Reading<'a> {
    pub code: &'a str,
    pub value: f64,
    pub unit: &'a str,
    pub at: Option<Ts>,
    pub metadata: Obj,
}

impl<'a> Reading<'a> {
    pub fn new(code: &'a str, entry: &'a Value, at: Option<&str>) -> Result<Reading<'a>> {
        let value = entry.get("value").ok_or_else(|| anyhow!("'value'"))?;
        Ok(Reading {
            code,
            value: number(value).ok_or_else(|| match value {
                Value::String(s) => anyhow!("could not convert string to float: '{s}'"),
                _ => anyhow!("could not convert {value} to a number"),
            })?,
            unit: entry.text("unit").unwrap_or_default(),
            at: at.map(time::parse_iso).transpose().map_err(|e| anyhow!(e))?,
            metadata: entry.obj("metadata").cloned().unwrap_or_default(),
        })
    }
}

/// Store measurements, each in its term's canonical unit.
pub async fn record(c: &impl GenericClient, user: Uuid, group: Option<Uuid>, readings: &[Reading<'_>]) -> Result<()> {
    let codes: BTreeSet<&str> = readings.iter().map(|r| r.code).collect();
    let terms = terms(c, &codes.into_iter().collect::<Vec<_>>()).await?;
    let mut units: HashMap<&str, Option<Uuid>> = HashMap::new();
    let mut new = NewObservations::default();
    let mut now = time::now();
    for r in readings {
        let code = r.code;
        let term = terms.get(code).ok_or_else(|| anyhow!("Ontology term '{code}' not found"))?;
        if term.data_type.is_none() {
            bail!("Term '{code}' is not a value term; only value terms may be stored as observations");
        }
        let (unit, unit_term) = match &term.unit {
            Some(unit) => {
                if !r.unit.is_empty() && r.unit != unit {
                    log!("WARNING", "'{code}' supplied unit '{}' != canonical '{unit}'; storing canonical", r.unit);
                }
                (unit.as_str(), term.unit_term)
            }
            None if r.unit.is_empty() => ("", None),
            None => {
                if !units.contains_key(r.unit) {
                    let sql = "SELECT term_id FROM unit_term WHERE canonical_symbol = $1 LIMIT 1";
                    units.insert(r.unit, db::opt(c, sql, &[&r.unit]).await?.map(|row| row.get(0)));
                }
                (r.unit, units[r.unit])
            }
        };
        let mut value = json!({"v": r.value, "unit": unit});
        if !r.metadata.is_empty() {
            value["metadata"] = r.metadata.clone().into();
        }
        // Undated readings keep their order: "latest" must mean the last one sent.
        now += chrono::Duration::microseconds(1);
        new.push(term.id, value, unit_term, r.at.unwrap_or(now));
    }
    new.insert(c, &Origin { user, group, ..Default::default() }).await
}

pub async fn telemetry(c: &Client, user: &str, codes: &[&str], limit: i64) -> Result<Value> {
    // The latest few of each term come straight off the index; a user has years of the others.
    let sql = "SELECT o.id, t.code, o.value, o.measured_at FROM term t JOIN value_term v ON v.term_id = t.id
        CROSS JOIN LATERAL (SELECT id, value, measured_at FROM observation
            WHERE user_id = (SELECT id FROM app_user WHERE external_identity_id = $1) AND term_id = t.id
                AND executable_request_id IS NULL ORDER BY measured_at DESC LIMIT $3) o
        WHERE cardinality($2::text[]) = 0 OR t.code = ANY($2)
        ORDER BY o.measured_at DESC, t.code LIMIT $3";
    let rows = db::rows(c, sql, &[&user, &codes, &limit]).await?;
    Ok(rows
        .iter()
        .map(|r| {
            json!({"id": r.get::<_, Uuid>(0), "user_id": user, "loinc_code": r.get::<_, String>(1),
                "value": r.get::<_, Value>(2), "timestamp": iso_opt(r.get(3))})
        })
        .collect())
}

/// The latest measured number for each of `codes` that has one.
pub async fn latest(c: &impl GenericClient, user: Uuid, codes: &[&str]) -> Result<HashMap<String, f64>> {
    let sql = "SELECT t.code, o.value->'v' FROM term t CROSS JOIN LATERAL (
            SELECT value FROM observation WHERE user_id = $1 AND term_id = t.id AND executable_request_id IS NULL
            ORDER BY measured_at DESC LIMIT 1) o
        WHERE t.code = ANY($2)";
    let rows = db::rows(c, sql, &[&user, &codes]).await?;
    Ok(rows.iter().filter_map(|r| Some((r.get(0), number(&r.get::<_, Option<Value>>(1)?)?))).collect())
}

/// Delete a user's measurements, optionally of one term or before a time. A term nobody knows
/// deletes nothing.
pub async fn delete(c: &Client, user: &str, code: Option<&str>, before: Option<&str>) -> Result<u64> {
    let sql = "DELETE FROM observation WHERE user_id = (SELECT id FROM app_user WHERE external_identity_id = $1)
        AND executable_request_id IS NULL
        AND ($2::text IS NULL OR term_id IN (SELECT id FROM term WHERE code = $2))
        AND ($3::text IS NULL OR measured_at < $3::text::timestamptz)";
    db::exec(c, sql, &[&user, &code, &before]).await
}

/// A posted panel has to contain at least `min_points` of each member the panel requires.
async fn validate_panel(c: &impl GenericClient, panel: &str, members: &[Value]) -> Result<Uuid> {
    let sql = "SELECT t.id, m.code, pm.min_points FROM (SELECT id FROM term WHERE code = $1 ORDER BY created_at LIMIT 1) t
        LEFT JOIN panel_member pm ON pm.panel_term_id = t.id LEFT JOIN term m ON m.id = pm.member_term_id
        ORDER BY m.code";
    let rules = db::rows(c, sql, &[&panel]).await?;
    let Some(first) = rules.first() else { bail!("Panel term '{panel}' not found") };
    if first.get::<_, Option<String>>(1).is_none() {
        bail!("Panel '{panel}' has no completeness rule — cannot validate");
    }
    for rule in &rules {
        let (code, need): (String, i32) = (rule.get(1), rule.get(2));
        let have = members.iter().filter(|m| member_code(m) == Some(&code)).count();
        if have < need.max(0) as usize {
            bail!("Panel '{panel}' incomplete: member '{code}' has {have} point(s), needs {need}");
        }
    }
    Ok(first.get(0))
}

fn member_code(m: &Value) -> Option<&str> {
    m.text("loinc_code").or(m.text("code"))
}

/// Store a complete panel (an OGTT, say), or nothing. Returns the group and its size.
pub async fn submit_panel(c: &mut Client, user: &str, panel: &str, kind: &str, members: &[Value]) -> Result<(Uuid, usize)> {
    let panel_id = validate_panel(c, panel, members).await?;
    let user = ensure_user(c, user).await?;
    let mut readings = Vec::with_capacity(members.len());
    for m in members {
        let Some(code) = member_code(m) else { continue };
        let mut r = Reading::new(code, m, m.text("recorded_at"))?;
        if let Some(t) = m.val("t_min") {
            r.metadata.insert("t_min".into(), json!(number(t)));
        }
        readings.push(r);
    }
    let tx = c.transaction().await?;
    let sql = "INSERT INTO observation_group (user_id, group_type, panel_term_id, status, ended_at)
        VALUES ($1, $2::text::observation_group_type, $3, 'COMPLETE', now()) RETURNING id";
    let group: Uuid = db::rows(&tx, sql, &[&user, &kind, &panel_id]).await?[0].get(0);
    record(&tx, user, Some(group), &readings).await?;
    tx.commit().await?;
    Ok((group, readings.len()))
}

/// Mark a group as used, so that it cannot trigger its models twice.
pub async fn consume_group(c: &impl GenericClient, group: Uuid) -> Result<()> {
    let sql = "UPDATE observation_group SET status = 'CONSUMED', ended_at = coalesce(ended_at, now()) WHERE id = $1";
    db::exec(c, sql, &[&group]).await?;
    Ok(())
}

/// One curve per term in the group, in minutes since its first observation unless the
/// observations carry their own clock (`metadata.t_min`).
pub async fn group_curves(c: &impl GenericClient, group: Uuid) -> Result<Vec<(String, Curve)>> {
    let sql = "SELECT t.code, o.value, o.measured_at FROM observation o JOIN term t ON t.id = o.term_id
        WHERE o.group_id = $1 ORDER BY o.measured_at, o.ctid";
    let rows = db::rows(c, sql, &[&group]).await?;
    let mut curves: Vec<(String, Curve)> = vec![];
    for r in &rows {
        let (code, value, at): (String, Value, Ts) = (r.get(0), r.get(1), r.get(2));
        let Some(v) = value.get("v").and_then(number) else { continue };
        let own_clock = value.get("metadata").and_then(|m| m.val("t_min")).and_then(number);
        let t = own_clock.unwrap_or_else(|| minutes(rows[0].get(2), at));
        let i = curves.iter().position(|(c, _)| *c == code).unwrap_or_else(|| {
            let unit = value.text("unit").unwrap_or_default().to_owned();
            curves.push((code, Curve { unit, ..Default::default() }));
            curves.len() - 1
        });
        curves[i].1.t.push(t);
        curves[i].1.v.push(v);
    }
    Ok(curves)
}

/// The curves of the user's most recent group of a kind, to pre-fill the what-if editor.
pub async fn latest_group(c: &Client, user: &str, kind: &str) -> Result<Value> {
    let sql = "SELECT g.id FROM observation_group g JOIN app_user u ON u.id = g.user_id
        WHERE u.external_identity_id = $1 AND g.group_type = $2::text::observation_group_type
        ORDER BY g.started_at DESC LIMIT 1";
    let Some(row) = db::opt(c, sql, &[&user, &kind]).await? else { return Ok(json!({})) };
    let curves = group_curves(c, row.get(0)).await?;
    Ok(Value::Object(curves.into_iter().map(|(code, curve)| (code, curve.to_json())).collect()))
}

/// Append samples to the user's open CGM session, opening one if there is none.
pub async fn append_cgm(c: &mut Client, user: &str, code: &str, window_min: i64, samples: &[Value]) -> Result<Option<Uuid>> {
    if samples.is_empty() {
        return Ok(None);
    }
    let id = ensure_user(c, user).await?;
    let readings: Vec<Reading> =
        samples.iter().map(|s| Reading::new(code, s, s.text("ts").or(s.text("recorded_at")))).collect::<Result<_>>()?;
    let tx = c.transaction().await?;
    // Another instance of this service must not open a second session at the same moment.
    lock(&tx, &format!("cgm-session:{user}")).await?;
    let sql = "SELECT id FROM observation_group WHERE user_id = $1 AND group_type = 'CGM_SESSION' AND status = 'OPEN'
        ORDER BY started_at DESC LIMIT 1";
    let group: Uuid = match db::opt(&tx, sql, &[&id]).await? {
        Some(r) => r.get(0),
        None => {
            let sql = "INSERT INTO observation_group (user_id, group_type, metadata) VALUES ($1, 'CGM_SESSION', $2) RETURNING id";
            db::rows(&tx, sql, &[&id, &json!({"session_window_min": window_min})]).await?[0].get(0)
        }
    };
    record(&tx, id, Some(group), &readings).await?;
    tx.commit().await?;
    Ok(Some(group))
}

/// Serialise with other holders of `key` until the transaction ends.
pub async fn lock(tx: &Transaction<'_>, key: &str) -> Result<()> {
    db::exec(tx, "SELECT pg_advisory_xact_lock(hashtext($1)::int8)", &[&key]).await?;
    Ok(())
}

/// Put a model output into the form its data type is stored in. None if it has no value.
pub fn wrap(val: &Value, data_type: &str) -> Option<Value> {
    let number = |v: &Value| number(v).filter(|_| !v.is_string());
    match (data_type, val) {
        ("TIME_SERIES", Value::Array(_)) => Some(json!({"series": val})),
        ("CATEGORICAL", Value::String(_)) => Some(json!({"v": val})),
        ("BOOLEAN", Value::Bool(_)) => Some(json!({"v": val})),
        // A diagnosis arrives as {"present": bool}.
        ("BOOLEAN", Value::Object(o)) if !o.contains_key("v") && o.contains_key("present") => {
            Some(json!({"v": truthy(&o["present"])}))
        }
        (_, Value::Object(_)) => Some(val.clone()),
        _ => number(val).map(|v| json!({"v": v})),
    }
}

/// `id` as sent by a client, for a lookup by id or name.
pub async fn find_service(c: &impl GenericClient, id_or_name: &str) -> Result<Option<Uuid>> {
    let sql = "SELECT id FROM service WHERE id = $1 OR name = $2 ORDER BY id = $1 DESC LIMIT 1";
    let row = db::opt(c, sql, &[&uuid(id_or_name).ok(), &id_or_name]).await?;
    Ok(row.map(|r| r.get(0)))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn outputs_are_wrapped_by_data_type() {
        for (val, dt, want) in [
            (json!(5), "SCALAR", json!({"v": 5.0})),
            (json!(true), "SCALAR", json!({"v": 1.0})),
            (json!({"v": 5}), "SCALAR", json!({"v": 5})),
            (json!([1, 2]), "TIME_SERIES", json!({"series": [1, 2]})),
            (json!("LOW"), "CATEGORICAL", json!({"v": "LOW"})),
            (json!(false), "BOOLEAN", json!({"v": false})),
            (json!({"present": true, "p": 1}), "BOOLEAN", json!({"v": true})),
            (json!({"k1": 1}), "BUNDLE", json!({"k1": 1})),
        ] {
            assert_eq!(wrap(&val, dt), Some(want), "{val} as {dt}");
        }
        for (val, dt) in [(json!(null), "SCALAR"), (json!("x"), "SCALAR"), (json!([1]), "SCALAR")] {
            assert_eq!(wrap(&val, dt), None, "{val} as {dt}");
        }
    }

    #[test]
    fn readings_need_a_value() {
        let error = |e: Value| Reading::new("x", &e, None).err().unwrap().to_string();
        assert_eq!(error(json!({})), "'value'");
        assert!(error(json!({"value": "high"})).contains("high"));
        assert_eq!(Reading::new("x", &json!({"value": "5.5"}), None).unwrap().value, 5.5);
    }
}
