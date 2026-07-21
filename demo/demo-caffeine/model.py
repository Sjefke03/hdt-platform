"""demo-caffeine — a trivial new-measurement demo model.

Single-compartment pharmacokinetic decay of plasma caffeine after an oral dose:

    C(t) = (dose / Vd) * exp(-ke * t)        [mg/L]

It exists to demonstrate the platform's low-code / model-agnostic path end to end:
a brand-new measurement type (caffeine, not glucose) is registered through the SAME
ontology-as-runtime-contract as EDES, run by the SAME orchestrator, visualized by the
SAME line-graph widget, and nudged on by the SAME notifier — with no platform code
touched. The exponential is deliberately the simplest thing that "shows a line".

Container IO contract (identical to the other models — see flat_baseline/model.py):
read /data/input.json keyed by ontology term code, write /data/output.json keyed by
the native output name the service manifest maps to the ontology term.
"""
from __future__ import annotations

import json
import math
import os
import sys

INPUT_DIR = os.environ.get("DEMO_INPUT_DIR", "/data")
OUTPUT_DIR = os.environ.get("DEMO_OUTPUT_DIR", "/data")
INPUT_PATH = os.path.join(INPUT_DIR, "input.json")
OUTPUT_PATH = os.path.join(OUTPUT_DIR, "output.json")

DOSE_TERM = "HDT-DEMO-CAFFEINE-DOSE"   # input, mg

# Physiological constants (single-compartment, first-order elimination).
VD_L = 36.0          # volume of distribution (L) ~ 0.5 L/kg * ~72 kg
KE_PER_MIN = 0.0023  # elimination rate (1/min) -> half-life ln(2)/ke ~ 5 h
WINDOW_MIN = 480.0   # simulated horizon (min) = 8 h
DT_MIN = 15.0        # output sampling resolution


def _scalar(raw, default=0.0):
    """Extract a numeric value from whatever shape the platform hands in.

    _assemble_inputs serializes a SCALAR input as {"value": v}; be tolerant of a bare
    number, {"v": v} or {"value": v} so the container also runs on hand-made inputs."""
    if isinstance(raw, bool):
        return float(default)
    if isinstance(raw, (int, float)):
        return float(raw)
    if isinstance(raw, dict):
        for k in ("value", "v"):
            if isinstance(raw.get(k), (int, float)) and not isinstance(raw.get(k), bool):
                return float(raw[k])
    return float(default)


def generate(inputs: dict) -> dict:
    """Emit the caffeine decay curve + the residual level at the horizon end."""
    dose_mg = _scalar(inputs.get(DOSE_TERM), default=80.0)
    # Optional what-if overrides (harmless if absent).
    vd = _scalar(inputs.get("Vd"), default=VD_L) or VD_L
    ke = _scalar(inputs.get("ke"), default=KE_PER_MIN) or KE_PER_MIN
    window = _scalar(inputs.get("window_min"), default=WINDOW_MIN) or WINDOW_MIN

    c0 = dose_mg / vd  # mg/L, concentration immediately after the dose

    ts, vals = [], []
    t = 0.0
    while t <= window + 1e-9:
        ts.append(round(t, 2))
        vals.append(round(c0 * math.exp(-ke * t), 4))
        t += DT_MIN

    level = round(c0 * math.exp(-ke * window), 4)  # residual concentration at horizon end

    return {
        "caffeine_conc": {"timestamps_min": ts, "values": vals},
        "caffeine_level": level,
    }


def main() -> int:
    try:
        with open(INPUT_PATH) as f:
            inputs = json.load(f)
    except Exception as exc:  # noqa: BLE001
        print(f"[demo-caffeine] failed to read {INPUT_PATH}: {exc}", file=sys.stderr)
        return 1

    try:
        outputs = generate(inputs if isinstance(inputs, dict) else {})
    except Exception as exc:  # noqa: BLE001
        print(f"[demo-caffeine] generate failed: {exc}", file=sys.stderr)
        return 1

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    with open(OUTPUT_PATH, "w") as f:
        json.dump(outputs, f, indent=2)
    n = len(outputs["caffeine_conc"]["values"])
    print(f"[demo-caffeine] OK -> {OUTPUT_PATH} "
          f"({n} points, level={outputs['caffeine_level']} mg/L)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
