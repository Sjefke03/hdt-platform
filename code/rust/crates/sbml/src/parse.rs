//! Reading an SBML document into plain structures. Nothing here interprets the model; it
//! only says what the document declares, and refuses what this engine does not implement
//! rather than ignoring it, because a silently dropped element is a wrong result that
//! looks right.

use anyhow::{bail, Context, Result};
use roxmltree::{Document as Xml, Node};

use crate::math::{parse_math, Ast};

#[derive(Debug)]
pub struct Compartment {
    pub id: String,
    pub size: Option<f64>,
    pub constant: bool,
}

#[derive(Debug)]
pub struct Species {
    pub id: String,
    pub compartment: String,
    pub initial_amount: Option<f64>,
    pub initial_concentration: Option<f64>,
    /// `true`: the model's maths means an amount wherever it names this species.
    pub substance_units_only: bool,
    /// `true`: reactions do not change it; only rules do.
    pub boundary: bool,
    pub constant: bool,
    /// Multiplies every reaction's contribution to this species (SBML L3 §4.6.7).
    pub conversion_factor: Option<String>,
}

#[derive(Debug)]
pub struct Parameter {
    pub id: String,
    pub value: Option<f64>,
    pub constant: bool,
}

#[derive(Debug)]
pub struct SpeciesRef {
    pub species: String,
    pub stoichiometry: f64,
}

#[derive(Debug)]
pub struct Reaction {
    pub id: String,
    pub reactants: Vec<SpeciesRef>,
    pub products: Vec<SpeciesRef>,
    pub kinetic_law: Ast,
}

#[derive(Debug)]
pub struct Rule {
    pub variable: String,
    pub math: Ast,
}

#[derive(Debug, Default)]
pub struct Document {
    pub id: String,
    pub compartments: Vec<Compartment>,
    pub species: Vec<Species>,
    pub parameters: Vec<Parameter>,
    pub reactions: Vec<Reaction>,
    pub initial_assignments: Vec<Rule>,
    pub assignment_rules: Vec<Rule>,
    pub rate_rules: Vec<Rule>,
    /// The model-wide conversion factor for every species that declares none.
    pub conversion_factor: Option<String>,
}

fn attr_f64(node: Node, name: &str) -> Result<Option<f64>> {
    match node.attribute(name) {
        None => Ok(None),
        Some(text) => Ok(Some(
            text.trim()
                .parse::<f64>()
                .with_context(|| format!("attribute {name}=\"{text}\" is not a number"))?,
        )),
    }
}

/// SBML's booleans are `"true"` / `"false"`; `default` covers an attribute the document omits.
fn attr_bool(node: Node, name: &str, default: bool) -> bool {
    match node.attribute(name) {
        Some("true" | "1") => true,
        Some("false" | "0") => false,
        _ => default,
    }
}

fn id_of(node: Node) -> Result<String> {
    node.attribute("id")
        .map(str::to_owned)
        .ok_or_else(|| anyhow::anyhow!("<{}> has no id", node.tag_name().name()))
}

fn child<'a, 'i>(node: Node<'a, 'i>, name: &str) -> Option<Node<'a, 'i>> {
    node.children().find(|c| c.is_element() && c.tag_name().name() == name)
}

fn elements<'a, 'i>(node: Node<'a, 'i>, name: &str) -> impl Iterator<Item = Node<'a, 'i>> {
    let list = child(node, name);
    list.into_iter()
        .flat_map(|l| l.children().filter(|c| c.is_element()).collect::<Vec<_>>())
}

pub fn parse(xml: &str) -> Result<Document> {
    let doc = Xml::parse(xml).context("the model document is not valid XML")?;
    let sbml = doc.root_element();
    if sbml.tag_name().name() != "sbml" {
        bail!("the document's root element is <{}>, not <sbml>", sbml.tag_name().name());
    }
    let model = child(sbml, "model").ok_or_else(|| anyhow::anyhow!("<sbml> has no <model>"))?;
    let mut out = Document {
        id: model.attribute("id").unwrap_or_default().to_owned(),
        conversion_factor: model.attribute("conversionFactor").map(str::to_owned),
        ..Default::default()
    };

    if elements(model, "listOfFunctionDefinitions").next().is_some() {
        bail!("functionDefinitions are not supported by this engine");
    }
    if elements(model, "listOfEvents").next().is_some() {
        bail!("events are not supported by this engine");
    }
    if elements(model, "listOfConstraints").next().is_some() {
        // A constraint does not change the trajectory, but it is a statement about validity
        // that this engine cannot check, so the document is refused rather than half-run.
        bail!("constraints are not supported by this engine");
    }

    for c in elements(model, "listOfCompartments") {
        out.compartments.push(Compartment {
            id: id_of(c)?,
            size: attr_f64(c, "size")?,
            constant: attr_bool(c, "constant", true),
        });
    }
    for s in elements(model, "listOfSpecies") {
        out.species.push(Species {
            id: id_of(s)?,
            compartment: s
                .attribute("compartment")
                .map(str::to_owned)
                .ok_or_else(|| anyhow::anyhow!("species has no compartment"))?,
            initial_amount: attr_f64(s, "initialAmount")?,
            initial_concentration: attr_f64(s, "initialConcentration")?,
            substance_units_only: attr_bool(s, "hasOnlySubstanceUnits", false),
            boundary: attr_bool(s, "boundaryCondition", false),
            constant: attr_bool(s, "constant", false),
            conversion_factor: s.attribute("conversionFactor").map(str::to_owned),
        });
    }
    for p in elements(model, "listOfParameters") {
        out.parameters.push(Parameter {
            id: id_of(p)?,
            value: attr_f64(p, "value")?,
            constant: attr_bool(p, "constant", true),
        });
    }
    for r in elements(model, "listOfReactions") {
        out.reactions.push(reaction(r)?);
    }
    for a in elements(model, "listOfInitialAssignments") {
        let variable = a
            .attribute("symbol")
            .map(str::to_owned)
            .ok_or_else(|| anyhow::anyhow!("<initialAssignment> has no symbol"))?;
        out.initial_assignments.push(Rule { math: math_of(a, &variable)?, variable });
    }
    for r in elements(model, "listOfRules") {
        let kind = r.tag_name().name();
        let variable = r.attribute("variable").unwrap_or_default().to_owned();
        match kind {
            "assignmentRule" => {
                out.assignment_rules.push(Rule { math: math_of(r, &variable)?, variable })
            }
            "rateRule" => out.rate_rules.push(Rule { math: math_of(r, &variable)?, variable }),
            "algebraicRule" => bail!("algebraic rules are not supported by this engine"),
            other => bail!("<{other}> is not a rule this engine knows"),
        }
    }
    Ok(out)
}

fn math_of(node: Node, what: &str) -> Result<Ast> {
    let math = child(node, "math")
        .ok_or_else(|| anyhow::anyhow!("'{what}' has no <math>"))?;
    parse_math(math).with_context(|| format!("in the maths of '{what}'"))
}

fn reaction(node: Node) -> Result<Reaction> {
    let id = id_of(node)?;
    let law = child(node, "kineticLaw")
        .ok_or_else(|| anyhow::anyhow!("reaction '{id}' has no kineticLaw"))?;
    if elements(law, "listOfLocalParameters").next().is_some()
        || elements(law, "listOfParameters").next().is_some()
    {
        bail!("reaction '{id}' declares local parameters, which this engine does not support");
    }
    let refs = |name: &str| -> Result<Vec<SpeciesRef>> {
        elements(node, name)
            .map(|r| {
                if child(r, "stoichiometryMath").is_some() {
                    bail!("reaction '{id}' uses stoichiometryMath, which is not supported");
                }
                Ok(SpeciesRef {
                    species: r
                        .attribute("species")
                        .map(str::to_owned)
                        .ok_or_else(|| anyhow::anyhow!("a speciesReference has no species"))?,
                    stoichiometry: attr_f64(r, "stoichiometry")?.unwrap_or(1.0),
                })
            })
            .collect()
    };
    Ok(Reaction {
        reactants: refs("listOfReactants")?,
        products: refs("listOfProducts")?,
        kinetic_law: math_of(law, &id)?,
        id,
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const DOC: &str = r#"<?xml version="1.0"?>
      <sbml xmlns="http://www.sbml.org/sbml/level3/version2/core" level="3" version="2">
        <model id="m">
          <listOfCompartments><compartment id="V" size="2" constant="false"/></listOfCompartments>
          <listOfSpecies>
            <species id="S" compartment="V" initialConcentration="3" hasOnlySubstanceUnits="false"
                     boundaryCondition="false" constant="false"/>
          </listOfSpecies>
          <listOfParameters><parameter id="k" value="0.5" constant="true"/></listOfParameters>
          <listOfRules>
            <rateRule variable="k"><math xmlns="http://www.w3.org/1998/Math/MathML">
              <cn>1</cn></math></rateRule>
          </listOfRules>
          <listOfReactions>
            <reaction id="r" reversible="false">
              <listOfReactants><speciesReference species="S" stoichiometry="2" constant="true"/></listOfReactants>
              <kineticLaw><math xmlns="http://www.w3.org/1998/Math/MathML">
                <apply><times/><ci>k</ci><ci>S</ci></apply></math></kineticLaw>
            </reaction>
          </listOfReactions>
        </model>
      </sbml>"#;

    #[test]
    fn reads_what_the_document_declares() {
        let d = parse(DOC).unwrap();
        assert_eq!(d.compartments[0].size, Some(2.0));
        assert!(!d.compartments[0].constant);
        assert_eq!(d.species[0].initial_concentration, Some(3.0));
        assert_eq!(d.parameters[0].value, Some(0.5));
        assert_eq!(d.reactions[0].reactants[0].stoichiometry, 2.0);
        assert_eq!(d.rate_rules.len(), 1);
    }

    #[test]
    fn unsupported_elements_are_refused_not_ignored() {
        let with_event = DOC.replace("<listOfReactions>", "<listOfEvents><event/></listOfEvents><listOfReactions>");
        let err = parse(&with_event).unwrap_err().to_string();
        assert!(err.contains("events are not supported"), "{err}");
    }
}
