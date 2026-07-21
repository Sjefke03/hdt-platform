"""
Tests for management_data_manager/repository.py — ManagementRepository.
Uses SQLite in-memory DB via db_session_factory fixture from conftest.
"""
import uuid
from datetime import datetime

import pytest
from shared.orm_models import (
    RunnerState, Term, StructuralTerm, WidgetRule,
    ExecutableRequest, ServiceEnrollment, ServiceVersion, ServiceRequest,
    Executable, ExecutableVersion,
)
from tests.conftest import (
    seed_data_type, seed_ontology, seed_ontology_system,
    seed_service, seed_visual_component, seed_app_user, seed_value_term,
)


def _make_model_run(status):
    return ExecutableRequest(
        id=uuid.uuid4(),
        service_request_id=uuid.uuid4(),
        executable_version_id=uuid.uuid4(),
        step_order=0,
        status=status,
    )


# ── log_runner_status ─────────────────────────────────────────────────────────

def test_log_runner_status_insert(management_repo, db_session_factory):
    management_repo.log_runner_status({"payload": {"runner_id": "r1", "status": "ACTIVE"}})
    with db_session_factory() as s:
        row = s.query(RunnerState).filter_by(runner_id="r1").first()
    assert row is not None
    assert row.status == "ACTIVE"


def test_log_runner_status_upsert_updates_status(management_repo, db_session_factory):
    management_repo.log_runner_status({"payload": {"runner_id": "r1", "status": "ACTIVE"}})
    management_repo.log_runner_status({"payload": {"runner_id": "r1", "status": "IDLE"}})
    with db_session_factory() as s:
        rows = s.query(RunnerState).filter_by(runner_id="r1").all()
    assert len(rows) == 1
    assert rows[0].status == "IDLE"


def test_log_runner_status_invalid_status_falls_back(management_repo, db_session_factory):
    management_repo.log_runner_status({"payload": {"runner_id": "r2", "status": "BOGUS"}})
    with db_session_factory() as s:
        row = s.query(RunnerState).filter_by(runner_id="r2").first()
    assert row.status == "UNAVAILABLE"


def test_log_runner_status_maps_busy_to_active(management_repo, db_session_factory):
    # executable_runners report "busy"/"free" per job — map them onto the runner_status enum.
    management_repo.log_runner_status({"payload": {"runner_id": "r4", "status": "busy"}})
    with db_session_factory() as s:
        row = s.query(RunnerState).filter_by(runner_id="r4").first()
    assert row.status == "ACTIVE"


def test_log_runner_status_maps_free_to_idle(management_repo, db_session_factory):
    management_repo.log_runner_status({"payload": {"runner_id": "r5", "status": "free"}})
    with db_session_factory() as s:
        row = s.query(RunnerState).filter_by(runner_id="r5").first()
    assert row.status == "IDLE"


# ── platform_stats ────────────────────────────────────────────────────────────

def test_platform_stats_empty(management_repo):
    stats = management_repo.platform_stats()
    assert stats["executable_runs"] == {"total": 0, "by_status": {}}
    assert stats["active_users"] == 0
    assert stats["total_users"] == 0
    assert stats["services"] == 0
    assert stats["executables"] == 0
    assert stats["ontology_systems"] == 0
    assert stats["terms"] == 0
    assert stats["relations"] == 0


def test_platform_stats_counts(management_repo, db_session_factory):
    with db_session_factory() as s:
        seed_service(s, "svc-stats")
        u1 = seed_app_user(s, "user-001")
        u2 = seed_app_user(s, "user-002")
        svc = seed_service(s, "svc-enroll")
        s.flush()
        s.add(ServiceEnrollment(id=uuid.uuid4(), user_id=u1.id, service_id=svc.id))  # active
        s.add(ServiceEnrollment(id=uuid.uuid4(), user_id=u2.id, service_id=svc.id,
                                time_deleted=datetime(2020, 1, 1)))  # unenrolled (soft-deleted)
        s.add(_make_model_run("COMPLETED"))
        s.add(_make_model_run("COMPLETED"))
        s.add(_make_model_run("FAILED"))
        s.commit()

    stats = management_repo.platform_stats()
    assert stats["executable_runs"]["total"] == 3
    assert stats["executable_runs"]["by_status"]["COMPLETED"] == 2
    assert stats["executable_runs"]["by_status"]["FAILED"] == 1
    assert stats["active_users"] == 1          # only the ACTIVE enrollment counts
    assert stats["total_users"] == 2
    assert stats["services"] == 2


# ── executable_run_stats ───────────────────────────────────────────────────────────

def _seed_model(s, name):
    m = Executable(id=uuid.uuid4(), name=name)
    s.add(m)
    s.flush()
    mv = ExecutableVersion(id=uuid.uuid4(), executable_id=m.id, image_uri=f"img/{name}:1", is_active=True)
    s.add(mv)
    s.flush()
    return mv


def _seed_request(s, service):
    user = seed_app_user(s, f"u-{uuid.uuid4().hex[:8]}")
    sv = ServiceVersion(id=uuid.uuid4(), service_id=service.id, version_tag="1.0.0", is_active=True)
    s.add(sv)
    s.flush()
    sr = ServiceRequest(id=uuid.uuid4(), service_version_id=sv.id, user_id=user.id, status="COMPLETED")
    s.add(sr)
    s.flush()
    return sr


def _add_run(s, request, model_version, status, execution_ms=None, started_at=None):
    run = ExecutableRequest(
        id=uuid.uuid4(), service_request_id=request.id,
        executable_version_id=model_version.id, step_order=0, status=status,
        execution_ms=execution_ms, started_at=started_at,
    )
    s.add(run)
    s.flush()
    return run


def test_executable_run_stats_empty(management_repo):
    stats = management_repo.executable_run_stats()
    assert stats["overall"]["total"] == 0
    assert stats["overall"]["success_rate"] is None
    assert stats["overall"]["avg_ms"] is None
    assert stats["services"] == []
    assert stats["executables"] == []


def test_executable_run_stats_aggregates(management_repo, db_session_factory):
    with db_session_factory() as s:
        svc_a = seed_service(s, "cardio")
        svc_b = seed_service(s, "edes")
        mvX = _seed_model(s, "lung_model")
        mvY = _seed_model(s, "blood_model")
        mvZ = _seed_model(s, "edes-cgm")
        req_a = _seed_request(s, svc_a)
        req_b = _seed_request(s, svc_b)
        _add_run(s, req_a, mvX, "COMPLETED", 100, datetime(2026, 6, 1, 10, 0))
        _add_run(s, req_a, mvX, "COMPLETED", 200, datetime(2026, 6, 2, 10, 0))
        _add_run(s, req_a, mvY, "FAILED", None, datetime(2026, 6, 3, 10, 0))
        _add_run(s, req_b, mvZ, "COMPLETED", 500, datetime(2026, 6, 4, 10, 0))
        s.commit()

    stats = management_repo.executable_run_stats()

    # overall
    o = stats["overall"]
    assert o["total"] == 4
    assert o["completed"] == 3 and o["failed"] == 1
    assert o["success_rate"] == pytest.approx(0.75)
    assert o["avg_ms"] == pytest.approx((100 + 200 + 500) / 3)
    assert o["total_ms"] == 800
    assert o["min_ms"] == 100 and o["max_ms"] == 500
    assert o["by_status"]["COMPLETED"] == 3 and o["by_status"]["FAILED"] == 1

    # per model — sorted by run count desc
    models = {m["executable_name"]: m for m in stats["executables"]}
    assert stats["executables"][0]["executable_name"] == "lung_model"   # 2 runs leads
    assert models["lung_model"]["runs"] == 2
    assert models["lung_model"]["avg_ms"] == pytest.approx(150)
    assert models["blood_model"]["failed"] == 1
    assert models["blood_model"]["avg_ms"] is None            # no timed run
    assert models["edes-cgm"]["runs"] == 1

    # per service — cardio leads with 3 runs and 2 distinct models
    services = {x["service_name"]: x for x in stats["services"]}
    assert stats["services"][0]["service_name"] == "cardio"
    cardio = services["cardio"]
    assert cardio["runs"] == 3 and cardio["distinct_models"] == 2
    assert cardio["success_rate"] == pytest.approx(2 / 3)
    assert cardio["avg_ms"] == pytest.approx(150)             # null FAILED ignored
    # nested per-model breakdown, sorted by run count desc
    assert cardio["executables"][0]["executable_name"] == "lung_model"
    assert cardio["executables"][0]["runs"] == 2
    assert {m["executable_name"] for m in cardio["executables"]} == {"lung_model", "blood_model"}
    assert services["edes"]["distinct_models"] == 1
    assert services["edes"]["last_run"] is not None


# ── list_services ─────────────────────────────────────────────────────────────

def test_list_services_empty(management_repo):
    assert management_repo.list_services() == []


def test_list_services_populated(management_repo, db_session_factory):
    with db_session_factory() as s:
        seed_service(s, "cardiorespiratory")
        s.commit()
    result = management_repo.list_services()
    assert len(result) == 1
    assert result[0]["name"] == "cardiorespiratory"
    assert result[0]["id"]


# ── list_visual_components ────────────────────────────────────────────────────

def test_list_visual_components_empty(management_repo):
    assert management_repo.list_visual_components() == []


def test_list_visual_components_populated(management_repo, db_session_factory):
    with db_session_factory() as s:
        seed_visual_component(s, "Line Chart", "line-chart")
        s.commit()
    result = management_repo.list_visual_components()
    assert len(result) == 1
    assert result[0]["component_key"] == "line-chart"


# ── create_dashboard / update_dashboard ──────────────────────────────────────

def test_create_dashboard_by_uuid(management_repo, db_session_factory):
    with db_session_factory() as s:
        svc = seed_service(s, "svc-a")
        s.commit()
        svc_id = str(svc.id)
    result = management_repo.create_dashboard(svc_id, "Main Dashboard")
    assert result["name"] == "Main Dashboard"
    assert result["id"]
    assert result["service_id"] == svc_id


def test_create_dashboard_by_name(management_repo, db_session_factory):
    with db_session_factory() as s:
        seed_service(s, "named-svc")
        s.commit()
    result = management_repo.create_dashboard("named-svc", "Dash by Name")
    assert result["name"] == "Dash by Name"


def test_update_dashboard_changes_name(management_repo, db_session_factory):
    with db_session_factory() as s:
        svc = seed_service(s, "svc-upd")
        s.commit()
        svc_id = str(svc.id)
    created = management_repo.create_dashboard(svc_id, "Old Name")
    updated = management_repo.update_dashboard(created["id"], {"name": "New Name"})
    assert updated["name"] == "New Name"


def test_update_dashboard_not_found(management_repo):
    result = management_repo.update_dashboard(str(uuid.uuid4()), {"name": "x"})
    assert result["status"] == "not_found"


def test_update_dashboard_no_changes(management_repo, db_session_factory):
    with db_session_factory() as s:
        svc = seed_service(s, "svc-nochg")
        s.commit()
        svc_id = str(svc.id)
    created = management_repo.create_dashboard(svc_id, "Dash")
    result = management_repo.update_dashboard(created["id"], {})
    assert result["status"] == "no_changes"


# ── create_widget / update_widget / delete_widget ─────────────────────────────

def test_create_widget(management_repo, db_session_factory):
    with db_session_factory() as s:
        svc = seed_service(s, "svc-w1")
        seed_visual_component(s, "Gauge", "gauge")
        s.commit()
        svc_id = str(svc.id)
    dash = management_repo.create_dashboard(svc_id, "WDash")
    widget = management_repo.create_widget(dash["id"], "gauge", title="HR Gauge")
    assert widget["title"] == "HR Gauge"
    assert widget["id"]


def test_create_widget_unknown_component_raises(management_repo, db_session_factory):
    with db_session_factory() as s:
        svc = seed_service(s, "svc-w2")
        s.commit()
        svc_id = str(svc.id)
    dash = management_repo.create_dashboard(svc_id, "WDash2")
    with pytest.raises(ValueError, match="Unknown component_key"):
        management_repo.create_widget(dash["id"], "no-such-component")


def test_update_widget(management_repo, db_session_factory):
    with db_session_factory() as s:
        svc = seed_service(s, "svc-w3")
        seed_visual_component(s, "Table", "table")
        s.commit()
        svc_id = str(svc.id)
    dash = management_repo.create_dashboard(svc_id, "WDash3")
    widget = management_repo.create_widget(dash["id"], "table", title="Original")
    updated = management_repo.update_widget(widget["id"], {"title": "Updated"})
    assert updated["title"] == "Updated"


def test_update_widget_not_found(management_repo):
    result = management_repo.update_widget(str(uuid.uuid4()), {"title": "x"})
    assert result["status"] == "not_found"


def test_delete_widget(management_repo, db_session_factory):
    with db_session_factory() as s:
        svc = seed_service(s, "svc-w4")
        seed_visual_component(s, "Scatter", "scatter")
        s.commit()
        svc_id = str(svc.id)
    dash = management_repo.create_dashboard(svc_id, "WDash4")
    widget = management_repo.create_widget(dash["id"], "scatter")
    count = management_repo.delete_widget(widget["id"])
    assert count == 1


# ── add_widget_binding ────────────────────────────────────────────────────────

def test_add_widget_binding(management_repo, db_session_factory):
    with db_session_factory() as s:
        dt = seed_data_type(s, "SCALAR")
        svc = seed_service(s, "svc-bind")
        ont = seed_ontology(s, "Canonical Ontology")
        sys_ = seed_ontology_system(s, ont.id, "LOINC", "1.0.0")
        term = Term(
            id=uuid.uuid4(), system_id=sys_.id,
            code="8867-4", display_name="Heart Rate", term_class="OBSERVABLE",
        )
        s.add(term)
        s.flush()
        seed_value_term(s, term.id, dt.id)  # SCALAR value → value_term (v2 §1 / C2)
        seed_visual_component(s, "Gauge2", "gauge2")
        s.commit()
        svc_id = str(svc.id)
    dash = management_repo.create_dashboard(svc_id, "BindDash")
    widget = management_repo.create_widget(dash["id"], "gauge2")
    result = management_repo.add_widget_binding(widget["id"], "8867-4", "LOINC")
    assert result["id"]
    assert result["widget_id"] == widget["id"]


def test_list_dashboards_serves_binding_unit(management_repo, db_session_factory):
    """list_dashboards serves the bound term's canonical unit ON THE BINDING (b.unit),
    resolved from term.attributes['unit'] — so the builder shows the unit read-only
    instead of the admin hand-typing it into display_config (v2: unit is a property of
    the observation/term, not the widget config)."""
    with db_session_factory() as s:
        dt = seed_data_type(s, "SCALAR")
        svc = seed_service(s, "svc-unit")
        ont = seed_ontology(s, "Canonical Ontology")
        sys_ = seed_ontology_system(s, ont.id, "HDT-EDES", "1.0.0")
        term = Term(
            id=uuid.uuid4(), system_id=sys_.id,
            code="HDT-EDES-PLASMA-GLUCOSE", display_name="Plasma Glucose",
            term_class="OBSERVABLE", attributes={"unit": "mmol/L"},
        )
        s.add(term)
        s.flush()
        seed_value_term(s, term.id, dt.id)
        seed_visual_component(s, "TS", "TimeSeriesPanel")
        s.commit()
        svc_id = str(svc.id)
    dash = management_repo.create_dashboard(svc_id, "UnitDash")
    widget = management_repo.create_widget(dash["id"], "TimeSeriesPanel")
    management_repo.add_widget_binding(widget["id"], "HDT-EDES-PLASMA-GLUCOSE", "HDT-EDES")

    dashboards = management_repo.list_dashboards(svc_id)
    bindings = dashboards[0]["widgets"][0]["bindings"]
    assert len(bindings) == 1
    assert bindings[0]["term_code"] == "HDT-EDES-PLASMA-GLUCOSE"
    assert bindings[0]["term_name"] == "Plasma Glucose"
    assert bindings[0]["unit"] == "mmol/L"


def test_upload_dashboard_rule_targets_structural_term(management_repo, user_repo, db_session_factory):
    """C4: a widget rule's render target is resolved to a structural_term (target_term_id),
    not a bare string; target_key carries the structural term's render_key, and
    get_service_dashboards serves that render_key as target_term_code."""
    with db_session_factory() as s:
        dt = seed_data_type(s, "BOOLEAN")
        svc = seed_service(s, "svc-rule")
        ont = seed_ontology(s, "Canonical Ontology")
        sys_ = seed_ontology_system(s, ont.id, "HDT-EDES", "1.0.0")
        # source: an observable (value) term the rule reads
        src = Term(id=uuid.uuid4(), system_id=sys_.id, code="HDT-DIAG-INSULIN-RESISTANCE",
                   display_name="IR", term_class="OBSERVABLE")
        # target: a structural term (a body region) with a render_key
        anat = Term(id=uuid.uuid4(), system_id=sys_.id, code="HDT-ANATOMY-PANCREAS",
                    display_name="Pancreas", term_class="STRUCTURAL")
        s.add_all([src, anat]); s.flush()
        seed_value_term(s, src.id, dt.id)
        s.add(StructuralTerm(term_id=anat.id, render_key="pancreas_group"))
        seed_visual_component(s, "BodyMap", "BodyMapLayer")
        s.commit()
        svc_id = str(svc.id)

    management_repo.upload_dashboard({
        "service_id": "svc-rule", "name": "BodyDash",
        "widgets": [{
            "component_key": "BodyMapLayer", "title": "Body",
            "bindings": [],
            "rules": [{
                "source_term_code": "HDT-DIAG-INSULIN-RESISTANCE", "source_term_system": "HDT-EDES",
                "target_term_code": "HDT-ANATOMY-PANCREAS",
                "condition": {"present": True}, "visual_state": {"glow": "amber"}, "priority": 1,
            }],
        }],
    })

    with db_session_factory() as s:
        rule = s.query(WidgetRule).first()
        anat = s.query(Term).filter_by(code="HDT-ANATOMY-PANCREAS").first()
        assert rule is not None
        assert rule.target_term_id == anat.id          # FK → structural_term, not a bare string
        assert rule.target_key == "pancreas_group"      # resolved render_key

    # serving path: get_service_dashboards resolves target_term_code from the structural_term
    served = user_repo.get_service_dashboards(svc_id)
    served_rules = [r for d in served for w in d["widgets"] for r in w["rules"]]
    assert len(served_rules) == 1
    # the render target is a structural_term: served as its term code + its render_key (SVG group id)
    assert served_rules[0]["target_term_code"] == "HDT-ANATOMY-PANCREAS"
    assert served_rules[0]["target_render_key"] == "pancreas_group"
    assert served_rules[0]["source_term_code"] == "HDT-DIAG-INSULIN-RESISTANCE"
