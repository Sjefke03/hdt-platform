//! The engine against the reference fixtures, the same bar the Python runner is held to
//! (`code/tests/test_sbml_reference_fixtures.py`). Needs a checkout of the models:
//!
//!     HDT_SBML_MODELS=../hdt-test-models/sbml_models cargo test -p hdt-sbml -- --nocapture
use serde_json::{json, Value};

#[test]
fn every_reference_case_matches() {
    let Ok(root) = std::env::var("HDT_SBML_MODELS") else {
        eprintln!("HDT_SBML_MODELS is not set: skipping the reference fixtures");
        return;
    };
    let (cases, checks, failures) =
        hdt_sbml::fixtures::check(std::path::Path::new(&root), &mut |line| println!("{line}"))
            .expect("the fixtures run");
    assert!(failures.is_empty(), "{} of {checks} checks differ:\n{}", failures.len(), failures.join("\n"));
    assert!(cases >= 34, "only {cases} cases were checked");
}

/// The EDES predictors and day curves against the Julia model they were converted from. They
/// live in this repository, so this one always runs.
#[test]
fn edes_matches_the_julia_model() {
    let root = edes();
    let (cases, checks, failures) =
        hdt_sbml::fixtures::check(&root, &mut |line| println!("{line}")).expect("the fixtures run");
    assert!(failures.is_empty(), "{} of {checks} checks differ:\n{}", failures.len(), failures.join("\n"));
    assert_eq!(cases, 23 + 12);
}

fn edes() -> std::path::PathBuf {
    std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../../services/edes_service/sbml")
}

/// An estimator's spec with its document in it. Fewer starts than it ships with: enough here,
/// and quick without optimisation.
fn estimator(scenario: &str) -> Value {
    let folder = edes().join(format!("edes-{scenario}-estimator-sbml"));
    let read = |path: std::path::PathBuf| std::fs::read_to_string(&path).unwrap_or_else(|e| panic!("{path:?}: {e}"));
    let manifest: Value = serde_json::from_str(&read(folder.join("manifest.json"))).unwrap();
    let mut spec = manifest["executable"]["sbml"].clone();
    spec["document"] = read(folder.join(spec["document_path"].as_str().unwrap())).into();
    spec["fit"]["starts"] = json!(12);
    spec
}

/// Measurements read off the Julia model's own curve have to give back the parameters that
/// curve was made with.
#[test]
fn a_fit_finds_the_parameters_the_julia_model_was_given() {
    for (scenario, fitted) in [("ogtt3", &["k1", "k5", "k6"][..]), ("ogtt4", &["k1", "k5", "k6", "k8"])] {
        let path = edes().join(format!("reference/edes-{scenario}-predictor-sbml.json"));
        let reference: Value = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
        let case = &reference["cases"][0];
        let measured = |name: &str| {
            let samples = case["series"][name]["samples"].as_array().unwrap();
            let column = |key: &str| samples.iter().map(|s| s[key].clone()).collect::<Vec<_>>();
            json!({"timestamps_min": column("t_min"), "values": column("value")})
        };
        let panel = json!({"113076002": {
            "14749-6": measured("plasma_glucose_sim"), "20448-7": measured("plasma_insulin_sim")}});
        let spec = estimator(scenario);
        let (outputs, _) = hdt_sbml::run_sbml(&spec, &panel, scenario, 0).unwrap();
        for name in fitted {
            let got = outputs["fitted_parameters"][name].as_f64().unwrap();
            let want = case["resolved_targets"][name].as_f64().unwrap();
            assert!((got / want - 1.0).abs() < 1e-3, "{scenario} {name}: {got}, made with {want}");
        }
        let (again, _) = hdt_sbml::run_sbml(&spec, &panel, scenario, 0).unwrap();
        assert_eq!(outputs, again, "{scenario}: the same measurements give the same answer");
    }
}

/// What the ogtt3 container answers for its own example (`src/scenario.jl`), noise levels
/// included: they follow from the likelihood, which a curve without noise does not test.
#[test]
fn a_fit_gives_the_answer_of_the_julia_estimator() {
    let times = json!([0, 15, 30, 45, 60, 90, 120]);
    let panel = json!({"113076002": {
        "14749-6": {"timestamps_min": times, "values": [5.4, 7.1, 8.6, 8.9, 8.5, 7.6, 6.6]},
        "20448-7": {"timestamps_min": times, "values": [7.9, 36.7, 64.8, 75.6, 79.6, 80.5, 68.7]}}});
    let (outputs, _) = hdt_sbml::run_sbml(&estimator("ogtt3"), &panel, "ogtt3", 0).unwrap();
    for (name, want) in [("k1", 0.01535), ("k5", 0.051146), ("k6", 1.5511), ("sigma_g", 0.040021), ("sigma_i", 16.32)] {
        let got = outputs["fitted_parameters"][name].as_f64().unwrap();
        assert!((got / want - 1.0).abs() < 2e-3, "{name}: {got}, the container says {want}");
    }
    for (name, present) in [("dx_igt", true), ("dx_t2d", false), ("dx_normal_glucose", false), ("dx_normal_ir", true)] {
        assert_eq!(outputs[name]["present"], present, "{name}");
    }
}

/// The cgm container's own example (`src/scenario.jl`), which fits best with more insulin per
/// glucose than the model allows: the answer has to stop at the bound.
#[test]
fn a_fit_stays_within_its_bounds() {
    let times: Vec<f64> = (0..26).map(|i| 5.0 * f64::from(i)).collect();
    let session = json!({"14749-6": {"timestamps_min": times, "values": [
        6.1, 6.2, 6.4, 6.7, 7.1, 7.6, 8.1, 8.5, 8.9, 9.2, 9.4, 9.5, 9.6,
        9.6, 9.5, 9.4, 9.3, 9.2, 9.0, 8.9, 8.8, 8.6, 8.5, 8.3, 8.2, 7.9]}});
    let (outputs, _) = hdt_sbml::run_sbml(&estimator("cgm"), &session, "cgm", 0).unwrap();
    for (name, want) in [("k1", 0.0088054), ("k5", 0.0095559), ("k6", 5.0), ("sigma_g", 0.19847)] {
        let got = outputs["fitted_parameters"][name].as_f64().unwrap();
        assert!((got / want - 1.0).abs() < 2e-3, "{name}: {got}, the container says {want}");
    }
    assert!(outputs["fitted_parameters"]["k6"].as_f64().unwrap() <= 5.0);
}

/// Insulin comes with a CGM session in several shapes, or not at all.
#[test]
fn a_cgm_fit_reports_its_findings() {
    let glucose = json!({"timestamps_min": [0, 30, 60, 90, 120], "values": [6.4, 9.0, 12.0, 11.5, 9.5]});
    for (insulin, homa) in [
        (Value::Null, "2.25"),
        (json!({"value": 12.0}), "3.41"),
        (json!({"value": 12.0, "unit": "mU/L"}), "3.41"),
        (json!({"timestamps_min": [0, 30], "values": [12.0, 50.0]}), "3.41"),
    ] {
        let mut spec = estimator("cgm");
        spec["fit"]["starts"] = json!(2);
        let inputs = json!({"14749-6": glucose, "20448-7": insulin});
        let (outputs, _) = hdt_sbml::run_sbml(&spec, &inputs, "cgm", 0).unwrap();
        assert_eq!(outputs["dx_normal_ir"]["evidence"], format!("HOMA-IR={homa}"));
        let holds = |name: &str| outputs[name]["present"].as_bool().unwrap();
        assert_eq!(holds("dx_insulin_resistance"), homa == "3.41");
        assert_eq!(holds("dx_borderline_ir"), homa == "2.25");
        assert!(holds("dx_elevated_fasting") && !holds("dx_normal_ir") && !holds("dx_normal_bcf"));
        assert!(holds("dx_t2d") && !holds("dx_igt"), "{}", outputs["dx_t2d"]);
        let said = outputs["adv_lifestyle_ir"]["message"].as_str().unwrap();
        assert_eq!(said.is_empty(), !holds("dx_insulin_resistance"), "an advice speaks only when it applies");
        assert_eq!(outputs["dx_elevated_fasting"]["evidence"], "fasting=6.4 mmol/L");
    }
}

#[test]
fn measurements_a_fit_cannot_use_are_refused() {
    let spec = estimator("cgm");
    for (series, why) in [
        (json!({"timestamps_min": [0, 30], "values": [5.0, 6.0]}), "at least 3"),
        (json!({"timestamps_min": [0, 30, 60], "values": [5.0, 6.0]}), "3 times and 2 values"),
        (json!({"timestamps_min": [0, 30, 300], "values": [5.0, 6.0, 5.0]}), "outside the 0 to 240"),
        (json!({"timestamps_min": [0, 30, 60], "values": [5.0, null, 5.0]}), "not a number"),
    ] {
        let err = hdt_sbml::run_sbml(&spec, &json!({"14749-6": series}), "cgm", 0).unwrap_err();
        assert!(format!("{err:#}").contains(why), "{err:#}");
    }
}
