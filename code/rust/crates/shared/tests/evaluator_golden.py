"""Regenerate evaluator_golden.json from the Python evaluator.

    cd code && python rust/crates/shared/tests/evaluator_golden.py
"""
import json
import pathlib
import random
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[4]))
from shared import evaluator as ev  # noqa: E402

rnd = random.Random(7)


def series(n, step, base, noise, start=0.0, dupes=False):
    ts, t = [], start
    for _ in range(n):
        ts.append(round(t, 3))
        if not (dupes and rnd.random() < 0.2):
            t += step * rnd.choice([1, 1, 1, 2, 5])
    vs = [round(base + rnd.gauss(0, noise) + 3 * (i % 9 == 4), 4) for i in range(n)]
    order = list(range(n))
    if dupes:
        rnd.shuffle(order)
    return {"timestamps_min": [ts[i] for i in order], "values": [vs[i] for i in order], "unit": "mmol/L"}


cases = []
for i in range(40):
    measured = series(rnd.choice([0, 1, 3, 12, 60, 200]), 15, 5.5, 1.0, dupes=i % 2 == 0)
    predicted = {f"m{k}": series(rnd.choice([0, 1, 5, 40, 300]), rnd.choice([1, 5, 15]), 5.8, 0.7,
                                 start=rnd.choice([0.0, 7.5, -30.0])) for k in range(rnd.choice([1, 2, 4]))}
    if i % 5 == 0:
        measured["values"] = [None if rnd.random() < 0.1 else v for v in measured["values"]]
    for mode in ("absolute", "excursion"):
        tour = ev.rank_methods(predicted, measured, mode=mode, min_points=3)
        cases.append({
            "measured": measured, "predicted": predicted, "mode": mode,
            "ranked": [[m.rank, ev.score_to_dict(m.score), m.score.rmse, m.score.margin_of_error]
                       for m in tour.ranked],
            "points": [[p.t_min, p.pred, p.residual, p.residual_excursion, p.interpolated]
                       for p in ev.align(measured, predicted["m0"], mode=mode)],
            "floor": ev.resting_floor(measured),
        })
pathlib.Path(__file__).with_suffix(".json").write_text(json.dumps(cases, separators=(",", ":")) + "\n")
