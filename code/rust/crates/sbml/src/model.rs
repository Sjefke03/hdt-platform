//! Turning a parsed document into something that can be evaluated: one flat value vector,
//! an initialisation plan, the assignment rules in dependency order, the reaction fluxes,
//! and the state vector the integrator advances.
//!
//! The point of compiling to slot indices is that re-initialising the model with a new body
//! weight is then an arithmetic pass over the plan — microseconds — rather than the LLVM
//! re-JIT that makes the same write cost up to two seconds in libroadrunner.

use std::collections::{BTreeMap, BTreeSet, HashMap};

use anyhow::{bail, Context, Result};

use crate::math::{Ast, Expr};
use crate::parse::{self, Document};

/// What a slot of the value vector holds. A species slot holds an **amount**; a reference in
/// concentration divides by the compartment at evaluation time.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Species,
    Compartment,
    Parameter,
    /// A reaction's own slot holds its flux: SBML lets a rule name a reaction id, and the
    /// flux then has to be computed in the same dependency order as the rules themselves.
    Reaction,
}

#[derive(Debug)]
pub struct Slot {
    pub id: String,
    pub kind: Kind,
    /// For a species: its compartment's slot.
    pub compartment: Option<usize>,
    /// For a species: whether the model's maths means an amount when it names it.
    pub substance_units_only: bool,
}

/// One write of the value vector.
#[derive(Clone, Debug)]
pub enum Step {
    /// `vals[slot] = ` the declared initial value, which a caller may have overridden,
    /// times the compartment's size when that value is a concentration.
    Declared { slot: usize, scale: Option<usize> },
    /// `vals[slot] = expr`, times the compartment's size when an amount slot is being
    /// written from a concentration.
    Eval { slot: usize, expr: Expr, scale: Option<usize> },
}

impl Step {
    pub fn slot(&self) -> usize {
        match self {
            Step::Declared { slot, .. } | Step::Eval { slot, .. } => *slot,
        }
    }
}

/// A variable the integrator advances. Species are advanced as amounts.
#[derive(Debug)]
pub struct StateVar {
    pub slot: usize,
    /// A rate rule gives this variable's derivative directly.
    pub rate: Option<Expr>,
    /// That rate is in concentration units: multiply by this compartment's size.
    pub rate_scale: Option<usize>,
}

#[derive(Debug)]
pub struct Reaction {
    pub id: String,
    /// Where this reaction's flux is kept; the plan writes it before it is read here.
    pub slot: usize,
    /// `(index into the state vector, signed stoichiometry)`.
    pub targets: Vec<(usize, f64)>,
    /// The same, for species whose contribution is scaled by a conversion factor held in a
    /// parameter slot: `(state index, factor slot, signed stoichiometry)`.
    pub scaled: Vec<(usize, usize, f64)>,
}

#[derive(Debug)]
pub struct Model {
    pub slots: Vec<Slot>,
    pub index: HashMap<String, usize>,
    /// Declared initial values in slot order: a parameter's `value`, a compartment's `size`,
    /// a species' `initialAmount`, or a species' `initialConcentration` (which the plan
    /// multiplies by the compartment size).
    pub declared: Vec<Option<f64>>,
    /// Everything that runs to put the model in its initial state, in dependency order.
    pub init_plan: Vec<Step>,
    /// Every assignment rule and reaction flux, in that same order: run once after the run's
    /// parameters have been written, so that a patient's organ volumes and blood flows follow
    /// from the body weight the caller just set.
    pub settle: Vec<Step>,
    /// The subset of those that depend on a state variable or on the clock: what has to be
    /// evaluated again at every step. A PBPK model computes most of its rules from the
    /// patient's constants alone, and leaving those out of the inner loop is what makes the
    /// right-hand side cheap enough to be called thousands of times.
    pub dynamic: Vec<Step>,
    /// Every slot an assignment rule computes, dynamic or not: writing one by hand would be
    /// undone by the rule, so it is refused.
    pub rule_targets: BTreeSet<usize>,
    pub reactions: Vec<Reaction>,
    pub state: Vec<StateVar>,
    pub state_of_slot: HashMap<usize, usize>,
}

#[derive(Clone, Copy, Debug)]
pub enum Selection {
    Time,
    Value(usize),
    Concentration { slot: usize, compartment: usize },
}

struct Symbols {
    slots: Vec<Slot>,
    index: HashMap<String, usize>,
}

impl Symbols {
    /// Link a parsed tree against the symbol table, and collect the slots it reads.
    fn link(&self, ast: &Ast, reads: &mut BTreeSet<usize>) -> Result<Expr> {
        Ok(match ast {
            Ast::Number(v) => Expr::Const(*v),
            Ast::True => Expr::Const(1.0),
            Ast::False => Expr::Const(0.0),
            Ast::Time => Expr::Time,
            Ast::Avogadro => Expr::Const(6.02214179e23),
            Ast::Name(name) => {
                let &slot = self
                    .index
                    .get(name.as_str())
                    .ok_or_else(|| anyhow::anyhow!("'{name}' is not defined in the model"))?;
                reads.insert(slot);
                let s = &self.slots[slot];
                match (s.kind, s.substance_units_only, s.compartment) {
                    (Kind::Species, false, Some(c)) => {
                        // A concentration reference reads the compartment too.
                        reads.insert(c);
                        Expr::Conc { species: slot, compartment: c }
                    }
                    _ => Expr::Slot(slot),
                }
            }
            Ast::Apply(op, args) => Expr::Apply(
                *op,
                args.iter().map(|a| self.link(a, reads)).collect::<Result<Vec<_>>>()?,
            ),
        })
    }
}

/// `true` when reactions, rather than a rule or nothing, drive this species.
fn reaction_driven(s: &parse::Species, ruled: &BTreeSet<&str>) -> bool {
    !s.constant && !s.boundary && !ruled.contains(s.id.as_str())
}

pub fn compile(doc: &Document) -> Result<Model> {
    let mut slots = Vec::new();
    let mut index = HashMap::new();
    let declare = |id: &str, kind, compartment, substance_units_only, slots: &mut Vec<Slot>, index: &mut HashMap<String, usize>| -> Result<usize> {
        if index.contains_key(id) {
            bail!("'{id}' is declared twice");
        }
        index.insert(id.to_owned(), slots.len());
        slots.push(Slot { id: id.to_owned(), kind, compartment, substance_units_only });
        Ok(slots.len() - 1)
    };
    // Compartments first, so a species' slot can point at its compartment's.
    for c in &doc.compartments {
        declare(&c.id, Kind::Compartment, None, false, &mut slots, &mut index)?;
    }
    for p in &doc.parameters {
        declare(&p.id, Kind::Parameter, None, false, &mut slots, &mut index)?;
    }
    for s in &doc.species {
        let compartment = *index
            .get(&s.compartment)
            .ok_or_else(|| anyhow::anyhow!("species '{}' names no known compartment", s.id))?;
        declare(
            &s.id,
            Kind::Species,
            Some(compartment),
            s.substance_units_only,
            &mut slots,
            &mut index,
        )?;
    }
    for r in &doc.reactions {
        declare(&r.id, Kind::Reaction, None, false, &mut slots, &mut index)?;
    }
    let sym = Symbols { slots, index };

    // ── Initial values, and what each definition depends on ──────────────────────────
    let mut declared: Vec<Option<f64>> = vec![None; sym.slots.len()];
    // BTreeMap so the plan is the same on every compile of the same document.
    let mut defs: BTreeMap<usize, (Step, BTreeSet<usize>)> = BTreeMap::new();
    for c in &doc.compartments {
        let slot = sym.index[&c.id];
        declared[slot] = c.size;
        if c.size.is_some() {
            defs.insert(slot, (Step::Declared { slot, scale: None }, BTreeSet::new()));
        }
    }
    for p in &doc.parameters {
        let slot = sym.index[&p.id];
        declared[slot] = p.value;
        if p.value.is_some() {
            defs.insert(slot, (Step::Declared { slot, scale: None }, BTreeSet::new()));
        }
    }
    for s in &doc.species {
        let slot = sym.index[&s.id];
        let compartment = sym.slots[slot].compartment.expect("a species has a compartment");
        match (s.initial_amount, s.initial_concentration) {
            (Some(_), Some(_)) => {
                bail!("species '{}' declares both an initial amount and a concentration", s.id)
            }
            (Some(a), None) => {
                declared[slot] = Some(a);
                defs.insert(slot, (Step::Declared { slot, scale: None }, BTreeSet::new()));
            }
            // An initial concentration is stored as an amount, so the compartment has to be
            // sized first. The *declared* value stays the concentration, because that is what
            // a caller's initial-value write means for such a species.
            (None, Some(c)) => {
                declared[slot] = Some(c);
                defs.insert(
                    slot,
                    (
                        Step::Declared { slot, scale: Some(compartment) },
                        BTreeSet::from([compartment]),
                    ),
                );
            }
            (None, None) => {}
        }
    }
    // An initial assignment replaces the declared value; an assignment rule replaces both,
    // because it holds at every time, the initial one included.
    for r in doc.initial_assignments.iter().chain(&doc.assignment_rules) {
        let &slot = sym.index.get(&r.variable).ok_or_else(|| {
            anyhow::anyhow!("a rule or initial assignment names unknown '{}'", r.variable)
        })?;
        let mut reads = BTreeSet::new();
        let expr = sym
            .link(&r.math, &mut reads)
            .with_context(|| format!("in the maths of '{}'", r.variable))?;
        let s = &sym.slots[slot];
        let scale = (s.kind == Kind::Species && !s.substance_units_only).then(|| {
            // Writing a concentration into an amount slot.
            s.compartment.expect("a species has a compartment")
        });
        if let Some(c) = scale {
            reads.insert(c);
        }
        defs.insert(slot, (Step::Eval { slot, expr, scale }, reads));
    }

    // A reaction's flux is a definition like any other, so that a rule reading a reaction id
    // and a flux reading a rule variable are both ordered correctly.
    for r in &doc.reactions {
        let slot = sym.index[&r.id];
        let mut reads = BTreeSet::new();
        let expr = sym
            .link(&r.kinetic_law, &mut reads)
            .with_context(|| format!("in the maths of reaction '{}'", r.id))?;
        defs.insert(slot, (Step::Eval { slot, expr, scale: None }, reads));
    }

    let order = topological(&defs, &sym.slots)?;
    let init_plan: Vec<Step> = order.iter().map(|slot| defs[slot].0.clone()).collect();

    // ── The assignment rules, in the same order, for every step of the integration ───
    let recomputed: BTreeSet<usize> = doc
        .assignment_rules
        .iter()
        .map(|r| sym.index[&r.variable])
        .chain(doc.reactions.iter().map(|r| sym.index[&r.id]))
        .collect();

    // ── The state vector ────────────────────────────────────────────────────────────
    let ruled: BTreeSet<&str> = doc.assignment_rules.iter().map(|r| r.variable.as_str()).collect();
    let rate_ruled: HashMap<&str, &parse::Rule> =
        doc.rate_rules.iter().map(|r| (r.variable.as_str(), r)).collect();
    let varying: BTreeSet<&str> = doc
        .compartments
        .iter()
        .filter(|c| !c.constant && rate_ruled.contains_key(c.id.as_str()))
        .map(|c| c.id.as_str())
        .collect();
    let mut state: Vec<StateVar> = Vec::new();
    let mut state_of_slot = HashMap::new();
    let mut reads = BTreeSet::new();
    for s in &doc.species {
        let rule = rate_ruled.get(s.id.as_str());
        if !reaction_driven(s, &ruled) && rule.is_none() {
            continue;
        }
        let slot = sym.index[&s.id];
        let compartment = sym.slots[slot].compartment.expect("a species has a compartment");
        let rate_scale = match (rule, s.substance_units_only) {
            (Some(_), false) => {
                if varying.contains(sym.slots[compartment].id.as_str()) {
                    bail!(
                        "species '{}' has a rate rule in concentration units inside a compartment \
                         whose size changes with time, which this engine does not support",
                        s.id
                    );
                }
                Some(compartment)
            }
            _ => None,
        };
        state_of_slot.insert(slot, state.len());
        state.push(StateVar {
            slot,
            rate: rule.map(|r| sym.link(&r.math, &mut reads)).transpose()?,
            rate_scale,
        });
    }
    for r in &doc.rate_rules {
        let &slot = sym
            .index
            .get(&r.variable)
            .ok_or_else(|| anyhow::anyhow!("rateRule names unknown '{}'", r.variable))?;
        if sym.slots[slot].kind == Kind::Species {
            continue; // handled above, where the species' units are known
        }
        if ruled.contains(r.variable.as_str()) {
            bail!("'{}' has both an assignment rule and a rate rule", r.variable);
        }
        state_of_slot.insert(slot, state.len());
        state.push(StateVar { slot, rate: Some(sym.link(&r.math, &mut reads)?), rate_scale: None });
    }

    // ── Reactions ───────────────────────────────────────────────────────────────────
    let mut reactions = Vec::new();
    for r in &doc.reactions {
        let mut targets: BTreeMap<usize, f64> = BTreeMap::new();
        let mut scaled = Vec::new();
        for (sref, sign) in r
            .reactants
            .iter()
            .map(|s| (s, -1.0))
            .chain(r.products.iter().map(|s| (s, 1.0)))
        {
            let species = doc.species.iter().find(|s| s.id == sref.species).ok_or_else(|| {
                anyhow::anyhow!("reaction '{}' names unknown species '{}'", r.id, sref.species)
            })?;
            let slot = sym.index[&species.id];
            // A constant, boundary or ruled species is not changed by reactions.
            let Some(&state_idx) = state_of_slot.get(&slot) else { continue };
            if !reaction_driven(species, &ruled) {
                continue;
            }
            match species.conversion_factor.as_deref().or(doc.conversion_factor.as_deref()) {
                None => *targets.entry(state_idx).or_insert(0.0) += sign * sref.stoichiometry,
                Some(name) => {
                    let &cf = sym.index.get(name).ok_or_else(|| {
                        anyhow::anyhow!("conversion factor '{name}' is not defined in the model")
                    })?;
                    scaled.push((state_idx, cf, sign * sref.stoichiometry));
                }
            }
        }
        reactions.push(Reaction {
            slot: sym.index[&r.id],
            id: r.id.clone(),
            targets: targets.into_iter().collect(),
            scaled,
        });
    }

    // Which recomputed definitions actually move during a run: those that read the clock or a
    // state variable, directly or through another such definition. The order of `init_plan`
    // is a dependency order, so one forward pass settles it.
    let mut moving: BTreeSet<usize> = state.iter().map(|sv| sv.slot).collect();
    let (mut settle, mut dynamic) = (Vec::new(), Vec::new());
    for step in &init_plan {
        let slot = step.slot();
        if !recomputed.contains(&slot) {
            continue;
        }
        settle.push(step.clone());
        let moves = match step {
            Step::Declared { .. } => false,
            Step::Eval { expr, scale, .. } => {
                reads_dynamic(expr, &moving) || scale.is_some_and(|c| moving.contains(&c))
            }
        };
        if moves {
            moving.insert(slot);
            dynamic.push(step.clone());
        }
    }

    let rule_targets: BTreeSet<usize> =
        doc.assignment_rules.iter().map(|r| sym.index[&r.variable]).collect();
    Ok(Model {
        slots: sym.slots,
        index: sym.index,
        declared,
        init_plan,
        settle,
        dynamic,
        rule_targets,
        reactions,
        state,
        state_of_slot,
    })
}

/// Does this expression read the clock or anything that changes during a run?
fn reads_dynamic(expr: &Expr, dynamic: &BTreeSet<usize>) -> bool {
    match expr {
        Expr::Const(_) => false,
        Expr::Time => true,
        Expr::Slot(slot) => dynamic.contains(slot),
        Expr::Conc { species, compartment } => {
            dynamic.contains(species) || dynamic.contains(compartment)
        }
        Expr::Apply(_, args) => args.iter().any(|a| reads_dynamic(a, dynamic)),
    }
}

/// Kahn's algorithm over the slots that have a definition. A cycle is a document this engine
/// cannot initialise, and naming the symbols in it is the whole diagnosis.
fn topological(
    defs: &BTreeMap<usize, (Step, BTreeSet<usize>)>,
    slots: &[Slot],
) -> Result<Vec<usize>> {
    let mut remaining: BTreeMap<usize, BTreeSet<usize>> = defs
        .iter()
        .map(|(&slot, (_, reads))| {
            (slot, reads.iter().copied().filter(|r| defs.contains_key(r)).collect())
        })
        .collect();
    let mut order = Vec::with_capacity(remaining.len());
    while !remaining.is_empty() {
        let ready: Vec<usize> =
            remaining.iter().filter(|(_, d)| d.is_empty()).map(|(&n, _)| n).collect();
        if ready.is_empty() {
            let cycle: Vec<&str> = remaining.keys().map(|&n| slots[n].id.as_str()).collect();
            bail!("these definitions depend on each other in a cycle: {}", cycle.join(", "));
        }
        for n in &ready {
            remaining.remove(n);
        }
        for d in remaining.values_mut() {
            for n in &ready {
                d.remove(n);
            }
        }
        order.extend(ready);
    }
    Ok(order)
}

impl Model {
    /// The slot a selection names. `X` is an amount or a value, `[X]` a concentration: they
    /// are different numbers, and a manifest says which one it means.
    pub fn selection(&self, selection: &str) -> Result<Selection> {
        let text = selection.trim();
        if text == "time" {
            return Ok(Selection::Time);
        }
        let (name, conc) = match text.strip_prefix('[').and_then(|t| t.strip_suffix(']')) {
            Some(inner) => (inner.trim(), true),
            None => (text, false),
        };
        let &slot = self
            .index
            .get(name)
            .ok_or_else(|| anyhow::anyhow!("selection '{selection}' names nothing in this model"))?;
        if !conc {
            return Ok(Selection::Value(slot));
        }
        let compartment = self.slots[slot].compartment.ok_or_else(|| {
            anyhow::anyhow!("'{name}' is not a species, so '[{name}]' has no meaning")
        })?;
        Ok(Selection::Concentration { slot, compartment })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn model(xml: &str) -> Model {
        compile(&crate::parse::parse(xml).unwrap()).unwrap()
    }

    const BODY: &str = r#"<?xml version="1.0"?>
      <sbml xmlns="http://www.sbml.org/sbml/level3/version2/core" level="3" version="2">
        <model id="m">
          <listOfCompartments><compartment id="V" size="1" constant="false"/></listOfCompartments>
          <listOfSpecies>
            <species id="S" compartment="V" initialConcentration="2" hasOnlySubstanceUnits="false"
                     boundaryCondition="false" constant="false"/>
          </listOfSpecies>
          <listOfParameters>
            <parameter id="BW" value="75" constant="true"/>
            <parameter id="FV" value="0.02" constant="true"/>
          </listOfParameters>
          <listOfRules>
            <assignmentRule variable="V"><math xmlns="http://www.w3.org/1998/Math/MathML">
              <apply><times/><ci>FV</ci><ci>BW</ci></apply></math></assignmentRule>
          </listOfRules>
          <listOfReactions>
            <reaction id="r" reversible="false">
              <listOfReactants><speciesReference species="S" stoichiometry="1" constant="true"/></listOfReactants>
              <kineticLaw><math xmlns="http://www.w3.org/1998/Math/MathML">
                <ci>S</ci></math></kineticLaw>
            </reaction>
          </listOfReactions>
        </model>
      </sbml>"#;

    #[test]
    fn a_compartment_rule_is_ordered_before_the_species_it_sizes() {
        let m = model(BODY);
        let v = m.index["V"];
        let s = m.index["S"];
        let position = |slot: usize| m.init_plan.iter().position(|p| p.slot() == slot).unwrap();
        assert!(position(v) < position(s), "the compartment must be sized first");
        assert_eq!(m.state.len(), 1, "one species is driven by the reaction");
        assert_eq!(m.reactions[0].targets, vec![(0, -1.0)]);
    }

    #[test]
    fn a_cycle_is_reported_with_its_symbols() {
        let cyclic = BODY.replace(
            r#"<apply><times/><ci>FV</ci><ci>BW</ci></apply>"#,
            r#"<apply><times/><ci>FV</ci><ci>V</ci></apply>"#,
        );
        let err = compile(&crate::parse::parse(&cyclic).unwrap()).unwrap_err().to_string();
        assert!(err.contains("cycle"), "{err}");
    }
}
