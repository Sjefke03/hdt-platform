"""
Input Validator — HDT test model
Reads /data/input.json, validates and clamps values, writes /data/output.json.

I/O is keyed by ontology term code (the platform contract): the orchestrator wires
steps by term code and the editor derives handles from the model's ontology
definitions, so the container must read and write the SAME codes.

Inputs (HDT-CARDIO-1.0.0):
  29463-7  patient body weight   kg
  9279-1   breathing rate        breaths/min
  8867-4   heart rate            bpm

Outputs (validated/clamped, same codes):
  29463-7  validated weight      kg
  9279-1   validated breathing   breaths/min
  8867-4   validated heart rate  bpm
"""

import json
import sys

INPUT_PATH = "/data/input.json"
OUTPUT_PATH = "/data/output.json"

# Ontology term codes (HDT-CARDIO-1.0.0) — the I/O keys.
WEIGHT = "29463-7"
BREATHING_RATE = "9279-1"
HEART_RATE = "8867-4"


def _num(val, default: float) -> float:
    """Read a scalar input that may arrive bare (manual /executable/run) or wrapped as
    {"value": n} / {"v": n} (triggered runs go through the SCALAR input assembler)."""
    if isinstance(val, dict):
        val = val.get("value", val.get("v"))
    try:
        return float(val)
    except (TypeError, ValueError):
        return float(default)


def validate(inputs: dict) -> dict:
    weight = max(1.0, min(300.0, _num(inputs.get(WEIGHT), 70.0)))
    breathing_rate = max(1.0, min(60.0, _num(inputs.get(BREATHING_RATE), 16.0)))
    heart_rate = max(20.0, min(220.0, _num(inputs.get(HEART_RATE), 70.0)))
    return {
        WEIGHT: round(weight, 2),
        BREATHING_RATE: round(breathing_rate, 1),
        HEART_RATE: round(heart_rate, 1),
    }


def main():
    try:
        with open(INPUT_PATH) as f:
            inputs = json.load(f)
    except Exception as exc:
        print(f"[input_validator] failed to read input: {exc}", file=sys.stderr)
        sys.exit(1)

    outputs = validate(inputs)

    with open(OUTPUT_PATH, "w") as f:
        json.dump(outputs, f, indent=2)

    print(f"[input_validator] validated weight={outputs[WEIGHT]}kg "
          f"br={outputs[BREATHING_RATE]} hr={outputs[HEART_RATE]}",
          flush=True)


if __name__ == "__main__":
    main()
