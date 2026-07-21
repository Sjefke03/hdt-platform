import traceback

from user_data_manager.logic import (
    maybe_trigger_auto_simulation,
    maybe_trigger_group_completion,
    _resolve_bundles,
    _assemble_inputs,
)
from user_data_manager.vvuq import (
    maybe_trigger_sequence_predictors,
    settle_on_measurement,
    prediction_vs_measured,
)


class UserApiHandlers:

    def __init__(self, db, respond, pickup, nudger_update, pending_workflows):
        self._db = db
        self._respond = respond
        self._pickup = pickup
        self._nudger_update = nudger_update
        self._pending = pending_workflows

    def dispatch(self, message, payload, corr_id):
        _dispatch = {
            "executable_run":            self._handle_model_run,
            "list_users":           self._handle_list_users,
            "enroll":               self._handle_enroll,
            "get_enrollments":      self._handle_get_enrollments,
            "get_service_dashboards": self._handle_get_service_dashboards,
            "get_service_terms":    self._handle_get_service_terms,
            "get_params":           self._handle_get_params,
            "get_runs":             self._handle_get_runs,
            "get_run":              self._handle_get_run,
            "submit_data":          self._handle_submit_data,
            "submit_observation_group": self._handle_submit_observation_group,
            "get_latest_group":     self._handle_get_latest_group,
            "get_data":             self._handle_get_data,
            "delete_data":          self._handle_delete_data,
            "get_profile":          self._handle_get_profile,
            "create_profile":       self._handle_create_profile,
            "update_profile":       self._handle_update_profile,
            "unenroll":             self._handle_unenroll,
            "submit_foodlog":       self._handle_submit_foodlog,
            "get_foodlogs":         self._handle_get_foodlogs,
            "get_nudges":           self._handle_get_nudges,
            "get_notifiables":      self._handle_get_notifiables,
            "set_notifiable":       self._handle_set_notifiable,
            "submit_cgm_batch":     self._handle_submit_cgm_batch,
            "get_prediction_terms":      self._handle_get_prediction_terms,
            "get_prediction_tournament": self._handle_get_prediction_tournament,
            "get_prediction_vs_measured": self._handle_get_prediction_vs_measured,
        }
        handler = _dispatch.get(message)
        if handler:
            handler(payload, corr_id)
        else:
            self._respond("ack", {"status": "ok"})

    def _handle_model_run(self, payload, corr_id):
        user_id  = payload.get("user_id", "user-001")
        executable_id = payload.get("executable_id", "")
        fe_inputs = payload.get("inputs", {}) or {}
        service_version_id, workflow_definition = self._db.get_workflow_definition(executable_id)
        if not (service_version_id and workflow_definition):
            # Not a runnable service: a model is only runnable through a service that
            # wires it into a workflow. No silent legacy single-model relay anymore.
            self._respond("error", {
                "correlation_id": corr_id,
                "error": f"'{executable_id}' is not a runnable service "
                         f"(no active workflow_definition)",
            })
            return

        # Resolve the service's inputs GENERICALLY by their ontology terms — no term-code or
        # model-name matching. The platform supplies reusable CONCEPT bundles (a prior model's
        # fitted-parameter/state hand-off, resolved by ontology linkage, canonical-only) plus
        # any latest-telemetry scalar / body weight; the browser's what-if inputs (a
        # hypothetical meal sequence, a fake OGTT curve, or tweaked coefficients) OVERRIDE
        # them. Whether a step then runs is decided ENTIRELY by the workflow's `when`
        # conditions in the manifest, never here: a fresh calibration curve fires `calibrate`,
        # a meal fires `accumulate`, and inputs that satisfy no step's `when` run zero steps
        # (surfaced as an incomplete run). `is_hypothetical` is set on the request and
        # propagates to every output, so a hypothetical fake-OGTT calibration produces a
        # hypothetical params bundle that canonical resolution never picks up.
        input_terms = self._db.get_service_input_terms(service_version_id)
        bundles, _ = _resolve_bundles(self._db, user_id, input_terms)
        resolved = _assemble_inputs(self._db, user_id, input_terms, bundles=bundles)
        inputs = {**resolved, **fe_inputs}   # browser-supplied what-if inputs win

        service_request_id = self._db.create_service_request(service_version_id, user_id,
                                                               is_hypothetical=True)
        self._pending[service_request_id] = {
            "user_id": user_id, "correlation_id": corr_id, "executable_id": executable_id,
            # The short client-facing id the API route handed the browser; echoed on
            # the executable_run_result so useExecutableRun (which polls by that id) matches.
            "client_run_id": payload.get("run_id"),
        }
        self._pickup({
            "service_request_id": service_request_id,
            "service_version_id": service_version_id,
            "workflow_definition": workflow_definition,
            "user_id": user_id,
            "inputs": inputs,
        })

    def _handle_list_users(self, payload, corr_id):
        try:
            self._respond("users", {"correlation_id": corr_id, "users": self._db.list_users()})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_enroll(self, payload, corr_id):
        user_id       = payload.get("user_id", "user-001")
        service_id    = payload.get("service_id", "")
        trigger_codes = payload.get("trigger_codes", [])
        try:
            result = self._db.enroll_model(user_id, service_id, trigger_codes)
            self._respond("enroll", {"correlation_id": corr_id, "status": "ok", "enrollment": result})
        except Exception as exc:
            self._respond("enroll_error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_get_enrollments(self, payload, corr_id):
        user_id = payload.get("user_id", "user-001")
        try:
            enrollments = self._db.get_enrollments(user_id)
            self._respond("enrollments", {"correlation_id": corr_id, "enrollments": enrollments})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_get_service_dashboards(self, payload, corr_id):
        service_id = payload.get("service_id", "")
        try:
            dashboards = self._db.get_service_dashboards(service_id)
            self._respond("service_dashboards", {"correlation_id": corr_id, "dashboards": dashboards})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_get_service_terms(self, payload, corr_id):
        service_id = payload.get("service_id", "")
        try:
            terms = self._db.get_service_terms(service_id)
            self._respond("service_terms", {"correlation_id": corr_id, "terms": terms})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_get_params(self, payload, corr_id):
        user_id  = payload.get("user_id", "user-001")
        executable_id = payload.get("executable_id", "")
        try:
            params = self._db.get_calibration_params_for_service(user_id, executable_id)
            self._respond("params", {"correlation_id": corr_id, "params": params})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_get_runs(self, payload, corr_id):
        user_id = payload.get("user_id", "user-001")
        try:
            runs = self._db.get_user_runs(user_id)
            self._respond("runs", {"correlation_id": corr_id, "runs": runs})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_get_run(self, payload, corr_id):
        user_id = payload.get("user_id", "user-001")
        run_id  = payload.get("run_id", "")
        try:
            run = self._db.get_run_by_id(user_id, run_id)
            if run:
                self._respond("run", {"correlation_id": corr_id, "status": "ok", "run": run})
            else:
                self._respond("run", {"correlation_id": corr_id, "status": "not_found"})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_submit_data(self, payload, corr_id):
        user_id    = payload.get("user_id", "user-001")
        loinc_code = payload.get("loinc_code", "")
        entries    = payload.get("entries", [])
        # Ungrouped telemetry only. A bounded panel (OGTT) is posted atomically via
        # /user/observation-group (a complete batch fires once); it never accumulates
        # draw-by-draw here. CGM streams group into a CGM_SESSION via /user/cgm-batch.
        try:
            saved = 0
            for entry in entries:
                self._db.save_telemetry(
                    user_id=user_id,
                    loinc_code=loinc_code,
                    value=float(entry["value"]),
                    unit=entry.get("unit", ""),
                    recorded_at=entry.get("recorded_at"),
                    metadata=entry.get("metadata"),
                )
                saved += 1

            trigger_result = {}
            if entries:
                try:
                    trigger_result = maybe_trigger_auto_simulation(
                        self._db, self._pickup,
                        self._pending, user_id, loinc_code,
                        float(entries[0]["value"]),
                    )
                except Exception as tex:
                    print(f"[user_data_manager] auto-trigger ERROR user={user_id} "
                          f"code={loinc_code}: {tex}", flush=True)
                    traceback.print_exc()
                # A new observation may also re-run enrolled predictors whose aggregate
                # input term is DERIVED_FROM this term (e.g. a logged meal dose → the
                # meal-stacking accumulators — the VVUQ tournament path). Structural: no
                # term literal; a clean no-op when nothing is DERIVED_FROM loinc_code, so
                # ordinary telemetry never builds a bogus sequence.
                try:
                    predictor_result = maybe_trigger_sequence_predictors(
                        self._db, self._pickup, self._pending, user_id, loinc_code,
                    )
                    if predictor_result.get("triggered"):
                        trigger_result = {**(trigger_result or {}), "predictors": predictor_result}
                except Exception as cex:
                    print(f"[user_data_manager] predictor-trigger ERROR user={user_id}: {cex}",
                          flush=True)
                    traceback.print_exc()
                # Measurement edge (VVUQ): a measured point may settle an outstanding forecast
                # on THIS term — the owner's "slowly upload glucose over the hour" path. The
                # enrollment + verifiable gates make it a free no-op for ordinary telemetry
                # (body weight, a logged meal dose — inputs no enrolled service outputs).
                try:
                    settle_result = settle_on_measurement(self._db, user_id, loinc_code)
                    if settle_result.get("scored"):
                        trigger_result = {**(trigger_result or {}), "vvuq": settle_result}
                except Exception as vex:
                    print(f"[user_data_manager] settlement ERROR user={user_id}: {vex}",
                          flush=True)
                    traceback.print_exc()
            resp = {"correlation_id": corr_id, "status": "ok", "saved": saved, **trigger_result}
            self._respond("submit_data", resp)
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_submit_observation_group(self, payload, corr_id):
        """Batch OGTT submission: create a group and write all member scalar draws
        in one call, then fire EDES estimation if the panel is complete."""
        user_id         = payload.get("user_id", "user-001")
        panel_term_code = payload.get("panel_term_code", "")
        group_type      = payload.get("group_type", "OGTT")
        members         = payload.get("members", [])
        try:
            result = self._db.submit_observation_group(user_id, panel_term_code, members, group_type)
            trigger_result = self._evaluate_group(user_id, result["group_id"], panel_term_code,
                                                  status=result.get("status"))
            self._respond("submit_observation_group", {
                "correlation_id": corr_id, "status": "ok", **result, **trigger_result,
            })
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _evaluate_group(self, user_id, group_id, panel_term_code, status=None):
        """If the posted group is COMPLETE, fire its GROUP_COMPLETE triggers. Errors are
        logged, never fatal to the ingestion response. A batch post marks the group
        COMPLETE on write (existence-as-posted) — there is no incremental count-promotion."""
        try:
            if status != "COMPLETE":
                return {"triggered": False, "trigger_reason": f"group_{(status or 'unknown').lower()}"}
            if not panel_term_code:
                panel_term_code = self._db.get_group_panel_code(group_id)
            if not panel_term_code:
                return {"triggered": False, "trigger_reason": "no_panel_code"}
            return maybe_trigger_group_completion(
                self._db, self._pickup, self._pending, user_id, group_id, panel_term_code,
            )
        except Exception as tex:
            print(f"[user_data_manager] group-trigger ERROR user={user_id} "
                  f"group={group_id}: {tex}", flush=True)
            traceback.print_exc()
            return {"triggered": False, "trigger_reason": "group_trigger_error"}

    def _handle_get_latest_group(self, payload, corr_id):
        """Return the reconstructed series of the user's most recent group of a
        kind (default OGTT), to pre-fill the calibration what-if editor."""
        user_id    = payload.get("user_id", "user-001")
        group_type = payload.get("group_type", "OGTT")
        try:
            series = self._db.get_latest_group_series(user_id, group_type)
            self._respond("latest_group", {"correlation_id": corr_id, "series": series})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_get_data(self, payload, corr_id):
        user_id     = payload.get("user_id", "user-001")
        loinc_codes = payload.get("loinc_codes")
        limit       = int(payload.get("limit", 20))
        try:
            rows = self._db.get_recent_telemetry(user_id, loinc_codes, limit)
            self._respond("telemetry", {"correlation_id": corr_id, "rows": rows})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_delete_data(self, payload, corr_id):
        user_id    = payload.get("user_id", "user-001")
        loinc_code = payload.get("loinc_code")
        before_ts  = payload.get("before_ts")
        try:
            deleted = self._db.delete_telemetry(user_id, loinc_code, before_ts)
            self._respond("delete_data", {"correlation_id": corr_id, "status": "ok", "deleted": deleted})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_get_profile(self, payload, corr_id):
        user_id = payload.get("user_id", "user-001")
        try:
            profile = self._db.get_user_profile(user_id)
            if profile:
                self._respond("profile", {"correlation_id": corr_id, "status": "ok", "profile": profile})
            else:
                self._respond("profile", {"correlation_id": corr_id, "status": "not_found"})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_create_profile(self, payload, corr_id):
        user_id        = payload.get("user_id", "user-001")
        display_name   = payload.get("display_name")
        date_of_birth  = payload.get("date_of_birth")
        biological_sex = payload.get("biological_sex")
        try:
            profile = self._db.create_user_profile(user_id, display_name, date_of_birth, biological_sex)
            self._respond("profile", {"correlation_id": corr_id, "status": "ok", "profile": profile})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_update_profile(self, payload, corr_id):
        user_id = payload.get("user_id", "user-001")
        fields  = {k: payload.get(k) for k in ("display_name", "date_of_birth", "biological_sex")}
        try:
            profile = self._db.update_user_profile(user_id, fields)
            self._respond("profile", {"correlation_id": corr_id, "status": "ok", "profile": profile})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_unenroll(self, payload, corr_id):
        user_id    = payload.get("user_id", "user-001")
        service_id = payload.get("service_id", "")
        try:
            deleted = self._db.unenroll_model(user_id, service_id)
            self._respond("unenroll", {"correlation_id": corr_id, "status": "ok", "deleted": deleted})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_submit_foodlog(self, payload, corr_id):
        user_id     = payload.get("user_id", "user-001")
        name        = payload.get("name", "")
        grams       = float(payload.get("grams", 0))
        meal_type   = payload.get("meal_type", "")
        meal_time   = payload.get("meal_time") or None
        recorded_at = payload.get("recorded_at") or meal_time
        # Which observable term a logged meal feeds (the model's intake term) is a
        # domain choice, supplied by the caller/dashboard config — NOT hardcoded here.
        # The platform just records the food log and, if a dose term is named, writes
        # it and fires whatever model listens on it.
        dose_term_code = payload.get("dose_term_code")
        try:
            # 1. Generic food-log history entry.
            self._db.save_telemetry(
                user_id=user_id,
                loinc_code="HDT-FOOD-LOG",
                value=grams,
                unit="g",
                recorded_at=recorded_at,
                metadata={"name": name, "grams": grams, "meal_type": meal_type, "meal_time": meal_time},
            )
            # 2. Optionally also record the configured intake/dose term so a model
            #    that triggers on it runs. Standalone (no group_id) → single-term path.
            trigger_code = dose_term_code or "HDT-FOOD-LOG"
            if dose_term_code:
                self._db.save_telemetry(
                    user_id=user_id,
                    loinc_code=dose_term_code,
                    value=grams,
                    unit="g",
                    recorded_at=recorded_at,
                    metadata={"name": name, "meal_type": meal_type, "source": "food_log"},
                )
            trigger_result = maybe_trigger_auto_simulation(
                self._db, self._pickup,
                self._pending, user_id, trigger_code, grams,
            )
            # Also re-run any enrolled predictors whose aggregate input is DERIVED_FROM the
            # logged dose term (the meal-stacking accumulators — the VVUQ tournament path).
            # Structural; non-fatal.
            predictor_result = {}
            if dose_term_code:
                try:
                    predictor_result = maybe_trigger_sequence_predictors(
                        self._db, self._pickup, self._pending, user_id, dose_term_code,
                    )
                except Exception as cex:
                    print(f"[user_data_manager] predictor-trigger ERROR user={user_id}: {cex}",
                          flush=True)
                    traceback.print_exc()
            self._respond("submit_foodlog", {
                "correlation_id": corr_id, "status": "ok",
                **trigger_result, "predictors": predictor_result,
            })
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_get_foodlogs(self, payload, corr_id):
        user_id = payload.get("user_id", "user-001")
        limit   = int(payload.get("limit", 50))
        try:
            rows = self._db.get_food_logs(user_id, limit)
            self._respond("foodlogs", {"correlation_id": corr_id, "rows": rows})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_get_nudges(self, payload, corr_id):
        user_id = payload.get("user_id", "user-001")
        limit   = int(payload.get("limit", 50))
        try:
            nudges = self._db.get_nudge_history(user_id, limit)
            self._respond("nudges", {"correlation_id": corr_id, "nudges": nudges})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_get_notifiables(self, payload, corr_id):
        user_id = payload.get("user_id", "user-001")
        service_id = payload.get("service_id")
        try:
            notifiables = self._db.get_user_notifiables(user_id, service_id)
            self._respond("notifiables", {"correlation_id": corr_id, "notifiables": notifiables})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_set_notifiable(self, payload, corr_id):
        user_id       = payload.get("user_id", "user-001")
        notifiable_id = payload.get("notifiable_id", "")
        enabled       = bool(payload.get("enabled", True))
        try:
            result = self._db.set_user_notifiable(user_id, notifiable_id, enabled)
            self._respond("notifiable_updated", {"correlation_id": corr_id, **result})
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    # ── VVUQ predictor tournament ─────────────────────────────────────────

    def _handle_submit_cgm_batch(self, payload, corr_id):
        """Ingest a batch of real measured samples (the ground truth) for a term, group them
        into a CGM_SESSION, and settle any forecast on THAT term against them. The term is
        whatever the batch carries — nothing glucose-specific here; settlement is scoped to it."""
        user_id     = payload.get("user_id", "user-001")
        cgm_code    = payload.get("cgm_term_code", "14749-6")
        samples     = payload.get("samples", [])
        window_min  = int(payload.get("session_window_min", 240))
        try:
            group_id = self._db.upsert_cgm_session(user_id, samples, cgm_code, window_min)
            scoring = {}
            try:
                # Measurement edge: settle the batch's own term (not a glucose-assuming
                # full recompute). No-op if no enrolled model predicts it / no forecast yet.
                scoring = settle_on_measurement(self._db, user_id, cgm_code)
            except Exception as sex:
                print(f"[user_data_manager] tournament-scoring ERROR user={user_id}: {sex}",
                      flush=True)
                traceback.print_exc()
            self._respond("submit_cgm_batch", {
                "correlation_id": corr_id, "status": "ok",
                "group_id": group_id, "ingested": len(samples), **scoring,
            })
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_get_prediction_terms(self, payload, corr_id):
        """Predicted terms the VVUQ explorer should DISPLAY — those with an actual SCORED
        prediction (a real predicted-vs-measured comparison). NOT the broader scoring-candidate
        set (`get_verifiable_prediction_terms`), so a term with only unscored sim rows — e.g. a
        CGM-only patient's insulin, with no measured insulin curve — is not offered as an empty tab."""
        user_id = payload.get("user_id", "user-001")
        try:
            terms = self._db.get_scored_prediction_terms(user_id)
            self._respond("prediction_terms", {
                "correlation_id": corr_id, "status": "ok", "terms": terms,
            })
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_get_prediction_tournament(self, payload, corr_id):
        user_id = payload.get("user_id", "user-001")
        term    = payload.get("term") or payload.get("predicted_term")
        try:
            tournament = self._db.get_tournament(user_id, predicted_term=term)
            self._respond("prediction_tournament", {
                "correlation_id": corr_id, "status": "ok", "tournament": tournament,
            })
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

    def _handle_get_prediction_vs_measured(self, payload, corr_id):
        user_id = payload.get("user_id", "user-001")
        term    = payload.get("term") or payload.get("predicted_term", "")
        method  = payload.get("method", "")
        day     = payload.get("day")
        mode    = payload.get("mode", "absolute")
        try:
            result = prediction_vs_measured(self._db, user_id, term, method,
                                            day_iso=day, mode=mode)
            self._respond("prediction_vs_measured", {
                "correlation_id": corr_id, "status": "ok", "result": result,
            })
        except Exception as exc:
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})
