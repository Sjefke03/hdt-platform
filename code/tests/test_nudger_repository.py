"""Tests for nudger/repository.py — the pure condition-evaluation logic."""
from types import SimpleNamespace

from nudger.repository import _condition_met, _scalar


def _nf(condition_type, threshold=None):
    return SimpleNamespace(condition_type=condition_type, threshold=threshold)


# ── _scalar ─────────────────────────────────────────────────────────────────

def test_scalar_bare_number():
    assert _scalar(6.5) == 6.5
    assert _scalar(7) == 7.0


def test_scalar_wrapped():
    assert _scalar({"v": 9.1, "unit": "mmol/L"}) == 9.1


def test_scalar_non_numeric_is_none():
    assert _scalar({"series": [[0, 1]]}) is None   # TIME_SERIES
    assert _scalar({"present": True}) is None        # diagnosis/advice dict
    assert _scalar("high") is None
    assert _scalar(True) is None                     # bool is not a measurement


# ── PRESENT ───────────────────────────────────────────────────────────────────

def test_present_dict_with_flag():
    assert _condition_met(_nf("PRESENT"), {"present": True}) is True
    assert _condition_met(_nf("PRESENT"), {"present": False}) is False


def test_present_dict_without_flag_defaults_true():
    assert _condition_met(_nf("PRESENT"), {"name": "X"}) is True


def test_present_truthy_bare():
    assert _condition_met(_nf("PRESENT"), True) is True
    assert _condition_met(_nf("PRESENT"), 0) is False


# ── THRESHOLD_GT / THRESHOLD_LT ─────────────────────────────────────────────────

def test_threshold_gt():
    nf = _nf("THRESHOLD_GT", 11.0)
    assert _condition_met(nf, 11.5) is True
    assert _condition_met(nf, {"v": 12.0}) is True
    assert _condition_met(nf, 11.0) is False   # strict
    assert _condition_met(nf, 9.0) is False


def test_threshold_lt():
    nf = _nf("THRESHOLD_LT", 4.0)
    assert _condition_met(nf, 3.5) is True
    assert _condition_met(nf, 4.0) is False
    assert _condition_met(nf, 5.0) is False


def test_threshold_non_numeric_value_no_match():
    assert _condition_met(_nf("THRESHOLD_GT", 11.0), {"present": True}) is False
    assert _condition_met(_nf("THRESHOLD_GT", 11.0), {"series": [[0, 99]]}) is False


def test_threshold_without_threshold_no_match():
    assert _condition_met(_nf("THRESHOLD_GT", None), 99.0) is False


def test_unknown_condition_no_match():
    assert _condition_met(_nf("WHATEVER"), {"present": True}) is False
