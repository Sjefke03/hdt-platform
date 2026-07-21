"""
Lung Function Model — HDT test model
Reads /data/input.json, writes /data/output.json.

I/O is keyed by ontology term code (the platform contract).

Inputs (HDT-CARDIO-1.0.0):
  29463-7  patient body weight   kg
  9279-1   breathing rate        breaths/min

Outputs:
  19218-7                  fvc            L      — forced vital capacity (Quanjer simplified)
  20150-9                  fev1           L      — FEV1
  59408-5                  o2_saturation  %      — SpO2 estimate
  HDT-LUNG-FEV1-FVC-RATIO  fev1_fvc_ratio ratio
"""

import json
import sys

INPUT_PATH = "/data/input.json"
OUTPUT_PATH = "/data/output.json"

# Ontology term codes — the I/O keys.
WEIGHT = "29463-7"
BREATHING_RATE = "9279-1"
FVC = "19218-7"
FEV1 = "20150-9"
O2_SATURATION = "59408-5"
FEV1_FVC_RATIO = "HDT-LUNG-FEV1-FVC-RATIO"


def _num(val, default: float) -> float:
    """Read a scalar input that may arrive bare or wrapped as {"value": n}/{"v": n}."""
    if isinstance(val, dict):
        val = val.get("value", val.get("v"))
    try:
        return float(val)
    except (TypeError, ValueError):
        return float(default)


def compute(weight_kg: float, breathing_rate: float) -> dict:
    # FVC: simplified Quanjer reference — acceptable for both sexes at ~40 yr
    fvc = max(0.5, 0.055 * weight_kg - 1.2)
    fev1 = round(fvc * 0.80, 3)
    fvc = round(fvc, 3)
    fev1_fvc_ratio = round(fev1 / fvc, 3) if fvc > 0 else 0.0

    # SpO2: baseline 98 %, penalise outside normal 12–20 breaths/min
    o2_saturation = 98.0
    if breathing_rate < 12:
        o2_saturation -= (12 - breathing_rate) * 0.5
    elif breathing_rate > 20:
        o2_saturation -= (breathing_rate - 20) * 0.4
    o2_saturation = round(max(85.0, min(100.0, o2_saturation)), 1)

    return {
        FVC: fvc,
        FEV1: fev1,
        O2_SATURATION: o2_saturation,
        FEV1_FVC_RATIO: fev1_fvc_ratio,
    }


def main():
    try:
        with open(INPUT_PATH) as f:
            inputs = json.load(f)
    except Exception as exc:
        print(f"[lung_model] failed to read input: {exc}", file=sys.stderr)
        sys.exit(1)

    weight = _num(inputs.get(WEIGHT), 70.0)
    br = _num(inputs.get(BREATHING_RATE), 16.0)

    outputs = compute(weight, br)

    with open(OUTPUT_PATH, "w") as f:
        json.dump(outputs, f, indent=2)

    print(f"[lung_model] fvc={outputs[FVC]} fev1={outputs[FEV1]} "
          f"spo2={outputs[O2_SATURATION]}%", flush=True)


if __name__ == "__main__":
    main()
