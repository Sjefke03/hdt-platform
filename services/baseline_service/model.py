"""baseline — a cheap, dependency-free Python glucose model that imitates EDES.

A deliberately simple *impulse-response superposition* model, registered through the
SAME ontology-as-runtime-contract as the EDES Julia ODE so it competes head-to-head in
the VVUQ glucose tournament (method tag "baseline"). It is the platform's model-agnostic
proof + the tournament's independent baseline comparator. See
Projects/Thesis/validation-strategy.md (Pillars 1 & 2b).

Two modes (one image each, dispatched by --mode), mirroring EDES's universal runner:

  estimate   — calibrate from an OGTT panel: read the plasma-glucose curve, extract a
               closed-form impulse-response (no ODE, no optimiser) and emit a fitted
               parameter bundle + the fitted single-meal trajectory.
  cumulative — predict a day's food→glucose response: linearly superimpose one impulse
               response per logged meal on the patient's basal, emit the CGM-comparable
               cumulative glucose series scored against the patient's CGM.

Container IO contract (identical to the other models): read /data/input.json, write
/data/output.json keyed by the native output names the service manifest maps to ontology
terms. Args arrive via the Dockerfile ENTRYPOINT.

The kernel is a normalised two-exponential surge h(s) = (e^-s/td - e^-s/tr)/kmax, s>=0,
peaking at 1 at the observed time-to-peak — so a 75 g OGTT reproduces its peak excursion
and an arbitrary meal scales linearly with its carbohydrate grams.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import sys

INPUT_DIR = os.environ.get("BASELINE_INPUT_DIR", "/data")
OUTPUT_DIR = os.environ.get("BASELINE_OUTPUT_DIR", "/data")
INPUT_PATH = os.path.join(INPUT_DIR, "input.json")
OUTPUT_PATH = os.path.join(OUTPUT_DIR, "output.json")

OGTT_PANEL = "113076002"      # SNOMED Glucose tolerance test panel
GLUCOSE = "14749-6"           # LOINC plasma glucose
PARAMS_KEY = "HDT-BASELINE-PARAMS"
MEAL_SEQUENCE_KEY = "HDT-EDES-MEAL-SEQUENCE"
GLUCOSE_TERM = "14749-6"      # this model predicts glucose; pick its basal from the per-term map
OGTT_LOAD_G = 75.0            # standard oral glucose load (grams)
DT_MIN = 5.0                  # output sampling resolution (>=3 points overlap the CGM stream)


def _glucose_basal(seq: dict, default: float) -> float:
    """The glucose resting floor from the meal sequence. The platform sends a per-term basal
    MAP ({term_code: value}); a bare scalar is the legacy glucose-only form. Falls back to
    `default` when neither carries a usable glucose basal."""
    b = seq.get("basal")
    if isinstance(b, dict):
        b = b.get(GLUCOSE_TERM)
    return float(b) if b is not None else default


# ── Impulse-response kernel ──────────────────────────────────────────────────

def _kernel_raw(s: float, tau_r: float, tau_d: float) -> float:
    """Un-normalised two-exponential surge: rise (tau_r) then decay (tau_d). 0 for s<0."""
    if s < 0:
        return 0.0
    return math.exp(-s / tau_d) - math.exp(-s / tau_r)


def _kernel_peak_value(tau_r: float, tau_d: float) -> float:
    """Max of the un-normalised kernel (so the normalised kernel peaks at exactly 1)."""
    horizon = int(max(4.0 * tau_d, 60.0))
    return max((_kernel_raw(float(s), tau_r, tau_d) for s in range(0, horizon + 1)), default=1.0) or 1.0


def _kernel(s: float, tau_r: float, tau_d: float, kmax: float) -> float:
    return _kernel_raw(s, tau_r, tau_d) / kmax if kmax > 0 else 0.0


def _analytic_peak_time(tau_r: float, tau_d: float) -> float:
    """Time at which the un-normalised kernel peaks (tau_d > tau_r required)."""
    if tau_d <= tau_r:
        return 0.0
    return (tau_r * tau_d / (tau_d - tau_r)) * math.log(tau_d / tau_r)


# ── Tolerant input parsing ───────────────────────────────────────────────────

def _series(obj) -> tuple[list, list]:
    """Extract (times_min, values) from any of the shapes the platform may deliver:
    {timestamps_min, values}, {series:[{t_min,value}]}, or a raw list of points."""
    if isinstance(obj, dict):
        if "timestamps_min" in obj and "values" in obj:
            return list(obj["timestamps_min"]), [float(v) for v in obj["values"]]
        if isinstance(obj.get("series"), list):
            obj = obj["series"]
        else:
            return [], []
    if not isinstance(obj, list):
        return [], []
    ts, vs = [], []
    for pt in obj:
        if not isinstance(pt, dict):
            continue
        t = pt.get("t_min", pt.get("timestamp_min", pt.get("t")))
        v = pt.get("value", pt.get("v"))
        if t is not None and v is not None:
            ts.append(float(t))
            vs.append(float(v))
    return ts, vs


def _glucose_curve(inputs: dict) -> tuple[list, list]:
    """Read the plasma-glucose curve from the OGTT panel (nested), or a flat fallback."""
    node = inputs.get(OGTT_PANEL)
    if isinstance(node, dict) and GLUCOSE in node:
        return _series(node[GLUCOSE])
    if GLUCOSE in inputs:
        return _series(inputs[GLUCOSE])
    if isinstance(node, dict):  # panel delivered already as the glucose member
        return _series(node)
    return [], []


def _extract_params(obj) -> dict:
    """Unwrap the fitted-parameter bundle from common wrapper shapes."""
    keys = ("G0", "A", "tau_r", "tau_d")
    if isinstance(obj, dict):
        if all(k in obj for k in keys):
            return {k: float(obj[k]) for k in keys}
        for w in ("value", "params", "v", "fitted_parameters"):
            if isinstance(obj.get(w), dict):
                return _extract_params(obj[w])
    raise ValueError(f"baseline params not found in input bundle: {obj!r}")


# ── Modes ────────────────────────────────────────────────────────────────────

def estimate(inputs: dict) -> dict:
    """Calibrate a closed-form impulse-response from the OGTT glucose curve."""
    times, vals = _glucose_curve(inputs)
    if len(vals) < 2:
        raise ValueError("estimate mode requires an OGTT glucose curve with >=2 points")

    g0 = vals[0]
    peak = max(vals)
    t_peak = times[vals.index(peak)]
    a_per_g = max(0.0, peak - g0) / OGTT_LOAD_G   # excursion per gram (normalised kernel peaks at 1)

    # Decay constant tau_d from a log-linear fit of the post-peak excursion; default/clamp.
    tau_d = _fit_decay(times, vals, t_peak, peak, g0)
    # Rise constant tau_r chosen (cheap grid, no optimiser) so the kernel peaks at t_peak.
    tau_r = _fit_rise(t_peak, tau_d)

    params = {"G0": g0, "A": a_per_g, "tau_r": tau_r, "tau_d": tau_d}

    # Fitted single-meal (75 g) trajectory over 0..240 min — the calibration-view curve.
    kmax = _kernel_peak_value(tau_r, tau_d)
    ts = [DT_MIN * i for i in range(0, int(240.0 / DT_MIN) + 1)]
    fit_vals = [g0 + OGTT_LOAD_G * a_per_g * _kernel(t, tau_r, tau_d, kmax) for t in ts]

    return {
        "fitted_parameters": params,
        "plasma_glucose_sim": {"timestamps_min": ts, "values": fit_vals},
    }


def _fit_decay(times: list, vals: list, t_peak: float, peak: float, g0: float) -> float:
    """tau_d from log-linear regression of ln(excursion) over the post-peak samples."""
    xs, ys = [], []
    span = max(peak - g0, 1e-6)
    for t, v in zip(times, vals):
        if t > t_peak and (v - g0) > 0.05 * span:
            xs.append(t - t_peak)
            ys.append(math.log((v - g0) / span))
    if len(xs) >= 2:
        n = len(xs)
        sx, sy = sum(xs), sum(ys)
        sxx = sum(x * x for x in xs)
        sxy = sum(x * y for x, y in zip(xs, ys))
        denom = n * sxx - sx * sx
        slope = (n * sxy - sx * sy) / denom if abs(denom) > 1e-9 else 0.0
        tau_d = -1.0 / slope if slope < -1e-6 else 60.0
    else:
        tau_d = 60.0
    return min(180.0, max(20.0, tau_d))


def _fit_rise(t_peak: float, tau_d: float) -> float:
    """Pick tau_r in (1, tau_d) so the kernel's analytic peak lands at t_peak (cheap grid)."""
    target = max(5.0, t_peak)
    best_tr, best_err = max(1.0, tau_d * 0.3), float("inf")
    steps = 60
    hi = max(2.0, tau_d - 0.5)
    for i in range(1, steps + 1):
        tr = 1.0 + (hi - 1.0) * i / steps
        err = abs(_analytic_peak_time(tr, tau_d) - target)
        if err < best_err:
            best_err, best_tr = err, tr
    return best_tr


def cumulative(inputs: dict) -> dict:
    """Superimpose one impulse response per meal on basal → cumulative glucose series."""
    params = _extract_params(inputs.get(PARAMS_KEY))
    seq = inputs.get(MEAL_SEQUENCE_KEY) or {}
    if not isinstance(seq, dict):
        raise ValueError("cumulative mode requires HDT-EDES-MEAL-SEQUENCE")

    g0, a_per_g = params["G0"], params["A"]
    tau_r, tau_d = params["tau_r"], params["tau_d"]
    kmax = _kernel_peak_value(tau_r, tau_d)

    meals = seq.get("meals") or []
    basal = _glucose_basal(seq, g0)
    last_meal = max((float(m.get("clock_min", 0)) for m in meals), default=0.0)
    now = float(seq.get("now_min", last_meal + 240.0))

    ts, vals = [], []
    t = 0.0
    while t <= now + 1e-9:
        g = basal
        for m in meals:
            dose = float(m.get("dose", 0.0))
            t_m = float(m.get("clock_min", 0.0))
            g += dose * a_per_g * _kernel(t - t_m, tau_r, tau_d, kmax)
        ts.append(t)
        vals.append(g)
        t += DT_MIN

    return {"cumulative_glucose_sim": {"timestamps_min": ts, "values": vals}}


# ── Entrypoint ───────────────────────────────────────────────────────────────

def main() -> int:
    ap = argparse.ArgumentParser(description="baseline cheap glucose model")
    ap.add_argument("--mode", required=True, choices=["estimate", "cumulative"])
    args = ap.parse_args()

    try:
        with open(INPUT_PATH) as f:
            inputs = json.load(f)
    except Exception as exc:  # noqa: BLE001
        print(f"[baseline] failed to read {INPUT_PATH}: {exc}", file=sys.stderr)
        return 1

    try:
        outputs = estimate(inputs) if args.mode == "estimate" else cumulative(inputs)
    except Exception as exc:  # noqa: BLE001
        print(f"[baseline] {args.mode} failed: {exc}", file=sys.stderr)
        return 1

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    with open(OUTPUT_PATH, "w") as f:
        json.dump(outputs, f, indent=2)
    print(f"[baseline] {args.mode} OK → {OUTPUT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
