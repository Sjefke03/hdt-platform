//! VVUQ scoring: how well a predicted series matches the measured one, and which prediction
//! method matches best (the "tournament"). Pure functions, no I/O.
//!
//! A port of `code/shared/evaluator.py`. Sums run in the same order as there so results agree
//! to the last bit; `tests/evaluator_golden.rs` checks that against values Python produced.
//!
//! Rules worth knowing:
//! * No extrapolation: a measurement outside the predicted time range is dropped (lowering
//!   coverage), never scored as zero error.
//! * A method with fewer than `min_points` points is not ranked. Low coverage only warns.
//! * `Mode::Excursion` compares each side's deviation above its own resting floor;
//!   `Mode::Absolute` compares the raw curves.

use anyhow::{bail, Result};
use serde_json::{json, Value};

use crate::json::{round, Get};

const Z95: f64 = 1.959963984540054;
const BASAL_STEP_MIN: f64 = 15.0;
const BASAL_WINDOW_MIN: f64 = 240.0;
const BASAL_MAX_GAP_MIN: f64 = 45.0;
const FLOOR_PERCENT: f64 = 10.0;

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Mode {
    Absolute,
    Excursion,
}

impl Mode {
    /// Anything but "excursion" scores raw curves.
    pub fn parse(s: &str) -> Mode {
        if s == "excursion" { Mode::Excursion } else { Mode::Absolute }
    }
}

/// A time series on a minute clock, strictly increasing in time.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct Series {
    pub t: Vec<f64>,
    pub v: Vec<f64>,
    pub unit: String,
}

impl Series {
    /// Read `{timestamps_min, values, unit}`: pairs that are not numbers are dropped,
    /// duplicate timestamps (CGM sensors emit them) are averaged, the rest is sorted.
    pub fn from_json(s: &Value) -> Result<Series> {
        let (ts, vs) = (s.arr("timestamps_min"), s.arr("values"));
        if ts.len() != vs.len() {
            bail!("series length mismatch: {} timestamps vs {} values", ts.len(), vs.len());
        }
        let pairs = ts.iter().zip(vs).filter_map(|(t, v)| Some((number(t)?, number(v)?))).collect();
        Ok(Series::from_pairs(pairs, s.val("unit").and_then(Value::as_str).unwrap_or("")))
    }

    pub fn from_pairs(mut pairs: Vec<(f64, f64)>, unit: &str) -> Series {
        pairs.retain(|(t, v)| t.is_finite() && v.is_finite());
        pairs.sort_by(|a, b| a.0.total_cmp(&b.0));
        let mut out = Series { unit: unit.to_owned(), ..Default::default() };
        for same_time in pairs.chunk_by(|a, b| a.0 == b.0) {
            let sum: f64 = same_time.iter().fold(0.0, |s, p| s + p.1);
            out.t.push(same_time[0].0);
            out.v.push(sum / same_time.len() as f64);
        }
        out
    }

    fn span(&self) -> (f64, f64) {
        match (self.t.first(), self.t.last()) {
            (Some(a), Some(b)) => (*a, *b),
            _ => (0.0, 0.0),
        }
    }

    /// Linear interpolation at `t`; None outside the series. The flag says whether the value
    /// was interpolated rather than read off a sample.
    fn at(&self, t: f64) -> Option<(f64, bool)> {
        let n = self.t.len();
        if n == 0 {
            return None;
        }
        let (lo, hi) = (self.t[0], self.t[n - 1]);
        if n == 1 {
            return ((t - lo).abs() <= 1e-6).then_some((self.v[0], false));
        }
        if t < lo - 1e-12 || t > hi + 1e-12 {
            return None;
        }
        if t <= lo {
            return Some((self.v[0], (t - lo).abs() > 1e-6));
        }
        if t >= hi {
            return Some((self.v[n - 1], (t - hi).abs() > 1e-6));
        }
        let j = self.t.partition_point(|x| *x <= t);
        let (t0, t1, v0, v1) = (self.t[j - 1], self.t[j], self.v[j - 1], self.v[j]);
        if (t - t0).abs() <= 1e-6 {
            return Some((v0, false));
        }
        if (t - t1).abs() <= 1e-6 {
            return Some((v1, false));
        }
        let frac = if t1 - t0 > 1e-9 { (t - t0) / (t1 - t0) } else { 0.0 };
        Some((v0 + frac * (v1 - v0), true))
    }
}

/// `float(x)` for JSON values: numbers, numeric strings and booleans.
fn number(v: &Value) -> Option<f64> {
    match v {
        Value::Number(n) => n.as_f64(),
        Value::String(s) => s.trim().parse().ok(),
        Value::Bool(b) => Some((*b).into()),
        _ => None,
    }
}

fn median(sorted: &[f64]) -> f64 {
    let (n, mid) = (sorted.len(), sorted.len() / 2);
    match n {
        0 => 0.0,
        _ if n % 2 == 1 => sorted[mid],
        _ => (sorted[mid - 1] + sorted[mid]) / 2.0,
    }
}

fn percentile(sorted: &[f64], pct: f64) -> f64 {
    let Some(last) = sorted.len().checked_sub(1) else { return 0.0 };
    let k = last as f64 * (pct / 100.0);
    let (f, c) = (k.floor(), k.ceil());
    if f == c {
        return sorted[k as usize];
    }
    sorted[f as usize] * (c - k) + sorted[c as usize] * (k - f)
}

/// The platform's one definition of "basal": the median of the lowest 10% of readings, so
/// neither a lone sensor dropout nor the exact cut decides it. None for an empty series.
pub fn resting_floor(s: &Series) -> Option<f64> {
    if s.v.is_empty() {
        return None;
    }
    let mut sorted = s.v.clone();
    sorted.sort_by(f64::total_cmp);
    let k = ((sorted.len() as f64 * FLOOR_PERCENT / 100.0).round_ties_even() as usize).max(1);
    Some(median(&sorted[..k]))
}

/// The resting floor as a flat series on a 15-minute grid, with holes where no reading is
/// within 45 minutes.
fn basal(s: &Series) -> Series {
    let Some(level) = resting_floor(s) else { return Series::default() };
    let mut out = Series { unit: s.unit.clone(), ..Default::default() };
    let (mut t, end) = s.span();
    while t <= end + 1e-9 {
        let j = s.t.partition_point(|x| *x < t);
        let after = s.t.get(j).map_or(f64::INFINITY, |x| (x - t).abs());
        let before = if j > 0 { (t - s.t[j - 1]).abs() } else { f64::INFINITY };
        if after.min(before) <= BASAL_MAX_GAP_MIN.min(BASAL_WINDOW_MIN / 2.0) {
            out.t.push(t);
            out.v.push(level);
        }
        t += BASAL_STEP_MIN;
    }
    out
}

/// One measurement next to the prediction for the same moment.
#[derive(Debug, Clone, PartialEq)]
pub struct Point {
    pub t_min: f64,
    pub measured: f64,
    pub predicted: f64,
    /// predicted - measured
    pub residual: f64,
    /// The same, each side relative to its own resting floor (excursion mode only).
    pub residual_excursion: Option<f64>,
    pub interpolated: bool,
}

impl Point {
    fn error(&self) -> f64 {
        self.residual_excursion.unwrap_or(self.residual)
    }
}

pub fn align(measured: &Series, predicted: &Series, mode: Mode) -> Vec<Point> {
    align_in(measured, predicted, mode, measured.span(), None)
}

fn align_in(
    measured: &Series,
    predicted: &Series,
    mode: Mode,
    (start, end): (f64, f64),
    measured_basal: Option<&Series>,
) -> Vec<Point> {
    let basals = (mode == Mode::Excursion)
        .then(|| (measured_basal.cloned().unwrap_or_else(|| basal(measured)), basal(predicted)));
    let mut out = Vec::with_capacity(measured.t.len());
    for (&t, &m) in measured.t.iter().zip(&measured.v) {
        if t < start - 1e-9 || t > end + 1e-9 {
            continue;
        }
        let Some((p, interpolated)) = predicted.at(t) else { continue };
        let residual_excursion = match &basals {
            None => None,
            Some((mb, pb)) => match (mb.at(t), pb.at(t)) {
                (Some((mb, _)), Some((pb, _))) => Some((p - pb) - (m - mb)),
                _ => continue,
            },
        };
        out.push(Point { t_min: t, measured: m, predicted: p, residual: p - m, residual_excursion, interpolated });
    }
    out
}

#[derive(Debug, Clone, PartialEq)]
pub struct Score {
    pub method: String,
    pub mode: Mode,
    pub n_points: usize,
    pub coverage_min: f64,
    pub coverage_ratio: f64,
    pub rmse: f64,
    pub mae: f64,
    /// Mean absolute relative difference, always on raw values.
    pub mard_pct: f64,
    pub bias: f64,
    pub residual_sd: f64,
    /// 95% half-width after removing the bias.
    pub margin_of_error: f64,
    pub p90_abs_error: f64,
    /// Enough points to be ranked.
    pub sufficient: bool,
    /// Warning only.
    pub low_coverage: bool,
    pub window: (f64, f64),
}

impl Score {
    /// The rounded form that is stored and sent to clients.
    pub fn to_json(&self) -> Value {
        json!({
            "method": self.method,
            "mode": if self.mode == Mode::Excursion { "excursion" } else { "absolute" },
            "n_points": self.n_points,
            "coverage_min": round(self.coverage_min, 3),
            "coverage_ratio": round(self.coverage_ratio, 4),
            "rmse": round(self.rmse, 4),
            "mae": round(self.mae, 4),
            "mard_pct": round(self.mard_pct, 3),
            "bias": round(self.bias, 4),
            "residual_sd": round(self.residual_sd, 4),
            "margin_of_error": round(self.margin_of_error, 4),
            "p90_abs_error": round(self.p90_abs_error, 4),
            "sufficient": self.sufficient,
            "low_coverage": self.low_coverage,
            "window_start_min": self.window.0,
            "window_end_min": self.window.1,
        })
    }
}

/// Score one method over the whole measured span.
pub fn score(measured: &Series, predicted: &Series, method: &str, mode: Mode, min_points: usize) -> Score {
    score_with(measured, predicted, method, mode, min_points, None)
}

fn score_with(
    measured: &Series,
    predicted: &Series,
    method: &str,
    mode: Mode,
    min_points: usize,
    measured_basal: Option<&Series>,
) -> Score {
    let window = measured.span();
    let points = align_in(measured, predicted, mode, window, measured_basal);
    let n = points.len();
    let mut s = Score {
        method: method.to_owned(),
        mode,
        n_points: n,
        coverage_min: if n >= 2 { points[n - 1].t_min - points[0].t_min } else { 0.0 },
        coverage_ratio: if measured.t.is_empty() { 0.0 } else { n as f64 / measured.t.len() as f64 },
        rmse: 0.0,
        mae: 0.0,
        mard_pct: 0.0,
        bias: 0.0,
        residual_sd: 0.0,
        margin_of_error: 0.0,
        p90_abs_error: 0.0,
        sufficient: n >= min_points,
        low_coverage: false,
        window,
    };
    s.low_coverage = s.coverage_ratio < 0.5;
    if n == 0 {
        return s;
    }
    let count = n as f64;
    let sum = |it: &mut dyn Iterator<Item = f64>| it.fold(0.0, |a, b| a + b);
    let errors: Vec<f64> = points.iter().map(Point::error).collect();
    let mut magnitudes: Vec<f64> = errors.iter().map(|e| e.abs()).collect();
    magnitudes.sort_by(f64::total_cmp);
    s.bias = sum(&mut errors.iter().copied()) / count;
    s.rmse = (sum(&mut errors.iter().map(|e| e * e)) / count).sqrt();
    s.mae = sum(&mut magnitudes.iter().copied()) / count;
    s.residual_sd = (sum(&mut errors.iter().map(|e| (e - s.bias) * (e - s.bias))) / count).sqrt();
    s.margin_of_error = Z95 * s.residual_sd;
    s.p90_abs_error = percentile(&magnitudes, 90.0);
    let relative: Vec<f64> =
        points.iter().filter(|p| p.measured > 1e-9).map(|p| p.residual.abs() / p.measured).collect();
    if !relative.is_empty() {
        s.mard_pct = 100.0 * (sum(&mut relative.iter().copied()) / relative.len() as f64);
    }
    s
}

/// Rank methods by RMSE on identical ground. The unranked ones (too few points) come last,
/// with rank None.
pub fn rank(
    predicted: &[(String, Series)],
    measured: &Series,
    mode: Mode,
    min_points: usize,
) -> Vec<(Option<i32>, Score)> {
    let shared_basal = (mode == Mode::Excursion).then(|| basal(measured));
    let (mut ranked, mut rest): (Vec<Score>, Vec<Score>) = predicted
        .iter()
        .map(|(name, s)| score_with(measured, s, name, mode, min_points, shared_basal.as_ref()))
        .partition(|s| s.sufficient);
    ranked.sort_by(|a, b| {
        a.rmse
            .total_cmp(&b.rmse)
            .then(a.mae.total_cmp(&b.mae))
            .then(a.p90_abs_error.total_cmp(&b.p90_abs_error))
            .then(a.bias.abs().total_cmp(&b.bias.abs()))
            .then(b.coverage_ratio.total_cmp(&a.coverage_ratio))
            .then_with(|| a.method.cmp(&b.method))
    });
    rest.sort_by(|a, b| a.method.cmp(&b.method));
    let ranked = ranked.into_iter().zip(1..).map(|(s, i)| (Some(i), s));
    ranked.chain(rest.into_iter().map(|s| (None, s))).collect()
}
