"""Pure unit tests for the predictor tournament — ranking, margins, and the
fairness traps (sparse-but-accurate, no-overlap)."""

import math
import pytest

from shared.evaluator import rank_methods


def _series(ts, vs):
    return {"timestamps_min": list(ts), "values": list(vs), "unit": "mmol/L"}


def _bump(t):
    # a postprandial excursion peaking ~4 mmol/L around t=60
    return 4.0 * math.exp(-((t - 60) ** 2) / (2 * 40 ** 2))


def _synthetic_cgm():
    # a baseline ~5 with the postprandial excursion riding on it
    ts = list(range(0, 245, 15))
    return _series(ts, [5.0 + _bump(t) for t in ts])


def test_closer_method_wins_with_smaller_margin():
    cgm = _synthetic_cgm()
    ts = cgm["timestamps_min"]
    # Both share the patient's fasting floor; they differ in EXCURSION amplitude —
    # which is exactly what excursion mode judges (a constant offset would be
    # invisible here, so the methods must differ in shape, not in a fixed bias).
    close = _series(ts, [5.0 + 1.05 * _bump(t) for t in ts])   # excursion 5% too large
    far = _series(ts, [5.0 + 1.60 * _bump(t) for t in ts])     # excursion 60% too large

    t = rank_methods({"close": close, "far": far}, cgm,
                     primary_metric="rmse", mode="excursion", min_points=3)
    assert t.winner == "close"
    ranked = {mr.method: mr for mr in t.ranked}
    assert ranked["close"].rank == 1
    assert ranked["far"].rank == 2
    assert ranked["close"].score.rmse <= ranked["far"].score.rmse
    assert t.n_methods_ranked == 2


def test_sparse_but_accurate_method_is_not_winner():
    cgm = _synthetic_cgm()
    ts = cgm["timestamps_min"]
    dense_ok = _series(ts, [v + 0.5 for v in cgm["values"]])   # full coverage, modest error
    # a method that only overlaps 2 early points but matches them exactly
    sparse = _series(ts[:2], [cgm["values"][0], cgm["values"][1]])

    t = rank_methods({"dense": dense_ok, "sparse": sparse}, cgm,
                     primary_metric="rmse", mode="excursion",
                     min_points=6, min_coverage_ratio=0.5)
    ranked = {mr.method: mr for mr in t.ranked}
    assert ranked["sparse"].rank is None          # excluded despite low raw error
    assert ranked["sparse"].score.sufficient is False
    assert t.winner == "dense"


def test_low_coverage_method_still_ranks_but_is_flagged():
    """Low coverage is a WARNING, not an exclusion: a method with enough points to score
    but covering only part of the window still gets a rank (so a recently-added method
    that fits well isn't buried), flagged low_coverage. Too-few-points stays unranked."""
    cgm = _synthetic_cgm()
    ts = cgm["timestamps_min"]
    full = _series(ts, [5.0 + 1.1 * _bump(t) for t in ts])           # full coverage
    partial = _series(ts[:6], [5.0 + 1.0 * _bump(t) for t in ts[:6]])  # ~35% of the window
    t = rank_methods({"full": full, "partial": partial}, cgm,
                     primary_metric="rmse", mode="absolute", min_points=3, min_coverage_ratio=0.5)
    ranked = {mr.method: mr for mr in t.ranked}
    assert ranked["partial"].rank is not None                 # ranked, not excluded
    assert ranked["partial"].score.low_coverage is True       # but flagged
    assert ranked["full"].score.low_coverage is False
    assert ranked["full"].score.coverage_ratio == pytest.approx(1.0, abs=1e-9)


def test_no_overlap_method_does_not_crash_and_is_unranked():
    cgm = _synthetic_cgm()
    overlapping = _series(cgm["timestamps_min"], [v + 0.3 for v in cgm["values"]])
    disjoint = _series([1000, 1015, 1030], [5.0, 5.0, 5.0])   # entirely outside CGM range

    t = rank_methods({"ok": overlapping, "disjoint": disjoint}, cgm,
                     primary_metric="rmse", mode="excursion", min_points=3)
    ranked = {mr.method: mr for mr in t.ranked}
    assert ranked["disjoint"].score.n_points == 0
    assert ranked["disjoint"].rank is None
    assert t.winner == "ok"


def test_empty_when_no_method_sufficient():
    cgm = _synthetic_cgm()
    only_sparse = _series(cgm["timestamps_min"][:2], cgm["values"][:2])
    t = rank_methods({"sparse": only_sparse}, cgm, min_points=6, mode="excursion")
    assert t.winner is None
    assert t.n_methods_ranked == 0
