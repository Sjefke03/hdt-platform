"""Model-agnostic VVUQ evaluator — scores a predicted glucose series against a
real CGM stream and ranks competing prediction *methods* (the "tournament").

This is a **pure, stdlib-only** module (``math`` / ``statistics`` / ``bisect``) so
it can be imported by any service (the runtimes ship no numpy) and unit-tested in
isolation. It holds NO state, does NO I/O, and knows nothing about the DB, the
queue, or which model produced a series — the caller supplies the series and
persists the result.

Flowchart Phase 5 lives here:
  * T4 — ``extract_basal``: the resting *floor* of the CGM stream — the level meal
    responses ride on. The default is one **flat** resting level for the whole window
    (a noise-robust low percentile of the day), because basal glucose is
    physiologically stable; a rolling mean/median chases the postprandial peaks and
    makes the basal lurch with the meals.
  * T5 — ``align``: an instantaneous predicted-vs-actual error at each real CGM
    point.
  * accumulate / ``score_method`` / ``rank_methods``: roll the per-point error up
    into a per-method score + a margin of error, then rank the methods.

Fairness rules baked in (see the module tests):
  * Default ``mode="excursion"`` compares each side's deviation *above its own
    basal* — so a method is not penalised for a constant calibration/fasting
    offset (the basal already explains it). ``mode="absolute"`` compares the raw
    curves (and surfaces the offset as ``bias``).
  * No extrapolation: a CGM point outside the predicted series' time range is
    *dropped* (and lowers coverage) — never scored as zero error.
  * A method with too few *points* (``n < min_points``) is flagged
    ``sufficient=False`` and excluded from the ranking — a 2-point RMSE is
    meaningless. **Low coverage does NOT exclude**: a method that simply predicts
    fewer days/points still ranks (so a recently-added method that fits its days
    well isn't buried under longer-running ones), but is flagged ``low_coverage`` so
    the UI can warn that its rank rests on less data.
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple, Union


# ── Data structures ───────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Series:
    """A time series on a minute clock. ``timestamps_min`` strictly increasing."""
    timestamps_min: List[float]
    values: List[float]
    unit: str = ""   # model-agnostic: the real unit rides on the series/term, not a default


@dataclass(frozen=True)
class BasalProfile:
    """Tracked baseline (flowchart S3) — knots where a basal could be estimated."""
    timestamps_min: List[float]
    values: List[float]
    window_min: float
    method: str
    coverage_min: float


@dataclass(frozen=True)
class AlignedPoint:
    """One real CGM point compared to the synchronized predicted value (T5)."""
    t_min: float
    cgm: float
    pred: float
    cgm_basal: Optional[float]
    pred_basal: Optional[float]
    residual: float            # pred - cgm  (absolute)
    residual_excursion: Optional[float]  # (pred-pred_basal) - (cgm-cgm_basal)
    interpolated: bool         # True if pred was linearly interpolated (not a native node)


@dataclass(frozen=True)
class ScoreResult:
    method: str
    mode: str
    n_points: int
    coverage_min: float
    coverage_ratio: float
    rmse: float
    mae: float
    mard_pct: float
    bias: float
    residual_sd: float
    margin_of_error: float     # 95% half-width = 1.96 * residual_sd (de-biased)
    p90_abs_error: float
    sufficient: bool           # enough POINTS to rank (n >= min_points)
    low_coverage: bool         # warning only — covers < min_coverage_ratio of the window
    window_start_min: float
    window_end_min: float


@dataclass(frozen=True)
class MethodRanking:
    method: str
    rank: Optional[int]        # None when the method is not sufficient to rank
    score: ScoreResult


@dataclass(frozen=True)
class Tournament:
    user_scope: str
    primary_metric: str
    mode: str
    unit: str
    ranked: List[MethodRanking]
    winner: Optional[str]
    n_methods_ranked: int


SeriesLike = Union[Series, Dict[str, object], None]

_EPS = 1e-9
_Z95 = 1.959963984540054  # 1.96 — 95% normal half-width


# ── Coercion / normalisation ──────────────────────────────────────────────────

def _as_series(s: SeriesLike) -> Series:
    """Coerce a dict ``{timestamps_min, values, unit}`` or ``Series`` into a clean
    ``Series``: drop non-finite/None pairs, average exact-duplicate timestamps
    (CGM sensors emit dupes), sort ascending. Raises on length mismatch."""
    if s is None:
        return Series([], [], "")
    if isinstance(s, Series):
        ts, vs, unit = list(s.timestamps_min), list(s.values), s.unit
    else:
        ts = list(s.get("timestamps_min", []) or [])  # type: ignore[union-attr]
        vs = list(s.get("values", []) or [])           # type: ignore[union-attr]
        unit = s.get("unit", "")                        # type: ignore[union-attr]
    if len(ts) != len(vs):
        raise ValueError(f"series length mismatch: {len(ts)} timestamps vs {len(vs)} values")

    clean: Dict[float, List[float]] = {}
    order: List[float] = []
    for t, v in zip(ts, vs):
        if t is None or v is None:
            continue
        try:
            tf, vf = float(t), float(v)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(tf) and math.isfinite(vf)):
            continue
        if tf not in clean:
            clean[tf] = []
            order.append(tf)
        clean[tf].append(vf)

    order.sort()
    out_ts = order
    out_vs = [sum(clean[t]) / len(clean[t]) for t in order]
    return Series(out_ts, out_vs, unit if isinstance(unit, str) else "")


# ── Resampling ────────────────────────────────────────────────────────────────

def resample_onto(target_ts: Sequence[float], source: Series,
                  max_extrap_min: float = 0.0) -> Tuple[List[Optional[float]], List[bool]]:
    """Linear-interpolate ``source`` onto ``target_ts``.

    Returns ``(values, was_interp)``. A target time outside
    ``[t0 - max_extrap, t_last + max_extrap]`` yields ``None`` (no extrapolation
    by default) — the caller drops such points. ``was_interp`` is ``False`` only
    when the target lands on a native source node (within 1e-6)."""
    st, sv = source.timestamps_min, source.values
    out: List[Optional[float]] = []
    interp: List[bool] = []
    n = len(st)
    if n == 0:
        return [None] * len(target_ts), [False] * len(target_ts)
    if n == 1:
        for t in target_ts:
            if abs(t - st[0]) <= 1e-6 or abs(t - st[0]) <= max_extrap_min:
                out.append(sv[0]); interp.append(abs(t - st[0]) > 1e-6)
            else:
                out.append(None); interp.append(False)
        return out, interp

    lo, hi = st[0], st[-1]
    for t in target_ts:
        if t < lo - max_extrap_min - 1e-12 or t > hi + max_extrap_min + 1e-12:
            out.append(None); interp.append(False)
            continue
        if t <= lo:
            out.append(sv[0]); interp.append(abs(t - lo) > 1e-6); continue
        if t >= hi:
            out.append(sv[-1]); interp.append(abs(t - hi) > 1e-6); continue
        j = bisect.bisect_right(st, t)
        t0, t1 = st[j - 1], st[j]
        v0, v1 = sv[j - 1], sv[j]
        if abs(t - t0) <= 1e-6:
            out.append(v0); interp.append(False); continue
        if abs(t - t1) <= 1e-6:
            out.append(v1); interp.append(False); continue
        frac = (t - t0) / (t1 - t0) if (t1 - t0) > _EPS else 0.0
        out.append(v0 + frac * (v1 - v0)); interp.append(True)
    return out, interp


# ── Basal extraction (T4) ─────────────────────────────────────────────────────

def extract_basal(series: SeriesLike, window_min: float = 240.0, step_min: float = 15.0,
                  method: str = "flat_floor", max_gap_min: float = 45.0,
                  percentile: float = 10.0) -> BasalProfile:
    """Tracked baseline = the resting **floor** the meal responses ride on, on a
    ``step_min`` grid.

    Default ``method="flat_floor"``: ONE constant resting level for the whole series
    — the ``percentile``-th value of *all* the readings (p10 by default). Basal
    glucose is physiologically stable, so within a day it is treated as a flat line
    at the day's resting floor; this is also the cleanest excursion baseline (it
    never absorbs part of a sustained excursion the way a wandering baseline does)
    and matches the platform's day-anchor ``repository.get_cgm_basal`` — one resting
    level per day. Because the cumulative prediction is day-bucketed, basal can still
    differ *across* days; it just stops lurching *within* one. Using the percentile
    *value* (not the literal minimum, nor a mean of the lowest few) makes a lone
    sub-percentile CGM dropout invisible to the floor — noise-robust by construction.

    Other methods (kept as knobs): ``"low_percentile"`` — the same low quantile over
    a sliding ``window_min`` window (gently follows slow drift, e.g. the dawn
    phenomenon, at the cost of some sensitivity); ``"rolling_median"`` /
    ``"rolling_mean"`` — the window centre, which gets dragged *up* by every
    postprandial peak (the lurching basal; kept only for comparison). A knot whose
    nearest sample is more than ``max_gap_min`` away is omitted (a hole), never
    fabricated."""
    s = _as_series(series)
    st, sv = s.timestamps_min, s.values
    if not st:
        return BasalProfile([], [], window_min, method, 0.0)

    # flat_floor: one resting level for the whole series (computed once, over ALL
    # readings — so a window momentarily dominated by a meal cannot lift it).
    flat_level = _bottom_fraction_median(sv, percentile) if method == "flat_floor" else None

    half = window_min / 2.0
    knot_ts: List[float] = []
    knot_vs: List[float] = []
    t = st[0]
    end = st[-1]
    # Guard against absurd grids
    if step_min <= 0:
        step_min = 15.0
    while t <= end + 1e-9:
        lo, hi = t - half, t + half
        lo_idx = bisect.bisect_left(st, lo)
        hi_idx = bisect.bisect_right(st, hi)
        window_vals = sv[lo_idx:hi_idx]
        # nearest sample to the knot, to enforce max_gap
        nearest = _nearest_gap(st, t)
        if window_vals and nearest <= max_gap_min:
            knot_ts.append(t)
            if method == "flat_floor":            # default: one flat resting level
                knot_vs.append(flat_level)
            elif method == "rolling_mean":
                knot_vs.append(sum(window_vals) / len(window_vals))
            elif method == "rolling_median":
                knot_vs.append(_median(window_vals))
            else:  # "low_percentile": the sliding noise-robust resting floor
                knot_vs.append(_percentile(sorted(window_vals), percentile))
        t += step_min

    coverage = _contiguous_coverage(knot_ts, step_min)
    return BasalProfile(knot_ts, knot_vs, window_min, method, coverage)


def _nearest_gap(sorted_ts: List[float], t: float) -> float:
    j = bisect.bisect_left(sorted_ts, t)
    best = math.inf
    if j < len(sorted_ts):
        best = min(best, abs(sorted_ts[j] - t))
    if j > 0:
        best = min(best, abs(t - sorted_ts[j - 1]))
    return best


def _contiguous_coverage(knot_ts: List[float], step_min: float) -> float:
    if not knot_ts:
        return 0.0
    if len(knot_ts) == 1:
        return 0.0
    total = 0.0
    for a, b in zip(knot_ts, knot_ts[1:]):
        gap = b - a
        if gap <= step_min * 1.5 + 1e-9:   # contiguous knots
            total += gap
    return total


def _median(vals: Sequence[float]) -> float:
    xs = sorted(vals)
    n = len(xs)
    if n == 0:
        return 0.0
    mid = n // 2
    if n % 2:
        return xs[mid]
    return (xs[mid - 1] + xs[mid]) / 2.0


def _percentile(sorted_vals: List[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f)


def _bottom_fraction_median(values: Sequence[float], pct: float = 10.0) -> float:
    """Resting-floor estimator = the **median of the lowest ``pct`` percent** of the readings.
    More robust than a single percentile point: it summarises the whole bottom band by its
    median, so neither a lone dropout nor the exact cut position dominates the floor. Assumes a
    non-empty input; callers guard for empty."""
    xs = sorted(values)
    if not xs:
        return 0.0
    k = max(1, round(len(xs) * pct / 100.0))
    return _median(xs[:k])


def resting_floor(series: SeriesLike, percentile: float = 10.0) -> Optional[float]:
    """The single resting-floor level of a series = the **median of the bottom ``percentile``%**
    of its readings (bottom-10% median by default). Noise-robust: a lone sub-percentile dropout
    is only one of the bottom band, so it cannot pull the floor down, and the median of that band
    is insensitive to the exact cut. This is the ONE definition of "basal" shared across the
    platform — the level a prediction is *anchored* to (``get_cgm_basal``) and the flat reference
    the chart shows. Returns ``None`` for an empty series.

    Basal is a property of the modelled signal (it belongs to the predictor/EDES), NOT a
    scoring artifact — the tournament scores predicted-vs-measured in absolute units and
    never subtracts it."""
    s = _as_series(series)
    if not s.values:
        return None
    return _bottom_fraction_median(s.values, percentile)


# ── Alignment (T5) ────────────────────────────────────────────────────────────

def align(cgm: SeriesLike, predicted: SeriesLike, *, window: Optional[Tuple[float, float]] = None,
          mode: str = "excursion", cgm_basal: Optional[BasalProfile] = None,
          pred_basal: Optional[BasalProfile] = None,
          basal_kwargs: Optional[dict] = None) -> List[AlignedPoint]:
    """For each real CGM point in ``window``, compute the synchronized predicted
    value (linear interp, no extrapolation) and the residual. In ``excursion``
    mode each side's own basal is subtracted (symmetric, fair)."""
    c = _as_series(cgm)
    p = _as_series(predicted)
    bk = basal_kwargs or {}
    if mode == "excursion":
        if cgm_basal is None:
            cgm_basal = extract_basal(c, **bk)
        if pred_basal is None:
            pred_basal = extract_basal(p, **bk)
        cgm_basal_series = Series(cgm_basal.timestamps_min, cgm_basal.values, c.unit)
        pred_basal_series = Series(pred_basal.timestamps_min, pred_basal.values, p.unit)

    ws = window[0] if window else (c.timestamps_min[0] if c.timestamps_min else 0.0)
    we = window[1] if window else (c.timestamps_min[-1] if c.timestamps_min else 0.0)

    pts: List[AlignedPoint] = []
    for t, g in zip(c.timestamps_min, c.values):
        if t < ws - 1e-9 or t > we + 1e-9:
            continue
        pred_vals, interp_flags = resample_onto([t], p)
        pred_val = pred_vals[0]
        if pred_val is None:          # no overlap → drop (never score as 0)
            continue
        residual = pred_val - g
        cb = pb = None
        resid_exc: Optional[float] = None
        if mode == "excursion":
            cb = resample_onto([t], cgm_basal_series)[0][0]
            pb = resample_onto([t], pred_basal_series)[0][0]
            if cb is None or pb is None:   # basal undefined here (gap) → drop in excursion
                continue
            resid_exc = (pred_val - pb) - (g - cb)
        pts.append(AlignedPoint(
            t_min=t, cgm=g, pred=pred_val, cgm_basal=cb, pred_basal=pb,
            residual=residual, residual_excursion=resid_exc, interpolated=interp_flags[0],
        ))
    return pts


# ── Accumulation ──────────────────────────────────────────────────────────────

def _accumulate(points: List[AlignedPoint], mode: str) -> dict:
    """Roll per-point residuals into metrics. ``r`` follows the active mode;
    MARD is *always* computed on the absolute residual / CGM."""
    n = len(points)
    if n == 0:
        return dict(rmse=0.0, mae=0.0, bias=0.0, residual_sd=0.0,
                    margin_of_error=0.0, p90_abs_error=0.0, mard_pct=0.0)
    if mode == "excursion":
        r = [pt.residual_excursion for pt in points]
    else:
        r = [pt.residual for pt in points]
    abs_r = sorted(abs(x) for x in r)
    mean_r = sum(r) / n
    rmse = math.sqrt(sum(x * x for x in r) / n)
    mae = sum(abs_r) / n
    bias = mean_r
    var = sum((x - mean_r) ** 2 for x in r) / n          # population variance around mean
    residual_sd = math.sqrt(var)
    margin = _Z95 * residual_sd
    p90 = _percentile(abs_r, 90.0)
    # MARD always on absolute glucose (reference = CGM); skip near-zero CGM
    ard = [abs(pt.residual) / pt.cgm for pt in points if pt.cgm > _EPS]
    mard_pct = 100.0 * (sum(ard) / len(ard)) if ard else 0.0
    return dict(rmse=rmse, mae=mae, bias=bias, residual_sd=residual_sd,
                margin_of_error=margin, p90_abs_error=p90, mard_pct=mard_pct)


# ── Per-method scoring ────────────────────────────────────────────────────────

def score_method(cgm_series: SeriesLike, predicted_series: SeriesLike,
                 verified_window: Optional[Tuple[float, float]] = None, *,
                 method: str = "", mode: str = "excursion",
                 min_points: int = 6, min_coverage_ratio: float = 0.5,
                 cgm_basal: Optional[BasalProfile] = None,
                 basal_kwargs: Optional[dict] = None) -> ScoreResult:
    """Score one method's predicted series against the patient's CGM over
    ``verified_window`` (default: the CGM span)."""
    c = _as_series(cgm_series)
    p = _as_series(predicted_series)
    if verified_window is not None:
        ws, we = float(verified_window[0]), float(verified_window[1])
    elif c.timestamps_min:
        ws, we = c.timestamps_min[0], c.timestamps_min[-1]
    else:
        ws = we = 0.0

    n_cgm_in_window = sum(1 for t in c.timestamps_min if ws - 1e-9 <= t <= we + 1e-9)
    points = align(c, p, window=(ws, we), mode=mode, cgm_basal=cgm_basal,
                   basal_kwargs=basal_kwargs)
    acc = _accumulate(points, mode)

    n = len(points)
    coverage_min = (points[-1].t_min - points[0].t_min) if n >= 2 else 0.0
    coverage_ratio = (n / n_cgm_in_window) if n_cgm_in_window else 0.0
    # Enough POINTS → rankable. Low coverage is a warning, not an exclusion, so a
    # method scored on fewer days still competes (and can win) on the data it has.
    sufficient = (n >= min_points)
    low_coverage = coverage_ratio < min_coverage_ratio

    return ScoreResult(
        method=method, mode=mode, n_points=n,
        coverage_min=coverage_min, coverage_ratio=coverage_ratio,
        rmse=acc["rmse"], mae=acc["mae"], mard_pct=acc["mard_pct"],
        bias=acc["bias"], residual_sd=acc["residual_sd"],
        margin_of_error=acc["margin_of_error"], p90_abs_error=acc["p90_abs_error"],
        sufficient=sufficient, low_coverage=low_coverage,
        window_start_min=ws, window_end_min=we,
    )


# ── Tournament ────────────────────────────────────────────────────────────────

_METRIC_ATTR = {"rmse": "rmse", "mae": "mae", "mard": "mard_pct", "mard_pct": "mard_pct"}


def rank_methods(predicted_by_method: Dict[str, SeriesLike], cgm_series: SeriesLike,
                 verified_window: Optional[Tuple[float, float]] = None, *,
                 user_scope: str = "", primary_metric: str = "rmse",
                 mode: str = "excursion", min_points: int = 6,
                 min_coverage_ratio: float = 0.5,
                 basal_kwargs: Optional[dict] = None) -> Tournament:
    """Rank competing methods against the SAME CGM, window, and (in excursion
    mode) the SAME CGM basal — identical ground for a fair comparison. Methods
    failing the sufficiency gate are excluded from the ranking (``rank=None``)
    and sorted last, never the winner."""
    c = _as_series(cgm_series)
    if verified_window is not None:
        window = (float(verified_window[0]), float(verified_window[1]))
    elif c.timestamps_min:
        window = (c.timestamps_min[0], c.timestamps_min[-1])
    else:
        window = (0.0, 0.0)

    shared_cgm_basal = extract_basal(c, **(basal_kwargs or {})) if mode == "excursion" else None
    metric_attr = _METRIC_ATTR.get(primary_metric, "rmse")

    scores: List[ScoreResult] = []
    for name, series in predicted_by_method.items():
        scores.append(score_method(
            c, series, window, method=name, mode=mode, min_points=min_points,
            min_coverage_ratio=min_coverage_ratio, cgm_basal=shared_cgm_basal,
            basal_kwargs=basal_kwargs,
        ))

    sufficient = [s for s in scores if s.sufficient]
    insufficient = [s for s in scores if not s.sufficient]

    def sort_key(s: ScoreResult):
        # primary metric, then deterministic tie-breakers
        return (getattr(s, metric_attr), s.mae, s.p90_abs_error, abs(s.bias),
                -s.coverage_ratio, s.method)

    sufficient.sort(key=sort_key)
    insufficient.sort(key=lambda s: s.method)

    ranked: List[MethodRanking] = []
    for i, s in enumerate(sufficient, start=1):
        ranked.append(MethodRanking(method=s.method, rank=i, score=s))
    for s in insufficient:
        ranked.append(MethodRanking(method=s.method, rank=None, score=s))

    winner = sufficient[0].method if sufficient else None
    return Tournament(
        user_scope=user_scope, primary_metric=primary_metric, mode=mode,
        unit=c.unit, ranked=ranked, winner=winner, n_methods_ranked=len(sufficient),
    )


# ── Serialisation helpers (for handlers building read-model payloads) ─────────

def score_to_dict(s: ScoreResult) -> dict:
    return dict(
        method=s.method, mode=s.mode, n_points=s.n_points,
        coverage_min=round(s.coverage_min, 3), coverage_ratio=round(s.coverage_ratio, 4),
        rmse=round(s.rmse, 4), mae=round(s.mae, 4), mard_pct=round(s.mard_pct, 3),
        bias=round(s.bias, 4), residual_sd=round(s.residual_sd, 4),
        margin_of_error=round(s.margin_of_error, 4), p90_abs_error=round(s.p90_abs_error, 4),
        sufficient=s.sufficient, low_coverage=s.low_coverage,
        window_start_min=s.window_start_min, window_end_min=s.window_end_min,
    )


def tournament_to_dict(t: Tournament) -> dict:
    methods = []
    for mr in t.ranked:
        d = score_to_dict(mr.score)
        d["rank"] = mr.rank
        methods.append(d)
    return dict(
        user_scope=t.user_scope, primary_metric=t.primary_metric, mode=t.mode,
        unit=t.unit, winner=t.winner, n_methods_ranked=t.n_methods_ranked,
        methods=methods,
    )
