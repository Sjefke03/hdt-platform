"""A minimal, real SBML document for the sbml-format tests.

Deliberately tiny — two species, one reaction, one assignment rule — so the suite
stays in the millisecond range while still exercising the real libroadrunner
compile/bind/integrate path rather than a mock of it. The assignment rule exists
to prove that writing a rule-driven target fails loudly instead of silently.
"""

MINI_SBML_DOCUMENT = """<?xml version="1.0" encoding="UTF-8"?>
<sbml xmlns="http://www.sbml.org/sbml/level3/version1/core" level="3" version="1">
  <model id="mini_decay" name="Minimal first-order decay">
    <listOfCompartments>
      <compartment id="cell" spatialDimensions="3" size="1" constant="true"/>
    </listOfCompartments>
    <listOfSpecies>
      <species id="A" compartment="cell" initialConcentration="10" hasOnlySubstanceUnits="false"
               boundaryCondition="false" constant="false"/>
      <species id="B" compartment="cell" initialConcentration="0" hasOnlySubstanceUnits="false"
               boundaryCondition="false" constant="false"/>
    </listOfSpecies>
    <listOfParameters>
      <parameter id="k" value="0.1" constant="true"/>
      <parameter id="k2" value="2" constant="true"/>
      <parameter id="k_eff" value="0" constant="false"/>
    </listOfParameters>
    <listOfRules>
      <assignmentRule variable="k_eff">
        <math xmlns="http://www.w3.org/1998/Math/MathML">
          <apply><times/><ci>k</ci><ci>k2</ci></apply>
        </math>
      </assignmentRule>
    </listOfRules>
    <listOfReactions>
      <reaction id="decay" reversible="false">
        <listOfReactants>
          <speciesReference species="A" stoichiometry="1" constant="true"/>
        </listOfReactants>
        <listOfProducts>
          <speciesReference species="B" stoichiometry="1" constant="true"/>
        </listOfProducts>
        <kineticLaw>
          <math xmlns="http://www.w3.org/1998/Math/MathML">
            <apply><times/><ci>k</ci><ci>A</ci><ci>cell</ci></apply>
          </math>
        </kineticLaw>
      </reaction>
    </listOfReactions>
  </model>
</sbml>
"""

# A second, distinguishable document (different initial amount) — two documents are
# needed to exercise cache keying and eviction.
VARIANT_SBML_DOCUMENT = MINI_SBML_DOCUMENT.replace('initialConcentration="10"',
                                                   'initialConcentration="20"')


def mini_sbml_spec(**overrides) -> dict:
    """A complete `executable.sbml` spec over the minimal document."""
    spec = {
        "document": MINI_SBML_DOCUMENT,
        "simulation": {"start": 0, "end": 10, "steps": 10, "time_scale": 1.0},
        "parameters": [
            {"input": "decay_rate", "target": "k", "unit": "1/min", "default": 0.1,
             "min": 0.0, "max": 10.0},
        ],
        "outputs": [
            {"name": "a_course", "selection": "[A]", "unit": "mmol/l", "kind": "series"},
        ],
        "provenance": {"license": "CC0-1.0", "attribution": "HDT platform test fixture"},
    }
    spec.update(overrides)
    return spec
