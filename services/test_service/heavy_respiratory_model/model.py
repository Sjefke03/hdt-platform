"""
Heavy Respiratory Model — HDT test model (for patients >= 75 kg)
Reads /data/input.json, writes /data/output.json.

I/O is keyed by ontology term code (the platform contract).

Inputs (HDT-CARDIO-1.0.0):
  29463-7  patient body weight   kg
  9279-1   breathing rate        breaths/min

Outputs:
  19218-7                  fvc            L      — forced vital capacity (adjusted Quanjer)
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
    # Adjusted Quanjer — heavier patients have relatively lower FVC per kg
    fvc = max(0.5, 0.048 * weight_kg - 0.5)
    fev1 = round(fvc * 0.78, 3)  # slightly lower FEV1/FVC ratio for heavier build
    fvc = round(fvc, 3)
    fev1_fvc_ratio = round(fev1 / fvc, 3) if fvc > 0 else 0.0

    # SpO2: 97.5% baseline for heavier patients, same breathing-rate penalty
    o2_saturation = 97.5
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
        print(f"[heavy_respiratory] failed to read input: {exc}", file=sys.stderr)
        sys.exit(1)

    weight = _num(inputs.get(WEIGHT), 80.0)
    br = _num(inputs.get(BREATHING_RATE), 16.0)

    outputs = compute(weight, br)

    with open(OUTPUT_PATH, "w") as f:
        json.dump(outputs, f, indent=2)

    print(f"[heavy_respiratory] fvc={outputs[FVC]} fev1={outputs[FEV1]} "
          f"spo2={outputs[O2_SATURATION]}%", flush=True)


if __name__ == "__main__":
    main()
