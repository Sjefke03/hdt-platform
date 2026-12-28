//! Fitting a model's parameters to a person's measurements (`documentation/v4/executable-formats.md`
//! §3.5): the maximum of a normal likelihood, searched by Nelder-Mead from many starting points.
//!
//! The simplex follows Optim.jl's defaults (its initial simplex, the dimension-dependent
//! coefficients, its stopping rule), because the models this runs were fitted with that. The
//! starting points come from a seed the manifest declares, so the same measurements always give
//! the same parameters, whatever the number of threads.

use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::time::Instant;

use anyhow::{bail, Context, Result};
use serde_json::{Map, Value};

use crate::instance::{Instance, Method, Settings};
use crate::run::find;

/// What a candidate outside its bounds, or one the model cannot be integrated for, scores.
const REJECTED: f64 = 1e10;

/// One fitted number: a model target, or the size of the measurement noise.
struct Parameter {
    name: String,
    /// The model symbol it is written to; none for a noise level.
    target: Option<String>,
    min: f64,
    max: f64,
}

/// One measured series and the model readout it is compared with.
struct Observed {
    /// The column of the simulated course.
    column: usize,
    /// `(row in the simulated course, measured value)`.
    points: Vec<(usize, f64)>,
    /// Which fitted number is this series' noise level.
    noise: usize,
}

pub struct Fit {
    parameters: Vec<Parameter>,
    observed: Vec<Observed>,
    selections: Vec<String>,
    times: Vec<f64>,
    settings: Settings,
    starts: usize,
    seed: u64,
    max_iterations: usize,
    tolerance: f64,
}

fn text<'a>(entry: &'a Value, key: &str, what: &str) -> Result<&'a str> {
    entry.get(key).and_then(Value::as_str).with_context(|| format!("{what} needs a `{key}`"))
}

/// The two columns of a measured series, checked before any time is spent on fitting them.
fn series(inputs: &Value, name: &str) -> Result<Vec<(f64, f64)>> {
    let found = find(inputs, name).with_context(|| format!("the measurements '{name}' are absent"))?;
    let column = |key: &str| -> Result<Vec<f64>> {
        found
            .get(key)
            .and_then(Value::as_array)
            .with_context(|| format!("the measurements '{name}' need '{key}', a list"))?
            .iter()
            .map(|v| v.as_f64().with_context(|| format!("'{key}' of '{name}' holds {v}, not a number")))
            .collect()
    };
    let (times, values) = (column("timestamps_min")?, column("values")?);
    if times.len() != values.len() {
        bail!("the measurements '{name}' have {} times and {} values", times.len(), values.len());
    }
    if times.len() < 3 {
        bail!("the measurements '{name}' have {} points, and a fit needs at least 3", times.len());
    }
    Ok(times.into_iter().zip(values).collect())
}

impl Fit {
    /// Read the manifest's `fit` block against one person's measurements.
    pub fn read(spec: &Map<String, Value>, inputs: &Value, simulation: Settings) -> Result<Fit> {
        let list = |key: &str| spec.get(key).and_then(Value::as_array).cloned().unwrap_or_default();
        let number = |key: &str, fallback: f64| spec.get(key).and_then(Value::as_f64).unwrap_or(fallback);

        let mut parameters = Vec::new();
        for entry in list("parameters") {
            let name = text(&entry, "name", "a fitted parameter")?.to_owned();
            let bound = |key: &str| {
                entry.get(key).and_then(Value::as_f64).with_context(|| format!("fitted parameter '{name}' needs a `{key}`"))
            };
            let (min, max) = (bound("min")?, bound("max")?);
            if min >= max {
                bail!("fitted parameter '{name}': its minimum {min} is not below its maximum {max}");
            }
            let target = entry.get("target").and_then(Value::as_str).map(str::to_owned);
            parameters.push(Parameter { name, target, min, max });
        }

        let mut measured = Vec::new();
        for entry in list("observations") {
            let input = text(&entry, "input", "a fitted observation")?;
            let selection = text(&entry, "selection", "a fitted observation")?.to_owned();
            let noise = text(&entry, "noise", "a fitted observation")?;
            let noise = parameters
                .iter()
                .position(|p| p.name == noise && p.target.is_none())
                .with_context(|| format!("observation '{input}': '{noise}' is not a fitted noise level"))?;
            measured.push((selection, noise, series(inputs, input)?));
        }
        if parameters.is_empty() || measured.is_empty() {
            bail!("a fit needs at least one parameter and one observation");
        }

        let mut times: Vec<f64> = measured.iter().flat_map(|(_, _, s)| s.iter().map(|p| p.0)).collect();
        times.sort_by(f64::total_cmp);
        times.dedup();
        let (first, last) = (times[0], times[times.len() - 1]);
        if first < simulation.start || last > simulation.end {
            bail!(
                "the measurements run from {first} to {last} min, outside the {} to {} min this model simulates",
                simulation.start, simulation.end
            );
        }
        let row = |t: f64| times.iter().position(|x| *x == t).expect("every time is in the grid");
        let selections = measured.iter().map(|(s, _, _)| s.clone()).collect();
        let observed = measured
            .iter()
            .enumerate()
            .map(|(column, (_, noise, points))| Observed {
                column,
                points: points.iter().map(|(t, v)| (row(*t), *v)).collect(),
                noise: *noise,
            })
            .collect();

        Ok(Fit {
            parameters,
            observed,
            selections,
            settings: Settings {
                atol: number("absolute_tolerance", 1e-8),
                rtol: number("relative_tolerance", 1e-6),
                method: Method::Explicit,
                ..simulation
            },
            times,
            starts: number("starts", 100.0).max(1.0) as usize,
            seed: spec.get("seed").and_then(Value::as_u64).unwrap_or(0),
            max_iterations: number("max_iterations", 1000.0) as usize,
            tolerance: number("tolerance", 1e-8),
        })
    }

    /// Write a candidate into the model.
    pub fn apply(&self, instance: &mut Instance, theta: &[f64]) -> Result<()> {
        for (p, v) in self.parameters.iter().zip(theta) {
            if let Some(target) = &p.target {
                instance.set_value(target, *v).with_context(|| format!("setting '{target}'"))?;
            }
        }
        Ok(())
    }

    pub fn named(&self, theta: &[f64]) -> Vec<(String, f64)> {
        self.parameters.iter().map(|p| p.name.clone()).zip(theta.iter().copied()).collect()
    }

    /// The negative log-likelihood of the measurements, leaving out its constant.
    fn loss(&self, bound: &Instance, theta: &[f64]) -> f64 {
        if self.parameters.iter().zip(theta).any(|(p, v)| !(p.min..=p.max).contains(v)) {
            return REJECTED;
        }
        let mut instance = bound.clone();
        let course = self
            .apply(&mut instance, theta)
            .and_then(|()| instance.course(self.settings, &self.times, &[], &self.selections));
        let Ok(course) = course else { return REJECTED };
        let mut total = 0.0;
        for o in &self.observed {
            let sigma = theta[o.noise];
            let squares: f64 =
                o.points.iter().map(|(row, v)| (course.columns[o.column][*row] - v).powi(2)).sum();
            total += o.points.len() as f64 * sigma.ln() + squares / (2.0 * sigma * sigma);
        }
        if total.is_finite() { total } else { REJECTED }
    }

    /// Search from every starting point and keep the best: `(loss, parameters)`. `bound` is the
    /// model with this person's values in it. `budget_ms` stops a search that takes too long.
    pub fn run(&self, bound: &Instance, budget_ms: Option<f64>) -> Result<(f64, Vec<f64>)> {
        // A target the model does not have would otherwise look like a fit that never works.
        self.apply(&mut bound.clone(), &vec![1.0; self.parameters.len()])?;
        let guesses = self.guesses();
        let (next, late, started) = (AtomicUsize::new(0), AtomicBool::new(false), Instant::now());
        let search = || {
            let mut best: Option<(f64, usize, Vec<f64>)> = None;
            loop {
                let i = next.fetch_add(1, Ordering::Relaxed);
                let Some(guess) = guesses.get(i) else { return best };
                if budget_ms.is_some_and(|ms| started.elapsed().as_secs_f64() * 1e3 > ms) {
                    late.store(true, Ordering::Relaxed);
                    return best;
                }
                let (loss, theta) =
                    nelder_mead(&|x| self.loss(bound, x), guess, self.max_iterations, self.tolerance);
                // A tie goes to the first start, so the answer does not depend on the threads.
                if best.as_ref().is_none_or(|b| (loss, i) < (b.0, b.1)) {
                    best = Some((loss, i, theta));
                }
            }
        };
        let threads = std::thread::available_parallelism().map_or(1, usize::from).min(guesses.len());
        let found: Vec<_> = std::thread::scope(|scope| {
            let running: Vec<_> = (0..threads).map(|_| scope.spawn(search)).collect();
            running.into_iter().filter_map(|t| t.join().expect("a search does not panic")).collect()
        });
        if late.into_inner() {
            bail!("the fit did not finish within the declared max_wall_ms of {}", budget_ms.unwrap_or(0.0));
        }
        let best = found.into_iter().min_by(|a, b| (a.0, a.1).partial_cmp(&(b.0, b.1)).expect("a loss is a number"));
        match best {
            Some((loss, _, theta)) if loss < REJECTED => Ok((loss, theta)),
            _ => bail!("no starting point gave a model that could be compared with the measurements"),
        }
    }

    /// A Latin hypercube: every parameter's range is cut into as many strata as there are
    /// starts, and each stratum is used once.
    fn guesses(&self) -> Vec<Vec<f64>> {
        let (n, mut random) = (self.starts, Random(self.seed));
        let mut out = vec![Vec::with_capacity(self.parameters.len()); n];
        for p in &self.parameters {
            let mut strata: Vec<usize> = (0..n).collect();
            for i in (1..n).rev() {
                strata.swap(i, (random.next() * (i + 1) as f64) as usize);
            }
            for (guess, stratum) in out.iter_mut().zip(strata) {
                guess.push(p.min + (p.max - p.min) * (stratum as f64 + random.next()) / n as f64);
            }
        }
        out
    }
}

/// SplitMix64: a few lines, and the same numbers on every machine and in every version.
struct Random(u64);

impl Random {
    /// A number in `[0, 1)`.
    fn next(&mut self) -> f64 {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        ((z ^ (z >> 31)) >> 11) as f64 / (1u64 << 53) as f64
    }
}

/// Minimise `f` from `start` with Optim.jl's Nelder-Mead: `(value, argument)`.
fn nelder_mead(
    f: &dyn Fn(&[f64]) -> f64,
    start: &[f64],
    max_iterations: usize,
    tolerance: f64,
) -> (f64, Vec<f64>) {
    let n = start.len();
    let d = n as f64;
    let (reflect, expand, contract, shrink) = (1.0, 1.0 + 2.0 / d, 0.75 - 0.5 / d, 1.0 - 1.0 / d);

    // Kept sorted, best first.
    let mut simplex: Vec<(f64, Vec<f64>)> = Vec::with_capacity(n + 1);
    simplex.push((f(start), start.to_vec()));
    for i in 0..n {
        let mut x = start.to_vec();
        x[i] = 1.5 * x[i] + 0.025;
        simplex.push((f(&x), x));
    }
    let sort = |s: &mut Vec<(f64, Vec<f64>)>| s.sort_by(|a, b| a.0.total_cmp(&b.0));
    sort(&mut simplex);
    let centroid = |s: &[(f64, Vec<f64>)]| -> Vec<f64> {
        (0..n).map(|k| s[..n].iter().map(|(_, x)| x[k]).sum::<f64>() / d).collect()
    };

    for _ in 0..max_iterations {
        let mean = simplex.iter().map(|s| s.0).sum::<f64>() / (d + 1.0);
        let spread = (simplex.iter().map(|s| (s.0 - mean).powi(2)).sum::<f64>() / (d + 1.0)).sqrt();
        if spread <= tolerance {
            break;
        }
        let c = centroid(&simplex);
        // A point on the line from the worst corner through the centroid of the others.
        let along = |by: f64| {
            let x: Vec<f64> = c.iter().zip(&simplex[n].1).map(|(c, w)| c + by * (c - w)).collect();
            (f(&x), x)
        };
        let reflected = along(reflect);
        let replacement = if reflected.0 < simplex[0].0 {
            let expanded = along(expand);
            Some(if expanded.0 < reflected.0 { expanded } else { reflected })
        } else if reflected.0 < simplex[n - 1].0 {
            Some(reflected)
        } else if reflected.0 < simplex[n].0 {
            Some(along(contract)).filter(|x| x.0 < reflected.0)
        } else {
            Some(along(-contract)).filter(|x| x.0 < simplex[n].0)
        };
        match replacement {
            Some(point) => simplex[n] = point,
            None => {
                let best = simplex[0].1.clone();
                for corner in &mut simplex[1..] {
                    for (x, b) in corner.1.iter_mut().zip(&best) {
                        *x = b + shrink * (*x - b);
                    }
                    corner.0 = f(&corner.1);
                }
            }
        }
        sort(&mut simplex);
    }
    let c = centroid(&simplex);
    let at_centroid = f(&c);
    if at_centroid < simplex[0].0 { (at_centroid, c) } else { simplex.swap_remove(0) }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_simplex_finds_the_bottom_of_a_curved_valley() {
        let rosenbrock = |x: &[f64]| (1.0 - x[0]).powi(2) + 100.0 * (x[1] - x[0] * x[0]).powi(2);
        let (value, x) = nelder_mead(&rosenbrock, &[-1.2, 1.0], 1000, 1e-8);
        assert!(value < 1e-7 && (x[0] - 1.0).abs() < 1e-3 && (x[1] - 1.0).abs() < 1e-3, "{value} at {x:?}");
    }

    #[test]
    fn the_random_numbers_never_change() {
        let mut random = Random(0);
        // SplitMix64's published first output for seed 0, 0xE220A8397B1DCDAF, as a fraction.
        assert_eq!(random.next(), (0xE220_A839_7B1D_CDAF_u64 >> 11) as f64 / (1u64 << 53) as f64);
        assert!((0..1000).all(|_| (0.0..1.0).contains(&random.next())));
    }
}
