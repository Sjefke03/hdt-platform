"""Consistency checks the test suite does not cover.

1. Every queue in shared/registry.yaml names a schema that exists in SCHEMA_MAP,
   and every SCHEMA_MAP key equals its class __name__ (a mismatch makes
   BaseService._schema_for() return None and validation silently skips).
2. Every service's SERVICE_NAME constant is a key in registry.yaml services:
   (a mismatch raises RegistryViolation only at container startup).

Run: python tools/check_registry_schema.py   (from code/)
Exit 0 = consistent.
"""
import re
import sys
from pathlib import Path

import yaml

CODE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE))

from shared import schemas  # noqa: E402

def main() -> int:
    reg = yaml.safe_load((CODE / "shared" / "registry.yaml").read_text())
    errors = []

    schema_map = schemas.SCHEMA_MAP
    for key, cls in schema_map.items():
        if key != cls.__name__:
            errors.append(f"SCHEMA_MAP key {key!r} != class name {cls.__name__!r}")

    for queue, spec in reg["queues"].items():
        name = spec.get("schema")
        if name not in schema_map:
            errors.append(f"queue {queue!r} names schema {name!r} not in SCHEMA_MAP")

    service_keys = set(reg["services"].keys())
    for svc_py in sorted(CODE.glob("*/service.py")):
        text = svc_py.read_text(encoding="utf-8", errors="replace")
        m = re.search(r'SERVICE_NAME\s*=\s*["\']([^"\']+)["\']', text)
        if m and m.group(1) not in service_keys:
            errors.append(
                f"{svc_py.parent.name}: SERVICE_NAME {m.group(1)!r} not in registry services keys"
            )

    declared = {q for spec in reg["services"].values()
                for q in (spec.get("produces") or []) + (spec.get("consumes") or [])}
    unknown = declared - set(reg["queues"])
    for q in sorted(unknown):
        errors.append(f"services section declares unknown queue {q!r}")

    for e in errors:
        print("FAIL:", e)
    print("OK: registry/schema/service-name consistency" if not errors
          else f"{len(errors)} consistency error(s)")
    return 1 if errors else 0

if __name__ == "__main__":
    raise SystemExit(main())
