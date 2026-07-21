"""
Blood Analysis Model — HDT test model
Reads /data/input.json, writes /data/output.json.

I/O is keyed by ontology term code (the platform contract).

Inputs:
  59408-5  o2_saturation   %    — SpO2 (from a respiratory model output via CWL variable passing)
  8867-4   heart rate      bpm
  29463-7  patient weight  kg

Outputs:
  HDT-BLOOD-HEMOGLOBIN  hemoglobin  g/dL
  HDT-BLOOD-RISK-SCORE  risk_score  0–100
  HDT-BLOOD-DIAGNOSIS   diagnosis   normal | elevated | high
"""

import json
import sys

INPUT_PATH = "/data/input.json"
OUTPUT_PATH = "/data/output.json"

# Ontology term codes — the I/O keys.
O2_SATURATION = "59408-5"
HEART_RATE = "8867-4"
WEIGHT = "29463-7"
HEMOGLOBIN = "HDT-BLOOD-HEMOGLOBIN"
RISK_SCORE = "HDT-BLOOD-RISK-SCORE"
DIAGNOSIS = "HDT-BLOOD-DIAGNOSIS"


def _num(val, default: float) -> float:
    """Read a scalar input that may arrive bare or wrapped as {"value": n}/{"v": n}."""
    if isinstance(val, dict):
        val = val.get("value", val.get("v"))
    try:
        return float(val)
    except (TypeError, ValueError):
        return float(default)


def compute(o2_sat: float, heart_rate: float, weight_kg: float) -> dict:
    # Hemoglobin estimate: normal ~15 g/dL; decreases with hypoxia
    hemoglobin = round(15.0 - (98.0 - o2_sat) * 0.4, 2)
    hemoglobin = max(5.0, min(20.0, hemoglobin))

    # Risk score: composite from SpO2 deficit, tachycardia, and extreme BMI
    bmi = weight_kg / (1.75 ** 2)
    o2_penalty  = max(0.0, (95.0 - o2_sat) * 6.0)
    hr_penalty  = max(0.0, (heart_rate - 80) * 0.4) + max(0.0, (50 - heart_rate) * 0.5)
    bmi_penalty = max(0.0, (bmi - 30) * 1.5) + max(0.0, (18.5 - bmi) * 2.0)
    risk_score  = round(min(100.0, o2_penalty + hr_penalty + bmi_penalty), 1)

    if risk_score < 25:
        diagnosis = "normal"
    elif risk_score < 55:
        diagnosis = "elevated"
    else:
        diagnosis = "high"

    return {
        HEMOGLOBIN: hemoglobin,
        RISK_SCORE: risk_score,
        DIAGNOSIS: diagnosis,
    }


def main():
    try:
        with open(INPUT_PATH) as f:
            inputs = json.load(f)
    except Exception as exc:
        print(f"[blood_model] failed to read input: {exc}", file=sys.stderr)
        sys.exit(1)

    o2_sat = _num(inputs.get(O2_SATURATION), 98.0)
    hr     = _num(inputs.get(HEART_RATE), 72.0)
    weight = _num(inputs.get(WEIGHT), 70.0)

    outputs = compute(o2_sat, hr, weight)

    with open(OUTPUT_PATH, "w") as f:
        json.dump(outputs, f, indent=2)

    print(f"[blood_model] hgb={outputs[HEMOGLOBIN]} risk={outputs[RISK_SCORE]} "
          f"dx={outputs[DIAGNOSIS]}", flush=True)


if __name__ == "__main__":
    main()
