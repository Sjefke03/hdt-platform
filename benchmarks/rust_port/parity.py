#!/usr/bin/env python3
"""Drive every endpoint of a running stack and record normalised responses + final DB rows.

    python stack.py up python && python parity.py record python.json
    python stack.py up rust   && python parity.py record rust.json
    python parity.py diff python.json rust.json

UUIDs, wall-clock timestamps and durations are masked; everything else must match exactly.
"""
import json
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone

from seed import MGMT, USER, call, seed

UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
NOW = re.compile(datetime.now(timezone.utc).strftime("%Y-%m-%d") + r"[T ]\d\d:\d\d:\d\d(\.\d+)?(\+00(:00)?)?")
DURATION = re.compile(r"(_ms|_s|avg|min|max|p\d\d)$")
MASK = {"correlation_id", "run_id", "client_run_id", "elapsed_ms", "execution_ms", "stage_timings"}
LATENCY = {"latency_ms", "queue_wait_ms", "avg_ms", "total_ms", "min_ms", "max_ms", "age_s",
           "ingress_latency_ms", "step_queue_wait_ms", "step_total_ms"}
out = {}


def norm(v, key=None):
    if key in MASK or key in LATENCY:
        return None if v is None else "<masked>"
    if key in ("error_log", "error_msg") and v and "px:1" in v:
        return "<image not found>" if "not found" in v.lower() else v  # Docker client's own wording
    if isinstance(v, dict):
        if len(v) > 1 and all(UUID.fullmatch(str(k)) for k in v):  # keyed by run id: order is chance
            return {"<uuid>": unordered([norm(x) for x in v.values()])}
        return {UUID.sub("<uuid>", str(k)): norm(x, k) for k, x in v.items()}
    if isinstance(v, list):
        return [norm(x) for x in v]
    if isinstance(v, str):
        return NOW.sub("<now>", UUID.sub("<uuid>", v))
    return v


def unordered(v):
    """Rows ordered by a random UUID (dashboard widgets, bindings) have no stable order."""
    if isinstance(v, dict):
        return {k: unordered(x) for k, x in v.items()}
    if isinstance(v, list):
        return sorted((unordered(x) for x in v), key=lambda x: json.dumps(x, sort_keys=True))
    return v


def rec(name, result, any_order=False):
    n = norm(list(result))
    out[name] = unordered(n) if any_order else n
    return result


def settle(expect=0, timeout=40):
    """Wait until every workflow has finished and its results have been stored."""
    end, calm = time.time() + timeout, 0
    while time.time() < end:
        n = int(sql("SELECT (SELECT count(*) FROM service_request WHERE status='RUNNING') + "
                    "(SELECT count(*) FROM workflow_execution WHERE status='RUNNING')"))
        total = int(sql("SELECT count(*) FROM service_request"))
        calm = calm + 1 if n == 0 and total >= expect else 0
        if calm >= 4:
            return total
        time.sleep(0.25)
    raise SystemExit("workflows did not settle")


def sql(q):
    return subprocess.run(["docker", "exec", "-i", "hdt_db", "psql", "-U", "platform", "-d", "platform",
                           "-qAt"], input=q, text=True, check=True, capture_output=True).stdout.strip()


def g(name, base, path, **kw):
    return rec(name, call("GET", base + path), **kw)


def p(name, base, path, body, method="POST", **kw):
    return rec(name, call(method, base + path, body), **kw)


def record(path):
    seed(rec)
    svc = {s["name"]: s["id"] for s in call("GET", MGMT + "/services")[1]["services"]}
    u = "user-001"
    # ── management plane reads
    for n in ("/health", "/services", "/visual-components", "/terms", "/terms?system=LOINC", "/stats",
              "/executable/list", "/service/list", "/executable/registry-status", "/ontology", "/ontology/systems",
              "/executable-runs", "/executable-run-stats", "/vvuq/cohort/terms",
              "/vvuq/cohort/leaderboard?term=14749-6", "/vvuq/cohort/patient?term=14749-6&user_id=user-001",
              "/service/%s/terms" % svc["edes-cgm"], "/service/not-a-uuid/dashboards", "/nope"):
        g("m0 " + UUID.sub("<uuid>", n), MGMT, n, any_order=True)
    g("m0 graph", MGMT, "/ontology/graph", any_order=True)
    for s in ("edes-cgm", "cardiorespiratory-assessment", "demo-caffeine"):
        g(f"m0 dash {s}", MGMT, f"/service/{svc.get(s, 'x')}/dashboards", any_order=True)
        g(f"u0 dash {s}", USER, f"/service/{svc.get(s, 'x')}/dashboards", any_order=True)
        g(f"u0 terms {s}", USER, f"/service/{svc.get(s, 'x')}/terms", any_order=True)
        if s not in svc:
            out[f"u0 terms {s}"] = [out[f"u0 terms {s}"][0]]        # driver-specific text
    systems = call("GET", MGMT + "/ontology/systems")[1]["data"]
    sid = next(s["id"] for s in systems if s["term_count"] > 5)
    for q in ("", "?limit=3&offset=2", "?search=gluc", "?search=%25", "?limit=x"):
        g(f"m0 systerms{q}", MGMT, f"/ontology/system/{sid}/terms{q}")
    terms = call("GET", MGMT + f"/ontology/version/{sid}/terms")[1]["data"]
    g("m0 version terms", MGMT, f"/ontology/version/{sid}/terms")
    g("m0 relations", MGMT, f"/ontology/term/{terms[0]['id']}/relations", any_order=True)
    glu = next(t["id"] for t in call("GET", MGMT + "/terms")[1]["terms"] if t["code"] == "14749-6")
    g("m0 relations glucose", MGMT, f"/ontology/term/{glu}/relations", any_order=True)
    g("m0 relations bad", MGMT, "/ontology/term/zzz/relations")
    # ── management plane writes + error paths
    _, o = p("m1 ontology", MGMT, "/ontology", {"payload": {"name": "Parity"}})
    oid = o["data"]["id"]
    _, v = p("m1 version", MGMT, f"/ontology/{oid}/versions", {"payload": {"version_tag": "P-1"}})
    vid = v["data"]["id"]
    g("m1 versions", MGMT, f"/ontology/{oid}/versions")
    for dt in ("SCALAR", "INPUT", "nonsense"):
        p(f"m1 term {dt}", MGMT, f"/ontology/version/{vid}/terms", {"payload": {"code": f"P-{dt}", "data_type": dt}})
    p("m1 term dup", MGMT, f"/ontology/version/{vid}/terms", {"payload": {"code": "P-SCALAR", "data_type": "SCALAR"}})
    out["m1 term dup"] = ["error" in str(out["m1 term dup"])]      # driver-specific text
    g("m1 version terms", MGMT, f"/ontology/version/{vid}/terms")
    p("m1 onto up bad", MGMT, "/ontology/upload", {"ontology": {"ontology_id": "x"}})
    out["m1 onto up bad"] = [out["m1 onto up bad"][0]]
    p("m1 onto rel", MGMT, "/ontology/upload", {"ontology": {
        "ontology_id": "PX", "version_tag": "PX-1", "description": "d",
        "terms": [{"type": "INPUT", "ontology_term_code": "PX-A", "name": "A", "description": "a", "unit": "mg",
                   "data_type": "SCALAR", "attributes": {"default": 2, "scale": 1.5}},
                  {"type": "PANEL", "ontology_term_code": "PX-P", "name": "P", "description": "p",
                   "attributes": {"completeness": {"required_members": [{"code": "PX-A", "min_points": 2}]}}}],
        "relations": [{"source_code": "PX-A", "target_code": "PX-P", "type": "PART_OF"},
                      {"source_code": "PX-A", "target_code": "ghost", "type": "PART_OF"},
                      {"source_code": "PX-A", "target_code": "14749-6", "target_system": "LOINC", "type": "SAME_AS"}]}})
    p("m1 exe bad", MGMT, "/executable/upload", {"manifest": {"executable_id": "x"}})
    out["m1 exe bad"] = [out["m1 exe bad"][0]]
    base = {"executable_id": "px", "name": "PX", "version": "1", "description": "d", "image_uri": "r:5000/px:1",
            "ontology_version_tag": "nope", "definitions": []}
    p("m1 exe no onto", MGMT, "/executable/upload", {"manifest": base})
    base["ontology_version_tag"] = "PX-1"
    p("m1 exe bad term", MGMT, "/executable/upload", {"manifest": {**base, "definitions": [
        {"type": "INPUT", "ontology_term_code": "ghost", "name": "g", "description": ""}]}})
    p("m1 exe ok", MGMT, "/executable/upload", {"manifest": {**base, "definitions": [
        {"type": "INPUT", "ontology_term_code": "PX-A", "name": "a", "description": "", "required": False}],
        "env_vars": {"A": "1"}, "execution_command": ["x", "y"]}})
    time.sleep(1)
    svcman = {"service_id": "px-svc", "name": "PX", "version": "1.0.0", "workflow_definition": {
        "inputs": {"a": {"ontologyTermCode": "PX-A", "trigger": True},
                   "g": {"ontologyTermCode": "ghost", "trigger": True}},
        "outputs": {"o": {"ontologyTermCode": "PX-A", "outputSource": "s/a",
                          "notification": {"condition_type": "threshold_gt", "threshold": 1, "message": "hi"}}},
        "steps": {"s": {"run": "px:1", "in": {"PX-A": "a"}, "out": ["a"]},
                  "t": {"run": "ghost:1", "in": {}, "out": []}}}}
    p("m1 svc ok", MGMT, "/service/upload", {"service_manifest": svcman})
    p("m1 svc dup", MGMT, "/service/upload", {"service_manifest": svcman})
    svcman["version"] = "1.1.0"
    svcman["workflow_definition"]["outputs"] = {}
    p("m1 svc bump", MGMT, "/service/upload", {"service_manifest": svcman})
    p("m1 svc bad", MGMT, "/service/upload", {"service_manifest": {}})
    out["m1 svc bad"] = [out["m1 svc bad"][0]]
    _, d = p("m1 dash", MGMT, "/dashboard", {"service_id": "px-svc", "name": "D"})
    did = d["dashboard"]["id"]
    p("m1 dash ghost", MGMT, "/dashboard", {"service_id": "ghost", "name": "D"})
    p("m1 dash invalid", MGMT, "/dashboard", {"name": 3})
    out["m1 dash invalid"] = [out["m1 dash invalid"][0]]
    p("m1 dash put", MGMT, f"/dashboard/{did}", {"description": "new"}, "PUT")
    p("m1 dash put none", MGMT, f"/dashboard/{did}", {}, "PUT")
    p("m1 dash put 404", MGMT, f"/dashboard/{oid}", {"name": "q"}, "PUT")
    _, w = p("m1 widget", MGMT, f"/dashboard/{did}/widget", {"component_key": "ScalarPanel", "title": "T",
                                                             "layout_config": {"w": 1.0, "h": 2}})
    wid = w["widget"]["id"]
    p("m1 widget bad", MGMT, f"/dashboard/{did}/widget", {"component_key": "Nope"})
    p("m1 widget put", MGMT, f"/widget/{wid}", {"display_config": {"z": [1, 2.5]}}, "PUT")
    p("m1 bind", MGMT, f"/widget/{wid}/binding", {"term_code": "PX-A", "term_system": "PX"})
    p("m1 bind ghost", MGMT, f"/widget/{wid}/binding", {"term_code": "ghost", "term_system": "PX"})
    g("m1 dashboards", MGMT, f"/service/{call('GET', MGMT + '/services')[1]['services'] and next(s['id'] for s in call('GET', MGMT + '/services')[1]['services'] if s['name'] == 'px-svc')}/dashboards")
    p("m1 widget del", MGMT, f"/widget/{wid}", None, "DELETE")
    p("m1 widget del2", MGMT, f"/widget/{wid}", None, "DELETE")
    p("m1 dash upload dup", MGMT, "/dashboard/upload", {"dashboard": {"service_id": "px-svc", "name": "D"}})
    p("m1 dash upload bad", MGMT, "/dashboard/upload", {"dashboard": {"service_id": "ghost", "name": "D"}})
    for q in ("/api/request", "/orchestrator/request", "/executable/request"):
        p("m1 " + q, MGMT, q, {})

    # ── user plane: profile, enrolment, error paths
    g("u1 users empty", USER, "/users")
    g("u1 profile 404", USER, f"/user/profile?user_id={u}")
    p("u1 profile", USER, "/user/profile", {"user_id": u, "display_name": "Ann", "date_of_birth": "1980-02-03"})
    p("u1 profile again", USER, "/user/profile", {"user_id": u, "display_name": "Bob"})
    p("u1 profile bad dob", USER, "/user/profile", {"user_id": "bad", "date_of_birth": "soon"})
    out["u1 profile bad dob"] = ["error" in str(out["u1 profile bad dob"])]
    p("u1 profile put", USER, "/user/profile", {"user_id": u, "biological_sex": "F"}, "PUT")
    p("u1 profile put none", USER, "/user/profile", {"user_id": u}, "PUT")
    g("u1 profile get", USER, f"/user/profile?user_id={u}")
    for s in ("cardiorespiratory-assessment", "edes-cgm", "edes-ogtt3", "edes-ogtt4", "baseline", "flat-baseline",
              "edes-cgm-prediction", "demo-caffeine", "px-svc", "ghost"):
        p(f"u1 enroll {s}", USER, "/user/enroll", {"user_id": u, "service_id": s})
    p("u1 enroll 422", USER, "/user/enroll", {"user_id": u})
    p("u1 enroll nojson", USER, "/user/enroll", None)
    g("u1 enrollments", USER, f"/user/enrollments?user_id={u}")
    p("u1 unenroll", USER, f"/user/enrollment?user_id={u}&service_id=px-svc", None, "DELETE")
    p("u1 unenroll2", USER, f"/user/enrollment?user_id={u}&service_id=px-svc", None, "DELETE")
    g("u1 executables", USER, "/executables", any_order=True)
    g("u1 services", USER, "/services")
    g("u1 notifiables", USER, f"/user/notifiables?user_id={u}", any_order=True)
    _, n = g("u1 notifiables cardio", USER, f"/user/notifiables?user_id={u}&service_id=cardiorespiratory-assessment")
    p("u1 notif bad", USER, "/user/notifiable", {"user_id": u, "notifiable_id": "x", "enabled": False}, "PUT")
    p("u1 notif off", USER, "/user/notifiable", {"user_id": u, "notifiable_id": n["notifiables"][0]["id"], "enabled": False}, "PUT")
    p("u1 notif on", USER, "/user/notifiable", {"user_id": u, "notifiable_id": n["notifiables"][0]["id"], "enabled": True}, "PUT")

    # ── telemetry
    p("u2 weight", USER, "/user/data", {"user_id": u, "loinc_code": "29463-7", "entries": [{"value": 82.0, "recorded_at": "2026-06-15T08:00:00Z"}]})
    p("u2 data unknown", USER, "/user/data", {"user_id": u, "loinc_code": "ghost", "entries": [{"value": 1}]})
    p("u2 data structural", USER, "/user/data", {"user_id": u, "loinc_code": "113076002", "entries": [{"value": 1}]})
    p("u2 data nonnum", USER, "/user/data", {"user_id": u, "loinc_code": "29463-7", "entries": [{"value": "abc"}]})
    p("u2 data missing", USER, "/user/data", {"user_id": u, "loinc_code": "29463-7", "entries": [{}]})
    p("u2 data badts", USER, "/user/data", {"user_id": u, "loinc_code": "29463-7", "entries": [{"value": 1, "recorded_at": "soon"}]})
    p("u2 data empty", USER, "/user/data", {"user_id": u, "loinc_code": "29463-7", "entries": []})
    p("u2 breathing", USER, "/user/data", {"user_id": u, "loinc_code": "9279-1", "unit": "wrong", "entries": [
        {"value": "15", "recorded_at": "2026-06-15 08:00:00", "metadata": {"src": "watch"}}]})
    g("u2 data", USER, f"/user/data?user_id={u}")
    g("u2 data code", USER, f"/user/data/29463-7?user_id={u}&limit=1")
    # heart rate → SINGLE_TERM trigger → 4-step conditional workflow → nudge
    p("u2 heart", USER, "/user/data", {"user_id": u, "loinc_code": "8867-4", "entries": [{"value": 72, "recorded_at": "2026-06-15T08:00:00+02:00"}]})
    # …which today is skipped: the intermediate SpO2 (59408-5) counts as a required input.
    # (Supplying it crashes the Python orchestrator; see resilience.py.)
    g("u2 nudges", USER, f"/user/nudges?user_id={u}")
    g("u2 runs", USER, f"/user/runs?user_id={u}")

    # ── calibration panels
    ogtt = [{"loinc_code": "14749-6", "t_min": t, "value": x} for t, x in ((0, 5.4), (30, 8.6), (60, 8.5), (120, 6.6))] + \
           [{"loinc_code": "20448-7", "t_min": t, "value": x} for t, x in ((0, 7.9), (30, 64.8), (60, 79.6), (120, 68.7))]
    grp = {"user_id": u, "panel_term_code": "113076002", "group_type": "OGTT"}
    p("u3 ogtt incomplete", USER, "/user/observation-group", {**grp, "members": ogtt[:2]})
    p("u3 panel unknown", USER, "/user/observation-group", {**grp, "panel_term_code": "ghost", "members": ogtt})
    p("u3 panel norule", USER, "/user/observation-group", {**grp, "panel_term_code": "29463-7", "members": ogtt})
    p("u3 ogtt", USER, "/user/observation-group", {**grp, "members": ogtt})
    out["u3 ogtt"][1]["trigger_model"] = "<one of the four>"        # Python lists them in no fixed order
    settle(3)
    p("u3 cgm panel", USER, "/user/observation-group", {"user_id": u, "panel_term_code": "HDT-LAB-CGM-PANEL",
      "group_type": "CGM_SESSION", "members": [{"loinc_code": "14749-6", "t_min": 30 * i, "value": x,
                                                "recorded_at": f"2026-06-14T{10 + i // 2:02d}:{30 * (i % 2):02d}:00Z"}
                                               for i, x in enumerate((5.4, 7.2, 8.1, 7.6, 6.8, 6.0, 5.6))] +
      [{"loinc_code": "HDT-EDES-MEAL-DOSE", "t_min": 0, "value": 75}]})
    settle(4)
    g("u3 latest group", USER, f"/user/observation-group/latest?user_id={u}")
    g("u3 latest none", USER, "/user/observation-group/latest?user_id=nobody")
    for s in ("edes-cgm", "edes-ogtt3", "baseline", "flat-baseline", "ghost"):
        g(f"u3 params {s}", USER, f"/user/params?user_id={u}&executable_id={s}")

    # ── a measured day: CGM + insulin + meals → predictors → tournament
    from math import exp
    day = datetime(2026, 6, 16, tzinfo=timezone.utc)
    meals = ((450, 45.0), (750, 75.0), (1110, 95.0))
    val = lambda t, b, a: round(b + sum(a * g_ / 75 * ((t - c) / 45) * exp(1 - (t - c) / 45) for c, g_ in meals if t >= c), 2)
    for h in range(0, 24, 4):
        s = [{"ts": (day + timedelta(minutes=t)).isoformat(), "value": val(t, 5.2, 3.0)} for t in range(h * 60, h * 60 + 240, 15)]
        p(f"u4 cgm {h}", USER, "/user/cgm-batch", {"user_id": u, "samples": s})
        settle()
        p(f"u4 insulin {h}", USER, "/user/data", {"user_id": u, "loinc_code": "20448-7", "entries": [
            {"value": val(t, 8.0, 45.0), "recorded_at": (day + timedelta(minutes=t)).isoformat()} for t in range(h * 60, h * 60 + 240, 30)]})
        for c, dose in meals:
            if h * 60 <= c < h * 60 + 240:
                p(f"u4 meal {c}", USER, "/user/data", {"user_id": u, "loinc_code": "HDT-EDES-MEAL-DOSE", "entries": [
                    {"value": dose, "recorded_at": (day + timedelta(minutes=c)).isoformat()}]})
                settle()
    p("u4 foodlog", USER, "/user/foodlog", {"user_id": u, "name": "apple", "grams": 20, "meal_type": "snack",
                                            "meal_time": "2026-06-17T09:00:00Z", "dose_term_code": "HDT-EDES-MEAL-DOSE"})
    settle()
    p("u4 foodlog plain", USER, "/user/foodlog", {"user_id": u, "name": "tea", "grams": 1})
    p("u4 cgm empty", USER, "/user/cgm-batch", {"user_id": u, "samples": []})
    p("u4 cgm bad", USER, "/user/cgm-batch", {"user_id": u, "samples": [{"ts": "2026-06-16T00:00:00Z"}]})
    g("u4 foodlogs", USER, f"/user/foodlogs?user_id={u}")
    g("u4 terms", USER, f"/user/prediction-terms?user_id={u}")
    for q in ("", "&term=14749-6", "&term=20448-7", "&term=ghost"):
        g(f"u4 tournament{q}", USER, f"/user/prediction-tournament?user_id={u}{q}")
    for m in ("edes-cgm", "edes-ogtt3", "baseline", "flat-baseline", "ghost"):
        g(f"u4 overlay {m}", USER, f"/user/prediction-vs-measured?user_id={u}&term=14749-6&method={m}")
        g(f"u4 overlay day {m}", USER, f"/user/prediction-vs-measured?user_id={u}&term=14749-6&method={m}&day=2026-06-16&mode=excursion")
    g("u4 overlay insulin", USER, f"/user/prediction-vs-measured?user_id={u}&term=20448-7&method=edes-ogtt4&day=2026-06-16")

    # ── manual what-if runs, including no-op, failure and unknown service
    for name, svc_id, inputs in (
            ("cardio light", "cardiorespiratory-assessment", {"patient_weight": 60.0, "breathing_rate": 15.0, "heart_rate": 72.0}),
            ("cardio codes", "cardiorespiratory-assessment", {"29463-7": {"value": 1}, "patient_weight": 90}),
            ("cardio bad", "cardiorespiratory-assessment", {"patient_weight": 82.0, "breathing_rate": None, "heart_rate": "zz"}),
            ("caffeine", "demo-caffeine", {"dose": 80}),
            ("cgm noop", "edes-ogtt3-prediction", {"pretrained_params": None}),
            ("flat what-if", "flat-baseline", {"meal_sequence": {"meals": [{"clock_min": 0, "dose": 30}], "now_min": 100}}),
            ("missing image", "px-svc", {"a": 1}),
            ("ghost", "ghost", {})):
        _, r = p(f"u5 run {name}", USER, "/executable/run", {"executable_id": svc_id, "user_id": u, "inputs": inputs})
        found = None
        for _ in range(200):
            for x in call("GET", USER + "/responses")[1]:
                if (x["payload"] or {}).get("correlation_id") == r["run_id"]:
                    found = x
            if found:
                break
            time.sleep(0.1)
        rec(f"u5 result {name}", [found])
        if name == "missing image":
            out[f"u5 result {name}"] = [found["payload"]["status"], found["payload"]["outputs"]]
        settle()
    p("u5 run 422", USER, "/executable/run", {"executable_id": "x"})
    _, runs = g("u5 runs", USER, f"/user/runs?user_id={u}", any_order=True)
    out["u5 runs newest first"] = [r["run_at"] for r in runs["runs"]] == sorted((r["run_at"] for r in runs["runs"]), reverse=True)
    rid = next(r["run_id"] for r in reversed(runs["runs"]) if r["executable_id"] == "edes-ogtt3")
    g("u5 run by id", USER, f"/user/runs/{rid}?user_id={u}")
    g("u5 run bad id", USER, f"/user/runs/xx?user_id={u}")
    g("u5 run other user", USER, f"/user/runs/{rid}?user_id=nobody")
    p("u5 delete bad", USER, "/user/data", {"user_id": u, "loinc_code": "9279-1", "before_ts": "2020-01-01"}, "DELETE")
    p("u5 delete", USER, "/user/data", {"user_id": u, "loinc_code": "9279-1"}, "DELETE")
    p("u5 delete none", USER, "/user/data", {"user_id": "nobody"}, "DELETE")
    g("u5 nudges", USER, f"/user/nudges?user_id={u}", any_order=True)
    g("u5 users", USER, "/users")

    # ── management plane after the runs
    for n in ("/stats", "/executable-run-stats", "/system-performance", "/vvuq/cohort/terms", "/vvuq/cohort/leaderboard?term=14749-6",
              "/vvuq/cohort/leaderboard?term=20448-7", "/vvuq/cohort/patient?term=14749-6&user_id=user-001", "/executable-runs"):
        g("m9 " + n, MGMT, n, any_order=True)

    # ── final database contents, table by table
    tables = sql("SELECT table_name FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE' ORDER BY 1").split()
    for t in tables:
        rows = [json.loads(x) for x in sql(f"SELECT row_to_json(t) FROM {t} t").splitlines()]
        out["db " + t] = sorted((norm(r) for r in rows), key=lambda r: json.dumps(r, sort_keys=True))
    json.dump(out, open(path, "w"), indent=1, sort_keys=True)
    print(f"{len(out)} records, {sum(len(v) for k, v in out.items() if k.startswith('db '))} db rows")


def diff(a, b):
    a, b = json.load(open(a)), json.load(open(b))
    bad = 0

    def walk(x, y, at):
        if type(x) is type(y) and isinstance(x, dict):
            for k in sorted(set(x) | set(y)):
                if k not in x or k not in y:
                    yield at + "." + k, x.get(k, "<absent>"), y.get(k, "<absent>")
                else:
                    yield from walk(x[k], y[k], at + "." + k)
        elif type(x) is type(y) and isinstance(x, list) and len(x) == len(y):
            for i, (p_, q) in enumerate(zip(x, y)):
                yield from walk(p_, q, f"{at}[{i}]")
        elif x != y or type(x) is not type(y):
            yield at, x, y

    for k in sorted(set(a) | set(b)):
        ds = list(walk(a.get(k, "<absent>"), b.get(k, "<absent>"), ""))
        if ds:
            bad += 1
            print(f"✗ {k}: {len(ds)} difference(s)")
            for at, x, y in ds[:4]:
                print(f"    {at}\n      A {json.dumps(x)[:300]}\n      B {json.dumps(y)[:300]}")
    print(f"{len(a) - bad}/{len(a)} records identical")
    return bad


if __name__ == "__main__":
    if sys.argv[1] == "record":
        record(sys.argv[2])
    else:
        sys.exit(1 if diff(sys.argv[2], sys.argv[3]) else 0)
