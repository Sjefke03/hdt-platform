//! The engine against the reference fixtures, the same bar the Python runner is held to
//! (`code/tests/test_sbml_reference_fixtures.py`). Needs a checkout of the models:
//!
//!     HDT_SBML_MODELS=../hdt-test-models/sbml_models cargo test -p hdt-sbml -- --nocapture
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

/// The EDES predictors against the Julia model they were converted from. They live in this
/// repository, so this one always runs.
#[test]
fn edes_matches_the_julia_model() {
    let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../../../services/edes_service/sbml");
    let (cases, checks, failures) =
        hdt_sbml::fixtures::check(&root, &mut |line| println!("{line}")).expect("the fixtures run");
    assert!(failures.is_empty(), "{} of {checks} checks differ:\n{}", failures.len(), failures.join("\n"));
    assert_eq!(cases, 23);
}
