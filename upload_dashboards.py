#!/usr/bin/env python3
"""Upload dashboard definitions (widgets + bindings) to the Management API.

Usage:
    python3 upload_dashboards.py <mgmt_api_url> <dashboard.json> [dashboard2.json ...]

Each JSON file has the shape:
    {
      "service_id": "<slug>",
      "name": "<dashboard name>",
      "description": "<optional>",
      "widgets": [
        {
          "title": "...", "component_key": "...",
          "layout_config": {...}, "display_config": {...},
          "bindings": [{"term_code": "...", "term_system": "..."}, ...]
        }
      ]
    }

Idempotent: skips dashboard creation if a dashboard with the same name already
exists for the service. Bindings use ON CONFLICT DO NOTHING server-side.
"""

import json
import sys
import urllib.request
import urllib.error


def _request(method, url, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json"} if data else {},
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return json.loads(resp.read()), None
    except urllib.error.HTTPError as e:
        return json.loads(e.read() or b"{}"), e.code


def upload_dashboard(base_url, definition_file):
    with open(definition_file, encoding="utf-8") as f:
        defn = json.load(f)

    slug = defn["service_id"]
    print(f"\nUploading dashboard for service: {slug}")

    # ── 1. Look up service UUID ────────────────────────────────────────────────
    resp, err = _request("GET", f"{base_url}/services")
    if err:
        print(f"  [ERR] GET /services failed: {err}")
        return
    services = resp.get("services", [])
    service_uuid = next((s["id"] for s in services if s.get("service_id") == slug), None)
    if not service_uuid:
        print(f"  [WARN] Service '{slug}' not found in DB — skipping")
        print(f"         Known services: {[s.get('service_id') for s in services]}")
        return

    # ── 2. Check for existing dashboard (idempotency) ─────────────────────────
    resp, _ = _request("GET", f"{base_url}/service/{service_uuid}/dashboards")
    existing = resp.get("dashboards", [])
    if any(d.get("name") == defn["name"] for d in existing):
        print(f"  [SKIP] Dashboard '{defn['name']}' already exists")
        return

    # ── 3. Create dashboard ───────────────────────────────────────────────────
    resp, err = _request("POST", f"{base_url}/dashboard", {
        "service_id": service_uuid,
        "name": defn["name"],
        "description": defn.get("description", ""),
    })
    if err or "error" in resp:
        print(f"  [ERR] Create dashboard: {resp}")
        return
    dash_id = resp.get("dashboard", {}).get("id", "")
    if not dash_id:
        print(f"  [ERR] No dashboard id in response: {resp}")
        return
    print(f"  [OK]  Dashboard '{defn['name']}' created ({dash_id[:8]}…)")

    # ── 4. Create widgets + bindings ──────────────────────────────────────────
    for widget in defn.get("widgets", []):
        w_resp, w_err = _request("POST", f"{base_url}/dashboard/{dash_id}/widget", {
            "component_key": widget["component_key"],
            "title": widget.get("title", ""),
            "layout_config": widget.get("layout_config"),
            "display_config": widget.get("display_config"),
        })
        if w_err or "error" in w_resp:
            print(f"  [WARN] Widget '{widget.get('title')}' failed: {w_resp}")
            continue
        widget_id = w_resp.get("widget", {}).get("id", "")
        if not widget_id:
            print(f"  [WARN] No widget id: {w_resp}")
            continue

        failed_bindings = []
        for binding in widget.get("bindings", []):
            b_resp, b_err = _request("POST", f"{base_url}/widget/{widget_id}/binding", {
                "term_code": binding["term_code"],
                "term_system": binding["term_system"],
            })
            if b_err and b_err not in (200, 201):
                failed_bindings.append(f"{binding['term_code']}({b_err})")
            elif "error" in b_resp and b_resp.get("status") != "already_exists":
                failed_bindings.append(f"{binding['term_code']}: {str(b_resp)[:60]}")

        status = f"  [OK]  Widget '{widget.get('title')}'"
        if failed_bindings:
            status += f" — binding warnings: {', '.join(failed_bindings)}"
        print(status)


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)

    base_url = sys.argv[1].rstrip("/")
    dashboard_files = sys.argv[2:]

    ok = 0
    for f in dashboard_files:
        try:
            upload_dashboard(base_url, f)
            ok += 1
        except Exception as exc:
            print(f"  [ERR] {f}: {exc}")

    print(f"\nDone: {ok}/{len(dashboard_files)} dashboard files processed.")


if __name__ == "__main__":
    main()
