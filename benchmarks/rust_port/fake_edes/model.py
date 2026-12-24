"""Deterministic stand-in for the EDES Julia images: same container contract and output
names, trivial maths. Lets parity.py exercise the EDES workflows without a Julia build."""
import json
import math
import os

mode, inp = os.environ["MODE"], json.load(open("/data/input.json"))
bias = {"cgm": 0.1, "ogtt3": 0.3, "ogtt4": -0.2}[os.environ["VARIANT"]]


def curve(base, amp, n=49, step=5.0, unit="mmol/L", meals=((0.0, 75.0),)):
    ts = [step * i for i in range(n)]
    vs = [base + sum(amp * d / 75.0 * ((t - c) / 45.0) * math.exp(1 - (t - c) / 45.0)
                     for c, d in meals if t >= c) for t in ts]
    return {"timestamps_min": ts, "values": vs, "unit": unit}


if mode == "estimator":
    out = {"fitted_parameters": {"k1": 0.0152 + bias, "k5": 0.05, "k6": 1.5, "sigma_g": 0.01, "sigma_i": 0.2},
           "dx_igt": {"present": True, "evidence": "peak"}, "dx_t2d": {"present": False},
           "dx_elevated_fasting": {"present": True}, "dx_insulin_resistance": {"present": False}}
    names = ("plasma_glucose_sim", "plasma_insulin_sim", "gut_glucose_sim", "interstitium_insulin_sim")
elif mode == "predictor":
    out, names = {}, ("plasma_glucose_sim", "plasma_insulin_sim", "gut_glucose_sim", "interstitium_insulin_sim")
else:
    out, names = {}, ("cumulative_glucose_sim", "cumulative_insulin_sim", "cumulative_gut_sim", "cumulative_irem_sim")
seq = inp.get("HDT-EDES-MEAL-SEQUENCE") or {}
meals = [(m["clock_min"], m["dose"]) for m in seq.get("meals", [])] or [(0.0, 75.0)]
basal = seq.get("basal") or {}
n = int(seq.get("now_min", 240) // 5) + 1
for name, code, base, amp, unit in zip(names, ("14749-6", "20448-7", None, None), (5.2, 8.0, 0.0, 0.0),
                                       (3.0 + bias, 45.0 + 10 * bias, 900.0, 10.0),
                                       ("mmol/L", "mU/L", "mg", "mU/L")):
    out[name] = curve(basal.get(code, base) + bias / 10, amp, n, 5.0, unit, meals)
json.dump(out, open("/data/output.json", "w"))
