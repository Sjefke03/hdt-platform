"""
Logic tests for the VVUQ predictor fan-out, prediction writeback, and scoring wiring.
The repository is a MagicMock — these cover the pure trigger/scoring logic in
user_data_manager/vvuq.py without a DB.
"""
from unittest.mock import MagicMock

import pytest

import user_data_manager.vvuq as vvuq_mod
from user_data_manager.vvuq import (
    maybe_trigger_sequence_predictors, on_run_complete, run_tournament_scoring,
    settle_on_measurement,
)

SEQ = "HDT-EDES-MEAL-SEQUENCE"   # aggregate input term (test-local literal; no code constant)
DOSE = "HDT-EDES-MEAL-DOSE"      # the source term observations arrive under
GLU = "14749-6"                  # the measured glucose term a forecast is written on
INS = "20448-7"                  # the measured insulin term (second tournament)


def _base_repo():
    """A MagicMock repo wired so a sequence predictor can fire for two methods, discovered
    structurally (get_predictors_for_source_term) via the DERIVED_FROM trigger relation."""
    repo = MagicMock()
    repo.get_predictors_for_source_term.return_value = [
        {"executable_id": "edes-ogtt4", "service_version_id": "sv-4",
         "sequence_term": SEQ, "source_term": DOSE},
        {"executable_id": "edes-ogtt3", "service_version_id": "sv-3",
         "sequence_term": SEQ, "source_term": DOSE},
    ]
    repo.get_verified_meal_sequence.return_value = {
        "meals": [{"clock_min": 0.0, "dose": 75.0}, {"clock_min": 240.0, "dose": 60.0}],
        "now_min": 480.0, "t0_iso": "2026-06-16T08:00:00+00:00",
        "day_iso": "2026-06-16T08:00:00+00:00",
    }
    # both methods have a params bundle (CONCEPT input) + the sequence input
    repo.get_service_input_terms.return_value = [
        {"code": "HDT-EDES-PARAMS", "operational_type": None, "is_required": True, "attributes": {}},
        {"code": SEQ, "operational_type": "VALUE", "data_type": "TIME_SERIES", "is_required": True, "attributes": {}},
    ]
    repo.get_input_bundle.return_value = {"k1": 0.02, "k5": 0.03, "k6": 1.2}
    repo.get_latest_telemetry_value.return_value = None
    repo.get_workflow_definition.return_value = ("sv", {"steps": []})
    counter = {"n": 0}

    def _create_sr(svid, uid, is_hypothetical=False):
        counter["n"] += 1
        return f"sr-{counter['n']}"
    repo.create_service_request.side_effect = _create_sr
    return repo


def test_predictor_fans_out_per_method_with_sequence_injected():
    repo = _base_repo()
    fired, pending = [], {}
    maybe_trigger_sequence_predictors(repo, lambda p: fired.append(p), pending, "u", DOSE)
    assert len(fired) == 2                                   # one run per method
    for payload in fired:
        # the verified sequence is injected under the predictor's declared aggregate term
        assert SEQ in payload["inputs"]
        assert payload["inputs"][SEQ]["meals"][0]["dose"] == 75.0
    # each run's pending context carries the forecast epoch t0 (for the writeback), no is_cumulative flag
    assert all(ctx.get("t0_iso") == "2026-06-16T08:00:00+00:00" for ctx in pending.values())
    assert all("is_cumulative" not in ctx for ctx in pending.values())


def test_predictor_skips_method_without_params():
    repo = _base_repo()
    repo.get_input_bundle.side_effect = lambda user_id, code, **kw: None  # no params for anyone
    fired = []
    maybe_trigger_sequence_predictors(repo, lambda p: fired.append(p), {}, "u", DOSE)
    assert fired == []   # required CONCEPT bundle missing → neither fires


def test_predictor_no_verified_source_data():
    repo = _base_repo()
    repo.get_verified_meal_sequence.return_value = None
    fired = []
    result = maybe_trigger_sequence_predictors(repo, lambda p: fired.append(p), {}, "u", DOSE)
    assert fired == []
    assert result["triggered"] is False
    assert result["trigger_reason"] == "no_verified_source_data"


def test_predictor_none_derived_from_term():
    repo = _base_repo()
    repo.get_predictors_for_source_term.return_value = []   # nothing DERIVED_FROM this term
    result = maybe_trigger_sequence_predictors(repo, lambda p: None, {}, "u", "SOME-OTHER-TERM")
    assert result["triggered"] is False
    assert result["trigger_reason"] == "no_sequence_predictor"


# ── writeback + recognition + scoring wiring (on_run_complete) ─────────────────

def test_on_run_complete_predictor_schedules_scoring(monkeypatch):
    repo = MagicMock()
    repo.write_run_prediction_observations.return_value = 6          # wrote 6 predicted points
    repo.run_produced_verifiable_terms.return_value = [GLU]          # a verifiable predictor run
    repo.get_verifiable_prediction_terms.return_value = []           # scoring itself is a no-op here
    result = on_run_complete(repo, "u", "sr-1", {GLU: {"timestamps_min": [0], "values": [5.0]}},
                             "2026-06-16T08:00:00+00:00")
    repo.write_run_prediction_observations.assert_called_once_with(
        "u", "sr-1", {GLU: {"timestamps_min": [0], "values": [5.0]}}, "2026-06-16T08:00:00+00:00")
    assert result["written"] == 6
    # a verifiable predictor run reaches scoring (which returns its own no-op here)
    assert result.get("reason") != "not_a_predictor_run"


def test_on_run_complete_non_predictor_is_noop():
    repo = MagicMock()
    repo.write_run_prediction_observations.return_value = 0
    repo.run_produced_verifiable_terms.return_value = []             # not a predictor run
    result = on_run_complete(repo, "u", "sr-1", {}, None)
    assert result["scored"] is False
    assert result["reason"] == "not_a_predictor_run"


def test_run_tournament_scoring_no_verifiable_terms():
    repo = MagicMock()
    repo.get_verifiable_prediction_terms.return_value = []
    result = run_tournament_scoring(repo, "u")
    assert result["scored"] is False
    assert result["reason"] == "no_verifiable_predictions"


def test_run_tournament_scoring_no_measured_overlap():
    repo = MagicMock()
    repo.get_verifiable_prediction_terms.return_value = [
        {"predicted_term": GLU, "measured_term": GLU},
    ]
    repo.get_predicted_series.return_value = {
        "edes-ogtt4": [{"series": {"timestamps_min": [0, 30], "values": [5, 6]},
                        "t0_iso": "2026-06-16T08:00:00", "day_iso": "2026-06-16T08:00:00",
                        "source_run_id": None}],
    }
    repo.get_measured_series.return_value = {"timestamps_min": [], "values": [], "unit": ""}
    result = run_tournament_scoring(repo, "u")
    assert result["scored"] is False
    assert result["reason"] == "no_measured_overlap"


def test_run_tournament_scoring_scopes_to_terms():
    """`terms=` restricts the pass to the requested term(s) — the event-driven settlement path
    scores only the term that just gained data."""
    repo = MagicMock()
    repo.get_verifiable_prediction_terms.return_value = [
        {"predicted_term": GLU, "measured_term": GLU},
        {"predicted_term": INS, "measured_term": INS},
    ]
    seen = {}
    def _fake_predicted(user_id, predicted_term_code=None):
        seen.setdefault("terms", []).append(predicted_term_code)
        return {}   # empty → term skipped after discovery; we only assert which terms were visited
    repo.get_predicted_series.side_effect = _fake_predicted
    run_tournament_scoring(repo, "u", terms={INS})
    assert seen["terms"] == [INS]   # glucose (GLU) filtered out before the predicted read


# ── settle_on_measurement (the MEASUREMENT edge — enrollment + verifiable gate) ─

def test_settle_scores_when_both_gates_pass(monkeypatch):
    repo = MagicMock()
    repo.get_verifiable_prediction_terms.return_value = [{"predicted_term": GLU, "measured_term": GLU}]
    repo.get_enrolled_services_producing_term.return_value = ["edes-cgm"]
    seen = {}
    monkeypatch.setattr(vvuq_mod, "run_tournament_scoring",
                        lambda r, u, terms=None: seen.update(terms=terms) or {"scored": True})
    res = settle_on_measurement(repo, "u", GLU)
    assert res["scored"] is True
    assert seen["terms"] == {GLU}


def test_settle_no_enrolled_producer_is_noop(monkeypatch):
    repo = MagicMock()
    repo.get_verifiable_prediction_terms.return_value = [{"predicted_term": GLU, "measured_term": GLU}]
    repo.get_enrolled_services_producing_term.return_value = []   # gate (a) fails: no model predicts it
    monkeypatch.setattr(vvuq_mod, "run_tournament_scoring",
                        lambda *a, **k: pytest.fail("must not score when no enrolled producer"))
    res = settle_on_measurement(repo, "u", "29463-7")   # body weight
    assert res == {"scored": False, "reason": "no_settleable_terms"}


def test_settle_no_predicted_stream_is_noop(monkeypatch):
    repo = MagicMock()
    repo.get_verifiable_prediction_terms.return_value = []        # gate (b) fails: no forecast yet
    repo.get_enrolled_services_producing_term.return_value = ["edes-cgm"]
    monkeypatch.setattr(vvuq_mod, "run_tournament_scoring",
                        lambda *a, **k: pytest.fail("must not score with no predicted stream"))
    res = settle_on_measurement(repo, "u", GLU)
    assert res == {"scored": False, "reason": "no_settleable_terms"}


def test_settle_scopes_to_settleable_terms(monkeypatch):
    """Given several measured terms, settle only the ones with an enrolled producer AND a
    predicted stream — the others are silently skipped."""
    repo = MagicMock()
    repo.get_verifiable_prediction_terms.return_value = [{"predicted_term": GLU, "measured_term": GLU}]
    repo.get_enrolled_services_producing_term.side_effect = \
        lambda u, c: ["edes-cgm"] if c == GLU else []
    seen = {}
    monkeypatch.setattr(vvuq_mod, "run_tournament_scoring",
                        lambda r, u, terms=None: seen.update(terms=terms) or {"scored": True})
    settle_on_measurement(repo, "u", [GLU, INS])
    assert seen["terms"] == {GLU}   # INS has no predicted stream → excluded


def test_settle_empty_codes_is_noop():
    repo = MagicMock()
    res = settle_on_measurement(repo, "u", [])
    assert res == {"scored": False, "reason": "no_measured_terms"}
    repo.get_verifiable_prediction_terms.assert_not_called()
