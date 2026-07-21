"""Pure unit tests for shared.evaluator — the metric math, basal extraction,
resampling, and the fairness traps. No DB, no I/O."""

import math
import pytest

from shared.evaluator import (
    Series, extract_basal, resample_onto, score_method, align, resting_floor,
)


def _series(ts, vs, unit="mmol/L"):
    return {"timestamps_min": list(ts), "values": list(vs), "unit": unit}


# ── Perfect prediction scores ~0 ──────────────────────────────────────────────

def test_perfect_prediction_scores_zero():
    ts = [0, 15, 30, 45, 60, 90, 120, 150, 180]
    vs = [5.0, 6.0, 7.5, 7.0, 6.5, 6.0, 5.5, 5.2, 5.0]
    s = score_method(_series(ts, vs), _series(ts, vs), method="perfect",
                     mode="absolute", min_points=1)
    assert s.rmse < 1e-9
    assert s.mae < 1e-9
    assert s.mard_pct < 1e-9
    assert abs(s.bias) < 1e-9
    assert s.margin_of_error < 1e-9
    assert s.sufficient is True


# ── Known RMSE / MAE / bias (constant offset, absolute mode) ──────────────────

def test_known_rmse_mae_bias_absolute():
    ts = [0, 30, 60]
    cgm = _series(ts, [5.0, 6.0, 7.0])
    pred = _series(ts, [5.5, 6.5, 7.5])     # uniform +0.5
    s = score_method(cgm, pred, method="m", mode="absolute", min_points=1)
    assert s.rmse == pytest.approx(0.5, abs=1e-9)
    assert s.mae == pytest.approx(0.5, abs=1e-9)
    assert s.bias == pytest.approx(0.5, abs=1e-9)        # signed offset
    assert s.residual_sd == pytest.approx(0.0, abs=1e-9)  # no spread, pure offset


# ── Excursion mode removes a constant calibration offset (fairness) ───────────

def test_excursion_mode_neutralizes_constant_offset():
    ts = [0, 30, 60]
    cgm = _series(ts, [5.0, 6.0, 7.0])
    pred = _series(ts, [5.5, 6.5, 7.5])     # +0.5 everywhere → pure offset
    s_abs = score_method(cgm, pred, method="m", mode="absolute", min_points=1)
    s_exc = score_method(cgm, pred, method="m", mode="excursion", min_points=1)
    # absolute penalizes the offset; excursion (basal-subtracted) sees no error
    assert s_abs.rmse == pytest.approx(0.5, abs=1e-9)
    assert s_exc.rmse < 1e-9
    # MARD is always vs absolute CGM, independent of mode
    assert s_exc.mard_pct > 0.0


# ── MARD is computed on absolute glucose ──────────────────────────────────────

def test_known_mard():
    ts = [0, 30]
    cgm = _series(ts, [5.0, 10.0])
    pred = _series(ts, [5.5, 9.0])          # |0.5|/5=0.1 ; |1|/10=0.1
    s = score_method(cgm, pred, method="m", mode="absolute", min_points=1)
    assert s.mard_pct == pytest.approx(10.0, abs=1e-9)


# ── Margin of error = 1.96 * residual SD (de-biased band) ─────────────────────

def test_margin_of_error_from_residual_sd():
    ts = [0, 30, 60, 90]
    cgm = _series(ts, [5.0, 5.0, 5.0, 5.0])
    pred = _series(ts, [6.0, 4.0, 6.0, 4.0])   # residuals +1,-1,+1,-1
    s = score_method(cgm, pred, method="m", mode="absolute", min_points=1)
    assert abs(s.bias) < 1e-9
    assert s.residual_sd == pytest.approx(1.0, abs=1e-9)
    assert s.margin_of_error == pytest.approx(1.959963984540054, abs=1e-6)
    assert s.rmse == pytest.approx(1.0, abs=1e-9)


# ── Basal: the default flat floor holds at the resting level (regression) ─────

def test_basal_flat_floor_is_constant_across_meals():
    """The default ``flat_floor`` is ONE resting level for the whole window — it does
    not move with the meals at all (the 'make the basal even less sensitive' contract)."""
    ts = list(range(0, 361, 5))
    vs = [9.0 if 60 <= t <= 210 else 5.0 for t in ts]   # broad 150-min meal response
    floor = extract_basal(_series(ts, vs))               # default: flat_floor
    assert max(floor.values) - min(floor.values) < 1e-9  # perfectly flat
    assert floor.values[0] == pytest.approx(5.0, abs=0.3)  # at the fasting level


def test_basal_floor_ignores_sustained_postprandial_elevation():
    """The lurching-basal bug: a 150-min meal response dominates a centred window, so
    the rolling MEDIAN climbs into the excursion. The default floor stays at fasting."""
    ts = list(range(0, 361, 5))
    vs = [9.0 if 60 <= t <= 210 else 5.0 for t in ts]   # broad meal response on a 5.0 floor
    floor = extract_basal(_series(ts, vs))                       # default: flat resting floor
    median = extract_basal(_series(ts, vs), method="rolling_median")

    def at(profile, target):
        k = min(range(len(profile.timestamps_min)),
                key=lambda i: abs(profile.timestamps_min[i] - target))
        return profile.values[k]

    assert at(median, 135) > 7.0                          # median dragged up into the meal
    assert at(floor, 135) == pytest.approx(5.0, abs=0.5)  # floor holds at fasting


def test_resting_floor_is_p10_value_and_dropout_robust():
    """The shared resting-floor scalar (used by the EDES anchor AND the chart reference)
    is the p10 VALUE — near the trace floor, and a lone dropout sits below it."""
    ts = list(range(0, 245, 5))
    vs = [5.0] * len(ts)
    assert resting_floor(_series(ts, vs)) == pytest.approx(5.0, abs=1e-9)
    vs[ts.index(100)] = 1.0                                  # one dropout
    assert resting_floor(_series(ts, vs)) == pytest.approx(5.0, abs=1e-9)  # ignored
    assert resting_floor(_series([], [])) is None


def test_basal_floor_rejects_single_dropout():
    """A lone low CGM dropout must not drag the floor down — the p10 *value* sits
    above a single sub-percentile outlier, so the dropout is invisible to it."""
    ts = list(range(0, 245, 5))
    vs = [5.0] * len(ts)
    vs[ts.index(100)] = 1.0                               # single noisy dropout
    floor = extract_basal(_series(ts, vs))
    assert all(v == pytest.approx(5.0, abs=0.6) for v in floor.values)


# ── Basal: rolling median is robust to short postprandial bumps ───────────────

def test_basal_median_below_mean_over_bump():
    ts = list(range(0, 245, 5))
    vs = [10.0 if 90 <= t <= 120 else 5.0 for t in ts]   # short bump on a flat 5 baseline
    med = extract_basal(_series(ts, vs), method="rolling_median")
    mean = extract_basal(_series(ts, vs), method="rolling_mean")
    # at the knot nearest the bump center, the median sits at baseline, the mean is dragged up
    i = min(range(len(med.timestamps_min)), key=lambda k: abs(med.timestamps_min[k] - 105))
    j = min(range(len(mean.timestamps_min)), key=lambda k: abs(mean.timestamps_min[k] - 105))
    assert med.values[i] < mean.values[j]
    assert med.values[i] == pytest.approx(5.0, abs=1e-9)


def test_basal_flat_recovers_level():
    ts = list(range(0, 200, 10))
    b = extract_basal(_series(ts, [5.5] * len(ts)))
    assert all(abs(v - 5.5) < 1e-9 for v in b.values)
    assert len(b.values) > 0


# ── Basal: gaps produce holes, not fabricated knots ───────────────────────────

def test_basal_gap_leaves_hole():
    # samples 0..60, then a 120-min hole, then 180..240
    ts = [0, 15, 30, 45, 60, 180, 195, 210, 225, 240]
    b = extract_basal(_series(ts, [5.0] * len(ts)), step_min=15.0, max_gap_min=30.0)
    # no knot should land deep inside the hole (nearest sample > 30 min away)
    assert not any(100 < t < 140 for t in b.timestamps_min)
    # and the profile should show a gap larger than a couple of steps
    gaps = [b.timestamps_min[k + 1] - b.timestamps_min[k] for k in range(len(b.timestamps_min) - 1)]
    assert max(gaps) > 30.0


# ── Resampling: interpolate inside, drop outside (no extrapolation) ───────────

def test_resample_interpolates_and_drops_out_of_range():
    src = Series([0.0, 60.0], [5.0, 11.0], "mmol/L")
    vals, interp = resample_onto([0.0, 30.0, 90.0], src)
    assert vals[0] == pytest.approx(5.0)      # native node
    assert interp[0] is False
    assert vals[1] == pytest.approx(8.0)      # midpoint interpolation
    assert interp[1] is True
    assert vals[2] is None                    # beyond range → no extrapolation


def test_align_drops_non_overlapping_cgm():
    cgm = _series([0, 30, 60, 300], [5, 6, 7, 8])   # 300 is beyond the prediction
    pred = _series([0, 30, 60], [5, 6, 7])
    pts = align(cgm, pred, mode="absolute")
    assert len(pts) == 3                       # the 300-min CGM point is dropped, not scored as 0
    assert all(p.t_min <= 60 for p in pts)


# ── Sufficiency gate ──────────────────────────────────────────────────────────

def test_insufficient_points_flagged():
    ts = [0, 30, 60]
    s = score_method(_series(ts, [5, 6, 7]), _series(ts, [5, 6, 7]),
                     method="m", mode="absolute", min_points=6)
    assert s.n_points == 3
    assert s.sufficient is False
