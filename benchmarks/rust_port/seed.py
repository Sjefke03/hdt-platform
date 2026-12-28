#!/usr/bin/env python3
"""Upload the repository's ontologies, manifests and dashboards (start_demo.sh phases 6-8)."""
import base64
import json
import pathlib
import time
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
MGMT, USER = "http://localhost:18001", "http://localhost:18000"
S = ROOT / "services"
ONTOLOGIES = [ROOT / f"ontologies/foundation/{n}_ontology.json"
              for n in ("ucum", "qudt", "saref", "sosa", "loinc", "snomed")] + \
             [ROOT / f"ontologies/domain/{n}_ontology.json"
              for n in ("edes", "cardio", "baseline", "anatomy")] + [ROOT / "demo/demo_ontology.json"]
EXECUTABLES = [S / f"test_service/{d}/manifest.json"
               for d in ("input_validator", "lung_model", "blood_model", "heavy_respiratory_model")] + \
              sorted((S / "edes_service").glob("edes-*/manifest.json")) + \
              sorted((S / "edes_service/sbml").glob("edes-*-predictor-sbml/manifest.json")) + \
              [S / f"baseline_service/{d}/manifest.json" for d in ("baseline-estimator", "baseline-cumulative")] + \
              [S / "flat_baseline_service/flat-cumulative/manifest.json", ROOT / "demo/demo-caffeine/manifest.json"]
SERVICES = [S / "test_service/workflow/service_manifest.json"] + \
           [S / f"edes_service/workflow/service_manifest_{n}.json"
            for n in ("cgm", "ogtt3", "ogtt4", "cgm_prediction", "ogtt3_prediction", "ogtt4_prediction")] + \
           [S / "baseline_service/workflow/service_manifest_baseline.json",
            S / "flat_baseline_service/workflow/service_manifest_flat.json",
            ROOT / "demo/service_manifest_demo.json"]
DASHBOARDS = sorted((S / "edes_service/workflow").glob("dashboard_*.json")) + \
             [S / "test_service/workflow/dashboard.json", ROOT / "demo/dashboard_demo.json"]


def call(method, url, body=None, timeout=60):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw.decode(errors="replace")


def load(path):
    """A file to upload. The API takes an SBML document itself, not a path to it."""
    body = json.loads(path.read_text())
    sbml = (body.get("executable") or {}).get("sbml") or {}
    if "document_path" in sbml:
        document = (path.parent / sbml.pop("document_path")).read_bytes().replace(b"\r\n", b"\n")
        sbml["document_base64"] = base64.b64encode(document).decode()
    return body


def seed(record=lambda name, result: None):
    for files, path, key in ((ONTOLOGIES, "/ontology/upload", "ontology"),
                             (EXECUTABLES, "/executable/upload", "manifest"),
                             (SERVICES, "/service/upload", "service_manifest"),
                             (DASHBOARDS, "/dashboard/upload", "dashboard")):
        for f in files:
            status, body = call("POST", MGMT + path, {key: load(f)})
            record(f"upload {f.relative_to(ROOT)}", (status, body))
            if status >= 300:
                print("WARN", f, status, str(body)[:200])
        if key == "manifest":   # executable uploads are asynchronous
            want = {json.loads(f.read_text())["executable_id"] for f in files}
            for _ in range(100):
                _, r = call("GET", MGMT + "/executable/list")
                if want <= {e["executable_id"] for e in r.get("executables") or []}:
                    break
                time.sleep(0.2)


if __name__ == "__main__":
    t = time.time()
    seed()
    print(f"seeded in {time.time() - t:.2f}s")
