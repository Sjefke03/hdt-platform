#!/usr/bin/env python3
"""Write the EDES model as SBML, and the manifests that run it as the three predictors.

    pip install python-libsbml
    python services/edes_service/sbml/tools/build.py

The equations are `edesode!` in ../../src/model.jl, one for one. Everything this writes is
committed (edes.xml, <executable>/manifest.json, <executable>/service_manifest.json); run it
again after changing an equation, a constant or a bound, then regenerate the reference with
tools/generate_reference.jl, which integrates the Julia source itself.
"""
import hashlib
import json
import pathlib

import libsbml

HERE = pathlib.Path(__file__).resolve().parents[1]
SERVICE = HERE.parent
VERSION = "1.0.0"

# ── The model ────────────────────────────────────────────────────────────────

# unit id → [(kind, exponent, scale, multiplier)]
UNITS = {
    "min": [("second", 1, 0, 60)],
    "per_min": [("second", -1, 0, 60)],
    "mmol": [("mole", 1, -3, 1)],
    "mg": [("gram", 1, -3, 1)],
    "mg_per_min": [("gram", 1, -3, 1), ("second", -1, 0, 60)],
    # Insulin is counted in international units, which SBML has no kind for: `item` it is.
    "mU": [("item", 1, -3, 1)],
    "mmol_per_l": [("mole", 1, -3, 1), ("litre", -1, 0, 1)],
    "mU_per_l": [("item", 1, -3, 1), ("litre", -1, 0, 1)],
    "mmol_per_l_min": [("mole", 1, -3, 1), ("litre", -1, 0, 1), ("second", -1, 0, 60)],
    "mU_per_l_min": [("item", 1, -3, 1), ("litre", -1, 0, 1), ("second", -1, 0, 60)],
    "mmol_per_mU_min": [("mole", 1, -3, 1), ("item", -1, -3, 1), ("second", -1, 0, 60)],
    "mU_per_mmol_min": [("item", 1, -3, 1), ("mole", -1, -3, 1), ("second", -1, 0, 60)],
    "mU_per_mmol": [("item", 1, -3, 1), ("mole", -1, -3, 1)],
    "mmol_per_mg": [("mole", 1, -3, 1), ("gram", -1, -3, 1)],
    "l_per_min": [("litre", 1, 0, 1), ("second", -1, 0, 60)],
    "l_per_kg": [("litre", 1, 0, 1), ("kilogram", -1, 0, 1)],
}

# id, value, unit, name. Values: ../../src/constants.jl, and ogtt3's basals from scenario.jl.
PARAMETERS = [
    ("k1", 0.015, "per_min", "rate of gastric emptying (fitted)"),
    ("k2", 0.28, "per_min", "glucose appearance from the gut"),
    ("k3", 6.07e-3, "per_min", "suppression of hepatic glucose release by plasma glucose"),
    ("k4", 2.35e-4, "mmol_per_mU_min", "suppression of hepatic glucose release by remote insulin"),
    ("k5", 0.05, "mmol_per_mU_min", "insulin-dependent glucose uptake into tissue (fitted)"),
    ("k6", 1.55, "mU_per_mmol_min", "insulin production, proportional term (fitted)"),
    ("k7", 1.15, "mU_per_mmol", "insulin production, integral term"),
    ("k8", 7.25, "mU_per_mmol_min", "insulin production, derivative term (fitted in ogtt4)"),
    ("k9", 3.83e-2, "per_min", "outflow of plasma insulin to the remote compartment"),
    ("k10", 2.84e-1, "per_min", "degradation of remote insulin"),
    ("tau_i", 31.0, "min", "time constant of the integral term"),
    ("tau_d", 3.0, "min", "time constant of the derivative term"),
    ("beta", 1.0, "dimensionless", "insulin conversion factor"),
    ("Gren", 9.0, "mmol_per_l", "renal threshold for glucose"),
    ("EGPb", 0.043, "mmol_per_l_min", "basal endogenous glucose production"),
    ("Km", 13.2, "mmol_per_l", "Michaelis constant of glucose uptake"),
    ("f_G", 0.005551, "mmol_per_mg", "conversion of glucose from mg to mmol"),
    ("c1", 0.1, "l_per_min", "renal glucose clearance above the threshold"),
    ("sigma", 1.4, "dimensionless", "shape of the gastric emptying curve"),
    ("Dmeal", 75.0e3, "mg", "carbohydrate load"),
    ("BW", 70.0, "kilogram", "body weight"),
    ("Gb", 5.4, "mmol_per_l", "basal plasma glucose, set point and initial value"),
    ("Ib", 7.9, "mU_per_l", "basal plasma insulin, set point and initial value"),
]

# Written in dependency order for the reader; SBML itself does not care.
ASSIGNMENTS = [
    ("Vg", "V / BW", "l_per_kg", "glucose distribution volume per kg body weight"),
    # sigma·k1^sigma·t^(sigma-1), with the powers taken of the dimensionless k1·t.
    ("meal", "sigma * k1 * (k1 * time)^(sigma - 1) * exp(-(k1 * time)^sigma) * Dmeal",
     "mg_per_min", "glucose entering the gut from the stomach"),
    ("g_liv", "EGPb - k3 * (Gpl - Gb) - k4 * beta * Irem", "mmol_per_l_min",
     "net hepatic glucose flux"),
    ("g_gut", "k2 * (f_G / (Vg * BW)) * Ggut", "mmol_per_l_min", "glucose appearing from the gut"),
    ("u_ii", "EGPb * ((Km + Gb) / Gb) * (Gpl / (Km + Gpl))", "mmol_per_l_min",
     "insulin-independent glucose uptake"),
    ("u_id", "k5 * beta * Irem * (Gpl / (Km + Gpl))", "mmol_per_l_min",
     "insulin-dependent glucose uptake"),
    ("u_ren", "piecewise(c1 / (Vg * BW) * (Gpl - Gren), Gpl > Gren, 0 mmol_per_l_min)", "mmol_per_l_min",
     "renal glucose excretion"),
    ("dGpl", "g_liv + g_gut - u_ii - u_id - u_ren", "mmol_per_l_min",
     "rate of change of plasma glucose"),
    ("i_pnc", "(k6 * (Gpl - Gb) + (k7 / tau_i) * Gb + k8 * tau_d * dGpl) / beta", "mU_per_l_min",
     "pancreatic insulin production (PID controller)"),
    ("i_liv", "k7 * Gb * Ipl / (beta * tau_i * Ib)", "mU_per_l_min", "hepatic insulin degradation"),
    ("i_int", "k9 * (Ipl - Ib)", "mU_per_l_min", "insulin transport to the interstitium"),
]

RATES = [
    ("Ggut", "meal - k2 * Ggut"),
    ("Gpl", "dGpl"),
    ("Ipl", "i_pnc - i_liv - i_int"),
    ("Irem", "i_int - k10 * Irem"),
]

NOTES = """<body xmlns="http://www.w3.org/1999/xhtml">
<h1>EDES: Eindhoven Diabetes Education Simulator</h1>
<p>Glucose and insulin after an oral carbohydrate load. This is the model of
services/edes_service/src/model.jl (function edesode!) in SBML, equation for equation.</p>
<p>Model: Maas AH et al., J Diabetes Sci Technol 2015;9(2):282-292,
doi:10.1177/1932296814562607; equations as revised by Rozendaal YJ et al., Model-based analysis
of postprandial glycemic response dynamics for different types of food, Clinical Nutrition
Experimental 2018. See services/edes_service/EDES_Explained.pdf.</p>
<p>Body weight has no effect on the result: Vg is 17 l divided by body weight, and the
equations only use Vg multiplied by body weight.</p>
</body>"""


def ok(code, what):
    if code is not None and code != libsbml.LIBSBML_OPERATION_SUCCESS:
        raise SystemExit(f"{what}: {libsbml.OperationReturnValue_toString(code)}")


def math(formula):
    ast = libsbml.parseL3Formula(formula)
    if ast is None:
        raise SystemExit(f"{formula}: {libsbml.getLastParseL3Error()}")
    return ast


def build_model():
    doc = libsbml.SBMLDocument(3, 1)
    m = doc.createModel()
    m.setId("edes")
    m.setName("EDES glucose-insulin model")
    for call, unit in ((m.setTimeUnits, "min"), (m.setVolumeUnits, "litre"),
                       (m.setSubstanceUnits, "mmol"), (m.setExtentUnits, "mmol")):
        ok(call(unit), unit)
    ok(m.setNotes(NOTES), "notes")

    for uid, parts in UNITS.items():
        definition = m.createUnitDefinition()
        definition.setId(uid)
        for kind, exponent, scale, multiplier in parts:
            u = definition.createUnit()
            u.setKind(libsbml.UnitKind_forName(kind))
            u.setExponent(exponent)
            u.setScale(scale)
            u.setMultiplier(multiplier)

    for cid, name in (("V", "plasma (glucose distribution volume)"),):
        c = m.createCompartment()
        c.setId(cid)
        c.setName(name)
        c.setSize(17.0)
        c.setSpatialDimensions(3)
        c.setUnits("litre")
        c.setConstant(True)

    # Gut glucose is an amount; the other three are concentrations, as in the Julia state.
    for sid, name, unit, amount in (
            ("Ggut", "glucose in the gut", "mg", True),
            ("Gpl", "plasma glucose", "mmol", False),
            ("Ipl", "plasma insulin", "mU", False),
            ("Irem", "interstitial (remote) insulin", "mU", False)):
        s = m.createSpecies()
        s.setId(sid)
        s.setName(name)
        s.setCompartment("V")
        s.setSubstanceUnits(unit)
        s.setHasOnlySubstanceUnits(amount)
        s.setBoundaryCondition(False)
        s.setConstant(False)
        if amount:
            s.setInitialAmount(0.0)
        elif sid == "Irem":
            s.setInitialConcentration(0.0)

    for pid, value, unit, name in PARAMETERS:
        p = m.createParameter()
        p.setId(pid)
        p.setName(name)
        p.setValue(value)
        ok(p.setUnits(unit), pid)
        p.setConstant(True)
    for pid, _, unit, name in ASSIGNMENTS:
        p = m.createParameter()
        p.setId(pid)
        p.setName(name)
        ok(p.setUnits(unit), pid)
        p.setConstant(False)

    for symbol, formula in (("Gpl", "Gb"), ("Ipl", "Ib")):
        a = m.createInitialAssignment()
        a.setSymbol(symbol)
        a.setMath(math(formula))
    for variable, formula, _, _ in ASSIGNMENTS:
        r = m.createAssignmentRule()
        r.setVariable(variable)
        r.setMath(math(formula))
    for variable, formula in RATES:
        r = m.createRateRule()
        r.setVariable(variable)
        r.setMath(math(formula))

    doc.checkConsistency()
    problems = [doc.getError(i) for i in range(doc.getNumErrors())]
    for p in problems:
        print(f"{p.getSeverityAsString()} {p.getErrorId()}: {p.getMessage().strip()}")
    if problems:
        raise SystemExit("the model is not consistent")
    # Without the libSBML version and the timestamp, so that a rebuild is byte-identical.
    writer = libsbml.SBMLWriter()
    text = writer.writeSBMLToString(doc)
    head, body = text.split("<sbml ", 1)
    return head.split("<!--", 1)[0].rstrip() + "\n<sbml " + body


# ── The manifests ────────────────────────────────────────────────────────────

# What differs between the predictors: ../../src/scenario.jl.
SCENARIOS = {"cgm": {"Gb": 6.1, "k8": 7.25}, "ogtt3": {"Gb": 5.4, "k8": 7.25},
             "ogtt4": {"Gb": 5.4, "k8": None}}
BOUNDS = {"k1": (0.001, 0.1, "1/min"), "k5": (0.001, 0.15, "mmol/mU/min"),
          "k6": (0.5, 5.0, "mU/mmol/min"), "k8": (0.1, 25.0, "mU/mmol/min")}
SERIES = [("plasma_glucose_sim", "[Gpl]", "mmol/L"), ("plasma_insulin_sim", "[Ipl]", "mU/L"),
          ("gut_glucose_sim", "Ggut", "mg"), ("interstitium_insulin_sim", "[Irem]", "mU/L")]


def fitted(name):
    low, high, unit = BOUNDS[name]
    return {"input": f"HDT-EDES-PARAMS.{name}", "target": name, "unit": unit,
            "min": low, "max": high}


def build_manifest(scenario, checksum):
    base = json.loads((SERVICE / f"edes-{scenario}-predictor/manifest.json").read_text())
    differs = SCENARIOS[scenario]
    parameters = [fitted("k1"), fitted("k5"), fitted("k6")]
    parameters.append(fitted("k8") if differs["k8"] is None
                      else {"target": "k8", "unit": BOUNDS["k8"][2], "const": differs["k8"]})
    parameters += [
        {"input": "HDT-EDES-MEAL-DOSE", "target": "Dmeal", "unit": "mg", "default": 75000.0},
        {"input": "29463-7", "target": "BW", "unit": "kg", "default": 70.0},
        {"target": "Gb", "unit": "mmol/L", "const": differs["Gb"], "apply": "initial"},
        {"target": "Ib", "unit": "mU/L", "const": 7.9, "apply": "initial"},
    ]
    return {
        "executable_id": f"{base['executable_id']}-sbml",
        "name": f"{base['name']} (SBML)",
        "version": VERSION,
        "description": f"{base['description']} The same model as {base['executable_id']}, as an "
                       "SBML document that runs in the runner's own process instead of a container.",
        "ontology_version_tag": base["ontology_version_tag"],
        "executable": {"format": "sbml", "sbml": {
            "document_path": "../edes.xml",
            "checksum": checksum,
            "simulation": {"start": 0, "end": 240, "steps": 240, "integrator": "cvode",
                           "absolute_tolerance": 1e-10, "relative_tolerance": 1e-8,
                           "steady_state": False, "time_scale": 1.0, "max_wall_ms": 10000},
            "parameters": parameters,
            "outputs": [{"name": n, "selection": s, "unit": u, "kind": "series"}
                        for n, s, u in SERIES],
            "provenance": {
                "source_repository": "https://github.com/Sjefke03/EDES_container",
                "source_path": "src/model.jl",
                # Neither repository states a licence, and this file cannot grant one.
                "license": "NOASSERTION",
                "attribution": "Maas AH et al. (2015) and Rozendaal YJ et al. (2018), "
                               "Eindhoven Diabetes Education Simulator",
                "doi": "10.1177/1932296814562607",
            },
        }},
        "definitions": base["definitions"],
    }


def build_service(scenario):
    base = json.loads(
        (SERVICE / f"workflow/service_manifest_{scenario}_prediction.json").read_text())
    base["service_id"] += "-sbml"
    base["name"] += " (SBML)"
    base["description"] += " Runs the SBML version of the predictor."
    base["workflow_definition"]["label"] += " (SBML)"
    base["workflow_definition"]["steps"]["predict"]["run"] = \
        f"edes-{scenario}-predictor-sbml:{VERSION}"
    return base


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def main():
    text = build_model()
    (HERE / "edes.xml").write_text(text, encoding="utf-8")
    checksum = "sha256:" + hashlib.sha256(text.encode()).hexdigest()
    for scenario in SCENARIOS:
        folder = HERE / f"edes-{scenario}-predictor-sbml"
        write_json(folder / "manifest.json", build_manifest(scenario, checksum))
        write_json(folder / "service_manifest.json", build_service(scenario))
    print(f"edes.xml {len(text)} bytes, {checksum}")


if __name__ == "__main__":
    main()
