from management_data_manager.repository import ManagementRepository


class ManagementApiHandlers:

    def __init__(self, db: ManagementRepository, respond):
        self._db = db
        self._respond = respond

    def dispatch(self, message, payload, corr_id):
        def ok(msg_type, data):
            self._respond(msg_type, {"correlation_id": corr_id, **data})

        def err(exc):
            self._respond("error", {"correlation_id": corr_id, "error": str(exc)})

        _dispatch = {
            "platform_stats":         self._handle_platform_stats,
            "query_executable_runs":       self._handle_query_executable_runs,
            "executable_run_stats":        self._handle_executable_run_stats,
            "system_performance":     self._handle_system_performance,
            "cohort_comparable_terms": self._handle_cohort_comparable_terms,
            "cohort_leaderboard":     self._handle_cohort_leaderboard,
            "cohort_patient_detail":  self._handle_cohort_patient_detail,
            "list_services":          self._handle_list_services,
            "list_visual_components": self._handle_list_visual_components,
            "list_terms":             self._handle_list_terms,
            "list_service_terms":     self._handle_list_service_terms,
            "list_dashboards":        self._handle_list_dashboards,
            "create_dashboard":       self._handle_create_dashboard,
            "update_dashboard":       self._handle_update_dashboard,
            "create_widget":          self._handle_create_widget,
            "update_widget":          self._handle_update_widget,
            "delete_widget":          self._handle_delete_widget,
            "add_widget_binding":     self._handle_add_widget_binding,
            "upload_dashboard":       self._handle_upload_dashboard,
        }
        handler = _dispatch.get(message)
        if handler:
            handler(payload, corr_id, ok, err)
        else:
            self._handle_fallback(message, payload, corr_id)

    def _handle_platform_stats(self, payload, corr_id, ok, err):
        try:
            ok("platform_stats", {"stats": self._db.platform_stats()})
        except Exception as exc:
            err(exc)

    def _handle_query_executable_runs(self, payload, corr_id, ok, err):
        limit = payload.get("limit", 50)
        try:
            ok("model_runs", {"runs": self._db.query_executable_runs(limit)})
        except Exception as exc:
            print(f"[management_data_manager] DB read failed (query_executable_runs): {exc}")
            err(exc)

    def _handle_executable_run_stats(self, payload, corr_id, ok, err):
        try:
            ok("executable_run_stats", {"stats": self._db.executable_run_stats()})
        except Exception as exc:
            print(f"[management_data_manager] DB read failed (executable_run_stats): {exc}")
            err(exc)

    def _handle_system_performance(self, payload, corr_id, ok, err):
        try:
            ok("system_performance", {"stats": self._db.system_performance()})
        except Exception as exc:
            print(f"[management_data_manager] DB read failed (system_performance): {exc}")
            err(exc)

    def _handle_cohort_comparable_terms(self, payload, corr_id, ok, err):
        try:
            ok("cohort_terms", {"terms": self._db.cohort_comparable_terms()})
        except Exception as exc:
            print(f"[management_data_manager] DB read failed (cohort_comparable_terms): {exc}")
            err(exc)

    def _handle_cohort_leaderboard(self, payload, corr_id, ok, err):
        term = payload.get("predicted_term_code") or payload.get("term")
        min_points = int(payload.get("min_points", 3))
        try:
            ok("cohort_leaderboard", {"result": self._db.cohort_leaderboard(term, min_points=min_points)})
        except Exception as exc:
            print(f"[management_data_manager] DB read failed (cohort_leaderboard): {exc}")
            err(exc)

    def _handle_cohort_patient_detail(self, payload, corr_id, ok, err):
        term = payload.get("predicted_term_code") or payload.get("term")
        user_id = payload.get("user_id")
        try:
            ok("cohort_patient_detail", {"result": self._db.cohort_patient_detail(term, user_id)})
        except Exception as exc:
            print(f"[management_data_manager] DB read failed (cohort_patient_detail): {exc}")
            err(exc)

    def _handle_list_services(self, payload, corr_id, ok, err):
        try:
            ok("services", {"services": self._db.list_services()})
        except Exception as exc:
            err(exc)

    def _handle_list_visual_components(self, payload, corr_id, ok, err):
        try:
            ok("visual_components", {"components": self._db.list_visual_components()})
        except Exception as exc:
            err(exc)

    def _handle_list_terms(self, payload, corr_id, ok, err):
        system_name = payload.get("system_name")
        try:
            ok("terms", {"terms": self._db.list_terms(system_name)})
        except Exception as exc:
            err(exc)

    def _handle_list_service_terms(self, payload, corr_id, ok, err):
        service_id = payload.get("service_id", "")
        try:
            ok("terms", {"terms": self._db.list_terms_by_service(service_id)})
        except Exception as exc:
            err(exc)

    def _handle_list_dashboards(self, payload, corr_id, ok, err):
        try:
            ok("dashboards", {"dashboards": self._db.list_dashboards(payload.get("service_id", ""))})
        except Exception as exc:
            err(exc)

    def _handle_create_dashboard(self, payload, corr_id, ok, err):
        try:
            d = self._db.create_dashboard(
                payload["service_id"], payload["name"], payload.get("description")
            )
            ok("dashboard_created", {"dashboard": d})
        except Exception as exc:
            err(exc)

    def _handle_update_dashboard(self, payload, corr_id, ok, err):
        try:
            d = self._db.update_dashboard(payload.get("dashboard_id", ""), payload)
            ok("dashboard_updated", {"dashboard": d})
        except Exception as exc:
            err(exc)

    def _handle_create_widget(self, payload, corr_id, ok, err):
        try:
            w = self._db.create_widget(
                payload["dashboard_id"], payload["component_key"],
                payload.get("title"), payload.get("layout_config"), payload.get("display_config"),
            )
            ok("widget_created", {"widget": w})
        except Exception as exc:
            err(exc)

    def _handle_update_widget(self, payload, corr_id, ok, err):
        try:
            w = self._db.update_widget(payload.get("widget_id", ""), payload)
            ok("widget_updated", {"widget": w})
        except Exception as exc:
            err(exc)

    def _handle_delete_widget(self, payload, corr_id, ok, err):
        try:
            count = self._db.delete_widget(payload.get("widget_id", ""))
            ok("widget_deleted", {"deleted": count})
        except Exception as exc:
            err(exc)

    def _handle_add_widget_binding(self, payload, corr_id, ok, err):
        try:
            b = self._db.add_widget_binding(
                payload["widget_id"], payload["term_code"], payload["term_system"]
            )
            ok("binding_added", {"binding": b})
        except Exception as exc:
            err(exc)

    def _handle_upload_dashboard(self, payload, corr_id, ok, err):
        try:
            result = self._db.upload_dashboard(payload.get("definition", {}))
            ok("dashboard_uploaded", result)
        except Exception as exc:
            err(exc)

    def _handle_fallback(self, message, payload, corr_id):
        # Unknown message types are acked, not persisted — the old operations_log sink was
        # write-only (no reader) and is dropped. Log for visibility.
        print(f"[management_data_manager] unhandled message '{message}' — acked", flush=True)
        self._respond("ack", {"status": "ok"})
