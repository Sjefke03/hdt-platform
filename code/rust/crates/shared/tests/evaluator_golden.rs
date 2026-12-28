//! The Rust evaluator must agree with the Python one bit for bit, not approximately:
//! rankings are stored, and a verdict has to recompute identically whichever one runs.

use hdt_shared::evaluator::{align, rank, resting_floor, Mode, Series};
use serde_json::{json, Value};

#[test]
fn agrees_with_python() {
    let cases: Vec<Value> = serde_json::from_str(include_str!("evaluator_golden.json")).unwrap();
    assert!(cases.len() >= 80);
    for (i, c) in cases.iter().enumerate() {
        let mode = Mode::parse(c["mode"].as_str().unwrap());
        let measured = Series::from_json(&c["measured"]).unwrap();
        let predicted: Vec<(String, Series)> = c["predicted"]
            .as_object()
            .unwrap()
            .iter()
            .map(|(k, v)| (k.clone(), Series::from_json(v).unwrap()))
            .collect();
        let ranked: Value = rank(&predicted, &measured, mode, 3)
            .iter()
            .map(|(r, s)| json!([r, s.to_json(), s.rmse, s.margin_of_error]))
            .collect();
        assert_eq!(ranked, c["ranked"], "case {i}");
        let points: Value = align(&measured, &predicted[0].1, mode)
            .iter()
            .map(|p| json!([p.t_min, p.predicted, p.residual, p.residual_excursion, p.interpolated]))
            .collect();
        assert_eq!(points, c["points"], "case {i}");
        assert_eq!(json!(resting_floor(&measured)), c["floor"], "case {i}");
    }
}

#[test]
fn mismatched_lengths_are_an_error() {
    let e = Series::from_json(&json!({"timestamps_min": [1, 2], "values": [1]})).unwrap_err();
    assert_eq!(e.to_string(), "series length mismatch: 2 timestamps vs 1 values");
}
