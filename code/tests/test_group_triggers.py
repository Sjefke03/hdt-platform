"""
Tests for observation-group input assembly and group-completeness triggers.
The repository is a MagicMock — these cover the pure, model-agnostic
trigger logic in user_data_manager/logic.py.
"""
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from shared.orm_models import (
    DataType, ObservationGroup, Ontology, OntologySystem, Term, PanelTerm, PanelMember,
)
from user_data_manager.logic import (
    _assemble_inputs, _missing_required,
    maybe_trigger_auto_simulation, maybe_trigger_group_completion,
)
from user_data_manager.repository import _reusable_bundle
from tests.conftest import (seed_app_user, seed_data_type, seed_ontology, seed_ontology_system,
                            seed_value_term)


# ── _assemble_inputs (driven by data_type + attributes, not term-code strings) ──

def test_assemble_inputs_reconstructs_series_from_group():
    repo = MagicMock()
    input_terms = [
        {"code": "14749-6", "operational_type": "VALUE", "data_type": "TIME_SERIES", "is_required": True, "attributes": {}},
        {"code": "HDT-EDES-MEAL-DOSE", "operational_type": "VALUE", "data_type": "SCALAR", "is_required": False, "attributes": {"scale": 1000}},
    ]
    series = {
        "14749-6": {"timestamps_min": [0, 30, 60, 90], "values": [5, 8, 7, 6]},
        "HDT-EDES-MEAL-DOSE": {"timestamps_min": [0], "values": [75]},
    }
    inputs = _assemble_inputs(repo, "u", input_terms, bundles=None, group_series=series)
    assert inputs["14749-6"] == {"timestamps_min": [0, 30, 60, 90], "values": [5, 8, 7, 6]}
    assert inputs["HDT-EDES-MEAL-DOSE"] == {"value": 75000}  # × attributes.scale (g → mg)


def test_assemble_inputs_scalar_analyte_in_group_becomes_curve():
    """Regression: an OGTT panel's glucose/insulin are SCALAR analytes (each draw is
    one scalar observation), but a model consuming the completed panel reads them as
    curves. A multi-draw grouped member must be handed over as {timestamps_min,
    values}, NOT collapsed to its last point — otherwise the EDES estimator gets a
    scalar where it expects a series (KeyError: 'timestamps_min')."""
    repo = MagicMock()
    input_terms = [
        {"code": "14749-6", "operational_type": "VALUE", "data_type": "SCALAR", "is_required": True, "attributes": {}},
        {"code": "20448-7", "operational_type": "VALUE", "data_type": "SCALAR", "is_required": True, "attributes": {}},
    ]
    series = {
        "14749-6": {"timestamps_min": [0, 30, 60, 120], "values": [5.4, 8.6, 8.5, 6.6]},
        "20448-7": {"timestamps_min": [0, 30, 60, 120], "values": [7.9, 64.8, 79.6, 68.7]},
    }
    inputs = _assemble_inputs(repo, "u", input_terms, bundles=None, group_series=series)
    assert inputs["14749-6"] == {"timestamps_min": [0, 30, 60, 120], "values": [5.4, 8.6, 8.5, 6.6]}
    assert inputs["20448-7"] == {"timestamps_min": [0, 30, 60, 120], "values": [7.9, 64.8, 79.6, 68.7]}


def test_assemble_inputs_never_fabricates_a_series():
    """A TIME_SERIES input with no grouped data is omitted (never faked)."""
    repo = MagicMock()
    repo.get_latest_telemetry_value.return_value = 5.5
    input_terms = [{"code": "14749-6", "operational_type": "VALUE", "data_type": "TIME_SERIES", "is_required": True, "attributes": {}}]
    inputs = _assemble_inputs(repo, "u", input_terms)
    assert "14749-6" not in inputs


def test_assemble_inputs_scalar_uses_attributes_scale_and_default():
    repo = MagicMock()
    repo.get_latest_telemetry_value.return_value = 80.0
    # latest telemetry → {value: v × scale (default 1)}
    inputs = _assemble_inputs(repo, "u", [{"code": "29463-7", "operational_type": "VALUE", "data_type": "SCALAR", "attributes": {}}])
    assert inputs["29463-7"] == {"value": 80.0}
    # no telemetry → falls back to attributes.default (× scale)
    repo.get_latest_telemetry_value.return_value = None
    inputs = _assemble_inputs(repo, "u", [{"code": "29463-7", "operational_type": "VALUE", "data_type": "SCALAR", "attributes": {"default": 70}}])
    assert inputs["29463-7"] == {"value": 70}


def test_assemble_inputs_concept_from_bundle():
    repo = MagicMock()
    params = {"k1": 0.02, "k5": 0.03}
    inputs = _assemble_inputs(
        repo, "u",
        [{"code": "HDT-EDES-PARAMS", "operational_type": None, "attributes": {}}],
        bundles={"HDT-EDES-PARAMS": params},
    )
    assert inputs["HDT-EDES-PARAMS"] == params


# ── _missing_required (CONCEPT inputs are exempt, by data_type) ─────────────────

def test_missing_required_exempts_concept():
    input_terms = [
        {"code": "14749-6", "operational_type": "VALUE", "data_type": "TIME_SERIES", "is_required": True},
        {"code": "HDT-EDES-PARAMS", "operational_type": None, "is_required": True},  # bundle-supplied
        {"code": "29463-7", "operational_type": "VALUE", "data_type": "SCALAR", "is_required": False},
    ]
    assert _missing_required(input_terms, {"14749-6": {}}) == []
    assert _missing_required(input_terms, {}) == ["14749-6"]


# ── maybe_trigger_group_completion ──────────────────────────────────────────────

def _ogtt_repo():
    repo = MagicMock()
    repo.get_group_complete_subscriptions.return_value = [
        {"id": "e1", "executable_id": "edes-ogtt4-calibration", "service_version_id": "sv1"},
    ]
    repo.get_group_series.return_value = {
        "14749-6": {"timestamps_min": [0, 30, 60, 90], "values": [5, 8, 7, 6]},
        "20448-7": {"timestamps_min": [0, 30, 60, 90], "values": [10, 40, 30, 20]},
        "HDT-EDES-MEAL-DOSE": {"timestamps_min": [0], "values": [75]},
    }
    # The OGTT estimator declares the OGTT panel itself (SNOMED 113076002, a PANEL operational
    # kind) as its single curve input — the platform hands it the whole group nested.
    repo.get_service_input_terms.return_value = [
        {"code": "113076002", "operational_type": "PANEL", "is_required": True, "attributes": {}},
    ]
    repo.get_workflow_definition.return_value = ("sv1", {"steps": {}, "inputs": {}, "outputs": {}})
    repo.create_service_request.return_value = "sr1"
    return repo


def test_group_completion_fires_once_and_consumes():
    repo = _ogtt_repo()
    produced = []
    res = maybe_trigger_group_completion(
        repo, lambda m: produced.append(m), {}, "u", "g1", "113076002")
    assert res["triggered"] is True
    repo.set_group_status.assert_called_once_with("g1", "CONSUMED")
    # The model receives the OGTT panel as one nested object keyed by member code.
    panel = produced[0]["inputs"]["113076002"]
    assert panel["14749-6"]["values"] == [5, 8, 7, 6]
    assert panel["20448-7"]["values"] == [10, 40, 30, 20]


def test_group_completion_no_subscription():
    repo = MagicMock()
    repo.get_group_complete_subscriptions.return_value = []
    res = maybe_trigger_group_completion(repo, lambda m: None, {}, "u", "g1", "113076002")
    assert res["triggered"] is False
    repo.set_group_status.assert_not_called()


def test_lone_glucose_does_not_fire_series_model():
    """A single basal glucose must NOT fire a model that needs a curve."""
    repo = MagicMock()
    repo.get_trigger_subscriptions.return_value = [
        {"id": "e", "executable_id": "edes-cgm-calibration", "service_version_id": "sv"},
    ]
    repo.get_service_input_terms.return_value = [
        {"code": "14749-6", "operational_type": "VALUE", "data_type": "TIME_SERIES", "is_required": True, "attributes": {}},
    ]
    res = maybe_trigger_auto_simulation(repo, lambda m: None, {}, "u", "14749-6", 5.5)
    assert res["triggered"] is False


# ── Split calibration/prediction: bundle hand-off (generic, via get_input_bundle) ──

def _predictor_repo(bundle):
    """A predictor service that triggers on the meal dose and needs a CONCEPT bundle."""
    repo = MagicMock()
    repo.get_trigger_subscriptions.return_value = [
        {"id": "e", "executable_id": "edes-ogtt4-prediction", "service_version_id": "svp"},
    ]
    repo.get_service_input_terms.return_value = [
        {"code": "HDT-EDES-PARAMS", "operational_type": None, "is_required": True, "attributes": {}},
        {"code": "HDT-EDES-MEAL-DOSE", "operational_type": "VALUE", "data_type": "SCALAR", "is_required": False, "attributes": {"scale": 1000}},
        {"code": "29463-7", "operational_type": "VALUE", "data_type": "SCALAR", "is_required": False, "attributes": {}},
    ]
    repo.get_input_bundle.return_value = bundle
    repo.get_latest_telemetry_value.return_value = 75.0
    repo.get_workflow_definition.return_value = ("svp", {"steps": {}, "inputs": {}, "outputs": {}})
    repo.create_service_request.return_value = "srp"
    return repo


def test_predictor_fires_on_meal_with_bundle():
    params = {"k1": 0.02, "k5": 0.03, "k6": 1.2, "k8": 4.0, "sigma_g": 0.2, "sigma_i": 3.0}
    repo = _predictor_repo(params)
    produced = []
    res = maybe_trigger_auto_simulation(
        repo, lambda m: produced.append(m), {}, "u", "HDT-EDES-MEAL-DOSE", 75.0)
    assert res["triggered"] is True
    repo.get_input_bundle.assert_called_with("u", "HDT-EDES-PARAMS")
    assert produced[0]["inputs"]["HDT-EDES-PARAMS"] == params
    assert produced[0]["inputs"]["HDT-EDES-MEAL-DOSE"] == {"value": 75000.0}


def test_predictor_skips_when_required_bundle_missing():
    repo = _predictor_repo(None)  # no bundle produced yet
    res = maybe_trigger_auto_simulation(repo, lambda m: None, {}, "u", "HDT-EDES-MEAL-DOSE", 75.0)
    assert res["triggered"] is False


# ── Pure helpers (repository) ───────────────────────────────────────────────────

def test_reusable_bundle_by_ontology_metadata():
    # CONCEPT + OUTPUT role → a reusable bundle
    assert _reusable_bundle(SimpleNamespace(term_class="CONCEPT", attributes={"io_type": "OUTPUT"})) is True
    # CONCEPT defaults to OUTPUT when io_type absent
    assert _reusable_bundle(SimpleNamespace(term_class="CONCEPT", attributes={})) is True
    # CONCEPT but a DIAGNOSIS/ADVICE → not a reusable bundle
    assert _reusable_bundle(SimpleNamespace(term_class="CONCEPT", attributes={"io_type": "DIAGNOSIS"})) is False
    # OBSERVABLE trajectory → not a bundle
    assert _reusable_bundle(SimpleNamespace(term_class="OBSERVABLE", attributes={"io_type": "OUTPUT"})) is False
    assert _reusable_bundle(None) is False


# ── OGTT atomic-post + panel validation (repo-level) ───────────────────

_PANEL = "113076002"
_COMPLETENESS = {"required_members": [{"code": "14749-6", "min_points": 3},
                                      {"code": "20448-7", "min_points": 3}]}


def _seed_ogtt_panel(s):
    """Seed the OGTT panel as an operational panel_term + its analyte value_term members
    with panel_member completeness rules (v2 §1 / C3) — the source _panel_completeness reads."""
    ont = seed_ontology(s)
    sys_ = seed_ontology_system(s, ont.id, "HDT", "1.0.0")
    scalar = seed_data_type(s, "SCALAR")
    # The panel itself carries no data_type (v2 §1 / C2); its scalar analyte members do (value_term).
    panel = Term(id=uuid.uuid4(), system_id=sys_.id, code=_PANEL,
                 display_name="Glucose tolerance test", term_class="STRUCTURAL", attributes={})
    s.add(panel); s.flush()
    s.add(PanelTerm(term_id=panel.id)); s.flush()
    for member in _COMPLETENESS["required_members"]:
        m = Term(id=uuid.uuid4(), system_id=sys_.id, code=member["code"],
                 display_name=member["code"], term_class="OBSERVABLE", attributes={})
        s.add(m); s.flush()
        seed_value_term(s, m.id, scalar.id)
        s.add(PanelMember(panel_term_id=panel.id, member_term_id=m.id,
                          min_points=member["min_points"]))
    s.flush()


def _ogtt_members(n_glucose=3, n_insulin=3):
    members = [{"loinc_code": "14749-6", "unit": "mmol/L", "t_min": 30 * i, "value": 5.0 + i}
               for i in range(n_glucose)]
    members += [{"loinc_code": "20448-7", "unit": "mU/L", "t_min": 30 * i, "value": 10.0 + i}
                for i in range(n_insulin)]
    return members


def test_submit_observation_group_complete_marks_complete(user_repo, db_session_factory):
    """A valid atomic batch is written as ONE group marked COMPLETE on post — no
    incremental count-promotion."""
    with db_session_factory() as s:
        seed_app_user(s, "u-ogtt")
        _seed_ogtt_panel(s)
        s.commit()
    result = user_repo.submit_observation_group("u-ogtt", _PANEL, _ogtt_members(), "OGTT")
    assert result["status"] == "COMPLETE"
    assert result["saved"] == 6
    with db_session_factory() as s:
        groups = s.query(ObservationGroup).all()
        assert len(groups) == 1
        assert groups[0].status == "COMPLETE"
        assert groups[0].group_type == "OGTT"


def test_submit_observation_group_incomplete_is_rejected(user_repo, db_session_factory):
    """A batch missing a required member raises and creates NO group (validate-first)."""
    with db_session_factory() as s:
        seed_app_user(s, "u-bad")
        _seed_ogtt_panel(s)
        s.commit()
    with pytest.raises(ValueError):
        user_repo.submit_observation_group("u-bad", _PANEL, _ogtt_members(n_insulin=0), "OGTT")
    with db_session_factory() as s:
        assert s.query(ObservationGroup).count() == 0      # nothing created on rejection


def test_validate_panel_members_predicate(user_repo, db_session_factory):
    """validate_panel_members is a pure schema check: passes when satisfied, raises for a
    missing/under-min member and for an unknown panel."""
    with db_session_factory() as s:
        _seed_ogtt_panel(s)
        s.commit()
    user_repo.validate_panel_members(_PANEL, _ogtt_members())          # complete → no raise
    with pytest.raises(ValueError):
        user_repo.validate_panel_members(_PANEL, _ogtt_members(n_glucose=2))   # under min
    with pytest.raises(ValueError):
        user_repo.validate_panel_members("NO-SUCH-PANEL", _ogtt_members())     # unknown panel
