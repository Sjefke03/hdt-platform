"""flat_baseline — the VVUQ tournament's no-skill floor.

A deliberately trivial model: it predicts a CONSTANT glucose series at the patient's
p10 resting-floor basal across the whole day window, ignoring the meals entirely. It is
registered through the SAME ontology-as-runtime-contract as EDES and the impulse-response
baseline, so it competes head-to-head in the glucose tournament (method tag "flat") as the
no-skill reference a real model must beat — if a mechanistic model cannot lower the RMSE
below a flat line at the resting floor, its "skill" is illusory.

It needs NO calibration and NO measured CGM in-container: the basal and the day window
arrive inside the platform-assembled, day-scoped meal sequence. That makes it compete on
BOTH synthetic-OGTT and real CGM-only patients (which post no OGTT), and makes it a third,
non-mechanistic model-agnosticism demonstration — one step, no parameters, one unchanged
contract.

Container IO contract (identical to the other models): read /data/input.json, write
/data/output.json keyed by the native output name the service manifest maps to the ontology
term. The mode arrives via the Dockerfile ENTRYPOINT.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

INPUT_DIR = os.environ.get("FLAT_INPUT_DIR", "/data")
OUTPUT_DIR = os.environ.get("FLAT_OUTPUT_DIR", "/data")
INPUT_PATH = os.path.join(INPUT_DIR, "input.json")
OUTPUT_PATH = os.path.join(OUTPUT_DIR, "output.json")

MEAL_SEQUENCE_KEY = "HDT-EDES-MEAL-SEQUENCE"
GLUCOSE_TERM = "14749-6"   # this model predicts glucose; pick its basal from the per-term map
DEFAULT_BASAL = 5.5   # mmol/L — fallback only if no CGM-derived basal is present yet
DT_MIN = 5.0          # output sampling resolution (matches the other cumulative models)


def _glucose_basal(seq: dict, default: float) -> float:
    """The glucose resting floor from the meal sequence. The platform sends a per-term basal
    MAP ({term_code: value}); a bare scalar is the legacy glucose-only form. Falls back to
    `default` when neither carries a usable glucose basal."""
    b = seq.get("basal")
    if isinstance(b, dict):
        b = b.get(GLUCOSE_TERM)
    return float(b) if b is not None else default


def cumulative(inputs: dict) -> dict:
    """Emit a constant series at the patient's basal across the day window.

    The basal is the platform's single resting-floor definition (p10 of the day's CGM),
    handed in via the meal sequence. Meals are deliberately ignored — a flat line is the
    whole point of the floor."""
    seq = inputs.get(MEAL_SEQUENCE_KEY) or {}
    if not isinstance(seq, dict):
        raise ValueError("flat cumulative requires HDT-EDES-MEAL-SEQUENCE")

    basal = _glucose_basal(seq, DEFAULT_BASAL)
    meals = seq.get("meals") or []
    last_meal = max((float(m.get("clock_min", 0.0)) for m in meals), default=0.0)
    now = float(seq.get("now_min", last_meal + 240.0))

    ts, vals = [], []
    t = 0.0
    while t <= now + 1e-9:
        ts.append(t)
        vals.append(basal)
        t += DT_MIN

    return {"cumulative_glucose_sim": {"timestamps_min": ts, "values": vals}}


def main() -> int:
    ap = argparse.ArgumentParser(description="flat-baseline no-skill floor model")
    ap.add_argument("--mode", default="cumulative", choices=["cumulative"])
    ap.parse_args()

    try:
        with open(INPUT_PATH) as f:
            inputs = json.load(f)
    except Exception as exc:  # noqa: BLE001
        print(f"[flat-baseline] failed to read {INPUT_PATH}: {exc}", file=sys.stderr)
        return 1

    try:
        outputs = cumulative(inputs)
    except Exception as exc:  # noqa: BLE001
        print(f"[flat-baseline] cumulative failed: {exc}", file=sys.stderr)
        return 1

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    with open(OUTPUT_PATH, "w") as f:
        json.dump(outputs, f, indent=2)
    print(f"[flat-baseline] cumulative OK -> {OUTPUT_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
