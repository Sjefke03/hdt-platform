import math
import re
import statistics
import uuid
from datetime import datetime, timezone, timedelta
from typing import Optional

from sqlalchemy import text, func, case, or_
from sqlalchemy.dialects.postgresql import insert

from shared import evaluator
from shared.timing import ms_between
from shared.messaging import field
from shared.orm_models import (
    BaseRepository,
    AppUser, Dashboard, ExecutableRequest, Executable, ExecutableVersion,
    OrchestratorState, Prediction, Relation, RunnerState,
    Service, ServiceEnrollment, ServiceRequest, ServiceVersion,
    Term, OntologySystem, PanelTerm, StructuralTerm, ValueTerm, VisualComponent,
    Widget, WidgetDataBinding, WidgetRule, WorkflowExecution, WorkflowRun,
)

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)

# Cohort pooling: each patient's frozen (already per-day-concatenated) prediction series
# is shifted onto a disjoint axis by this per-patient stride so that pooling residuals
# across patients never interpolates one patient onto another. Must dwarf the within-user
# day stride (1e6 in user_data_manager.logic) times any realistic #days per patient.
_COHORT_STRIDE = 1_000_000_000_000


class ManagementRepository(BaseRepository):

    # executable_runners report "busy"/"free" per job; map them onto the runner_status enum.
    _RUNNER_STATUS_MAP = {
        "BUSY": "ACTIVE", "ACTIVE": "ACTIVE",
        "FREE": "IDLE", "IDLE": "IDLE",
        "UNAVAILABLE": "UNAVAILABLE",
    }

    def log_runner_status(self, msg):
        payload = field(msg, "payload") or {}
        runner_id = payload.get("runner_id", "unknown")
        raw_status = (payload.get("status") or "").strip().upper()
        status = self._RUNNER_STATUS_MAP.get(raw_status, "UNAVAILABLE")
        with self._session() as s:
            stmt = (
                insert(RunnerState)
                .values(runner_id=runner_id, status=status, last_heartbeat=func.now())
                .on_conflict_do_update(
                    index_elements=["runner_id"],
                    set_={"status": status, "last_heartbeat": func.now()},
                )
            )
            s.execute(stmt)
            s.commit()

    def query_executable_runs(self, limit: int = 50) -> list:
        with self._session() as s:
            rows = (
                s.query(
                    ExecutableRequest.id,
                    Executable.name.label("executable_id"),
                    Service.name.label("service"),
                    ExecutableRequest.status,
                    ExecutableRequest.input_payload,
                    ExecutableRequest.output_payload,
                    ExecutableRequest.execution_ms,
                    ExecutableRequest.started_at,
                    ExecutableRequest.completed_at,
                    ExecutableRequest.error_log,
                )
                .join(ExecutableVersion, ExecutableVersion.id == ExecutableRequest.executable_version_id)
                .join(Executable, Executable.id == ExecutableVersion.executable_id)
                # Service chain is LEFT-joined so a run still shows even if its
                # service row is missing; the model joins stay INNER as before.
                .outerjoin(ServiceRequest, ServiceRequest.id == ExecutableRequest.service_request_id)
                .outerjoin(ServiceVersion, ServiceVersion.id == ServiceRequest.service_version_id)
                .outerjoin(Service, Service.id == ServiceVersion.service_id)
                .order_by(ExecutableRequest.started_at.desc().nullslast())
                .limit(limit)
                .all()
            )
            return [
                {
                    "run_id": str(r.id),
                    "executable_id": r.executable_id,
                    "service": r.service,
                    "status": r.status,
                    "inputs": r.input_payload,
                    "outputs": r.output_payload,
                    "execution_ms": r.execution_ms,
                    "run_at": r.started_at.isoformat() if r.started_at else None,
                    "completed_at": r.completed_at.isoformat() if r.completed_at else None,
                    "error_msg": r.error_log,
                }
                for r in rows
            ]

    def platform_stats(self) -> dict:
        with self._session() as s:
            by_status = {
                str(status): count
                for status, count in (
                    s.query(ExecutableRequest.status, func.count(ExecutableRequest.id))
                    .group_by(ExecutableRequest.status)
                    .all()
                )
            }
            return {
                "executable_runs": {"total": sum(by_status.values()), "by_status": by_status},
                "active_users": s.query(func.count(func.distinct(ServiceEnrollment.user_id)))
                                 .filter(ServiceEnrollment.time_deleted.is_(None)).scalar() or 0,
                "total_users": s.query(func.count(AppUser.id)).scalar() or 0,
                "services": s.query(func.count(Service.id)).scalar() or 0,
                "executables": s.query(func.count(Executable.id)).scalar() or 0,
                "ontology_systems": s.query(func.count(OntologySystem.id)).scalar() or 0,
                "terms": s.query(func.count(Term.id)).scalar() or 0,
                "relations": s.query(func.count(Relation.id)).scalar() or 0,
            }

    # ── system performance (live orchestration view) ──────────────────────────
    # DB-derived only (no RabbitMQ-management introspection), so it is independent of
    # the broker topology (single broker, cluster, or multiple independent brokers).
    # Reads orchestrator_state + runner_state (instance liveness) and the workflow
    # tables (services in flight / backlog / queue→finish timing). Counts use portable
    # SQL; timestamp-difference timing is computed in Python over a bounded recent window
    # (EXTRACT EPOCH is not portable to SQLite) — the window cap is reported so a truncated
    # view is never silent.

    @staticmethod
    def _age_s(ts, now):
        """Seconds between ts and now; tz-tolerant. None if ts is None."""
        if ts is None:
            return None
        if getattr(ts, "tzinfo", None) is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return (now - ts).total_seconds()

    @staticmethod
    def _summary(values):
        """avg/min/max/n + p50/p90/p95/p99 over a list of numbers (None-safe, empty-safe).

        Percentiles: a latency-SLO claim needs the tail, not the mean — the platform
        computed only avg/min/max/n before, so any p95-vs-SLO wording had to be derived
        offline. Linear-interpolated on the sorted sample; the offline collector still recomputes
        from raw workflow rows for the write-up, this is the live-page number."""
        vals = sorted(v for v in values if v is not None)
        if not vals:
            return {"avg": None, "min": None, "max": None, "n": 0,
                    "p50": None, "p90": None, "p95": None, "p99": None}
        n = len(vals)

        def _pct(p):
            if n == 1:
                return vals[0]
            k = (n - 1) * (p / 100.0)
            f = int(k)
            if f + 1 >= n:
                return vals[-1]
            return vals[f] + (vals[f + 1] - vals[f]) * (k - f)

        return {"avg": sum(vals) / n, "min": vals[0], "max": vals[-1], "n": n,
                "p50": _pct(50), "p90": _pct(90), "p95": _pct(95), "p99": _pct(99)}

    def _instance_block(self, s, model, id_col, now, active_ttl_s, registered_window_s):
        """Roster for one instance tier (orchestrators or runners). registered = checked in
        within registered_window_s (long-dead instances drop off); active = within active_ttl_s.
        active_by_status counts statuses among ACTIVE instances only — for runners that gives
        busy (ACTIVE) vs free (IDLE), the basis for the utilization gauge."""
        rows = s.query(id_col, model.status, model.last_heartbeat).all()
        items, active, registered, by_status, active_by_status = [], 0, 0, {}, {}
        for iid, status, hb in rows:
            age = self._age_s(hb, now)
            if age is None or age > registered_window_s:
                continue
            registered += 1
            is_active = age <= active_ttl_s
            st = str(status) if status is not None else "UNKNOWN"
            by_status[st] = by_status.get(st, 0) + 1
            if is_active:
                active += 1
                active_by_status[st] = active_by_status.get(st, 0) + 1
            items.append({
                "id": str(iid), "status": st, "last_heartbeat": self._iso(hb),
                "age_s": round(age, 1), "active": is_active,
            })
        items.sort(key=lambda x: x["age_s"])
        return {"registered": registered, "active": active,
                "by_status": by_status, "active_by_status": active_by_status,
                "instances": items}

    def system_performance(self, active_ttl_s: int = 60,
                           registered_window_s: int = 3600,
                           recent_window: int = 500) -> dict:
        now = datetime.now(timezone.utc)
        with self._session() as s:
            instances = {
                "orchestrators": self._instance_block(
                    s, OrchestratorState, OrchestratorState.instance_id,
                    now, active_ttl_s, registered_window_s),
                "runners": self._instance_block(
                    s, RunnerState, RunnerState.runner_id,
                    now, active_ttl_s, registered_window_s),
            }

            # Workflows = services. by-status counts + end-to-end latency (Python, recent window).
            wf_by_status = {
                str(st): int(cnt) for st, cnt in (
                    s.query(WorkflowExecution.status,
                            func.count(WorkflowExecution.service_request_id))
                    .group_by(WorkflowExecution.status).all()
                )
            }
            recent_complete = (
                s.query(WorkflowExecution.created_at, WorkflowExecution.finished_at)
                .filter(WorkflowExecution.status == "COMPLETE",
                        WorkflowExecution.finished_at.isnot(None))
                .order_by(WorkflowExecution.finished_at.desc())
                .limit(recent_window).all()
            )
            latency_ms = [ms_between(c, f) for c, f in recent_complete]
            workflows = {
                "by_status": wf_by_status,
                "total": sum(wf_by_status.values()),
                "in_flight": wf_by_status.get("RUNNING", 0),     # services in flight
                "completed": wf_by_status.get("COMPLETE", 0),
                "failed": wf_by_status.get("FAILED", 0),
                "latency_ms": self._summary(latency_ms),
                "latency_window": {"requested": recent_window, "used": len(recent_complete)},
            }

            # Queue/backlog: in-flight runs = dispatched-but-unfinished = "services in queue".
            in_flight_runs = (
                s.query(func.count(WorkflowRun.run_id))
                .filter(WorkflowRun.finished_at.is_(None)).scalar() or 0
            )
            # Average queue wait is a SYSTEM property (it depends on arrival order + runner
            # contention, not on which step/service it is), so it is pooled across ALL
            # containers, not broken down per step.
            recent_runs = (
                s.query(WorkflowRun.dispatched_at, WorkflowRun.finished_at, WorkflowRun.execution_ms)
                .filter(WorkflowRun.finished_at.isnot(None))
                .order_by(WorkflowRun.finished_at.desc())
                .limit(recent_window).all()
            )
            queue_waits = []
            for disp, fin, exec_ms in recent_runs:
                total = ms_between(disp, fin)
                if total is None:
                    continue
                # queue wait = total time in system − model execution; clamp tiny clock skew.
                queue_waits.append(max(0, total - exec_ms) if exec_ms is not None else total)
            # A dispatched-but-unfinished run is EITHER executing on a runner OR waiting in the
            # bus queue. At most (active runners) can execute at once, so split them: the rest
            # are genuinely queued. (Servers-vs-queue framing; robust to status-heartbeat lag.)
            alive_runners = instances["runners"]["active"]
            in_flight = int(in_flight_runs)
            executing = min(in_flight, alive_runners)
            queued = in_flight - executing
            queue = {
                "in_flight_runs": in_flight,                     # executing + queued (dispatched, not finished)
                "executing": executing,                          # on a runner now (≤ active runners)
                "queued": queued,                                # dispatched, waiting for a free runner
                "running_workflows": workflows["in_flight"],
                "queue_wait_ms": self._summary(queue_waits),     # pooled across all containers
                "timing_window": {"requested": recent_window, "used": len(recent_runs)},
            }

            return {
                "instances": instances,
                "workflows": workflows,
                "queue": queue,
                "active_ttl_s": active_ttl_s,
                "generated_at": self._iso(now),
            }

    # ── model-run aggregation ─────────────────────────────────────────────────
    # Aggregations are computed in SQL over ALL runs (not just the recent slice
    # the raw log shows). Only portable functions are used (count/sum/avg/min/max
    # + CASE) so the unit tests run identically on SQLite and production Postgres.

    _COMPLETED = case((ExecutableRequest.status == "COMPLETED", 1), else_=0)
    _FAILED = case((ExecutableRequest.status == "FAILED", 1), else_=0)

    @staticmethod
    def _f(v):
        return float(v) if v is not None else None

    @staticmethod
    def _i(v):
        return int(v) if v is not None else None

    @staticmethod
    def _iso(v):
        return v.isoformat() if v else None

    @classmethod
    def _rate(cls, completed, total):
        return (completed / total) if total else None

    # ── cohort VVUQ accuracy (admin) ──────────────────────────────────────────
    # Reads the existing per-user SCORED `prediction` rows (written by
    # user_data_manager when each patient's data is fed) and aggregates them
    # ACROSS patients, per comparable output term. No re-scoring; no cross-plane
    # RPC. JSONB `score` is read in Python (the SQLite test harness has no `->>`),
    # mirroring user_data_manager.get_tournament.

    @staticmethod
    def _num(score, key):
        if not isinstance(score, dict):
            return None
        v = score.get(key)
        try:
            return float(v) if v is not None else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _mean(xs):
        return (sum(xs) / len(xs)) if xs else None

    @staticmethod
    def _median(xs):
        return statistics.median(xs) if xs else None

    @staticmethod
    def _sd(xs):
        return statistics.pstdev(xs) if len(xs) > 1 else (0.0 if xs else None)

    @staticmethod
    def _p90(xs):
        if not xs:
            return None
        ys = sorted(xs)
        idx = max(0, min(len(ys) - 1, int(math.ceil(0.9 * len(ys))) - 1))
        return ys[idx]

    def _term_meta(self, s, code):
        t = s.query(Term).filter_by(code=code).first()
        if t is None:
            return {"display": code, "unit": ""}
        attrs = getattr(t, "attributes", None) or {}
        return {"display": t.display_name or code, "unit": attrs.get("unit") or ""}

    def cohort_comparable_terms(self) -> list:
        """Every predicted term that, across the cohort, has scored predictions — the terms an
        admin can review model/service accuracy on. Same-term model: a scored prediction lives
        on the measured value term (predicted_term == measured_term), so its measured baseline
        is the term itself; a scored row only exists when scoring found a measured overlap.
        Surfaces
        SINGLE-method terms too (e.g. the CGM-only cohort, where only edes-cgm calibrates):
        the cohort accuracy view (per-patient RMSE + pooled residuals) is meaningful with one
        model; the leaderboard is then a single row.
        Returns [{predicted_term, measured_term, display, unit, methods, n_patients}]."""
        with self._session() as s:
            rows = (
                s.query(Prediction.predicted_term_code, Prediction.method, Prediction.user_id)
                .filter(Prediction.score.isnot(None), Prediction.is_hypothetical.is_(False),
                        Prediction.time_deleted.is_(None))   # live verdicts only
                .distinct()
                .all()
            )
        by_term = {}
        for pcode, method, uid in rows:
            if not pcode:
                continue
            d = by_term.setdefault(pcode, {"methods": set(), "users": set()})
            if method:
                d["methods"].add(method)
            d["users"].add(uid)
        out = []
        for pcode, d in by_term.items():
            if not d["methods"]:
                continue
            measured = pcode   # same-term: a forecast lives on the measured value term
            with self._session() as s:
                meta = self._term_meta(s, pcode)
            out.append({
                "predicted_term": pcode, "measured_term": measured,
                "display": meta["display"], "unit": meta["unit"],
                "methods": sorted(d["methods"]), "n_patients": len(d["users"]),
            })
        out.sort(key=lambda x: x["display"])
        return out

    def _latest_run_rows_by_user(self, rows):
        """Group (Prediction, ext_id, display_name) rows — ALREADY ordered grouped_at DESC —
        keeping only each user's latest tournament run (its newest row's tournament_run_id),
        mirroring user_data_manager.get_tournament's selection."""
        by_user = {}
        for pred, ext_id, disp in rows:
            u = by_user.get(ext_id)
            if u is None:
                by_user[ext_id] = {"display_name": disp or ext_id,
                                   "trid": pred.tournament_run_id, "rows": [pred]}
            elif pred.tournament_run_id == u["trid"]:
                u["rows"].append(pred)
        return by_user

    def cohort_leaderboard(self, predicted_term_code: str, *, min_points: int = 3) -> dict:
        """Combined accuracy of every method for one comparable term across all patients.
        Per method: per-patient distribution (mean/median/sd/p90 RMSE, mean margin) +
        WIN-RATE (#patients where the method ranked #1) + a POOLED residual figure
        (concat each patient's frozen series on a disjoint axis → evaluator). Per-patient
        summary rows carry NO series (compact); drill-down series come from
        cohort_patient_detail."""
        with self._session() as s:
            rows = (
                s.query(Prediction, AppUser.external_identity_id, AppUser.display_name)
                .join(AppUser, AppUser.id == Prediction.user_id)
                .filter(Prediction.predicted_term_code == predicted_term_code,
                        Prediction.score.isnot(None),
                        Prediction.is_hypothetical.is_(False),
                        Prediction.time_deleted.is_(None))   # live verdicts only
                .order_by(Prediction.grouped_at.desc())
                .all()
            )
            meta = self._term_meta(s, predicted_term_code)
        measured_term = predicted_term_code   # same-term: forecast lives on the measured term
        by_user = self._latest_run_rows_by_user(rows)

        agg = {}          # method -> accumulators
        pooled = {}       # method -> {"meas":{...}, "pred":{...}}
        patients = []
        for user_idx, (ext_id, u) in enumerate(by_user.items()):
            off = user_idx * _COHORT_STRIDE
            ranked_rows = sorted(
                u["rows"],
                key=lambda r: (r.rank is None, r.rank if r.rank is not None else 1e9, r.method),
            )
            methods_view, winner = [], None
            for pred in ranked_rows:
                m = pred.method
                score = pred.score or {}
                rmse = self._num(score, "rmse")
                margin = self._num(score, "margin_of_error")
                a = agg.setdefault(m, {"rmses": [], "margins": [], "mards": [], "maes": [],
                                       "n_patients": 0, "wins": 0, "ranked": 0})
                a["n_patients"] += 1
                if pred.rank is not None:
                    a["ranked"] += 1
                    if pred.rank == 1:
                        a["wins"] += 1
                        winner = m
                if rmse is not None:
                    a["rmses"].append(rmse)
                if margin is not None:
                    a["margins"].append(margin)
                mard = self._num(score, "mard_pct")
                if mard is not None:
                    a["mards"].append(mard)
                mae = self._num(score, "mae")
                if mae is not None:
                    a["maes"].append(mae)
                methods_view.append({
                    "method": m, "rank": pred.rank, "rmse": rmse,
                    "margin_of_error": margin, "coverage_ratio": self._num(score, "coverage_ratio"),
                })
                ps, ms = pred.predicted_series or {}, pred.measured_series or {}
                if ps.get("values") and ms.get("values"):
                    p = pooled.setdefault(m, {"meas": {"timestamps_min": [], "values": [], "unit": ""},
                                              "pred": {"timestamps_min": [], "values": [], "unit": ""}})
                    p["pred"]["timestamps_min"] += [x + off for x in ps.get("timestamps_min", [])]
                    p["pred"]["values"] += ps["values"]
                    p["pred"]["unit"] = ps.get("unit") or p["pred"]["unit"]
                    p["meas"]["timestamps_min"] += [x + off for x in ms.get("timestamps_min", [])]
                    p["meas"]["values"] += ms["values"]
                    p["meas"]["unit"] = ms.get("unit") or p["meas"]["unit"]
            patients.append({"user_id": ext_id, "display_name": u["display_name"],
                             "winner": winner, "methods": methods_view})

        leaderboard = []
        for m, a in agg.items():
            pooled_rmse = pooled_points = pooled_margin = None
            ps = pooled.get(m)
            if ps and ps["meas"]["values"] and ps["pred"]["values"]:
                try:
                    sd = evaluator.score_to_dict(
                        evaluator.score_method(ps["meas"], ps["pred"], method=m,
                                               mode="absolute", min_points=min_points))
                    pooled_rmse, pooled_points = sd.get("rmse"), sd.get("n_points")
                    pooled_margin = sd.get("margin_of_error")
                except Exception:
                    pass
            leaderboard.append({
                "method": m,
                "n_patients": a["n_patients"],
                "wins": a["wins"], "ranked_patients": a["ranked"],
                "win_rate": (a["wins"] / a["ranked"]) if a["ranked"] else None,
                "rmse_mean": self._mean(a["rmses"]), "rmse_median": self._median(a["rmses"]),
                "rmse_sd": self._sd(a["rmses"]), "rmse_p90": self._p90(a["rmses"]),
                "margin_of_error_mean": self._mean(a["margins"]),
                "mard_pct_mean": self._mean(a["mards"]), "mae_mean": self._mean(a["maes"]),
                "pooled_rmse": pooled_rmse, "pooled_points": pooled_points,
                "pooled_margin_of_error": pooled_margin,
            })
        leaderboard.sort(key=lambda r: (
            -(r["win_rate"] if r["win_rate"] is not None else -1.0),
            r["rmse_mean"] if r["rmse_mean"] is not None else 1e9,
            r["method"],
        ))
        return {
            "predicted_term": predicted_term_code, "measured_term": measured_term,
            "display": meta["display"], "unit": meta["unit"],
            "n_patients": len(by_user), "leaderboard": leaderboard, "patients": patients,
        }

    def cohort_patient_detail(self, predicted_term_code: str, user_id: str) -> dict:
        """One patient's latest standings for a term + the FROZEN predicted/measured series
        per method (the drill-down feed for the overlay). Mirrors get_tournament's standings
        shape so the shared tournament panel renders it unchanged."""
        with self._session() as s:
            rows = (
                s.query(Prediction, AppUser.display_name)
                .join(AppUser, AppUser.id == Prediction.user_id)
                .filter(AppUser.external_identity_id == user_id,
                        Prediction.predicted_term_code == predicted_term_code,
                        Prediction.score.isnot(None),
                        Prediction.is_hypothetical.is_(False),
                        Prediction.time_deleted.is_(None))   # live verdicts only
                .order_by(Prediction.grouped_at.desc())
                .all()
            )
            meta = self._term_meta(s, predicted_term_code)
        measured_term = predicted_term_code   # same-term: forecast lives on the measured term
        base = {"predicted_term": predicted_term_code, "measured_term": measured_term,
                "display": meta["display"], "unit": meta["unit"], "user_id": user_id}
        if not rows:
            return {**base, "display_name": user_id, "tournament_run_id": None,
                    "standings": [], "winner": None, "series_by_method": {}}
        disp = rows[0][1]
        trid = rows[0][0].tournament_run_id
        latest = [p for (p, _d) in rows if p.tournament_run_id == trid]
        latest.sort(key=lambda r: (r.rank is None, r.rank if r.rank is not None else 1e9, r.method))
        standings, series_by_method = [], {}
        for p in latest:
            score = p.score or {}
            standings.append({
                "method": p.method, "rank": p.rank,
                "accumulated_error": score.get("rmse"),
                "margin_of_error": score.get("margin_of_error"),
                "window_start_min": score.get("window_start_min"),
                "window_end_min": score.get("window_end_min"),
                "metrics": score,
                "computed_at": p.grouped_at.isoformat() if p.grouped_at else None,
            })
            series_by_method[p.method] = {
                "predicted": p.predicted_series, "measured": p.measured_series,
                "score": score, "day_iso": p.day_iso, "basal": p.basal,
            }
        winner = next((st["method"] for st in standings if st["rank"] == 1), None)
        return {**base, "display_name": disp or user_id,
                "tournament_run_id": str(trid) if trid else None,
                "standings": standings, "winner": winner, "series_by_method": series_by_method}

    def executable_run_stats(self) -> dict:
        comp, fail = self._COMPLETED, self._FAILED
        with self._session() as s:
            # ── overall (across every run, no join) ──
            o = s.query(
                func.count(ExecutableRequest.id),
                func.coalesce(func.sum(comp), 0),
                func.coalesce(func.sum(fail), 0),
                func.avg(ExecutableRequest.execution_ms),
                func.coalesce(func.sum(ExecutableRequest.execution_ms), 0),
                func.min(ExecutableRequest.execution_ms),
                func.max(ExecutableRequest.execution_ms),
                func.min(ExecutableRequest.started_at),
                func.max(ExecutableRequest.started_at),
            ).one()
            by_status = {
                str(st): c
                for st, c in s.query(ExecutableRequest.status, func.count(ExecutableRequest.id))
                                 .group_by(ExecutableRequest.status).all()
            }
            total = self._i(o[0]) or 0
            completed = self._i(o[1]) or 0
            overall = {
                "total": total,
                "by_status": by_status,
                "completed": completed,
                "failed": self._i(o[2]) or 0,
                "avg_ms": self._f(o[3]),
                "total_ms": self._i(o[4]) or 0,
                "min_ms": self._i(o[5]),
                "max_ms": self._i(o[6]),
                "first_run": self._iso(o[7]),
                "last_run": self._iso(o[8]),
                "success_rate": self._rate(completed, total),
            }

            # ── per model ──
            model_rows = (
                s.query(
                    Executable.id, Executable.name,
                    func.count(ExecutableRequest.id),
                    func.coalesce(func.sum(comp), 0),
                    func.coalesce(func.sum(fail), 0),
                    func.avg(ExecutableRequest.execution_ms),
                    func.coalesce(func.sum(ExecutableRequest.execution_ms), 0),
                    func.min(ExecutableRequest.execution_ms),
                    func.max(ExecutableRequest.execution_ms),
                    func.max(ExecutableRequest.started_at),
                )
                .join(ExecutableVersion, ExecutableVersion.id == ExecutableRequest.executable_version_id)
                .join(Executable, Executable.id == ExecutableVersion.executable_id)
                .group_by(Executable.id, Executable.name)
                .all()
            )
            models = [
                {
                    "executable_id": str(r[0]),
                    "executable_name": r[1],
                    "runs": self._i(r[2]) or 0,
                    "completed": self._i(r[3]) or 0,
                    "failed": self._i(r[4]) or 0,
                    "success_rate": self._rate(self._i(r[3]) or 0, self._i(r[2]) or 0),
                    "avg_ms": self._f(r[5]),
                    "total_ms": self._i(r[6]) or 0,
                    "min_ms": self._i(r[7]),
                    "max_ms": self._i(r[8]),
                    "last_run": self._iso(r[9]),
                }
                for r in model_rows
            ]
            models.sort(key=lambda m: m["runs"], reverse=True)

            # ── per service per model (which models a service runs, how often) ──
            sm_rows = (
                s.query(
                    Service.id, Executable.id, Executable.name,
                    func.count(ExecutableRequest.id),
                    func.coalesce(func.sum(comp), 0),
                    func.coalesce(func.sum(fail), 0),
                    func.avg(ExecutableRequest.execution_ms),
                    func.max(ExecutableRequest.started_at),
                )
                .join(ServiceRequest, ServiceRequest.id == ExecutableRequest.service_request_id)
                .join(ServiceVersion, ServiceVersion.id == ServiceRequest.service_version_id)
                .join(Service, Service.id == ServiceVersion.service_id)
                .join(ExecutableVersion, ExecutableVersion.id == ExecutableRequest.executable_version_id)
                .join(Executable, Executable.id == ExecutableVersion.executable_id)
                .group_by(Service.id, Executable.id, Executable.name)
                .all()
            )
            models_by_service: dict = {}
            for r in sm_rows:
                models_by_service.setdefault(str(r[0]), []).append({
                    "executable_id": str(r[1]),
                    "executable_name": r[2],
                    "runs": self._i(r[3]) or 0,
                    "completed": self._i(r[4]) or 0,
                    "failed": self._i(r[5]) or 0,
                    "avg_ms": self._f(r[6]),
                    "last_run": self._iso(r[7]),
                })
            for lst in models_by_service.values():
                lst.sort(key=lambda m: m["runs"], reverse=True)

            # ── per service ──
            service_rows = (
                s.query(
                    Service.id, Service.name,
                    func.count(ExecutableRequest.id),
                    func.coalesce(func.sum(comp), 0),
                    func.coalesce(func.sum(fail), 0),
                    func.avg(ExecutableRequest.execution_ms),
                    func.coalesce(func.sum(ExecutableRequest.execution_ms), 0),
                    func.count(func.distinct(ExecutableVersion.executable_id)),
                    func.max(ExecutableRequest.started_at),
                )
                .join(ServiceRequest, ServiceRequest.id == ExecutableRequest.service_request_id)
                .join(ServiceVersion, ServiceVersion.id == ServiceRequest.service_version_id)
                .join(Service, Service.id == ServiceVersion.service_id)
                .join(ExecutableVersion, ExecutableVersion.id == ExecutableRequest.executable_version_id)
                .group_by(Service.id, Service.name)
                .all()
            )
            services = [
                {
                    "service_id": str(r[0]),
                    "service_name": r[1],
                    "runs": self._i(r[2]) or 0,
                    "completed": self._i(r[3]) or 0,
                    "failed": self._i(r[4]) or 0,
                    "success_rate": self._rate(self._i(r[3]) or 0, self._i(r[2]) or 0),
                    "avg_ms": self._f(r[5]),
                    "total_ms": self._i(r[6]) or 0,
                    "distinct_models": self._i(r[7]) or 0,
                    "last_run": self._iso(r[8]),
                    "executables": models_by_service.get(str(r[0]), []),
                }
                for r in service_rows
            ]
            services.sort(key=lambda x: x["runs"], reverse=True)

            return {"overall": overall, "services": services, "executables": models}

    def list_services(self) -> list:
        with self._session() as s:
            rows = s.query(Service).order_by(Service.name).all()
            return [{"id": str(r.id), "name": r.name, "description": r.description} for r in rows]

    def list_visual_components(self) -> list:
        with self._session() as s:
            rows = s.query(VisualComponent).order_by(VisualComponent.name).all()
            return [
                {"id": str(r.id), "name": r.name, "component_key": r.component_key,
                 "description": r.description}
                for r in rows
            ]

    def list_terms(self, system_name: Optional[str] = None) -> list:
        with self._session() as s:
            q = s.query(Term, OntologySystem).join(OntologySystem, OntologySystem.id == Term.system_id)
            if system_name:
                q = q.filter(OntologySystem.name == system_name)
            else:
                q = q.order_by(OntologySystem.name, Term.code)
            rows = q.order_by(Term.code).all()
            return [
                {"id": str(t.id), "code": t.code, "name": t.display_name, "system": sys.name}
                for t, sys in rows
            ]

    def list_terms_by_service(self, service_id: str) -> list:
        with self._session() as s:
            rows = s.execute(
                text(
                    "SELECT term_id::text AS id, code, name, io_type, "
                    "       system_name AS system, data_type, attributes "
                    "FROM service_effective_terms "
                    "WHERE service_id = :sid "
                    "ORDER BY system_name, code"
                ),
                {"sid": service_id},
            ).fetchall()
            return [dict(r._mapping) for r in rows]

    def list_dashboards(self, service_id: str) -> list:
        with self._session() as s:
            dash_rows = (
                s.query(Dashboard)
                .filter(Dashboard.service_id == uuid.UUID(service_id))
                .order_by(Dashboard.name)
                .all()
            )
            if not dash_rows:
                return []

            dashboards = {
                str(d.id): {
                    "id": str(d.id),
                    "service_id": str(d.service_id),
                    "name": d.name,
                    "description": d.description,
                    "widgets": [],
                }
                for d in dash_rows
            }
            dash_ids = [d.id for d in dash_rows]

            rows = (
                s.query(
                    Widget.id.label("widget_id"),
                    Widget.dashboard_id,
                    VisualComponent.component_key,
                    Widget.title,
                    Widget.layout_config,
                    Widget.display_config,
                    WidgetDataBinding.id.label("binding_id"),
                    Term.code.label("term_code"),
                    Term.display_name.label("term_name"),
                    Term.attributes.label("term_attrs"),
                )
                .join(VisualComponent, VisualComponent.id == Widget.visual_component_id)
                .outerjoin(WidgetDataBinding, WidgetDataBinding.widget_id == Widget.id)
                .outerjoin(Term, Term.id == WidgetDataBinding.term_id)
                .filter(Widget.dashboard_id.in_(dash_ids))
                .order_by(Widget.id, WidgetDataBinding.id)
                .all()
            )
            widgets: dict = {}
            for r in rows:
                wid = str(r.widget_id)
                if wid not in widgets:
                    widgets[wid] = {
                        "id": wid,
                        "component_key": r.component_key,
                        "title": r.title,
                        "layout_config": r.layout_config,
                        "display_config": r.display_config,
                        "bindings": [],
                    }
                    dashboards[str(r.dashboard_id)]["widgets"].append(widgets[wid])
                if r.binding_id:
                    widgets[wid]["bindings"].append({
                        "id": str(r.binding_id),
                        "term_code": r.term_code,
                        "term_name": r.term_name,
                        # the bound term's canonical unit, served ON THE BINDING (v2: unit is a
                        # property of the observation/term, resolved from term.attributes['unit'],
                        # NOT authored into display_config)
                        "unit": (r.term_attrs or {}).get("unit"),
                    })
        return list(dashboards.values())

    # Notifiables are now declared per-service on a workflow output and materialised
    # on service upload by executable_manager.upsert_service. The standalone admin CRUD was
    # removed — the service manifest is the single source of truth.

    def create_dashboard(self, service_id: str, name: str, description: Optional[str] = None) -> dict:
        with self._session() as s:
            if not _UUID_RE.match(service_id):
                svc = s.query(Service).filter_by(name=service_id).first()
                if not svc:
                    raise ValueError(f"Service not found: {service_id}")
                svc_uuid = svc.id
            else:
                svc_uuid = uuid.UUID(service_id)
            d = Dashboard(service_id=svc_uuid, name=name, description=description)
            s.add(d)
            s.flush()
            result = {"id": str(d.id), "service_id": str(d.service_id), "name": d.name, "description": d.description}
            s.commit()
        return result

    def update_dashboard(self, dashboard_id: str, fields: dict) -> dict:
        allowlist = {"name", "description"}
        safe = {k: v for k, v in fields.items() if k in allowlist and v is not None}
        if not safe:
            return {"status": "no_changes"}
        with self._session() as s:
            d = s.query(Dashboard).filter(Dashboard.id == uuid.UUID(dashboard_id)).first()
            if d is None:
                return {"status": "not_found"}
            for k, v in safe.items():
                setattr(d, k, v)
            s.flush()
            result = {"id": str(d.id), "service_id": str(d.service_id), "name": d.name, "description": d.description}
            s.commit()
        return result

    def create_widget(self, dashboard_id: str, component_key: str,
                      title: Optional[str] = None, layout_config: Optional[dict] = None,
                      display_config: Optional[dict] = None) -> dict:
        with self._session() as s:
            vc = s.query(VisualComponent).filter_by(component_key=component_key).first()
            if not vc:
                raise ValueError(f"Unknown component_key: {component_key}")
            w = Widget(
                dashboard_id=uuid.UUID(dashboard_id),
                visual_component_id=vc.id,
                title=title,
                layout_config=layout_config,
                display_config=display_config,
            )
            s.add(w)
            s.flush()
            result = {
                "id": str(w.id),
                "dashboard_id": str(w.dashboard_id),
                "title": w.title,
                "layout_config": w.layout_config,
                "display_config": w.display_config,
            }
            s.commit()
        return result

    def update_widget(self, widget_id: str, fields: dict) -> dict:
        allowlist = {"title", "layout_config", "display_config"}
        safe = {k: v for k, v in fields.items() if k in allowlist and v is not None}
        if not safe:
            return {"status": "no_changes"}
        with self._session() as s:
            w = s.query(Widget).filter(Widget.id == uuid.UUID(widget_id)).first()
            if w is None:
                return {"status": "not_found"}
            for k, v in safe.items():
                setattr(w, k, v)
            s.flush()
            result = {
                "id": str(w.id),
                "title": w.title,
                "layout_config": w.layout_config,
                "display_config": w.display_config,
            }
            s.commit()
        return result

    def delete_widget(self, widget_id: str) -> int:
        with self._session() as s:
            count = s.query(Widget).filter(Widget.id == uuid.UUID(widget_id)).delete()
            s.commit()
        return count

    @staticmethod
    def _warn_if_not_observable(s, term_id, term_code: str) -> None:
        """A widget binding should target an OBSERVABLE (value_term ∪ panel_term). We WARN
        rather than reject: EDES parameter bundles are still CONCEPT terms today (their
        decomposition into observables is planned, not built) and the calibration dashboards
        bind them — a hard reject would break those seeds. Hard-reject becomes correct once
        every bound term is an observable."""
        is_observable = (
            s.query(ValueTerm.term_id).filter(ValueTerm.term_id == term_id).first()
            or s.query(PanelTerm.term_id).filter(PanelTerm.term_id == term_id).first()
        )
        if not is_observable:
            print(f"[management_data_manager] widget binding targets non-observable term "
                  f"'{term_code}' (not a value/panel term); bindings should bind observables.",
                  flush=True)

    def add_widget_binding(self, widget_id: str, term_code: str, term_system: str) -> dict:
        with self._session() as s:
            term = (
                s.query(Term, OntologySystem)
                .join(OntologySystem, OntologySystem.id == Term.system_id)
                .filter(Term.code == term_code, OntologySystem.name == term_system)
                .first()
            )
            if not term:
                raise ValueError(f"Term {term_code} in system {term_system} not found")
            t, _ = term
            self._warn_if_not_observable(s, t.id, term_code)
            stmt = (
                insert(WidgetDataBinding)
                .values(widget_id=uuid.UUID(widget_id), term_id=t.id)
                .on_conflict_do_nothing()
                .returning(WidgetDataBinding.id, WidgetDataBinding.widget_id, WidgetDataBinding.term_id)
            )
            row = s.execute(stmt).fetchone()
            s.commit()
        if row is None:
            return {"status": "already_exists"}
        return {"id": str(row.id), "widget_id": str(row.widget_id), "term_id": str(row.term_id)}

    def upload_dashboard(self, definition: dict) -> dict:
        service_slug = definition["service_id"]
        name = definition["name"]
        description = definition.get("description", "")
        widgets_def = definition.get("widgets", [])

        with self._session() as s:
            svc = s.query(Service).filter_by(name=service_slug).first()
            if not svc:
                raise ValueError(f"Service not found: {service_slug}")

            existing = (
                s.query(Dashboard)
                .filter_by(service_id=svc.id, name=name)
                .first()
            )
            if existing:
                return {"status": "already_exists"}

            d = Dashboard(service_id=svc.id, name=name, description=description)
            s.add(d)
            s.flush()

            widgets_created = 0
            bindings_created = 0
            rules_created = 0

            for w_def in widgets_def:
                vc = s.query(VisualComponent).filter_by(component_key=w_def["component_key"]).first()
                if not vc:
                    raise ValueError(f"Unknown component_key: {w_def['component_key']}")
                w = Widget(
                    dashboard_id=d.id,
                    visual_component_id=vc.id,
                    title=w_def.get("title"),
                    layout_config=w_def.get("layout_config"),
                    display_config=w_def.get("display_config"),
                )
                s.add(w)
                s.flush()
                widgets_created += 1

                for b in w_def.get("bindings", []):
                    term = (
                        s.query(Term, OntologySystem)
                        .join(OntologySystem, OntologySystem.id == Term.system_id)
                        .filter(Term.code == b["term_code"], OntologySystem.name == b["term_system"])
                        .first()
                    )
                    if not term:
                        raise ValueError(f"Term {b['term_code']} ({b['term_system']}) not found")
                    t, _ = term
                    self._warn_if_not_observable(s, t.id, b["term_code"])
                    stmt = (
                        insert(WidgetDataBinding)
                        .values(widget_id=w.id, term_id=t.id)
                        .on_conflict_do_nothing()
                    )
                    s.execute(stmt)
                    bindings_created += 1

                # Restyle rules: a rule reads an observable (source) and, when it recolours a body
                # region, anchors a structural_term render target (v2 §1 / C4 — a term, not a bare
                # string). target_key keeps the resolved render-key for the frontend.
                for r_def in w_def.get("rules", []):
                    src = (
                        s.query(Term)
                        .join(OntologySystem, OntologySystem.id == Term.system_id)
                        .filter(Term.code == r_def["source_term_code"],
                                OntologySystem.name == r_def["source_term_system"])
                        .first()
                    )
                    if not src:
                        raise ValueError(
                            f"Rule source term {r_def['source_term_code']} "
                            f"({r_def['source_term_system']}) not found")
                    target_term_id = None
                    target_key = r_def.get("target_term_code")
                    if target_key:
                        tgt = (
                            s.query(Term, StructuralTerm)
                            .join(StructuralTerm, StructuralTerm.term_id == Term.id)
                            .filter(Term.code == target_key)
                            .first()
                        )
                        if not tgt:
                            raise ValueError(
                                f"Rule target '{target_key}' is not a structural term")
                        target_term_id = tgt[0].id
                        target_key = tgt[1].render_key
                    s.add(WidgetRule(
                        widget_id=w.id, source_term_id=src.id,
                        target_term_id=target_term_id, target_key=target_key,
                        condition=r_def["condition"], visual_state=r_def["visual_state"],
                        priority=r_def.get("priority", 0),
                    ))
                    rules_created += 1

            s.commit()
        return {
            "status": "created",
            "dashboard_id": str(d.id),
            "widgets": widgets_created,
            "bindings": bindings_created,
            "rules": rules_created,
        }
