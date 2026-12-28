//! A model put to work: the value vector, the initial values a caller may override, and
//! the integration.
//!
//! An instance is cheap to re-initialise, which is the whole reason this engine exists:
//! writing a new body weight and re-running the initial assignments is an arithmetic pass
//! over the compiled plan, so a per-patient twin pays microseconds where libroadrunner pays
//! a model regeneration.

use std::cell::RefCell;
use std::sync::Arc;

use anyhow::{bail, Context, Result};
use diffsol::{
    DenseMatrix, FaerSparseLU, FaerSparseMat, NalgebraMat, OdeBuilder, OdeSolverMethod,
    OdeSolverProblem,
};

use crate::math::Expr;
use crate::model::{compile, Model, Selection, Step};
use crate::parse;

// A PBPK model's Jacobian is sparse: a species appears in a handful of the model's hundreds
// of reactions. Letting the solver find that pattern and colour the columns is what keeps
// the Newton iteration from costing one right-hand side per state variable.
type M = FaerSparseMat<f64>;
type LS = FaerSparseLU<f64>;

/// Which integrator runs.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Method {
    /// Implicit, variable order (BDF): what a stiff model needs, and right for any other.
    Implicit,
    /// Explicit Runge-Kutta (Tsitouras 5/4): far cheaper for a small model that is not stiff,
    /// which is what a fit runs many thousands of times.
    Explicit,
}

/// How the integration is run; the defaults are roadrunner's CVODE defaults.
#[derive(Clone, Copy, Debug)]
pub struct Settings {
    pub start: f64,
    pub end: f64,
    /// Number of output points, the start included.
    pub points: usize,
    pub atol: f64,
    pub rtol: f64,
    pub method: Method,
}

impl Default for Settings {
    fn default() -> Self {
        Settings { start: 0.0, end: 1.0, points: 101, atol: 1e-12, rtol: 1e-6, method: Method::Implicit }
    }
}

/// The integrated result: the output grid, and one column per requested selection.
#[derive(Clone, Debug)]
pub struct TimeCourse {
    pub times: Vec<f64>,
    pub columns: Vec<Vec<f64>>,
}

#[derive(Clone)]
pub struct Instance {
    model: Arc<Model>,
    /// The initial value of every slot, as declared or as overridden by a caller.
    inits: Vec<Option<f64>>,
    vals: Vec<f64>,
    time: f64,
}

impl Instance {
    pub fn new(xml: &str) -> Result<Instance> {
        let document = parse::parse(xml)?;
        Instance::from_model(Arc::new(compile(&document)?))
    }

    pub fn from_model(model: Arc<Model>) -> Result<Instance> {
        let mut instance = Instance {
            inits: model.declared.clone(),
            vals: vec![0.0; model.slots.len()],
            time: 0.0,
            model,
        };
        instance.reset()?;
        Ok(instance)
    }

    pub fn model(&self) -> &Arc<Model> {
        &self.model
    }

    fn slot(&self, id: &str) -> Result<usize> {
        self.model
            .index
            .get(id)
            .copied()
            .ok_or_else(|| anyhow::anyhow!("'{id}' is not defined in this model"))
    }

    /// The initial value of a symbol: what the document declares, or what was written here.
    /// For a species declared as a concentration this is a concentration, as in roadrunner.
    pub fn init(&self, id: &str) -> Result<f64> {
        let slot = self.slot(id)?;
        self.inits[slot].ok_or_else(|| {
            anyhow::anyhow!(
                "'{id}' has no initial value of its own (it is computed by a rule), so it \
                 cannot be set as one"
            )
        })
    }

    /// The value the document itself declares for a symbol, whatever was written since.
    pub fn declared(&self, id: &str) -> Result<f64> {
        let slot = self.slot(id)?;
        self.model.declared[slot]
            .ok_or_else(|| anyhow::anyhow!("'{id}' has no initial value of its own"))
    }

    /// Write an initial value. Nothing changes until [`Instance::reset`] runs the plan again.
    pub fn set_init(&mut self, id: &str, value: f64) -> Result<()> {
        let slot = self.slot(id)?;
        if self.inits[slot].is_none() {
            bail!(
                "'{id}' has no initial value of its own (it is computed by a rule), so it \
                 cannot be set as one"
            );
        }
        self.inits[slot] = Some(value);
        Ok(())
    }

    /// Write a current value: it holds until a rule or the integration overwrites it.
    pub fn set_value(&mut self, id: &str, value: f64) -> Result<()> {
        let slot = self.slot(id)?;
        let s = &self.model.slots[slot];
        if self.model.rule_targets.contains(&slot) {
            bail!("'{id}' is computed by an assignment rule, so writing it would be undone");
        }
        // A species named in concentration is written in concentration.
        self.vals[slot] = match (s.kind, s.substance_units_only, s.compartment) {
            (crate::model::Kind::Species, false, Some(c)) => value * self.vals[c],
            _ => value,
        };
        Ok(())
    }

    /// Put the model back in its initial state, with the initial values as they stand.
    pub fn reset(&mut self) -> Result<()> {
        self.time = 0.0;
        let model = self.model.clone();
        for step in &model.init_plan {
            let value = match step {
                Step::Declared { slot, .. } => self.inits[*slot].unwrap_or(0.0),
                Step::Eval { expr, .. } => expr.eval(&self.vals, 0.0),
            };
            let (slot, scale) = match step {
                Step::Declared { slot, scale } | Step::Eval { slot, scale, .. } => (*slot, *scale),
            };
            self.vals[slot] = match scale {
                Some(c) => value * self.vals[c],
                None => value,
            };
        }
        Ok(())
    }

    /// Read one selection in the model's current state.
    pub fn value(&self, selection: &str) -> Result<f64> {
        Ok(match self.model.selection(selection)? {
            Selection::Time => self.time,
            Selection::Value(slot) => self.vals[slot],
            Selection::Concentration { slot, compartment } => self.vals[slot] / self.vals[compartment],
        })
    }

    /// Integrate and read the selections on an evenly spaced grid.
    pub fn simulate(&mut self, settings: Settings, selections: &[String]) -> Result<TimeCourse> {
        if settings.end < settings.start {
            bail!("the simulation ends ({}) before it starts ({})", settings.end, settings.start);
        }
        if settings.points < 2 {
            bail!("a time course needs at least two output points");
        }
        let times: Vec<f64> = (0..settings.points)
            .map(|i| {
                settings.start
                    + (settings.end - settings.start) * i as f64 / (settings.points - 1) as f64
            })
            .collect();
        self.course(settings, &times, &[], selections)
    }

    /// Integrate from `settings.start` and read the selections at `times`, which ascend. The
    /// integration ends at the last of them; `settings.end` and `settings.points` are not used.
    /// It starts afresh at every one of `stops`: the moments the equations change abruptly,
    /// such as a meal, which an adaptive step would otherwise run past.
    pub fn course(
        &mut self,
        settings: Settings,
        times: &[f64],
        stops: &[f64],
        selections: &[String],
    ) -> Result<TimeCourse> {
        if times.is_empty() || times[0] < settings.start || times.windows(2).any(|w| w[1] <= w[0]) {
            bail!("the output times have to ascend from the start of the simulation");
        }
        // The rules and fluxes are settled once here, after the caller's writes: a body
        // weight written as a current value has to reach the organ volumes computed from it,
        // exactly as it does in a runner that re-evaluates every rule at every step.
        let model = self.model.clone();
        apply(&model.settle, &mut self.vals, settings.start);
        self.time = settings.start;

        let picks = selections
            .iter()
            .map(|s| self.model.selection(s))
            .collect::<Result<Vec<_>>>()?;

        let state = self.integrate(settings, times, stops)?;

        // The selections are read the way roadrunner reads them: the assignment rules are
        // evaluated again at each output point, since most readouts are rule variables.
        let mut columns = vec![Vec::with_capacity(times.len()); picks.len()];
        let mut vals = self.vals.clone();
        for (i, &t) in times.iter().enumerate() {
            for (k, sv) in self.model.state.iter().enumerate() {
                vals[sv.slot] = state[k][i];
            }
            apply(&self.model.dynamic, &mut vals, t);
            for (c, pick) in picks.iter().enumerate() {
                columns[c].push(match *pick {
                    Selection::Time => t,
                    Selection::Value(slot) => vals[slot],
                    Selection::Concentration { slot, compartment } => {
                        vals[slot] / vals[compartment]
                    }
                });
            }
        }
        // The model is left at the end of the window, as roadrunner leaves it.
        self.vals = vals;
        self.time = *times.last().expect("at least one point");
        Ok(TimeCourse { times: times.to_vec(), columns })
    }

    /// Run the integrator and return each state variable's values on the grid.
    fn integrate(&self, settings: Settings, times: &[f64], stops: &[f64]) -> Result<Vec<Vec<f64>>> {
        let n = self.model.state.len();
        if n == 0 {
            // Nothing to integrate: every variable is algebraic. The grid is still produced,
            // so an output or an expression over it behaves as it does for any other model.
            return Ok(Vec::new());
        }
        // The value vector as the binding left it. The equations start from this on every
        // call, so nothing a previous call wrote can leak into the next one.
        let base: Arc<Vec<f64>> = Arc::new(self.vals.clone());
        let mut y: Vec<f64> = self.model.state.iter().map(|sv| self.vals[sv.slot]).collect();

        let last = times[times.len() - 1];
        let mut ends: Vec<f64> =
            stops.iter().copied().filter(|t| *t > settings.start && *t < last).chain([last]).collect();
        ends.sort_by(f64::total_cmp);
        ends.dedup();

        let mut out = vec![Vec::with_capacity(times.len()); n];
        let mut from = settings.start;
        let mut next = 0;
        if times[0] == from {
            out.iter_mut().zip(&y).for_each(|(row, v)| row.push(*v));
            next = 1;
        }
        for to in ends {
            if to <= from {
                continue;
            }
            let upto = next + times[next..].iter().take_while(|t| **t <= to).count();
            // The end of a stretch is where the next one starts, so it is always solved for.
            let mut grid = times[next..upto].to_vec();
            if grid.last() != Some(&to) {
                grid.push(to);
            }
            let columns = self.stretch(settings, &base, &y, from, &grid)?;
            for (i, column) in columns.iter().enumerate() {
                out[i].extend_from_slice(&column[..upto - next]);
                y[i] = column[column.len() - 1];
            }
            (from, next) = (to, upto);
        }
        Ok(out)
    }

    /// One uninterrupted integration from `y0` at `from`, read at `times`.
    fn stretch(
        &self,
        settings: Settings,
        base: &Arc<Vec<f64>>,
        y0: &[f64],
        from: f64,
        times: &[f64],
    ) -> Result<Vec<Vec<f64>>> {
        let model = &self.model;
        let (n, y0) = (y0.len(), y0.to_vec());

        let equations = {
            let (model, base) = (model.clone(), base.clone());
            move |y: &[f64], _p: &[f64], t: f64, dy: &mut [f64]| {
                thread_local! {
                    static SCRATCH: RefCell<Vec<f64>> = const { RefCell::new(Vec::new()) };
                }
                SCRATCH.with(|scratch| {
                    let mut vals = scratch.borrow_mut();
                    vals.resize(base.len(), 0.0);
                    vals.copy_from_slice(&base);
                    rhs(&model, &mut vals, y, t, dy);
                });
            }
        };
        let not_built = |e| anyhow::anyhow!("the equations could not be set up: {e}");
        let not_started = |e| anyhow::anyhow!("the solver could not be started: {e}");
        let failed = |e| anyhow::anyhow!("the integration failed: {e}");
        if settings.method == Method::Explicit {
            let problem = OdeBuilder::<NalgebraMat<f64>>::new()
                .t0(from)
                .rtol(settings.rtol)
                .atol([settings.atol])
                .rhs(equations)
                .init(move |_p, _t, y| y.copy_from_slice(&y0), n)
                .build()
                .map_err(not_built)?;
            let mut solver = problem.tsit45().map_err(not_started)?;
            let (dense, _) = solver.solve_dense(times).map_err(failed)?;
            return Ok((0..n).map(|i| (0..times.len()).map(|j| dense.get_index(i, j)).collect()).collect());
        }
        let jacobian = {
            let (model, base) = (model.clone(), base.clone());
            move |x: &[f64], _p: &[f64], t: f64, v: &[f64], out: &mut [f64]| {
                // The action of the Jacobian by a one-sided difference, as CVODE's own dense
                // Jacobian is built: `eps` is scaled by the state so that it is a real
                // perturbation whatever the units of the variables are.
                thread_local! {
                    #[allow(clippy::type_complexity)]
                    static WORK: RefCell<(Vec<f64>, Vec<f64>, Vec<f64>, Vec<f64>, f64)> =
                        const { RefCell::new((Vec::new(), Vec::new(), Vec::new(), Vec::new(), f64::NAN)) };
                }
                WORK.with(|work| {
                    let (vals, shifted, f0, at, at_t) = &mut *work.borrow_mut();
                    vals.resize(base.len(), 0.0);
                    shifted.resize(x.len(), 0.0);
                    f0.resize(x.len(), 0.0);

                    // A Jacobian is built column by column at one point, so the unperturbed
                    // right-hand side is computed once and reused for the whole matrix.
                    if at.as_slice() != x || *at_t != t {
                        vals.copy_from_slice(&base);
                        rhs(&model, vals, x, t, f0);
                        at.clear();
                        at.extend_from_slice(x);
                        *at_t = t;
                    }

                    let scale = x.iter().fold(1.0f64, |m, v| m.max(v.abs()));
                    // The solver probes the Jacobian's structure by pushing a NaN through one
                    // direction and seeing which derivatives become NaN, so a NaN here is not
                    // a degenerate direction to shortcut: it has to reach the difference.
                    let probing = v.iter().any(|v| v.is_nan());
                    let norm = if probing {
                        1.0
                    } else {
                        v.iter().fold(0.0f64, |m, v| m.max(v.abs()))
                    };
                    if norm == 0.0 {
                        out.fill(0.0);
                        return;
                    }
                    let eps = f64::EPSILON.sqrt() * scale / norm;
                    for i in 0..x.len() {
                        shifted[i] = x[i] + eps * v[i];
                    }
                    vals.copy_from_slice(&base);
                    rhs(&model, vals, shifted, t, out);
                    for i in 0..out.len() {
                        out[i] = (out[i] - f0[i]) / eps;
                    }
                });
            }
        };

        let problem: OdeSolverProblem<_> = OdeBuilder::<M>::new()
            .t0(from)
            .rtol(settings.rtol)
            .atol([settings.atol])
            .use_coloring(true)
            .rhs_implicit(equations, jacobian)
            .init(move |_p, _t, y| y.copy_from_slice(&y0), n)
            .build()
            .map_err(not_built)?;
        let mut solver = problem.bdf::<LS>().map_err(not_started)?;
        let (dense, _) = solver.solve_dense(times).map_err(failed)?;
        Ok((0..n).map(|i| (0..times.len()).map(|j| dense.get_index(i, j)).collect()).collect())
    }

    /// Solve for the steady state by integrating until the state stops moving. roadrunner
    /// solves it with Newton's method; the state a long integration settles on is the same
    /// one, and it does not need a second solver that can fail on its own.
    pub fn steady_state(&mut self, settings: Settings) -> Result<()> {
        let mut settings = settings;
        let selections: Vec<String> = Vec::new();
        let mut window = (settings.end - settings.start).max(1.0);
        for _ in 0..12 {
            let before: Vec<f64> = self.model.state.iter().map(|sv| self.vals[sv.slot]).collect();
            settings.start = self.time;
            settings.end = self.time + window;
            settings.points = 2;
            self.simulate(settings, &selections)?;
            let after: Vec<f64> = self.model.state.iter().map(|sv| self.vals[sv.slot]).collect();
            let moved = before
                .iter()
                .zip(&after)
                .map(|(a, b)| (a - b).abs() / (1e-12 + a.abs().max(b.abs())))
                .fold(0.0f64, f64::max);
            if moved < 1e-9 {
                return Ok(());
            }
            window *= 4.0;
        }
        bail!("the model did not settle to a steady state")
    }

    /// The current value vector, for the tests and the audit path.
    pub fn values(&self) -> &[f64] {
        &self.vals
    }
}

/// Run a list of steps, in the order the compiler put them in.
fn apply(steps: &[Step], vals: &mut [f64], t: f64) {
    for rule in steps {
        if let Step::Eval { slot, expr, scale } = rule {
            let value = expr.eval(vals, t);
            vals[*slot] = match scale {
                Some(c) => value * vals[*c],
                None => value,
            };
        }
    }
}

/// The right-hand side: scatter the state, re-evaluate the rules, then the fluxes.
fn rhs(model: &Model, vals: &mut [f64], y: &[f64], t: f64, dy: &mut [f64]) {
    for (i, sv) in model.state.iter().enumerate() {
        vals[sv.slot] = y[i];
    }
    apply(&model.dynamic, vals, t);
    dy.fill(0.0);
    for reaction in &model.reactions {
        let flux = vals[reaction.slot];
        for &(state, coefficient) in &reaction.targets {
            dy[state] += coefficient * flux;
        }
        for &(state, factor, coefficient) in &reaction.scaled {
            dy[state] += coefficient * flux * vals[factor];
        }
    }
    for (i, sv) in model.state.iter().enumerate() {
        if let Some(rate) = &sv.rate {
            let value = rate.eval(vals, t);
            dy[i] = match sv.rate_scale {
                Some(c) => value * vals[c],
                None => value,
            };
        }
    }
}

/// Compile a document once; cloning the result is cheap and sharing it is safe.
pub fn load(xml: &str) -> Result<Arc<Model>> {
    let document = parse::parse(xml).context("reading the model document")?;
    Ok(Arc::new(compile(&document)?))
}

/// Expressions are evaluated nowhere else, so this keeps `Expr` out of the public surface.
pub fn evaluate(expr: &Expr, vals: &[f64], t: f64) -> f64 {
    expr.eval(vals, t)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// dS/dt = -k·S with S(0) = 2, k = 0.5: a case with a known answer, so a change in the
    /// engine that breaks the maths fails here rather than only against the fixtures.
    const DECAY: &str = r#"<?xml version="1.0"?>
      <sbml xmlns="http://www.sbml.org/sbml/level3/version2/core" level="3" version="2">
        <model id="decay">
          <listOfCompartments><compartment id="V" size="1" constant="true"/></listOfCompartments>
          <listOfSpecies>
            <species id="S" compartment="V" initialConcentration="2" hasOnlySubstanceUnits="false"
                     boundaryCondition="false" constant="false"/>
          </listOfSpecies>
          <listOfParameters><parameter id="k" value="0.5" constant="true"/></listOfParameters>
          <listOfReactions>
            <reaction id="r" reversible="false">
              <listOfReactants><speciesReference species="S" stoichiometry="1" constant="true"/></listOfReactants>
              <kineticLaw><math xmlns="http://www.w3.org/1998/Math/MathML">
                <apply><times/><ci>k</ci><ci>S</ci><ci>V</ci></apply></math></kineticLaw>
            </reaction>
          </listOfReactions>
        </model>
      </sbml>"#;

    #[test]
    fn integrates_a_decay_to_its_analytic_solution() {
        let mut m = Instance::new(DECAY).unwrap();
        let s = Settings { start: 0.0, end: 4.0, points: 5, atol: 1e-12, rtol: 1e-10, ..Settings::default() };
        for (method, stops) in [(Method::Implicit, vec![]), (Method::Explicit, vec![]), (Method::Implicit, vec![0.5, 2.0])] {
            m.reset().unwrap();
            let course = m
                .course(Settings { method, ..s }, &[0.0, 1.0, 2.0, 3.0, 4.0], &stops, &["[S]".to_owned()])
                .unwrap();
            assert_eq!(course.columns[0].len(), 5);
            for (t, v) in course.times.iter().zip(&course.columns[0]) {
                let exact = 2.0 * (-0.5 * t).exp();
                assert!((v - exact).abs() < 1e-7, "{method:?} {stops:?} at t={t}: {v} != {exact}");
            }
        }
    }

    /// Nothing happens for 1,000 minutes, then something short does: a solver whose steps have
    /// grown runs past it, unless it is told to stop there.
    #[test]
    fn a_stop_keeps_a_short_event_from_being_missed() {
        let quiet = DECAY.replace(
            "<ci>k</ci><ci>S</ci><ci>V</ci>",
            r#"<piecewise>
                 <piece><cn>1</cn><apply><and/>
                   <apply><gt/><csymbol definitionURL="http://www.sbml.org/sbml/symbols/time">t</csymbol><cn>1000</cn></apply>
                   <apply><lt/><csymbol definitionURL="http://www.sbml.org/sbml/symbols/time">t</csymbol><cn>1001</cn></apply>
                 </apply></piece><otherwise><cn>0</cn></otherwise></piecewise>"#,
        );
        for method in [Method::Implicit, Method::Explicit] {
            let end = |stops: &[f64]| {
                let mut m = Instance::new(&quiet).unwrap();
                let s = Settings { method, ..Settings::default() };
                m.course(s, &[2000.0], stops, &["[S]".to_owned()]).unwrap().columns[0][0]
            };
            assert_eq!(end(&[]), 2.0, "{method:?} is expected to miss it");
            assert!((end(&[1000.0]) - 1.0).abs() < 1e-3, "{method:?}: {}", end(&[1000.0]));
        }
    }

    #[test]
    fn an_initial_value_write_is_cheap_and_takes_effect() {
        let mut m = Instance::new(DECAY).unwrap();
        assert_eq!(m.init("S").unwrap(), 2.0);
        m.set_init("S", 5.0).unwrap();
        m.reset().unwrap();
        assert_eq!(m.value("[S]").unwrap(), 5.0);
        // And the plan can run again without the first write leaking back.
        m.set_init("S", 1.0).unwrap();
        m.reset().unwrap();
        assert_eq!(m.value("[S]").unwrap(), 1.0);
    }

    #[test]
    fn a_rule_variable_cannot_be_written() {
        let with_rule = DECAY.replace(
            "<listOfReactions>",
            r#"<listOfRules><assignmentRule variable="k">
                 <math xmlns="http://www.w3.org/1998/Math/MathML"><cn>2</cn></math>
               </assignmentRule></listOfRules><listOfReactions>"#,
        );
        let mut m = Instance::new(&with_rule).unwrap();
        assert_eq!(m.value("k").unwrap(), 2.0);
        let err = m.set_value("k", 1.0).unwrap_err().to_string();
        assert!(err.contains("assignment rule"), "{err}");
    }
}
