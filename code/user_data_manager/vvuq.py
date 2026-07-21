"""VVUQ — the credibility tournament, decomposed.

A model's forecast is written back as ordinary observations on the measured value term,
tagged only by provenance (executable_request_id) and a future measured_at. The tournament
then discovers predicted-vs-measured STRUCTURALLY (provenance non-null vs null, same term)
and scores it by RMSE — no ESTIMATES relation, no basal, `method` = the producing service.

Components (see the plan / data_architecture.tex §Runtime, §Prediction record):
  B  persist_run_predictions           — a run's SCALAR-term series → per-point provenance obs
  C  on_run_complete                    — recognise a predictor run, schedule a VVUQ scoring job
  D  run_tournament_scoring             — score every verifiable term, freeze scored prediction rows
  E  prediction_vs_measured             — the per-(term, service, CALENDAR DAY) overlay
  F  maybe_trigger_sequence_predictors  — fire enrolled predictors on a new source observation

The generic input assembly / workflow firing lives in `logic.py`; this module reuses it.
"""
import time
import uuid
from datetime import datetime
from typing import Any, Optional

from shared import evaluator
from user_data_manager.logic import (
    _assemble_inputs,
    _fire_workflow,
    _missing_required,
    _resolve_bundles,
)

# Prediction SEGMENTS (episodes) are scored on a disjoint time axis (each segment offset by
# this stride) so a method's per-segment predictions pool into ONE error without any
# cross-segment interpolation. A "segment" = one producing run/episode, keyed by its forecast
# epoch t0 (NOT a calendar day) — the platform matches point-by-point within each segment.
_SEGMENT_STRIDE = 1_000_000.0


def _concat_segments(segments: list, seg_off: dict, unit: str) -> dict:
    """Concatenate a method's per-segment series onto the disjoint scoring axis (each segment
    shifted by its `_SEGMENT_STRIDE` offset) so segments never interpolate across each other
    and pool into ONE error. `segments` = [(segment_iso, series_dict), ...] (segment_iso = the
    episode's forecast epoch t0)."""
    ts, vs = [], []
    for segment_iso, series in segments:
        off = seg_off.get(segment_iso)
        if off is None or not isinstance(series, dict):
            continue
        for t, v in zip(series.get("timestamps_min") or [], series.get("values") or []):
            ts.append(t + off)
            vs.append(v)
    return {"timestamps_min": ts, "values": vs, "unit": unit}


# ── F. Meal→predictor trigger (de-hardcoded) ────────────────────────────────────

def maybe_trigger_sequence_predictors(repo, produce_fn, pending_workflows: dict,
                                      user_id: str, source_term_code: str) -> dict:
    """On a new observation of `source_term_code`, re-run every enrolled predictor whose
    aggregate input term is `DERIVED_FROM` it (structural — no EDES term literals). Each
    predictor is fed the day-scoped verified sequence the platform builds from that source
    stream (e.g. the day's logged meals + basal) as ONE continuous, carry-over simulation.
    Each method's fitted params (a CONCEPT bundle) gate it real-only; a method with no
    calibration yet is skipped. The run's forecast epoch t0 is stashed in the pending context
    so workflow-complete can date its predicted observations and score them."""
    predictors = repo.get_predictors_for_source_term(user_id, source_term_code)
    if not predictors:
        return {"triggered": False, "trigger_reason": "no_sequence_predictor"}

    seq = repo.get_verified_meal_sequence(user_id, source_term_code)
    if not seq or not seq.get("meals"):
        return {"triggered": False, "trigger_reason": "no_verified_source_data"}

    fired = []
    for p in predictors:
        executable_id = p["executable_id"]
        svid = str(p["service_version_id"])
        sequence_term = p["sequence_term"]
        input_terms = repo.get_service_input_terms(svid)

        bundles, ok = _resolve_bundles(repo, user_id, input_terms)
        if not ok:
            print(f"[user_data_manager] predictor skipped {user_id}/{executable_id}: "
                  f"calibration params not available yet", flush=True)
            continue

        inputs = _assemble_inputs(repo, user_id, input_terms, bundles=bundles)
        # Inject the day-scoped verified sequence as the accumulator's input (an aggregate of
        # the day's logged meals + the patient's basal — platform-derived, never a user upload).
        ms = {"meals": seq["meals"], "now_min": seq["now_min"]}
        if seq.get("basal") is not None:
            ms["basal"] = seq["basal"]
        inputs[sequence_term] = ms

        missing = _missing_required(input_terms, inputs)
        if missing:
            print(f"[user_data_manager] predictor skipped {user_id}/{executable_id}: "
                  f"missing required {','.join(missing)}", flush=True)
            continue

        rec = _fire_workflow(repo, produce_fn, pending_workflows, user_id,
                             executable_id, inputs, f"sequence_predictor:{source_term_code}")
        if rec:
            ctx = pending_workflows.get(rec["run_id"])
            if ctx is not None:
                # t0_iso = the forecast epoch (episode first-meal); dates the predicted
                # observations at workflow-complete so they align with the measured stream.
                ctx.update({"t0_iso": seq.get("t0_iso"),
                            "day_iso": seq.get("day_iso"),
                            "now_min": seq.get("now_min")})
            fired.append(rec)

    if not fired:
        return {"triggered": False, "trigger_reason": "no_predictor_fired"}
    return {"triggered": True, "predictor_runs": [r["run_id"] for r in fired]}


# ── B/C. Prediction writeback + predictor recognition → scoring ────────────────

def on_run_complete(repo, user_id: str, service_request_id: str,
                    outputs: dict, t0_iso: Optional[str]) -> dict:
    """VVUQ settlement — the PREDICTION edge, called at every workflow-complete. (1) Write the
    run's SCALAR-term series outputs back as per-point provenance observations (no-op without a
    t0 anchor, e.g. a display-only what-if). (2) Ask whether this is a PREDICTOR run — it
    produced verified predictions on a term the user also measures. (3) If so, settle THOSE
    terms (term-scoped) against whatever measured data already exists — so a prediction whose
    ground truth pre-arrived is scored immediately; otherwise the measurement edge
    (`settle_on_measurement`) closes it when the CGM streams in. The run producing the terms is
    itself proof of enrollment, so no enrollment gate here. Generic: a non-predictor run
    (calibration, telemetry, cardio…) is a clean no-op, no per-model flag."""
    written = repo.write_run_prediction_observations(user_id, service_request_id, outputs, t0_iso)
    terms = repo.run_produced_verifiable_terms(user_id, service_request_id)
    if not terms:
        return {"scored": False, "reason": "not_a_predictor_run", "written": written}
    result = run_tournament_scoring(repo, user_id, terms=set(terms))
    result["written"] = written
    return result


def settle_on_measurement(repo, user_id: str, measured_term_codes) -> dict:
    """VVUQ settlement — the MEASUREMENT edge, called on every measured-data ingest. When a
    measured point for a term arrives, settle any outstanding forecast on it: gate (a) is the
    user ENROLLED in a service that PRODUCES this term? and gate (b) does the term have a
    PREDICTED (and measured) stream to compare? If both hold, term-scoped-score it — measured
    vs predicted, point-by-point on the shared absolute clock. Generic over the term (no
    CGM/glucose/batch literals) and a cheap no-op for ordinary telemetry (body weight, a logged
    meal-dose — inputs no service outputs), so every measured-ingest path can call it
    unconditionally. Together with `on_run_complete` this makes settlement order-independent:
    whichever of prediction / measurement arrives last triggers the score.
    `measured_term_codes` may be a single code or an iterable."""
    codes = ({measured_term_codes} if isinstance(measured_term_codes, str)
             else set(measured_term_codes or []))
    if not codes:
        return {"scored": False, "reason": "no_measured_terms"}
    verifiable = {t["predicted_term"] for t in repo.get_verifiable_prediction_terms(user_id)}
    to_settle = set()
    for code in codes:
        if not repo.get_enrolled_services_producing_term(user_id, code):
            continue          # (a) no enrolled model predicts this term → nothing to settle
        if code not in verifiable:
            continue          # (b) no predicted stream yet (or no measured stream) → nothing to compare
        to_settle.add(code)
    if not to_settle:
        return {"scored": False, "reason": "no_settleable_terms"}
    return run_tournament_scoring(repo, user_id, terms=to_settle)


# ── D. Tournament scoring (generic, structural) ────────────────────────────────

def run_tournament_scoring(repo, user_id: str, *, terms=None, mode: str = "absolute",
                           min_points: int = 3) -> dict:
    """Score every method against the measured ground truth, for the verifiable terms
    (structurally discovered: a term the user has BOTH a predicted (provenance) and a
    measured (non-provenance) stream for — no EDES/CGM/glucose hardcoding, no ESTIMATES
    relation). Pass `terms` (a set/list of term codes) to scope the pass to just those terms —
    the event-driven settlement path scores only the term(s) that just gained data; `None`
    is a full recompute. Scoring is **absolute**: the predicted curve is interpolated onto the
    measured timestamps and the residual is `pred − measured` in real units (no basal).
    Predictions are matched **per prediction segment** (each producing run/episode, keyed by
    its forecast epoch t0), measured windowed by the segment's own span, aligned
    **point-by-point** and **pooled** into one error per method. `method` = the producing
    SERVICE name. Persists ONE live self-contained scored row per (term, method) via
    bitemporal supersede. Verified-only by construction."""
    _t0 = time.perf_counter()   # the scoring pass runs in-process (no CWL container) — time it.
    verifiable = repo.get_verifiable_prediction_terms(user_id)
    if terms is not None:
        want = set(terms)
        verifiable = [t for t in verifiable if t["predicted_term"] in want]
    if not verifiable:
        return {"scored": False, "reason": "no_verifiable_predictions"}

    tournament_run_id = str(uuid.uuid4())
    rows, scored = [], []
    for t in verifiable:
        # Same-term model: predicted and measured are the one value term.
        code = t["predicted_term"]
        segs_by_method = {m: segs for m, segs in
                          repo.get_predicted_series(user_id, predicted_term_code=code).items()
                          if segs}
        if not segs_by_method:
            continue
        # Union of prediction SEGMENTS (episodes) across methods → a shared offset per segment.
        # NB: `day_iso` here is the segment's forecast epoch t0 (the run's first predicted
        # point), NOT a calendar day — the platform matches per episode, point-by-point.
        segments = sorted({seg.get("day_iso") for segs in segs_by_method.values()
                           for seg in segs if seg.get("day_iso")})
        if not segments:
            continue
        seg_off = {d: i * _SEGMENT_STRIDE for i, d in enumerate(segments)}
        # Each segment's predicted SPAN (max predicted offset across methods) — the window we
        # match measured against. Windowing by the segment span (not a 24h/day box) de-hardcodes
        # the day and stops a multi-episode day double-counting shared measured points.
        seg_span = {}
        for segs in segs_by_method.values():
            for seg in segs:
                d = seg.get("day_iso")
                tsm = (seg.get("series") or {}).get("timestamps_min") or []
                if d and tsm:
                    seg_span[d] = max(seg_span.get(d, 0.0), tsm[-1])
        # Shared measured ground truth: each segment's own span window, concatenated on the offsets.
        concat_meas = {"timestamps_min": [], "values": [], "unit": ""}
        max_real_min = 0.0
        for d in segments:
            md = repo.get_measured_series(user_id, code, d, day_iso=d, span_min=seg_span.get(d))
            if not md.get("values"):
                continue
            off = seg_off[d]
            concat_meas["timestamps_min"] += [x + off for x in md["timestamps_min"]]
            concat_meas["values"] += md["values"]
            concat_meas["unit"] = md.get("unit") or concat_meas["unit"]
            max_real_min = max(max_real_min, md["timestamps_min"][-1] if md["timestamps_min"] else 0.0)
        if not concat_meas["values"]:
            continue
        # Each method's predicted series, concatenated on the SAME per-segment offsets.
        predicted_by_method, latest_run = {}, {}
        for method, segs in segs_by_method.items():
            predicted_by_method[method] = _concat_segments(
                [(seg.get("day_iso"), seg.get("series")) for seg in segs],
                seg_off, concat_meas["unit"])
            if segs:
                latest_run[method] = segs[-1].get("source_run_id")   # most recent segment
        tour = evaluator.rank_methods(predicted_by_method, concat_meas, user_scope=user_id,
                                      mode=mode, min_points=min_points)
        for mr in tour.ranked:
            score = evaluator.score_to_dict(mr.score)
            score["predicted_term_code"] = code
            score["measured_term_code"] = code
            score["n_days"] = len(segments)   # #segments (episodes) pooled into this verdict
            score["window_start_min"] = 0.0
            score["window_end_min"] = max_real_min
            # Freeze the pooled predicted + measured series this verdict was computed on,
            # so the scored row recomputes identically regardless of later measured backfill.
            rows.append({
                "method": mr.method, "rank": mr.rank,
                "predicted_term_code": code, "measured_term_code": code,
                "day_iso": segments[-1] if segments else None,   # marker: latest segment's t0
                "source_run_id": latest_run.get(mr.method),
                "predicted_series": predicted_by_method.get(mr.method),
                "measured_series": concat_meas,
                "basal": None,
                "score": score,
            })
        scored.append({"predicted_term": code, "winner": tour.winner,
                       "n_methods_ranked": tour.n_methods_ranked, "n_days": len(segments)})

    if not rows:
        return {"scored": False, "reason": "no_measured_overlap",
                "elapsed_ms": int((time.perf_counter() - _t0) * 1000)}
    repo.write_prediction_scores(user_id, tournament_run_id, rows)
    elapsed_ms = int((time.perf_counter() - _t0) * 1000)
    print(f"[user_data_manager] tournament scoring user={user_id}: "
          f"{len(rows)} rows / {len(scored)} terms in {elapsed_ms}ms", flush=True)
    return {"scored": True, "tournament_run_id": tournament_run_id, "terms": scored,
            "elapsed_ms": elapsed_ms}


# ── E. Overlay (predicted vs measured, one term/service/day) ───────────────────

def _parse_iso(v: Optional[str]) -> Optional[datetime]:
    """Parse an ISO-8601 timestamp (tz-aware, as stored by the writeback), else None."""
    if not v:
        return None
    try:
        return datetime.fromisoformat(v)
    except (TypeError, ValueError):
        return None


def prediction_vs_measured(repo, user_id: str, predicted_term: str, method: str, *,
                           day_iso: Optional[str] = None, mode: str = "absolute") -> dict:
    """Overlay payload for one (term, service `method`, CALENDAR DAY): EVERY meal-episode
    forecast the service produced that day, each as its own `predicted_segments[]` entry laid
    on a shared TIME-OF-DAY clock (minutes since local midnight of its own epoch), over the
    day's ONE continuous measured ground-truth stream (same value term, distinguished only by
    provenance). Generic over the term; `method` = a producing service name.

    `day_iso` here selects a CALENDAR DAY (``YYYY-MM-DD``; default: the most recent day with a
    prediction); `available_days` lists the distinct days for the UI. This is deliberately a
    different axis from scoring's per-episode disjoint stride: keeping each episode at its real
    time of day lets a whole day render as one chart — the measured line stays tied, only the
    predicted line breaks between meals. The best-effort day `score`/`points` (the chart does
    not display them; the tournament endpoint is authoritative) are pooled PER EPISODE on the
    scoring stride, so measured never interpolates across a fasting gap."""
    segs = repo.get_predicted_series(
        user_id, predicted_term_code=predicted_term).get(method) or []
    if not segs:
        return {"status": "no_prediction", "predicted_term": predicted_term, "method": method,
                "available_days": []}

    # Each segment's epoch t0 is a full timestamp; its calendar DATE is the "day". Group the
    # service's episode-segments by day and expose one entry per day (not per episode).
    dated = [(s, _parse_iso(s.get("t0_iso") or s.get("day_iso"))) for s in segs]
    dated = [(s, dt) for (s, dt) in dated if dt is not None]
    available_days = sorted({dt.date().isoformat() for (_, dt) in dated})
    if not available_days:
        return {"status": "no_prediction", "predicted_term": predicted_term, "method": method,
                "available_days": []}
    sel_day = day_iso if (day_iso in available_days) else available_days[-1]
    day_segs = [(s, dt) for (s, dt) in dated if dt.date().isoformat() == sel_day]

    # Lay each episode's predicted series on the DAY CLOCK: minutes since LOCAL midnight of its
    # own t0, so abutting meal forecasts sit at their real time of day. Each stays a SEPARATE
    # segment → the chart breaks the predicted line per meal; the measured stream stays one line.
    predicted_segments, flat_t, flat_v, unit = [], [], [], ""
    for s, dt in day_segs:
        midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        off = (dt - midnight).total_seconds() / 60.0
        ser = s.get("series") or {}
        ts = [off + float(m) for m in (ser.get("timestamps_min") or [])]
        vs = [float(v) for v in (ser.get("values") or [])]
        if not vs:
            continue
        unit = unit or (ser.get("unit") or "")
        predicted_segments.append({"timestamps_min": ts, "values": vs,
                                   "t0_iso": s.get("t0_iso"),
                                   "source_run_id": s.get("source_run_id")})
        flat_t += ts
        flat_v += vs
    if not predicted_segments:
        return {"status": "no_prediction", "predicted_term": predicted_term, "method": method,
                "available_days": available_days}

    # Measured: the WHOLE selected day, on the SAME day clock (minutes since local midnight).
    day_midnight = day_segs[0][1].replace(hour=0, minute=0, second=0, microsecond=0)
    measured = repo.get_measured_series(user_id, predicted_term, day_midnight.isoformat(),
                                        day_iso=day_midnight.isoformat(), span_min=24 * 60)
    if not measured.get("values"):
        return {"status": "no_measured", "predicted_term": predicted_term,
                "measured_term": predicted_term, "method": method,
                "day_iso": sel_day, "available_days": available_days}

    # Best-effort pooled day score/points — mirror scoring: window measured by EACH episode's own
    # span, concatenate on the disjoint stride so no cross-episode (fasting-gap) interpolation.
    concat_meas = {"timestamps_min": [], "values": [], "unit": ""}
    concat_pred = {"timestamps_min": [], "values": [], "unit": ""}
    for i, (s, _dt) in enumerate(day_segs):
        ser = s.get("series") or {}
        tsm = ser.get("timestamps_min") or []
        if not tsm:
            continue
        off = i * _SEGMENT_STRIDE
        md = repo.get_measured_series(user_id, predicted_term, s.get("t0_iso"),
                                      day_iso=s.get("day_iso"), span_min=tsm[-1])
        if md.get("values"):
            concat_meas["timestamps_min"] += [x + off for x in md["timestamps_min"]]
            concat_meas["values"] += md["values"]
            concat_meas["unit"] = md.get("unit") or concat_meas["unit"]
        concat_pred["timestamps_min"] += [t + off for t in tsm]
        concat_pred["values"] += list(ser.get("values") or [])
        concat_pred["unit"] = ser.get("unit") or concat_pred["unit"]

    points = evaluator.align(concat_meas, concat_pred, mode=mode)
    score = evaluator.score_method(concat_meas, concat_pred, method=method, mode=mode, min_points=1)
    meta = repo.get_term_meta(predicted_term) or {}
    return {
        "status": "ok", "predicted_term": predicted_term, "measured_term": predicted_term,
        "method": method, "mode": mode, "day_iso": sel_day,
        "available_days": available_days,
        "unit": measured.get("unit") or unit or meta.get("unit") or "",
        "display": meta.get("display_name") or predicted_term,
        "measured": {"timestamps_min": measured["timestamps_min"], "values": measured["values"]},
        # Flat concatenation of the day's episodes (tooltip / legacy consumers); the per-episode
        # `predicted_segments` is what the chart draws (broken per meal).
        "predicted": {"timestamps_min": flat_t, "values": flat_v},
        "predicted_segments": predicted_segments,
        "points": [
            {"t_min": p.t_min, "measured": p.cgm, "pred": p.pred,
             "residual": p.residual, "interpolated": p.interpolated}
            for p in points
        ],
        "score": evaluator.score_to_dict(score),
    }
