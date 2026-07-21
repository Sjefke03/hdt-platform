import uuid
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import func, text, or_, case
from sqlalchemy.orm import aliased
from sqlalchemy.dialects.postgresql import insert

from shared import evaluator
from shared.orm_models import (
    BaseRepository,
    AppUser, DataType, Executable, ExecutableTerm, ExecutableVersion,
    ExecutableRequest, Notifiable, Nudge, Observation, ObservationGroup, Prediction, Relation, Service,
    ServiceEnrollment, ServiceExecutable, ServiceRequest, ServiceTrigger, ServiceVersion,
    Term, UserNotifiable,
    ValueTerm, PanelTerm, PanelMember, UnitTerm, StructuralTerm,
    Dashboard, Widget, VisualComponent, WidgetDataBinding, WidgetRule,
)
from user_data_manager.logic import wrap_output_value


def _aware(dt):
    """Treat a DB datetime as UTC. Postgres TIMESTAMPTZ returns tz-aware; SQLite (tests)
    returns naive — coerce to aware UTC so timestamp arithmetic never mixes the two."""
    if dt is None:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _reusable_bundle(term) -> bool:
    """True when an OUTPUT term is a reusable parameter/state bundle that a
    downstream model can consume — decided by ontology metadata, not the term code:
    term_class CONCEPT (a structural payload, not an observation) with io role
    OUTPUT (so diagnoses/advice, which are also CONCEPT, are excluded)."""
    if term is None or term.term_class != "CONCEPT":
        return False
    io = (term.attributes or {}).get("io_type", "OUTPUT")
    return str(io).upper() == "OUTPUT"


class UserDataRepository(BaseRepository):

    # ── Private helpers ──────────────────────────────────────────────────────

    def _get_app_user_id(self, session, external_identity_id: str) -> Optional[uuid.UUID]:
        user = session.query(AppUser).filter_by(external_identity_id=external_identity_id).first()
        return user.id if user else None

    def _find_service(self, session, service_id: str) -> Optional[Service]:
        """Resolve a service by UUID (UI) or by name (scripts/manifests)."""
        try:
            svc = session.query(Service).filter_by(id=uuid.UUID(service_id)).first()
            if svc is not None:
                return svc
        except (ValueError, TypeError):
            pass
        return session.query(Service).filter_by(name=service_id).first()

    def _resolve_term_id(self, session, code: str) -> uuid.UUID:
        term = session.query(Term).filter_by(code=code).first()
        if term is None:
            raise ValueError(f"Ontology term '{code}' not found")
        return term.id

    def _resolve_model_version_id(self, session, executable_id: str) -> Optional[uuid.UUID]:
        row = (
            session.query(ExecutableVersion.id)
            .join(Executable, Executable.id == ExecutableVersion.executable_id)
            .filter(Executable.name == executable_id, ExecutableVersion.is_active.is_(True))
            .first()
        )
        return row[0] if row else None

    # ── Workflow helpers ─────────────────────────────────────────────────────

    def get_workflow_definition(self, service_name: str):
        with self._session() as s:
            row = (
                s.query(ServiceVersion.id, ServiceVersion.workflow_definition)
                .join(Service, Service.id == ServiceVersion.service_id)
                .filter(Service.name == service_name, ServiceVersion.is_active.is_(True))
                .first()
            )
        if row is None:
            return None, None
        return str(row.id), row.workflow_definition

    def create_service_request(self, service_version_id: str, user_id: str,
                                is_hypothetical: bool = False) -> str:
        self.upsert_user(user_id)
        with self._session() as s:
            app_user_id = self._get_app_user_id(s, user_id)
            sr = ServiceRequest(
                service_version_id=uuid.UUID(service_version_id),
                user_id=app_user_id,
                status="RUNNING",
                is_hypothetical=is_hypothetical,
            )
            s.add(sr)
            s.flush()
            sr_id = str(sr.id)
            s.commit()
        return sr_id

    def save_step_complete(self, service_request_id: str, step_id: str,
                           executable_id: str, step_order: int,
                           inputs: dict, outputs: dict, status: str,
                           execution_ms: int = None, error: str = None):
        mr_map = {"ok": "COMPLETED", "error": "FAILED"}
        mr_status = mr_map.get(status, "COMPLETED")
        with self._session() as s:
            executable_version_id = self._resolve_model_version_id(s, executable_id)
            if executable_version_id is None:
                print(f"[user_data_manager] save_step_complete: model '{executable_id}' not found",
                      flush=True)

            sr = s.query(ServiceRequest).filter(
                ServiceRequest.id == uuid.UUID(service_request_id)
            ).first()
            app_user_id = sr.user_id if sr else None

            # Persist the run regardless of outcome so a failed model run is tied to the
            # request that attempted it — input_payload + error_log make the failure
            # diagnosable after the fact (the runner's exception is otherwise transient).
            mr = ExecutableRequest(
                service_request_id=uuid.UUID(service_request_id),
                executable_version_id=executable_version_id,
                step_order=step_order,
                status=mr_status,
                input_payload=inputs or {},
                output_payload=outputs or {},
                started_at=datetime.now(timezone.utc),
                completed_at=datetime.now(timezone.utc),
                execution_ms=execution_ms,
                error_log=error,
            )
            s.add(mr)
            s.flush()

            if app_user_id and outputs:
                # A run's predicted observations are referenceable as one set via their
                # shared executable_request_id — no per-run wrapper group needed.
                # Resolve each step output to its term by CODE (cardio emits code-keyed
                # output.json) or by the declared OUTPUT NAME (EDES emits name-keyed, e.g.
                # plasma_glucose_sim / dx_insulin_resistance), so every model's outputs land
                # in the observed view (§3b). data_type lives on value_term (§1); only a
                # value term is written as an observation.
                name_map = {}
                ev = (s.query(ExecutableVersion).filter_by(id=executable_version_id).first()
                      if executable_version_id else None)
                if ev is not None:
                    for et, t in (
                        s.query(ExecutableTerm, Term)
                        .join(Term, Term.id == ExecutableTerm.term_id)
                        .filter(ExecutableTerm.executable_id == ev.executable_id,
                                ExecutableTerm.io_type == "OUTPUT",
                                ExecutableTerm.output_name.isnot(None))
                        .all()
                    ):
                        name_map[et.output_name] = t
                for key, val in outputs.items():
                    t = s.query(Term).filter_by(code=key).first() or name_map.get(key)
                    if t is None:
                        continue
                    vt = s.query(ValueTerm).filter_by(term_id=t.id).first()
                    if vt is None:
                        continue  # only value terms are observations (panels/units/etc. are not)
                    dt = s.query(DataType).filter_by(id=vt.data_type_id).first()
                    dt_name = dt.name if dt else ""
                    # A SCALAR value term cannot hold a series: a model that emits a dated
                    # {timestamps_min, values} curve on a scalar term (e.g. a day-replay
                    # predictor's glucose/insulin forecast on 14749-6/20448-7) is written
                    # PER-POINT — with proper measured_at timestamps — by the prediction
                    # writeback (write_run_prediction_observations), which owns the temporal
                    # anchor this per-step path lacks. Skip it here so it is not stored as one
                    # malformed blob observation. Generic: keyed on data_type + shape, not term.
                    if dt_name == "SCALAR" and isinstance(val, dict) and "values" in val:
                        continue
                    obs_value = wrap_output_value(val, dt_name)
                    if obs_value is None:
                        continue
                    # Tie the output observation to the term's canonical unit term (v2 §3a).
                    # A unit-less term (e.g. a boolean diagnosis) resolves to (None, None) and
                    # is stored without a unit, as before.
                    unit_term_id, canonical = self._resolve_canonical_unit_term_id(s, t)
                    if canonical and isinstance(obs_value, dict) and not obs_value.get("unit"):
                        obs_value = {**obs_value, "unit": canonical}
                    s.add(Observation(
                        user_id=app_user_id,
                        term_id=t.id,
                        # inference-ness is derived: executable_request_id set → inference
                        executable_request_id=mr.id,
                        value=obs_value,
                        unit_term_id=unit_term_id,
                        # a what-if run's outputs are hypothetical too, so a real consumer skips a
                        # hypothetical param bundle (get_latest_bundle filters is_hypothetical).
                        is_hypothetical=bool(sr.is_hypothetical) if sr else False,
                    ))
            s.commit()

    def write_run_prediction_observations(self, user_id: str, service_request_id: str,
                                          outputs: dict, t0_iso: Optional[str]) -> int:
        """Write a run's SCALAR-term series outputs back as PER-POINT provenance
        observations on the value term — the chapter model: a model's forecast is an
        ordinary observation, only tagged by its provenance (executable_request_id) and a
        future measured_at. Generic over the term: any output that is a
        {timestamps_min, values} series on a SCALAR value term is expanded; TIME_SERIES
        terms (e.g. GUT/IREM) are already stored once by save_step_complete and are left
        alone. measured_at = t0 + timestamps_min·60s (the series is clocked from the run's
        forecast epoch t0); is_hypothetical is inherited from the ServiceRequest so a
        what-if's predictions never enter scoring. No-op without a t0 anchor (a display-only
        what-if carries no forecast epoch). Returns the number of observations written."""
        if not t0_iso or not outputs:
            return 0
        try:
            t0 = _aware(datetime.fromisoformat(t0_iso))
        except (TypeError, ValueError):
            return 0
        written = 0
        with self._session() as s:
            app_user_id = self._get_app_user_id(s, user_id)
            if app_user_id is None:
                return 0
            sr = s.query(ServiceRequest).filter_by(id=uuid.UUID(service_request_id)).first()
            is_hyp = bool(sr.is_hypothetical) if sr else False
            # Provenance = the run's terminal (producing) step — the highest step_order
            # ExecutableRequest for this service_request.
            producer = (
                s.query(ExecutableRequest)
                .filter(ExecutableRequest.service_request_id == uuid.UUID(service_request_id))
                .order_by(ExecutableRequest.step_order.desc())
                .first()
            )
            if producer is None:
                return 0
            for code, series in outputs.items():
                if not (isinstance(series, dict) and series.get("values")
                        and series.get("timestamps_min")):
                    continue
                t = s.query(Term).filter_by(code=code).first()
                if t is None:
                    continue
                vt = s.query(ValueTerm).filter_by(term_id=t.id).first()
                if vt is None:
                    continue
                dt = s.query(DataType).filter_by(id=vt.data_type_id).first()
                if (dt.name if dt else "") != "SCALAR":
                    # only SCALAR-term series are per-point predictions; a TIME_SERIES term
                    # keeps its single series observation (written by save_step_complete).
                    continue
                # Tie each predicted point to the term's canonical unit term (v2 §3a); the
                # model-emitted unit is validated against it and the JSONB keeps it for display.
                emitted = series.get("unit") or ""
                unit_term_id, canonical = self._resolve_canonical_unit_term_id(s, t)
                if canonical:
                    if emitted and emitted != canonical:
                        print(f"[user_data_manager] prediction writeback: '{code}' emitted unit "
                              f"'{emitted}' != canonical '{canonical}'; storing canonical",
                              flush=True)
                    unit = canonical
                else:
                    unit = emitted
                    if unit:
                        ut = s.query(UnitTerm).filter_by(canonical_symbol=unit).first()
                        unit_term_id = ut.term_id if ut else None
                for ts_min, val in zip(series["timestamps_min"], series["values"]):
                    if val is None or ts_min is None:
                        continue
                    s.add(Observation(
                        user_id=app_user_id,
                        term_id=t.id,
                        executable_request_id=producer.id,   # provenance ⇒ predicted, not measured
                        is_hypothetical=is_hyp,
                        value={"v": float(val), "unit": unit},
                        unit_term_id=unit_term_id,
                        measured_at=t0 + timedelta(minutes=float(ts_min)),
                    ))
                    written += 1
            s.commit()
        return written

    @staticmethod
    def _new_bundle_group(session, app_user_id, output_term_code,
                          bundle, service_request_id, is_hypothetical=False) -> uuid.UUID:
        """Create a MODEL_BUNDLE observation_group — a reusable parameter/state bundle
        produced by a model, keyed by its OUTPUT term code so a downstream model whose
        CONCEPT input is that same per-variant term can consume it (see get_input_bundle).
        Carried in metadata (a CONCEPT is never an observation). is_hypothetical lets a
        *real* run avoid consuming a what-if bundle (see get_latest_bundle)."""
        grp = ObservationGroup(
            user_id=app_user_id,
            group_type="MODEL_BUNDLE",
            status="COMPLETE",
            metadata_={
                "output_term_code": output_term_code,
                "params": bundle,
                "service_request_id": str(service_request_id),
                "is_hypothetical": bool(is_hypothetical),
            },
        )
        session.add(grp)
        session.flush()
        return grp.id

    def complete_workflow(self, service_request_id: str, outputs: dict, status: str = "COMPLETED"):
        sr_map = {"ok": "COMPLETED", "error": "FAILED", "COMPLETED": "COMPLETED",
                  "FAILED": "FAILED"}
        sr_status = sr_map.get(status, "COMPLETED")
        with self._session() as s:
            sr = s.query(ServiceRequest).filter(
                ServiceRequest.id == uuid.UUID(service_request_id)
            ).first()
            if sr:
                sr.status = sr_status
                sr.output_payload = outputs or {}
                sr.completed_at = datetime.now(timezone.utc)
                # Persist any reusable-bundle OUTPUT (a CONCEPT/OUTPUT term, decided
                # by ontology metadata — not the code string) as a referenceable
                # bundle, keyed by its OUTPUT term code. A downstream model whose
                # CONCEPT input is SAME_AS that output then consumes it — no variant
                # or scenario logic. The workflow-complete outputs are keyed by
                # ontologyTermCode (resolve_workflow_outputs), so the bundle term is
                # present here (it is NOT on the raw per-step path).
                if sr_status == "COMPLETED" and isinstance(outputs, dict):
                    for key, val in outputs.items():
                        # Skip null/empty bundle outputs: in a consolidated service a
                        # conditional `calibrate` step that is skipped (e.g. an accumulate-only
                        # fire) yields a null params output — it must NOT overwrite the real
                        # fitted-params bundle with null.
                        if not val:
                            continue
                        term = s.query(Term).filter_by(code=key).first()
                        if _reusable_bundle(term):
                            self._new_bundle_group(
                                s, sr.user_id, key, val, sr.id,
                                is_hypothetical=bool(sr.is_hypothetical),
                            )
            s.commit()

    # ── User profile ─────────────────────────────────────────────────────────

    def list_users(self) -> list:
        """All registered users (id + display name), oldest first — drives the UI
        user-switcher. Read-only; no enrollment/status scoping needed."""
        with self._session() as s:
            rows = (
                s.query(
                    AppUser.external_identity_id,
                    AppUser.display_name,
                    AppUser.created_at,
                )
                .order_by(AppUser.created_at.asc())
                .all()
            )
        return [
            {
                "user_id": r.external_identity_id,
                "display_name": r.display_name,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]

    def upsert_user(self, user_id: str):
        with self._session() as s:
            stmt = (
                insert(AppUser)
                .values(external_identity_id=user_id)
                .on_conflict_do_nothing(index_elements=["external_identity_id"])
            )
            s.execute(stmt)
            s.commit()

    def create_user_profile(self, user_id: str, display_name: Optional[str],
                            date_of_birth: Optional[str],
                            biological_sex: Optional[str]) -> dict:
        with self._session() as s:
            stmt = (
                insert(AppUser)
                .values(
                    external_identity_id=user_id,
                    display_name=display_name,
                    date_of_birth=date_of_birth,
                    biological_sex=biological_sex,
                )
                .on_conflict_do_nothing(index_elements=["external_identity_id"])
                .returning(
                    AppUser.id, AppUser.external_identity_id, AppUser.display_name,
                    AppUser.date_of_birth, AppUser.biological_sex,
                    AppUser.created_at, AppUser.updated_at,
                )
            )
            row = s.execute(stmt).fetchone()
            s.commit()
        if row is None:
            return {"user_id": user_id, "status": "already_exists"}
        return {
            "id": str(row.id),
            "user_id": row.external_identity_id,
            "display_name": row.display_name,
            "date_of_birth": str(row.date_of_birth) if row.date_of_birth else None,
            "biological_sex": row.biological_sex,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        }

    def get_user_profile(self, user_id: str) -> Optional[dict]:
        with self._session() as s:
            u = s.query(AppUser).filter_by(external_identity_id=user_id).first()
        if u is None:
            return None
        return {
            "id": str(u.id),
            "user_id": u.external_identity_id,
            "display_name": u.display_name,
            "date_of_birth": str(u.date_of_birth) if u.date_of_birth else None,
            "biological_sex": u.biological_sex,
            "created_at": u.created_at.isoformat() if u.created_at else None,
            "updated_at": u.updated_at.isoformat() if u.updated_at else None,
        }

    def update_user_profile(self, user_id: str, fields: dict) -> dict:
        allowlist = {"display_name", "date_of_birth", "biological_sex"}
        safe = {k: v for k, v in fields.items() if k in allowlist and v is not None}
        if not safe:
            return {"status": "no_changes"}
        self.upsert_user(user_id)
        with self._session() as s:
            u = s.query(AppUser).filter_by(external_identity_id=user_id).first()
            if u is None:
                return {"status": "not_found"}
            for k, v in safe.items():
                setattr(u, k, v)
            u.updated_at = datetime.now(timezone.utc)
            s.flush()
            result = {
                "id": str(u.id),
                "user_id": u.external_identity_id,
                "display_name": u.display_name,
                "date_of_birth": str(u.date_of_birth) if u.date_of_birth else None,
                "biological_sex": u.biological_sex,
                "created_at": u.created_at.isoformat() if u.created_at else None,
                "updated_at": u.updated_at.isoformat() if u.updated_at else None,
            }
            s.commit()
        return result

    # ── Telemetry ─────────────────────────────────────────────────────────────

    @staticmethod
    def _resolve_canonical_unit_term_id(session, term):
        """The observable's canonical unit term — 'the only unit term' the platform uses for
        this term today (data-model v2 §3a; multi-unit is future work). A measurement has
        exactly one unit, carried on the observation as unit_term_id. We resolve it from the
        term's own declared unit (term.attributes['unit'], persisted by the ontology upload)
        matched to a seeded unit_term.canonical_symbol — NOT by traversing the QUDT chain,
        which is currently unreliable (insulin's chain resolves to mg/dL, not mU/L).

        Returns (unit_term_id, canonical_symbol): (uuid, symbol) when the term declares a unit
        that is seeded as a unit_term, (None, symbol) when it declares one that is not seeded,
        and (None, None) when the term declares no unit (e.g. a boolean diagnosis)."""
        declared = (term.attributes or {}).get("unit") if term is not None else None
        if not declared:
            return None, None
        ut = session.query(UnitTerm).filter_by(canonical_symbol=declared).first()
        return (ut.term_id if ut else None), declared

    def save_telemetry(self, user_id: str, loinc_code: str, value: float,
                       unit: str, recorded_at: Optional[str] = None,
                       metadata: Optional[dict] = None,
                       group_id: Optional[str] = None):
        self.upsert_user(user_id)
        ts = (
            datetime.fromisoformat(recorded_at.replace("Z", "+00:00"))
            if recorded_at
            else datetime.now(timezone.utc)
        )
        obs_value: dict = {"v": float(value), "unit": unit}
        if metadata:
            obs_value["metadata"] = metadata
        with self._session() as s:
            app_user_id = self._get_app_user_id(s, user_id)
            term = s.query(Term).filter_by(code=loinc_code).first()
            if term is None:
                raise ValueError(f"Ontology term '{loinc_code}' not found")
            # Only a value_term may be stored as an observation (v2 §1 / C3): value-term
            # membership — not term_class — is the operational source of truth.
            if s.query(ValueTerm).filter_by(term_id=term.id).first() is None:
                raise ValueError(
                    f"Term '{loinc_code}' is not a value term; "
                    "only value terms may be stored as observations"
                )
            # Tie the observation to the term's canonical unit term (v2 §3a / D). The
            # observable's single canonical unit is authoritative; a supplied unit that
            # differs is a data-entry warning (we still store canonical). The value JSONB
            # keeps the (canonical) unit string transitionally for display. If the term
            # declares no canonical unit, fall back to matching the supplied string.
            unit_term_id, canonical = self._resolve_canonical_unit_term_id(s, term)
            if canonical:
                if unit and unit != canonical:
                    print(f"[user_data_manager] save_telemetry: '{loinc_code}' supplied unit "
                          f"'{unit}' != canonical '{canonical}'; storing canonical", flush=True)
                unit = canonical
            elif unit:
                ut = s.query(UnitTerm).filter_by(canonical_symbol=unit).first()
                unit_term_id = ut.term_id if ut else None
            obs_value["unit"] = unit
            s.add(Observation(
                user_id=app_user_id,
                term_id=term.id,
                # measured/telemetry: executable_request_id left NULL (no producing run)
                is_hypothetical=False,        # telemetry is real/verified by construction
                value=obs_value,
                unit_term_id=unit_term_id,
                measured_at=ts,
                group_id=uuid.UUID(group_id) if group_id else None,
            ))
            s.commit()

    def get_recent_telemetry(self, user_id: str,
                             loinc_codes: Optional[List[str]] = None,
                             limit: int = 20) -> list:
        with self._session() as s:
            q = (
                s.query(
                    Observation.id,
                    AppUser.external_identity_id,
                    Term.code,
                    Observation.value,
                    Observation.measured_at,
                )
                .join(AppUser, AppUser.id == Observation.user_id)
                .join(Term, Term.id == Observation.term_id)
                .filter(
                    AppUser.external_identity_id == user_id,
                    Observation.executable_request_id.is_(None),
                )
            )
            if loinc_codes:
                q = q.filter(Term.code.in_(loinc_codes))
            rows = q.order_by(Observation.measured_at.desc()).limit(limit).all()
            return [
                {
                    "id": str(r[0]),
                    "user_id": r[1],
                    "loinc_code": r[2],
                    "value": r[3],
                    "timestamp": r[4].isoformat() if r[4] else None,
                }
                for r in rows
            ]

    def get_latest_telemetry_value(self, user_id: str, loinc_code: str) -> Optional[float]:
        with self._session() as s:
            row = (
                s.query(Observation.value)
                .join(AppUser, AppUser.id == Observation.user_id)
                .join(Term, Term.id == Observation.term_id)
                .filter(
                    AppUser.external_identity_id == user_id,
                    Term.code == loinc_code,
                    Observation.executable_request_id.is_(None),
                )
                .order_by(Observation.measured_at.desc())
                .first()
            )
        if row is None:
            return None
        val = row[0]
        if isinstance(val, dict):
            return float(val["v"]) if "v" in val else None
        return None

    def delete_telemetry(self, user_id: str, loinc_code: Optional[str] = None,
                         before_ts: Optional[str] = None) -> int:
        with self._session() as s:
            app_user_id = self._get_app_user_id(s, user_id)
            if app_user_id is None:
                return 0
            q = (
                s.query(Observation)
                .filter(
                    Observation.user_id == app_user_id,
                    Observation.executable_request_id.is_(None),
                )
            )
            if loinc_code:
                term = s.query(Term).filter_by(code=loinc_code).first()
                if term:
                    q = q.filter(Observation.term_id == term.id)
            if before_ts:
                q = q.filter(Observation.measured_at < before_ts)
            count = q.delete(synchronize_session=False)
            s.commit()
        return count

    # ── Observation groups ───────────────────────────────────────────────

    @staticmethod
    def _panel_completeness(session, panel_term_id: uuid.UUID) -> Optional[dict]:
        """A panel's completeness rule, read from panel_member (v2 §1 / C3) — the
        operational source of truth, not the term's attributes blob — as
        {required_members: [{code, min_points}]}. None if the term is not a panel
        (no panel_member rows)."""
        rows = (
            session.query(Term.code, PanelMember.min_points)
            .select_from(PanelMember)
            .join(Term, Term.id == PanelMember.member_term_id)
            .filter(PanelMember.panel_term_id == panel_term_id)
            .order_by(Term.code)
            .all()
        )
        if not rows:
            return None
        return {"required_members": [{"code": code, "min_points": mp} for code, mp in rows]}

    def create_observation_group(self, user_id: str, panel_term_code: Optional[str] = None,
                                 group_type: str = "OGTT",
                                 executable_request_id: Optional[str] = None,
                                 metadata: Optional[dict] = None) -> str:
        """Create an empty observation_group and return its id."""
        self.upsert_user(user_id)
        with self._session() as s:
            app_user_id = self._get_app_user_id(s, user_id)
            panel_term_id = None
            if panel_term_code:
                term = s.query(Term).filter_by(code=panel_term_code).first()
                if term is None:
                    raise ValueError(f"Panel term '{panel_term_code}' not found")
                panel_term_id = term.id
            grp = ObservationGroup(
                user_id=app_user_id,
                group_type=group_type,
                panel_term_id=panel_term_id,
                executable_request_id=uuid.UUID(executable_request_id) if executable_request_id else None,
                metadata_=metadata,
            )
            s.add(grp)
            s.flush()
            gid = str(grp.id)
            s.commit()
        return gid

    def submit_observation_group(self, user_id: str, panel_term_code: str,
                                 members: list, group_type: str = "OGTT") -> dict:
        """Atomically post a COMPLETE panel group (e.g. an OGTT) in one call.

        members: [{loinc_code, value, unit?, recorded_at?, t_min?}, ...]
        A panel is a bounded, owner-posted event: the post IS the completeness. The
        panel's completeness rule is a VALIDATION schema — `validate_panel_members`
        raises if a required member is absent/below its min_points, so a malformed
        batch creates NO group and fires nothing. A valid batch is written and marked
        COMPLETE directly (no incremental count-promotion).
        """
        self.validate_panel_members(panel_term_code, members)  # raises → no group created
        group_id = self.create_observation_group(user_id, panel_term_code, group_type)
        saved = 0
        for m in members:
            code = m.get("loinc_code") or m.get("code")
            if not code:
                continue
            metadata = dict(m.get("metadata") or {})
            if m.get("t_min") is not None:
                metadata["t_min"] = float(m["t_min"])
            self.save_telemetry(
                user_id=user_id,
                loinc_code=code,
                value=float(m["value"]),
                unit=m.get("unit", ""),
                recorded_at=m.get("recorded_at"),
                metadata=metadata or None,
                group_id=group_id,
            )
            saved += 1
        self.set_group_status(group_id, "COMPLETE")
        return {"group_id": group_id, "saved": saved, "status": "COMPLETE"}

    def get_group_series(self, group_id: str) -> dict:
        """Reconstruct per-term series from a group's scalar member observations.

        Returns {term_code: {"timestamps_min": [...], "values": [...], "unit": ...}},
        one entry per distinct member term, ordered by observation time. Minutes are
        relative to the earliest member observation (or an explicit metadata.t_min).
        Single-point members (e.g. the consumed dose) yield a one-element series.
        """
        with self._session() as s:
            rows = (
                s.query(Term.code, Observation.value, Observation.measured_at)
                .join(Term, Term.id == Observation.term_id)
                .filter(Observation.group_id == uuid.UUID(group_id))
                .order_by(Observation.measured_at)
                .all()
            )
        if not rows:
            return {}
        t0 = min(r[2] for r in rows if r[2] is not None)
        series: Dict[str, dict] = {}
        for code, val, ts in rows:
            if not isinstance(val, dict) or "v" not in val:
                continue
            meta = val.get("metadata") or {}
            if meta.get("t_min") is not None:
                t_min = float(meta["t_min"])
            elif ts is not None and t0 is not None:
                t_min = (ts - t0).total_seconds() / 60.0
            else:
                t_min = 0.0
            entry = series.setdefault(code, {"timestamps_min": [], "values": [], "unit": val.get("unit")})
            entry["timestamps_min"].append(t_min)
            entry["values"].append(float(val["v"]))
        return series

    def validate_panel_members(self, panel_term_code: str, members: list) -> None:
        """Validate a posted batch against the panel's completeness rule — a pure
        schema check over the in-memory member list (no DB writes). Raises ValueError
        if the panel is unknown / has no completeness rule, or if any required member
        is absent or below its min_points. This replaces incremental count-completeness:
        a panel is a bounded post, so the rule VALIDATES the batch rather than gating an
        accumulator. Works for any panel posted via the batch endpoint (OGTT, CGM panel)."""
        with self._session() as s:
            term = s.query(Term).filter_by(code=panel_term_code).first()
            if term is None:
                raise ValueError(f"Panel term '{panel_term_code}' not found")
            rule = self._panel_completeness(s, term.id)
        if not rule or not rule.get("required_members"):
            raise ValueError(f"Panel '{panel_term_code}' has no completeness rule — cannot validate")
        counts: Dict[str, int] = {}
        for m in members:
            code = m.get("loinc_code") or m.get("code")
            if code:
                counts[code] = counts.get(code, 0) + 1
        for member in rule["required_members"]:
            need = int(member.get("min_points", 1))
            have = counts.get(member["code"], 0)
            if have < need:
                raise ValueError(
                    f"Panel '{panel_term_code}' incomplete: member '{member['code']}' "
                    f"has {have} point(s), needs {need}"
                )

    def set_group_status(self, group_id: str, status: str) -> None:
        with self._session() as s:
            grp = s.query(ObservationGroup).filter_by(id=uuid.UUID(group_id)).first()
            if grp is not None:
                grp.status = status
                if status in ("COMPLETE", "CONSUMED") and grp.ended_at is None:
                    grp.ended_at = datetime.now(timezone.utc)
                s.commit()

    def get_latest_group(self, user_id: str, panel_term_code: str,
                         statuses: Optional[List[str]] = None) -> Optional[dict]:
        """The most recent observation_group of the given panel for a user,
        optionally filtered by status — the object a model run consumes."""
        statuses = statuses or ["COMPLETE", "CONSUMED"]
        with self._session() as s:
            row = (
                s.query(ObservationGroup.id, ObservationGroup.status,
                        ObservationGroup.started_at)
                .join(AppUser, AppUser.id == ObservationGroup.user_id)
                .join(Term, Term.id == ObservationGroup.panel_term_id)
                .filter(
                    AppUser.external_identity_id == user_id,
                    Term.code == panel_term_code,
                    ObservationGroup.status.in_(statuses),
                )
                .order_by(ObservationGroup.started_at.desc())
                .first()
            )
        if row is None:
            return None
        return {"group_id": str(row[0]), "status": row[1],
                "started_at": row[2].isoformat() if row[2] else None}

    def get_group_panel_code(self, group_id: str) -> Optional[str]:
        """The panel term code a group is typed by (or None for an untyped group)."""
        with self._session() as s:
            row = (
                s.query(Term.code)
                .join(ObservationGroup, ObservationGroup.panel_term_id == Term.id)
                .filter(ObservationGroup.id == uuid.UUID(group_id))
                .first()
            )
        return row[0] if row else None

    # ── Enrollment ───────────────────────────────────────────────────────────

    def enroll_model(self, user_id: str, service_id: str,
                     trigger_codes: list = None) -> dict:
        self.upsert_user(user_id)
        with self._session() as s:
            app_user_id = self._get_app_user_id(s, user_id)
            svc = self._find_service(s, service_id)
            if svc is None:
                raise ValueError(f"Service '{service_id}' not found — register the service first")

            # Immutable-ish enrollment: one row per (user, service); re-enrolling clears any
            # prior soft-delete. Active = time_deleted IS NULL (no status lifecycle).
            stmt = (
                insert(ServiceEnrollment)
                .values(user_id=app_user_id, service_id=svc.id)
                .on_conflict_do_update(
                    index_elements=["user_id", "service_id"],
                    set_={"time_deleted": None},
                )
                .returning(ServiceEnrollment.id, ServiceEnrollment.enrolled_at)
            )
            row = s.execute(stmt).fetchone()

            # Auto-run listeners are DERIVED, not materialised (trigger_subscription was dropped):
            # get_trigger_subscriptions reads the active service version's declared SINGLE_TERM
            # service_trigger terms on every incoming observation. trigger_codes is accepted for
            # API compatibility but no longer stored — the effective listeners are the service's
            # declared triggers, and `triggers` reports that declared count.
            triggers = 0
            sv = (
                s.query(ServiceVersion)
                .filter_by(service_id=svc.id, is_active=True)
                .first()
            )
            if sv is not None:
                triggers = (
                    s.query(ServiceTrigger)
                    .filter(ServiceTrigger.service_version_id == sv.id,
                            ServiceTrigger.condition_type == "SINGLE_TERM")
                    .count()
                )
            s.commit()
        return {
            "id": str(row.id),
            "user_id": user_id,
            "service_id": service_id,
            "status": "ACTIVE",
            "enrolled_at": row.enrolled_at.isoformat() if row.enrolled_at else None,
            "triggers": triggers,
        }

    def get_enrollments(self, user_id: str) -> list:
        with self._session() as s:
            rows = (
                s.query(
                    ServiceEnrollment.id,
                    AppUser.external_identity_id,
                    Service.id.label("service_pk"),
                    Service.name,
                    ServiceEnrollment.enrolled_at,
                )
                .join(AppUser, AppUser.id == ServiceEnrollment.user_id)
                .join(Service, Service.id == ServiceEnrollment.service_id)
                .filter(AppUser.external_identity_id == user_id)
                .filter(ServiceEnrollment.time_deleted.is_(None))
                .order_by(ServiceEnrollment.enrolled_at.desc())
                .all()
            )
            return [
                {
                    "id": str(r.id),
                    "user_id": r.external_identity_id,
                    "service_id": str(r.service_pk),
                    "executable_id": r.name,
                    "status": "ACTIVE",  # derived: only live (time_deleted IS NULL) rows are returned
                    "enrolled_at": r.enrolled_at.isoformat() if r.enrolled_at else None,
                }
                for r in rows
            ]

    def get_service_dashboards(self, service_id: str) -> list:
        with self._session() as s:
            rows = (
                s.query(
                    Dashboard.id.label("dashboard_id"),
                    Dashboard.service_id,
                    Dashboard.name.label("dashboard_name"),
                    Dashboard.description.label("dashboard_description"),
                    Widget.id.label("widget_id"),
                    VisualComponent.component_key,
                    Widget.title.label("widget_title"),
                    Widget.layout_config,
                    Widget.display_config,
                    WidgetDataBinding.id.label("binding_id"),
                    WidgetDataBinding.term_id,
                    Term.code.label("term_code"),
                    Term.display_name.label("term_name"),
                    Term.attributes.label("term_attributes"),
                    WidgetRule.id.label("rule_id"),
                )
                .join(Widget, Widget.dashboard_id == Dashboard.id)
                .join(VisualComponent, VisualComponent.id == Widget.visual_component_id)
                .outerjoin(WidgetDataBinding, WidgetDataBinding.widget_id == Widget.id)
                .outerjoin(Term, Term.id == WidgetDataBinding.term_id)
                .outerjoin(WidgetRule, WidgetRule.widget_id == Widget.id)
                .filter(Dashboard.service_id == uuid.UUID(service_id))
                .order_by(Dashboard.id, Widget.id, WidgetRule.priority)
                .all()
            )

        # Need source_term and target from WidgetRule — fetch rules separately for full data
        with self._session() as s:
            TargetTerm = aliased(Term)
            rule_rows = (
                s.query(
                    WidgetRule.id,
                    WidgetRule.widget_id,
                    Term.code.label("source_term_code"),
                    WidgetRule.target_key,
                    TargetTerm.code.label("target_term_code"),
                    StructuralTerm.render_key.label("target_render_key"),
                    WidgetRule.condition,
                    WidgetRule.visual_state,
                    WidgetRule.priority,
                )
                .join(Term, Term.id == WidgetRule.source_term_id)
                # the render target is a structural_term (v2 §1 / C4); serve its term code AND
                # its render_key (the SVG group id the body map resolves) as distinct fields.
                .outerjoin(TargetTerm, TargetTerm.id == WidgetRule.target_term_id)
                .outerjoin(StructuralTerm, StructuralTerm.term_id == WidgetRule.target_term_id)
                .filter(
                    WidgetRule.widget_id.in_(
                        s.query(Widget.id)
                        .join(Dashboard, Dashboard.id == Widget.dashboard_id)
                        .filter(Dashboard.service_id == uuid.UUID(service_id))
                        .scalar_subquery()
                    )
                )
                .all()
            )
        rules_by_widget: Dict[str, dict] = {}
        for r in rule_rows:
            wid = str(r.widget_id)
            if wid not in rules_by_widget:
                rules_by_widget[wid] = {}
            rules_by_widget[wid][str(r.id)] = {
                "id": str(r.id),
                "source_term_code": r.source_term_code,
                # the render target is a structural_term (C4): serve its term code, and the
                # render_key (SVG group id) the body map resolves — falling back to the
                # transitional target_key string for any pre-C4 row.
                "target_term_code": r.target_term_code,
                "target_render_key": r.target_render_key or r.target_key,
                "condition": r.condition,
                "visual_state": r.visual_state,
                "priority": r.priority,
            }

        dashboards: Dict[str, Any] = {}
        for row in rows:
            did = str(row.dashboard_id)
            if did not in dashboards:
                dashboards[did] = {
                    "id": did,
                    "service_id": str(row.service_id),
                    "name": row.dashboard_name,
                    "description": row.dashboard_description,
                    "widgets": {},
                }
            wid = str(row.widget_id) if row.widget_id else None
            if wid and wid not in dashboards[did]["widgets"]:
                dashboards[did]["widgets"][wid] = {
                    "id": wid,
                    "component_key": row.component_key,
                    "title": row.widget_title,
                    "layout_config": row.layout_config,
                    "display_config": row.display_config,
                    "bindings": {},
                    "rules": rules_by_widget.get(wid, {}),
                }
            w = dashboards[did]["widgets"].get(wid)
            if w and row.binding_id:
                bid = str(row.binding_id)
                w["bindings"][bid] = {
                    "id": bid,
                    "term_id": str(row.term_id),
                    "term_code": row.term_code,
                    "term_name": row.term_name,
                    # display unit comes from the bound term (its canonical unit, unit_term-backed),
                    # not a display_config copy — the frontend reads it here (data-arch §4).
                    # Extracted in Python so it is dialect-agnostic (attributes is JSONB on
                    # Postgres, JSON on the sqlite test DB).
                    "unit": (row.term_attributes or {}).get("unit"),
                }

        return [
            {**d, "widgets": [
                {**w,
                 "bindings": list(w["bindings"].values()),
                 "rules": list(w["rules"].values())}
                for w in d["widgets"].values()
            ]}
            for d in dashboards.values()
        ]

    def get_service_terms(self, service_id: str) -> list:
        """Effective terms for a service, with data_type + attributes so the
        frontend can build model inputs generically from the term's declared
        format. Mirrors the management-plane list_terms_by_service view query."""
        with self._session() as s:
            rows = s.execute(
                text(
                    "SELECT term_id::text AS id, code, name, io_type, "
                    "system_name AS system, data_type, attributes "
                    "FROM service_effective_terms "
                    "WHERE service_id = :sid "
                    "ORDER BY io_type, system_name, code"
                ),
                {"sid": service_id},
            ).fetchall()
            return [dict(r._mapping) for r in rows]

    def unenroll_model(self, user_id: str, service_id: str) -> int:
        with self._session() as s:
            app_user_id = self._get_app_user_id(s, user_id)
            svc = self._find_service(s, service_id)
            if app_user_id is None or svc is None:
                return 0
            count = (
                s.query(ServiceEnrollment)
                .filter_by(user_id=app_user_id, service_id=svc.id)
                .filter(ServiceEnrollment.time_deleted.is_(None))
                .update({"time_deleted": func.now()})
            )
            s.commit()
        return count

    def get_trigger_subscriptions(self, user_id: str, loinc_code: str) -> list:
        """Active enrollments that should auto-run on an incoming single observation of
        `loinc_code`. DERIVED: for each of the user's active enrollments, take its active
        service version's declared SINGLE_TERM service_trigger terms and fire when one equals
        `loinc_code`. This replaces the `trigger_subscription` materialisation table (since
        dropped) — which held exactly these terms — with an on-the-fly view. GROUP_COMPLETE (panel)
        triggers carry a NULL term_id and are handled separately by get_group_complete_subscriptions,
        so they never match here.
        """
        with self._session() as s:
            app_user_id = self._get_app_user_id(s, user_id)
            if app_user_id is None:
                return []

            rows = (
                s.query(
                    ServiceEnrollment.id,
                    Service.name.label("executable_id"),
                    ServiceVersion.id.label("service_version_id"),
                )
                .distinct()
                .join(Service, Service.id == ServiceEnrollment.service_id)
                .join(ServiceVersion,
                      (ServiceVersion.service_id == Service.id) & ServiceVersion.is_active)
                .join(ServiceTrigger,
                      (ServiceTrigger.service_version_id == ServiceVersion.id) &
                      (ServiceTrigger.condition_type == "SINGLE_TERM"))
                .join(Term, Term.id == ServiceTrigger.term_id)
                .filter(
                    ServiceEnrollment.user_id == app_user_id,
                    ServiceEnrollment.time_deleted.is_(None),
                    Term.code == loinc_code,
                )
                .all()
            )
            return [
                {
                    "id": str(r.id),
                    "executable_id": r.executable_id,
                    "service_version_id": r.service_version_id,
                }
                for r in rows
            ]

    def get_group_complete_subscriptions(self, user_id: str, panel_term_code: str) -> list:
        """Active enrollments whose active service version declares a
        GROUP_COMPLETE trigger on the given OGTT panel term."""
        with self._session() as s:
            app_user_id = self._get_app_user_id(s, user_id)
            if app_user_id is None:
                return []
            rows = (
                s.query(
                    ServiceEnrollment.id,
                    Service.name.label("executable_id"),
                    ServiceVersion.id.label("service_version_id"),
                )
                .distinct()
                .join(Service, Service.id == ServiceEnrollment.service_id)
                .join(ServiceVersion,
                      (ServiceVersion.service_id == Service.id) & ServiceVersion.is_active)
                .join(ServiceTrigger, ServiceTrigger.service_version_id == ServiceVersion.id)
                .join(Term, Term.id == ServiceTrigger.panel_term_id)
                .filter(
                    ServiceEnrollment.user_id == app_user_id,
                    ServiceEnrollment.time_deleted.is_(None),
                    ServiceTrigger.condition_type == "GROUP_COMPLETE",
                    Term.code == panel_term_code,
                )
                .all()
            )
            return [
                {
                    "id": str(r.id),
                    "executable_id": r.executable_id,
                    "service_version_id": r.service_version_id,
                }
                for r in rows
            ]

    # A term's operational kind (§1 / C2) derived from the definition tables: VALUE|PANEL|
    # UNIT|STRUCTURAL, or NULL = conceptual. The input-assembly logic routes on this
    # (a panel is handed over whole, a conceptual term is a reusable bundle, a value term
    # is serialised by its data_type) — the single source of truth, no term_class proxy.
    _OP_TYPE = case(
        (ValueTerm.term_id.isnot(None), "VALUE"),
        (PanelTerm.term_id.isnot(None), "PANEL"),
        (UnitTerm.term_id.isnot(None), "UNIT"),
        (StructuralTerm.term_id.isnot(None), "STRUCTURAL"),
        else_=None,
    )

    @staticmethod
    def _join_operational(q):
        """LEFT JOIN the four definition tables + data_type (via value_term) onto a query
        already selecting from Term, so data_type and operational_type resolve for any term."""
        return (
            q.outerjoin(ValueTerm, ValueTerm.term_id == Term.id)
             .outerjoin(PanelTerm, PanelTerm.term_id == Term.id)
             .outerjoin(UnitTerm, UnitTerm.term_id == Term.id)
             .outerjoin(StructuralTerm, StructuralTerm.term_id == Term.id)
             .outerjoin(DataType, DataType.id == ValueTerm.data_type_id)
        )

    def get_service_input_terms(self, service_version_id: str) -> list:
        with self._session() as s:
            rows = self._join_operational(
                s.query(Term.code, Term.attributes, Term.term_class,
                        ExecutableTerm.is_required, DataType.name.label("data_type"),
                        self._OP_TYPE.label("operational_type"))
                .select_from(ServiceExecutable)
                .join(ExecutableVersion, ExecutableVersion.id == ServiceExecutable.executable_version_id)
                .join(ExecutableTerm,
                      (ExecutableTerm.executable_id == ExecutableVersion.executable_id) &
                      (ExecutableTerm.io_type == "INPUT"))
                .join(Term, Term.id == ExecutableTerm.term_id)
            ).filter(ServiceExecutable.service_version_id == uuid.UUID(service_version_id)).all()
            return [
                {"code": r.code, "attributes": r.attributes, "term_class": r.term_class,
                 "is_required": r.is_required, "data_type": r.data_type,
                 "operational_type": r.operational_type}
                for r in rows
            ]

    def get_service_output_terms(self, service_version_id: str) -> list:
        with self._session() as s:
            rows = self._join_operational(
                s.query(Term.code, Term.attributes, ExecutableTerm.is_required,
                        DataType.name.label("data_type"),
                        self._OP_TYPE.label("operational_type"))
                .select_from(ServiceExecutable)
                .join(ExecutableVersion, ExecutableVersion.id == ServiceExecutable.executable_version_id)
                .join(ExecutableTerm,
                      (ExecutableTerm.executable_id == ExecutableVersion.executable_id) &
                      (ExecutableTerm.io_type == "OUTPUT"))
                .join(Term, Term.id == ExecutableTerm.term_id)
            ).filter(ServiceExecutable.service_version_id == uuid.UUID(service_version_id)).all()
            return [
                {"code": r.code, "attributes": r.attributes,
                 "is_required": r.is_required, "data_type": r.data_type,
                 "operational_type": r.operational_type}
                for r in rows
            ]

    def get_enrolled_services_producing_term(self, user_id: str, term_code: str) -> list:
        """The names of the services the user is CURRENTLY enrolled in whose active version
        declares `term_code` as a VALUE OUTPUT — i.e. "does any model this user runs predict
        this term?". This is the VVUQ event-driven ENROLLMENT GATE: when a measured point for
        `term_code` arrives, settlement runs only if this returns non-empty, so ordinary
        telemetry (body weight, a logged meal-dose — inputs no service outputs) is a free
        no-op. Structural, no term literals; the service name doubles as the tournament
        `method`, so gate and scoring speak the same vocabulary. ACTIVE = time_deleted IS NULL."""
        with self._session() as s:
            app_user_id = self._get_app_user_id(s, user_id)
            if app_user_id is None:
                return []
            rows = self._join_operational(
                s.query(Service.name)
                .select_from(ServiceEnrollment)
                .join(Service, Service.id == ServiceEnrollment.service_id)
                .join(ServiceVersion,
                      (ServiceVersion.service_id == Service.id) & (ServiceVersion.is_active.is_(True)))
                .join(ServiceExecutable, ServiceExecutable.service_version_id == ServiceVersion.id)
                .join(ExecutableVersion, ExecutableVersion.id == ServiceExecutable.executable_version_id)
                .join(ExecutableTerm,
                      (ExecutableTerm.executable_id == ExecutableVersion.executable_id) &
                      (ExecutableTerm.io_type == "OUTPUT"))
                .join(Term, Term.id == ExecutableTerm.term_id)
            ).filter(
                ServiceEnrollment.user_id == app_user_id,
                ServiceEnrollment.time_deleted.is_(None),
                Term.code == term_code,
                ValueTerm.term_id.isnot(None),
            ).distinct().all()
        return sorted({r.name for r in rows})

    # ── Model runs ────────────────────────────────────────────────────────────

    def get_calibration_params_for_service(self, user_id: str, service_name: str) -> Optional[dict]:
        """Params to PRE-FILL a service's coefficient sliders (UI display only): the
        latest bundle produced for the OUTPUT term each CONCEPT input of the service is
        SAME_AS (incl. hypothetical here — the UI run it seeds is itself hypothetical).
        Distinct from the auto-trigger path, which is real-only."""
        svid, _ = self.get_workflow_definition(service_name)
        if not svid:
            return None
        for t in self.get_service_input_terms(svid):
            # The params bundle is a reusable hand-off input: a legacy CONCEPT (no operational
            # kind) OR a BUNDLE-typed observable (v2 §1 / C2). Both are pre-fillable bundles.
            op = t.get("operational_type")
            if op is not None and (t.get("data_type") or "").upper() != "BUNDLE":
                continue
            b = self.get_input_bundle(user_id, t["code"], include_hypothetical=True)
            if b is not None:
                return b
        return None

    def get_input_bundle(self, user_id: str, term_code: str,
                         include_hypothetical: bool = False) -> Optional[dict]:
        """Resolve a CONCEPT input's value from the latest reusable bundle a prior
        model produced. The producer's OUTPUT term and the consumer's INPUT term are
        the same per-variant term code (e.g. HDT-EDES-OGTT3-PARAMS), so the bundle is
        looked up directly — no scenario, no variant tag, no SAME_AS indirection."""
        return self.get_latest_bundle(user_id, term_code, include_hypothetical=include_hypothetical)

    def get_latest_bundle(self, user_id: str, output_term_code: str,
                          include_hypothetical: bool = False) -> Optional[dict]:
        """The most recent bundle a model produced for an OUTPUT term. Two storage forms are
        read, in order:
          (1) BUNDLE-typed observable (v2): a first-class model-produced Observation of the
              term (executable_request_id IS NOT NULL — the mirror of the measured-only gate),
              value = the {param: value} dict. The EDES fitted-parameter bundles use this.
          (2) legacy CONCEPT bundle: still carried in a MODEL_BUNDLE observation_group's
              metadata (e.g. the baseline model's HDT-BASELINE-PARAMS, not migrated to a BUNDLE
              observation). Kept so any un-migrated CONCEPT-bundle model still hands off.
        By default a *real* consumer skips what-if (hypothetical) bundles, so a hypothetical run
        can never become the automatic input to a real measured run."""
        if not output_term_code:
            return None
        with self._session() as s:
            q = (
                s.query(Observation.value)
                .join(AppUser, AppUser.id == Observation.user_id)
                .join(Term, Term.id == Observation.term_id)
                .filter(
                    AppUser.external_identity_id == user_id,
                    Term.code == output_term_code,
                    Observation.executable_request_id.isnot(None),  # model-produced, not telemetry
                )
            )
            if not include_hypothetical:
                q = q.filter(Observation.is_hypothetical.is_(False))
            row = q.order_by(Observation.measured_at.desc()).first()
            if row is not None and isinstance(row[0], dict):
                return row[0]
            # (2) fall back to a legacy CONCEPT bundle in a MODEL_BUNDLE group (metadata filtered
            # in Python — portable across Postgres/SQLite; these groups per user are few).
            rows = (
                s.query(ObservationGroup.metadata_)
                .join(AppUser, AppUser.id == ObservationGroup.user_id)
                .filter(
                    AppUser.external_identity_id == user_id,
                    ObservationGroup.group_type == "MODEL_BUNDLE",
                )
                .order_by(ObservationGroup.started_at.desc())
                .all()
            )
        for (meta,) in rows:
            if not meta or meta.get("output_term_code") != output_term_code:
                continue
            if meta.get("is_hypothetical") and not include_hypothetical:
                continue
            return meta.get("params")
        return None

    def get_latest_group_series(self, user_id: str, group_type: str = "OGTT") -> dict:
        """Reconstructed series of the user's most recent group of a kind (default
        OGTT) — used to pre-fill the calibration what-if editor with the last real
        test. Returns {term_code: {timestamps_min, values, unit}} (possibly empty)."""
        with self._session() as s:
            row = (
                s.query(ObservationGroup.id)
                .join(AppUser, AppUser.id == ObservationGroup.user_id)
                .filter(
                    AppUser.external_identity_id == user_id,
                    ObservationGroup.group_type == group_type,
                )
                .order_by(ObservationGroup.started_at.desc())
                .first()
            )
        if row is None:
            return {}
        return self.get_group_series(str(row[0]))

    # ── VVUQ predictor tournament ─────────────────────────────────────────

    def get_verified_meal_sequence(self, user_id: str, dose_term_code: str,
                                   day_iso: Optional[str] = None) -> Optional[dict]:
        """Build the meal sequence the accumulator consumes, from VERIFIED (real,
        non-hypothetical) **logged meals**, scoped to ONE MEAL EPISODE. The chain is bounded
        by fasting: meals are grouped into episodes split at gaps >= 4h (no eating for 4h ⇒ the
        earlier response has fully decayed ⇒ no past influence), and the current episode
        (default: the one ending at the most recent meal; or the episode starting at ``day_iso``
        for a re-score) is returned. Clocked in minutes since the episode's FIRST meal (t0); dose
        stays in the logged unit (grams). The window runs to last-meal + 4h. A per-term, per-day
        basal MAP ({term_code: p10 resting floor}, scoped to the episode's calendar day; glucose
        → Gb, insulin → Ib downstream) anchors the replay. Returns
        {meals:[{clock_min, dose}], now_min, t0_iso, day_iso (=episode start), basal} or None if
        nothing eaten. This replaces calendar-day bucketing (which dropped a late-evening meal's
        tail at midnight and lumped fasting-separated meals into one segment).

        Only **ungrouped** doses count — a logged meal arrives via /user/data with no
        group_id. A panel-grouped dose (the CGM/OGTT calibration glucose LOAD, a member of
        an observation_group) is NOT a daily meal and is excluded, so the calibration load
        cannot hijack the prediction day (mirrors get_measured_series excluding panel
        glucose from the ground-truth stream)."""
        with self._session() as s:
            rows = (
                s.query(Observation.value, Observation.measured_at)
                .join(AppUser, AppUser.id == Observation.user_id)
                .join(Term, Term.id == Observation.term_id)
                .filter(
                    AppUser.external_identity_id == user_id,
                    Term.code == dose_term_code,
                    Observation.executable_request_id.is_(None),
                    Observation.is_hypothetical.is_(False),
                    Observation.group_id.is_(None),   # logged meals only; exclude panel calibration loads
                )
                .order_by(Observation.measured_at.asc())
                .all()
            )
        rows = [(v, _aware(ts)) for (v, ts) in rows if isinstance(v, dict) and "v" in v and ts is not None]
        if not rows:
            return None
        # Meal-episode scoping (replaces calendar-day bucketing). Split the verified meals into
        # episodes separated by a fasting gap >= FASTING_GAP_MIN (4h): once 4h pass with nothing
        # eaten the earlier meals' glucose response has fully decayed, so it is a clean segment
        # boundary — more physiological than a midnight cut, and it captures a late-evening meal's
        # response tail that a calendar-day boundary would drop. Each episode is ONE prediction /
        # scoring segment; its FIRST meal is the alignment epoch (t0), keyed by its start ISO in
        # place of a calendar day.
        FASTING_GAP_MIN = 240.0
        gap = timedelta(minutes=FASTING_GAP_MIN)
        episodes, cur = [], [rows[0]]
        for prev, nxt in zip(rows, rows[1:]):
            if (nxt[1] - prev[1]) >= gap:
                episodes.append(cur)
                cur = [nxt]
            else:
                cur.append(nxt)
        episodes.append(cur)
        # Pick the episode: the one starting at day_iso (re-score of a stored segment), else the
        # most recent episode (the live per-meal trigger).
        if day_iso:
            want = _aware(datetime.fromisoformat(day_iso))
            ep = next((e for e in episodes if abs((e[0][1] - want).total_seconds()) < 1.0), None)
            if ep is None:
                return None
        else:
            ep = episodes[-1]
        t0 = ep[0][1]
        meals = [
            {"clock_min": (ts - t0).total_seconds() / 60.0, "dose": float(v["v"])}
            for (v, ts) in ep
        ]
        now_min = meals[-1]["clock_min"] + FASTING_GAP_MIN   # cover the last meal's 4h response
        seq = {"meals": meals, "now_min": now_min,
               "t0_iso": t0.isoformat(), "day_iso": t0.isoformat()}
        # Per-term, per-day basal MAP: each anchorable measured observable's p10 resting floor
        # for THIS episode's calendar day (glucose → Gb, insulin → Ib downstream). Generic over
        # the term (ontology ESTIMATES); day-scoped so a day rides its own floor, not the deepest
        # nadir across the whole record. Platform-derived, never a user upload.
        day_mid = t0.replace(hour=0, minute=0, second=0, microsecond=0)
        basal = {}
        for term in self._anchorable_measured_terms():
            v = self.get_measured_basal(user_id, term, day_iso=day_mid.isoformat())
            if v is not None:
                basal[term] = v
        if basal:
            seq["basal"] = basal
        return seq

    def get_predictors_for_source_term(self, user_id: str, source_term_code: str) -> list:
        """Enrolled predictor services triggered by new observations of `source_term_code`.
        Structural, no term literals: a service qualifies iff it declares an INPUT term S
        that the ontology marks `S DERIVED_FROM source_term_code` (e.g. the meal-sequence
        aggregate DERIVED_FROM the logged meal-dose term). Returns
        [{executable_id, service_version_id, sequence_term, source_term}]. Empty when
        nothing is derived from this term — so the ingest path can call it for EVERY
        observation with no model coupling."""
        with self._session() as s:
            src = s.query(Term.id).filter_by(code=source_term_code).first()
            if src is None:
                return []
            seq_ids = [r[0] for r in (
                s.query(Relation.source_term_id)
                .filter(Relation.relationship_type == "DERIVED_FROM",
                        Relation.target_term_id == src[0])
                .all()
            )]
            if not seq_ids:
                return []
            seq_codes = {t.code for t in s.query(Term).filter(Term.id.in_(seq_ids)).all()}
        if not seq_codes:
            return []
        out = []
        for enr in self.get_enrollments(user_id):
            if enr.get("status") != "ACTIVE":
                continue
            executable_id = enr["executable_id"]
            svid, wf = self.get_workflow_definition(executable_id)
            if not (svid and wf):
                continue
            match = {t["code"] for t in self.get_service_input_terms(svid)} & seq_codes
            if match:
                out.append({"executable_id": executable_id, "service_version_id": svid,
                            "sequence_term": sorted(match)[0], "source_term": source_term_code})
        return out

    def get_measured_basal(self, user_id: str, measured_term_code: str, *,
                           day_iso: Optional[str] = None,
                           percentile: float = 10.0) -> Optional[float]:
        """The patient's basal level for ANY measured observable = the resting **floor** of
        that term's ground-truth stream (the level responses ride on). A MODEL INPUT — the
        anchor the day-replay accumulator rides the meal sequence on (glucose → EDES `Gb`,
        insulin → `Ib`) — NOT a scoring term: the tournament scores absolute predicted-vs-
        measured and never subtracts a basal. Generic over the term (no glucose/CGM literal)
        and, when `day_iso` (a calendar-day midnight) is given, scoped to THAT day's readings
        so each replayed day rides its own floor instead of the deepest nadir across the whole
        record. Reuses `get_measured_series` (same panel-exclusion filter — telemetry / CGM-
        session only, OGTT-panel draws excluded) and the one shared floor definition
        `evaluator.resting_floor` (the p10-band median, noise-robust to a lone dropout).
        Returns None if the term has no measured readings (that day)."""
        series = self.get_measured_series(user_id, measured_term_code,
                                          t0_iso=day_iso, day_iso=day_iso)
        return evaluator.resting_floor(series, percentile=percentile)

    def _anchorable_measured_terms(self) -> set:
        """The measured value terms that a predicted term ESTIMATES (ontology-discovered) —
        the observables the day-replay can anchor a model setpoint on. Fully generic: no
        glucose/insulin literals; the set comes from the ESTIMATES relation. Today: the CGM
        glucose (14749-6) and plasma insulin (20448-7) the EDES cumulative terms estimate."""
        with self._session() as s:
            tgt_ids = [r[0] for r in (
                s.query(Relation.target_term_id)
                .filter(Relation.relationship_type == "ESTIMATES")
                .distinct().all()
            )]
            if not tgt_ids:
                return set()
            return {t.code for t in s.query(Term).filter(Term.id.in_(tgt_ids)).all()}

    # ── Ontology-driven term metadata + verifiable-prediction discovery ─────────

    def get_term_meta(self, code: str) -> Optional[dict]:
        """Display metadata for a term code (for generic, non-hardcoded labelling)."""
        with self._session() as s:
            t = s.query(Term).filter_by(code=code).first()
            if t is None:
                return None
            attrs = t.attributes or {}
            return {"code": t.code, "display_name": t.display_name,
                    "unit": attrs.get("unit"), "term_class": t.term_class}

    def get_verifiable_prediction_terms(self, user_id: str) -> list:
        """Discover, purely from the user's observations, every value term that is
        verifiable: it has BOTH a PREDICTED stream (provenance obs — executable_request_id
        NOT NULL, verified) AND a MEASURED stream (no provenance, continuous — ungrouped or
        a CGM session). Structural: no ontology relation, no EDES/CGM/glucose literals; the
        predicted and measured terms are the SAME term (a forecast is an observation on the
        measured term, distinguished only by provenance). Returns
        [{predicted_term, measured_term, display, unit, methods:[...]}] with
        predicted_term == measured_term (measured_term kept for the stable API shape)."""
        with self._session() as s:
            base = (
                s.query(Term.code)
                .join(Observation, Observation.term_id == Term.id)
                .join(AppUser, AppUser.id == Observation.user_id)
                .filter(AppUser.external_identity_id == user_id,
                        Observation.is_hypothetical.is_(False))
            )
            predicted = {c for (c,) in
                         base.filter(Observation.executable_request_id.isnot(None)).distinct().all()}
            measured = {c for (c,) in
                        base.outerjoin(ObservationGroup, ObservationGroup.id == Observation.group_id)
                            .filter(Observation.executable_request_id.is_(None),
                                    or_(Observation.group_id.is_(None),
                                        ObservationGroup.group_type == "CGM_SESSION"))
                            .distinct().all()}
        out = []
        for code in sorted(predicted & measured):
            meta = self.get_term_meta(code) or {}
            out.append({
                "predicted_term": code, "measured_term": code,
                "display": meta.get("display_name") or code,
                "unit": meta.get("unit") or "",
                "methods": sorted(self.get_predicted_series(user_id, code).keys()),
            })
        return out

    def run_produced_verifiable_terms(self, user_id: str, service_request_id: str) -> list:
        """The verifiable value terms THIS run produced predictions for — the basis for
        'is this a predictor run?' at workflow-complete. A term qualifies iff this run wrote
        ≥1 VERIFIED provenance observation on it AND the user has a MEASURED (non-provenance,
        continuous) stream for it. Structural; drives generic VVUQ-job scheduling. A what-if
        run (hypothetical obs only) returns [] → no scoring is scheduled."""
        try:
            sr_uuid = uuid.UUID(service_request_id)
        except (TypeError, ValueError):
            return []
        with self._session() as s:
            produced = {c for (c,) in (
                s.query(Term.code)
                .join(Observation, Observation.term_id == Term.id)
                .join(ExecutableRequest, ExecutableRequest.id == Observation.executable_request_id)
                .filter(ExecutableRequest.service_request_id == sr_uuid,
                        Observation.is_hypothetical.is_(False))
                .distinct().all()
            )}
        return [c for c in sorted(produced)
                if self.get_measured_series(user_id, c, None).get("values")]

    def get_scored_prediction_terms(self, user_id: str) -> list:
        """Predicted terms that actually have ≥1 SCORED prediction for this user — i.e. the
        tournament really compared predicted vs measured and produced a verdict. This drives
        the VVUQ explorer DISPLAY, distinct from `get_verifiable_prediction_terms` (which lists
        SCORING CANDIDATES and must NOT require pre-existing scores, or nothing could ever get
        its first score). A term with only unscored sim rows — e.g. a CGM-only patient's
        insulin, where there is no measured insulin curve to score against — is omitted, so the
        UI never offers an empty insulin tournament. Same shape as the verifiable list."""
        with self._session() as s:
            rows = (
                s.query(Prediction.method, Prediction.predicted_term_code, Prediction.measured_term_code)
                .join(AppUser, AppUser.id == Prediction.user_id)
                .filter(AppUser.external_identity_id == user_id,
                        Prediction.is_hypothetical.is_(False),
                        Prediction.time_deleted.is_(None),   # live verdicts only
                        Prediction.score.isnot(None))
                .distinct()
                .all()
            )
        by_term: Dict[str, dict] = {}
        for method, pcode, mcode in rows:
            if not pcode:
                continue
            d = by_term.setdefault(pcode, {"methods": set(), "measured": None})
            if method:
                d["methods"].add(method)
            if mcode and not d["measured"]:
                d["measured"] = mcode
        out = []
        for pcode, d in by_term.items():
            measured = d["measured"] or pcode   # same-term: a forecast lives on the measured term
            if not measured:
                continue
            meta = self.get_term_meta(pcode) or {}
            out.append({
                "predicted_term": pcode, "measured_term": measured,
                "display": meta.get("display_name") or pcode,
                "unit": meta.get("unit") or "",
                "methods": sorted(d["methods"]),
            })
        return out

    def get_predicted_series(self, user_id: str, predicted_term_code: Optional[str] = None) -> dict:
        """Predicted day-segments per method, sourced from PROVENANCE observations (the
        chapter model — a forecast is an observation tagged by executable_request_id), for a
        given value term. Each producing RUN's predicted points form one segment (an
        episode); its epoch t0 = the earliest point's measured_at, and the method is the
        PRODUCING SERVICE name (join executable_request→service_request→service_version→
        service). Verified predictions only (is_hypothetical False; a what-if never scores).
        Keeps the LATEST run per (service, day) — newest completed_at wins. Returns
        {service_name: [{series:{timestamps_min(rel t0),values,unit}, t0_iso, day_iso,
        source_run_id}, ...]}, each list sorted by day ascending — the exact shape scoring +
        the measured reader consume, so predicted aligns with measured by the same t0."""
        with self._session() as s:
            q = (
                s.query(Service.name, ExecutableRequest.id,
                        ExecutableRequest.service_request_id, ExecutableRequest.completed_at,
                        Observation.value, Observation.measured_at)
                .join(AppUser, AppUser.id == Observation.user_id)
                .join(Term, Term.id == Observation.term_id)
                .join(ExecutableRequest, ExecutableRequest.id == Observation.executable_request_id)
                .join(ServiceRequest, ServiceRequest.id == ExecutableRequest.service_request_id)
                .join(ServiceVersion, ServiceVersion.id == ServiceRequest.service_version_id)
                .join(Service, Service.id == ServiceVersion.service_id)
                .filter(
                    AppUser.external_identity_id == user_id,
                    Observation.executable_request_id.isnot(None),
                    Observation.is_hypothetical.is_(False),
                    Observation.group_id.is_(None),
                )
            )
            if predicted_term_code is not None:
                q = q.filter(Term.code == predicted_term_code)
            rows = q.order_by(Observation.measured_at.asc()).all()
        # Group points by producing run (executable_request); each run = one episode segment.
        runs: Dict[Any, dict] = {}
        for svc_name, er_id, sr_id, completed_at, value, measured_at in rows:
            if not (isinstance(value, dict) and "v" in value) or measured_at is None:
                continue
            r = runs.setdefault(er_id, {"service": svc_name, "sr_id": sr_id,
                                        "completed_at": completed_at, "pts": []})
            r["pts"].append((_aware(measured_at), float(value["v"]), value.get("unit") or ""))
        # Newest run first → the first run seen for a (service, day) wins (latest re-sim).
        by_method: Dict[str, Dict[str, dict]] = {}
        for _er_id, r in sorted(
            runs.items(),
            key=lambda kv: (kv[1]["completed_at"] is not None, kv[1]["completed_at"]),
            reverse=True,
        ):
            pts = sorted(r["pts"], key=lambda p: p[0])
            if not pts:
                continue
            t0 = pts[0][0]
            unit = next((u for (_, _, u) in pts if u), "")
            series = {"timestamps_min": [(ts - t0).total_seconds() / 60.0 for (ts, _, _) in pts],
                      "values": [v for (_, v, _) in pts], "unit": unit}
            day_iso = t0.isoformat()
            days = by_method.setdefault(r["service"], {})
            if day_iso in days:      # a newer run for this (service, day) already taken
                continue
            days[day_iso] = {"series": series, "t0_iso": day_iso, "day_iso": day_iso,
                             "source_run_id": str(r["sr_id"]) if r["sr_id"] else None}
        return {m: [days[d] for d in sorted(days, key=lambda x: (x is None, x))]
                for m, days in by_method.items()}

    def upsert_cgm_session(self, user_id: str, samples: list, cgm_code: str = "14749-6",
                           window_min: int = 240) -> Optional[str]:
        """Append CGM samples into the latest OPEN CGM_SESSION group (else open one).
        Each sample is a scalar 14749-6 TELEMETRY observation sharing the session id.
        samples: [{ts|recorded_at, value, unit?}, ...]."""
        if not samples:
            return None
        self.upsert_user(user_id)   # ensure the app_user row exists (idempotent, ON CONFLICT)
        with self._session() as s:
            app_user_id = self._get_app_user_id(s, user_id)
            # Resolve-or-create the OPEN CGM_SESSION atomically. Without this, the read and the
            # create sat in SEPARATE transactions, so two concurrent same-user CGM batches could
            # both read "none open" and each create a group — duplicating/fragmenting the session.
            # Harmless under the single serial data-manager consumer today, but a real race if this
            # service is ever scaled to competing consumers. A per-user advisory lock (held for THIS
            # transaction, released on commit) serializes the resolve-or-create per user. Guarded to
            # Postgres so the SQLite-backed unit tests (no advisory-lock function) still run.
            if app_user_id is not None and s.get_bind().dialect.name == "postgresql":
                s.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k)::int8)"),
                          {"k": f"cgm-session:{user_id}"})
            existing = (
                s.query(ObservationGroup.id)
                .filter(
                    ObservationGroup.user_id == app_user_id,
                    ObservationGroup.group_type == "CGM_SESSION",
                    ObservationGroup.status == "OPEN",
                )
                .order_by(ObservationGroup.started_at.desc())
                .first()
            ) if app_user_id else None
            if existing:
                group_id = str(existing[0])
            else:
                grp = ObservationGroup(
                    user_id=app_user_id, group_type="CGM_SESSION", panel_term_id=None,
                    metadata_={"session_window_min": window_min},
                )
                s.add(grp)
                s.flush()
                group_id = str(grp.id)
            s.commit()   # commit releases the advisory xact lock before samples are appended
        for sample in samples:
            self.save_telemetry(
                user_id=user_id, loinc_code=cgm_code,
                value=float(sample["value"]),
                # unit resolves to the CGM term's canonical unit in save_telemetry (v2 §3a);
                # no hard-coded assumption here.
                unit=sample.get("unit", ""),
                recorded_at=sample.get("ts") or sample.get("recorded_at"),
                group_id=group_id,
            )
        return group_id

    def get_measured_series(self, user_id: str, measured_term_code: str,
                            t0_iso: Optional[str], day_iso: Optional[str] = None,
                            span_min: Optional[float] = None) -> dict:
        """The patient's measured ground-truth stream for ANY observable term, as a
        series in minutes since t0 (so it aligns with the predicted series). Generic —
        used for the glucose/CGM case and any future predicted↔measured pair. Continuous
        stream only: CGM-session-grouped or ungrouped samples — structured input panels
        (e.g. OGTT draws of the same term) are excluded. When ``day_iso`` is given the rows
        are restricted to the prediction SEGMENT's window starting at that epoch: [t0,
        t0+``span_min``] when a span is given (the segment's own predicted span — the
        de-hardcoded, point-by-point match), else the legacy [t0, t0+24h) fallback."""
        day_start = _aware(datetime.fromisoformat(day_iso)) if day_iso else None
        with self._session() as s:
            q = (
                s.query(Observation.value, Observation.measured_at)
                .join(AppUser, AppUser.id == Observation.user_id)
                .join(Term, Term.id == Observation.term_id)
                .outerjoin(ObservationGroup, ObservationGroup.id == Observation.group_id)
                .filter(
                    AppUser.external_identity_id == user_id,
                    Term.code == measured_term_code,
                    Observation.executable_request_id.is_(None),
                    Observation.is_hypothetical.is_(False),
                    or_(Observation.group_id.is_(None),
                        ObservationGroup.group_type == "CGM_SESSION"),
                )
            )
            if day_start is not None:
                if span_min is not None:
                    # Window by the segment's own predicted span (point-by-point match window).
                    # Inclusive of the end so a measured point exactly at the last predicted
                    # timestamp is scored; align drops any measured point past the predicted range.
                    q = q.filter(Observation.measured_at >= day_start,
                                 Observation.measured_at <= day_start + timedelta(minutes=float(span_min)))
                else:
                    q = q.filter(Observation.measured_at >= day_start,
                                 Observation.measured_at < day_start + timedelta(days=1))
            rows = q.order_by(Observation.measured_at.asc()).all()
        rows = [(v, ts) for (v, ts) in rows if isinstance(v, dict) and "v" in v and ts is not None]
        if not rows:
            return {"timestamps_min": [], "values": [], "unit": ""}
        t0 = _aware(datetime.fromisoformat(t0_iso)) if t0_iso else _aware(rows[0][1])
        ts_min, vals, unit = [], [], ""
        for v, ts in rows:
            ts_min.append((_aware(ts) - t0).total_seconds() / 60.0)
            vals.append(float(v["v"]))
            unit = v.get("unit") or unit
        return {"timestamps_min": ts_min, "values": vals, "unit": unit}

    def write_prediction_scores(self, user_id: str, tournament_run_id: str, rows: list) -> int:
        """Bitemporal supersede: write one SCORED row per (method, predicted term) for
        this settlement pass, and soft-delete the prior LIVE row(s) for the same scope — so
        there is exactly ONE live row per (user, predicted_term, method), refined as measured
        data streams in, with the full history preserved (superseded rows are never mutated,
        only `time_deleted` flips). Each row freezes the predicted series AND the measured
        snapshot + the evaluator verdict, so any given verdict recomputes identically forever.
        Enforced in application code (portable); the partial unique index is a backstop."""
        if not rows:
            return 0
        self.upsert_user(user_id)
        scope = {(r["predicted_term_code"], r["method"]) for r in rows}
        with self._session() as s:
            app_user_id = self._get_app_user_id(s, user_id)
            # Both edges (measurement arrival + prediction writeback) can settle the same term
            # near-simultaneously; a per-user advisory xact lock serialises the supersede+insert
            # so the live-row invariant holds. Degrades to a no-op on SQLite (the test DB), like
            # upsert_cgm_session.
            if app_user_id is not None and s.get_bind().dialect.name == "postgresql":
                s.execute(text("SELECT pg_advisory_xact_lock(hashtext(:k)::int8)"),
                          {"k": f"vvuq-settle:{user_id}"})
            for pcode, method in scope:
                (s.query(Prediction)
                 .filter(Prediction.user_id == app_user_id,
                         Prediction.predicted_term_code == pcode,
                         Prediction.method == method,
                         Prediction.is_hypothetical.is_(False),
                         Prediction.time_deleted.is_(None))
                 .update({Prediction.time_deleted: func.now()}, synchronize_session=False))
            s.flush()   # free the live-partial-index slot before inserting the fresh verdict
            for r in rows:
                s.add(Prediction(
                    user_id=app_user_id,
                    method=r["method"],
                    predicted_term_code=r["predicted_term_code"],
                    measured_term_code=r.get("measured_term_code"),
                    day_iso=r.get("day_iso"),
                    source_run_id=uuid.UUID(r["source_run_id"]) if r.get("source_run_id") else None,
                    predicted_series=r["predicted_series"],
                    measured_series=r["measured_series"],
                    basal=r.get("basal"),
                    score=r["score"],
                    tournament_run_id=uuid.UUID(tournament_run_id),
                    rank=r.get("rank"),
                    is_hypothetical=False,
                ))
            s.commit()
        return len(rows)

    def get_tournament(self, user_id: str, predicted_term: Optional[str] = None) -> dict:
        """The latest tournament standings for a user, for a given predicted term
        (default: any). Reads SCORED prediction rows (score IS NOT NULL) from the most
        recent scoring run that covered the term, rank-ordered (insufficient last). The
        per-method metrics live in the row's `score` JSONB (the evaluator ScoreResult +
        predicted/measured term codes + n_days + window)."""
        with self._session() as s:
            q = (
                s.query(Prediction)
                .join(AppUser, AppUser.id == Prediction.user_id)
                .filter(AppUser.external_identity_id == user_id,
                        Prediction.time_deleted.is_(None),   # live verdicts only
                        Prediction.score.isnot(None))
            )
            if predicted_term is not None:
                q = q.filter(Prediction.predicted_term_code == predicted_term)
            rows = q.order_by(Prediction.grouped_at.desc()).all()
        if not rows:
            return {"tournament_run_id": None, "predicted_term": predicted_term,
                    "standings": [], "computed_at": None, "winner": None}
        # Under bitemporal supersede there is one LIVE row per (term, method). For a single term
        # that is one row per method (the newest pass). For the CROSS-TERM view (predicted_term
        # is None) each term settles independently with its OWN tournament_run_id, so we must NOT
        # collapse to a single trid — that would drop every term but the last-settled one.
        if predicted_term is not None:
            trid0 = rows[0].tournament_run_id      # newest pass (defensive collapse; no-op under bitemporal supersede)
            rows = [r for r in rows if r.tournament_run_id == trid0]
        trid = rows[0].tournament_run_id           # informational (rows ordered grouped_at desc)
        rows.sort(key=lambda r: (r.rank is None, r.rank if r.rank is not None else 1e9, r.method))
        standings = []
        for r in rows:
            score = r.score or {}
            standings.append({
                "method": r.method, "rank": r.rank,
                "accumulated_error": score.get("rmse"),
                "margin_of_error": score.get("margin_of_error"),
                "window_start_min": score.get("window_start_min"),
                "window_end_min": score.get("window_end_min"),
                "metrics": score,
                "computed_at": r.grouped_at.isoformat() if r.grouped_at else None,
            })
        winner = next((s_["method"] for s_ in standings if s_["rank"] == 1), None)
        return {
            "tournament_run_id": str(trid) if trid else None,
            "predicted_term": predicted_term,
            "standings": standings,
            "winner": winner,
            "computed_at": standings[0]["computed_at"] if standings else None,
        }

    def get_user_runs(self, user_id: str, limit: int = 50) -> list:
        with self._session() as s:
            rows = (
                s.query(
                    ServiceRequest.id,
                    Service.name,
                    ServiceRequest.status,
                    ServiceRequest.requested_at,
                    ServiceRequest.output_payload,
                    ServiceRequest.is_hypothetical,
                )
                .join(AppUser, AppUser.id == ServiceRequest.user_id)
                .join(ServiceVersion, ServiceVersion.id == ServiceRequest.service_version_id)
                .join(Service, Service.id == ServiceVersion.service_id)
                .filter(AppUser.external_identity_id == user_id)
                .order_by(ServiceRequest.requested_at.desc())
                .limit(limit)
                .all()
            )

            # The user-facing inputs live on the per-step executable_request rows, not on
            # service_request. Merge each request's step inputs into one dict so
            # the run browser can summarise a case (meal dose, params, etc.).
            req_ids = [r[0] for r in rows]
            inputs_by_req: Dict[str, dict] = {}
            if req_ids:
                mr_rows = (
                    s.query(ExecutableRequest.service_request_id, ExecutableRequest.input_payload)
                    .filter(ExecutableRequest.service_request_id.in_(req_ids))
                    .order_by(ExecutableRequest.step_order)
                    .all()
                )
                for sr_id, ip in mr_rows:
                    if not ip:
                        continue
                    inputs_by_req.setdefault(str(sr_id), {}).update(ip)

            return [
                {
                    "run_id": str(r[0]),
                    "executable_id": r[1],
                    "status": r[2],
                    "run_at": r[3].isoformat() if r[3] else None,
                    "outputs": r[4],
                    "run_type": "simulation" if r[5] else "auto_trigger",
                    "input_payload": inputs_by_req.get(str(r[0])),
                    # A COMPLETED run that produced NO real output value executed zero steps
                    # (every `when` was false) — an incomplete/no-op run. An all-skipped
                    # workflow still resolves its declared outputs to None, so the reliable
                    # marker is "no non-None output", not "empty dict". A run that ran ≥1 step
                    # always emits at least one real output value.
                    "noop": (r[2] == "COMPLETED"
                             and not any(v is not None for v in (r[4] or {}).values())),
                }
                for r in rows
            ]

    def get_run_by_id(self, user_id: str, run_id: str) -> Optional[dict]:
        try:
            rid = uuid.UUID(run_id)
        except ValueError:
            return None
        with self._session() as s:
            row = (
                s.query(
                    ServiceRequest.id,
                    Service.name,
                    ServiceRequest.status,
                    ServiceRequest.requested_at,
                    ServiceRequest.output_payload,
                )
                .join(AppUser, AppUser.id == ServiceRequest.user_id)
                .join(ServiceVersion, ServiceVersion.id == ServiceRequest.service_version_id)
                .join(Service, Service.id == ServiceVersion.service_id)
                .filter(
                    AppUser.external_identity_id == user_id,
                    ServiceRequest.id == rid,
                )
                .first()
            )
        if row is None:
            return None
        return {
            "run_id": str(row[0]),
            "executable_id": row[1],
            "status": row[2],
            "run_at": row[3].isoformat() if row[3] else None,
            "outputs": row[4],
        }

    # ── Food log / nudge history ──────────────────────────────────────────────

    def get_food_logs(self, user_id: str, limit: int = 50) -> list:
        return self.get_recent_telemetry(user_id, ["HDT-FOOD-LOG"], limit)

    def get_nudge_history(self, user_id: str, limit: int = 50) -> list:
        """Delivered nudges for a user, newest first. Shaped for Nudges.jsx
        (action_id = the term code, plus message and sent_at)."""
        with self._session() as s:
            rows = (
                s.query(Nudge)
                .join(AppUser, AppUser.id == Nudge.user_id)
                .filter(AppUser.external_identity_id == user_id)
                .order_by(Nudge.sent_at.desc())
                .limit(limit)
                .all()
            )
            return [
                {
                    "id": str(n.id),
                    "action_id": n.term_code,
                    "message": n.message,
                    "sent_at": _aware(n.sent_at).isoformat() if n.sent_at else None,
                }
                for n in rows
            ]

    # ── Notification preferences ─────────────────────────────────────────

    def get_user_notifiables(self, user_id: str, service_id: Optional[str] = None) -> list:
        """The notifiable catalog with this user's effective enabled flag (a
        user_notifiable override if present, else the notifiable's default).
        When `service_id` (the service UUID or slug) is given, only that service's
        notifiables are returned — this powers the per-service notification settings modal."""
        with self._session() as s:
            user = s.query(AppUser).filter_by(external_identity_id=user_id).first()
            overrides = {}
            if user is not None:
                overrides = {
                    un.notifiable_id: un.enabled
                    for un in s.query(UserNotifiable).filter_by(user_id=user.id).all()
                }
            q = (
                s.query(Notifiable, Term)
                .join(Term, Term.id == Notifiable.term_id)
            )
            if service_id:
                # The UI passes the service UUID (the canonical id used everywhere — enroll,
                # routing, /services); a slug/name is also accepted. Resolve to the service,
                # then scope to its notifiables. An unknown id/slug yields no rows.
                svc = None
                try:
                    svc = s.query(Service).filter(Service.id == uuid.UUID(str(service_id))).first()
                except (ValueError, AttributeError, TypeError):
                    svc = None
                if svc is None:
                    svc = s.query(Service).filter_by(name=service_id).first()
                q = q.filter(Notifiable.service_id == (svc.id if svc else None))
            rows = q.order_by(Term.code).all()
            return [
                {
                    "id": str(nf.id),
                    "term_code": t.code,
                    "label": nf.display_name or t.display_name or t.code,
                    "message": nf.message,
                    "condition_type": nf.condition_type,
                    "threshold": nf.threshold,
                    "enabled": overrides.get(nf.id, nf.enabled_by_default),
                }
                for nf, t in rows
            ]

    def set_user_notifiable(self, user_id: str, notifiable_id: str, enabled: bool) -> dict:
        """Upsert a user's opt-in/out override for a notifiable."""
        with self._session() as s:
            user = s.query(AppUser).filter_by(external_identity_id=user_id).first()
            if user is None:
                return {"status": "user_not_found"}
            try:
                nf_uuid = uuid.UUID(notifiable_id)
            except (ValueError, TypeError):
                return {"status": "invalid_notifiable_id"}
            stmt = (
                insert(UserNotifiable)
                .values(user_id=user.id, notifiable_id=nf_uuid, enabled=bool(enabled))
                .on_conflict_do_update(
                    index_elements=["user_id", "notifiable_id"],
                    set_={"enabled": bool(enabled), "updated_at": datetime.now(timezone.utc)},
                )
            )
            s.execute(stmt)
            s.commit()
            return {"status": "ok", "notifiable_id": notifiable_id, "enabled": bool(enabled)}
