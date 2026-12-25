//! Timestamps in the exact text form Python's `datetime.isoformat()` produces, because
//! that text is part of the API and message contracts.

use chrono::{DateTime, FixedOffset, Local, NaiveDate, NaiveDateTime, NaiveTime, TimeZone, Utc};

pub type Ts = DateTime<Utc>;

/// Now, at the microsecond resolution Postgres and Python both use.
pub fn now() -> Ts {
    let t = Utc::now();
    DateTime::from_timestamp_micros(t.timestamp_micros()).unwrap_or(t)
}

pub fn clock() -> impl std::fmt::Display {
    Local::now().format("%H:%M:%S")
}

/// `2026-01-02T03:04:05+00:00`, with microseconds only when they are not zero.
pub fn iso(t: Ts) -> String {
    if t.timestamp_subsec_micros() == 0 {
        t.format("%Y-%m-%dT%H:%M:%S+00:00").to_string()
    } else {
        t.format("%Y-%m-%dT%H:%M:%S%.6f+00:00").to_string()
    }
}

pub fn iso_opt(t: Option<Ts>) -> serde_json::Value {
    t.map_or(serde_json::Value::Null, |t| iso(t).into())
}

/// Parse what `datetime.fromisoformat` accepts: date only, `T` or space separator, optional
/// seconds and fraction, optional offset or `Z`. No offset means UTC.
/// The error text is Python's, which callers surface to API clients.
pub fn parse_iso(s: &str) -> Result<Ts, String> {
    parse(s).ok_or_else(|| format!("Invalid isoformat string: '{s}'"))
}

fn parse(s: &str) -> Option<Ts> {
    if !s.is_ascii() || s.len() < 8 {
        return None;
    }
    let (date_len, date_fmt) = if s.as_bytes()[4] == b'-' { (10, "%Y-%m-%d") } else { (8, "%Y%m%d") };
    let date = NaiveDate::parse_from_str(s.get(..date_len)?, date_fmt).ok()?;
    let rest = &s[date_len..];
    if rest.is_empty() {
        return Some(Utc.from_utc_datetime(&date.and_time(NaiveTime::MIN)));
    }
    let rest = &rest[1..]; // any single separator character
    let (time, offset) = split_offset(rest)?;
    let time = time.replace(',', ".");
    let (hms, frac) = time.split_once('.').map_or((time.as_str(), None), |(a, b)| (a, Some(b)));
    let fmt = match (hms.len(), hms.contains(':')) {
        (8, true) => "%H:%M:%S",
        (5, true) => "%H:%M",
        (6, false) => "%H%M%S",
        (4, false) => "%H%M",
        (2, false) => return at(date, NaiveTime::from_hms_opt(hms.parse().ok()?, 0, 0)?, offset),
        _ => return None,
    };
    let mut t = NaiveTime::parse_from_str(hms, fmt).ok()?;
    if let Some(f) = frac {
        if f.is_empty() || !f.bytes().all(|b| b.is_ascii_digit()) {
            return None;
        }
        let micros: u32 = format!("{:0<6}", &f[..f.len().min(6)]).parse().ok()?;
        t += chrono::Duration::microseconds(micros.into());
    }
    at(date, t, offset)
}

fn at(d: NaiveDate, t: NaiveTime, offset: FixedOffset) -> Option<Ts> {
    let naive: NaiveDateTime = d.and_time(t);
    Some(offset.from_local_datetime(&naive).single()?.with_timezone(&Utc))
}

fn split_offset(s: &str) -> Option<(&str, FixedOffset)> {
    let utc = FixedOffset::east_opt(0)?;
    if let Some(t) = s.strip_suffix(['Z', 'z']) {
        return Some((t, utc));
    }
    let Some(i) = s.rfind(['+', '-']) else {
        return Some((s, utc));
    };
    let digits: String = s[i + 1..].chars().filter(|c| *c != ':').collect();
    if !matches!(digits.len(), 2 | 4 | 6) {
        return None;
    }
    let part = |a: usize| digits.get(a..a + 2).map_or(Some(0), |d| d.parse::<i32>().ok());
    let secs = part(0)? * 3600 + part(2)? * 60 + part(4)?;
    let sign = if s.as_bytes()[i] == b'-' { -1 } else { 1 };
    Some((&s[..i], FixedOffset::east_opt(sign * secs)?))
}

/// Milliseconds from `a` to `b`, rounded half to even like Python's `round()`.
pub fn ms_between(a: Ts, b: Ts) -> i64 {
    ((b - a).num_microseconds().unwrap_or(0) as f64 / 1000.0).round_ties_even() as i64
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn iso_matches_python() {
        for (input, out) in [
            ("2026-05-01T08:00:00+00:00", "2026-05-01T08:00:00+00:00"),
            ("2026-05-01T08:00:00Z", "2026-05-01T08:00:00+00:00"),
            ("2026-05-01 08:00", "2026-05-01T08:00:00+00:00"),
            ("2026-05-01", "2026-05-01T00:00:00+00:00"),
            ("20260501T080000", "2026-05-01T08:00:00+00:00"),
            ("2026-05-01T08:00:00.5+02:00", "2026-05-01T06:00:00.500000+00:00"),
            ("2026-05-01T08:00:00.123456789-0130", "2026-05-01T09:30:00.123456+00:00"),
        ] {
            assert_eq!(iso(parse_iso(input).unwrap()), out, "{input}");
        }
    }

    #[test]
    fn bad_timestamps_get_pythons_message() {
        for bad in ["yesterday", "", "2026-13-01", "2026-05-01T25:00", "2026-05-01T", "2026-05-01T08:00:00."] {
            assert_eq!(parse_iso(bad), Err(format!("Invalid isoformat string: '{bad}'")));
        }
    }
}
