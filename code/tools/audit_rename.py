"""Audit for the model->executable rename.

Two jobs:
  --baseline   write deny-list token counts to tools/rename_baseline.json
  (default)    1) deny-list counts must equal the baseline (sweep corrupted nothing)
               2) old-name tokens must be gone outside the allowlist

Scanned trees: code/ (minus node_modules, __pycache__, .venv), benchmarks/,
root scripts, services manifests. Path-protected trees are never scanned for
old tokens: database/migrations (a single consolidated baseline; frozen),
documentation/ (own phase), ontologies/, benchmarks/results, .claude, .git.

Run from code/: python tools/audit_rename.py [--baseline]
"""
import json
import re
import sys
from pathlib import Path

CODE = Path(__file__).resolve().parents[1]
ROOT = CODE.parent
BASELINE = Path(__file__).with_name("rename_baseline.json")

# Tokens the sweep must NEVER change (counted, compared against baseline).
DENY = [
    "model_config", "model_validator", "model_dump", "protected_namespaces",
    "BaseModel", "MODEL_BUNDLE", "model-agnostic",
    "lung-function-model", "blood-analysis-model", "heavy-respiratory-model",
    "params_model", "--params-model",
]

# Old-name tokens that must be zero after the sweep (word-ish matches).
OLD = [
    r"model_manager", r"model_runners", r"model_runner\b", r"model_registry",
    r"ModelManifest", r"ModelDefinitionEntry", r"ModelRunBody", r"ModelUploadBody",
    r"ModelOrchestrator", r"ModelRunner", r"ManagementModel", r"UserModel(?!s)",
    r"ModelModels", r"DtModel", r"ServiceModel", r"ModelRun\b", r"ModelRepository",
    r"ModelManagement", r"ModelRuns", r"ModelOutputVisualizer", r"ModelRunPanel",
    r"\bdt_model", r"\bmodel_run\b", r"model_run_id", r"source_model_run_id",
    r"model_run_result", r"model_run_stats", r"query_model_runs",
    r"management\.model\.", r"user\.model\.", r"model\.models\.",
    r"model\.orchestrator\.", r"model\.runner\.",
    r"MODEL_REGISTRY_HOST", r"MODEL_TAG", r"MODEL_CODE_PATH",
    r"hdt-model-", r"/model/", r"/models\b", r"model-runs", r"model-run-stats",
    r"model_effective_terms", r"fn_check_service_model_contract",
]

# Files/dirs never scanned for OLD tokens.
PROTECT_DIRS = [
    "code/database/migrations", "documentation", "ontologies", "graphify-out",
    "benchmarks/results", ".claude", ".git", "datasets", "latex", "svg_lib",
    "gamebus", "profiles",
]
PROTECT_FILE_PARTS = [
    "node_modules", "__pycache__", ".venv", "package-lock.json", ".pytest_cache",
    "tools/audit_rename.py", "tools/rename_baseline.json",
]

# Allowlisted OLD-token occurrences that are correct after the rename.
ALLOW = [
    # the deliberate legacy manifest alias + its docs/tests
    (r"model_id", None),  # handled specially below: bare model_id allowed only on alias lines
]
ALLOW_LINE_MARKERS = ["legacy", "Legacy", "alias", "renamed 2026"]

SCAN_TREES = [CODE, ROOT / "benchmarks", ROOT / "services"]
SCAN_FILES = [ROOT / "start_demo.sh", ROOT / "feed_cgm.py",
              ROOT / "upload_dashboards.py", ROOT / "datasets" / "build_cgmacros_profiles.py",
              ROOT / "CLAUDE.md"]
EXT = {".py", ".yaml", ".yml", ".json", ".sh", ".md", ".js", ".jsx", ".css",
       ".html", ".sql", ".txt", ".env", ".example", ".ipynb", ".jl"}


def iter_files():
    seen = set()
    for tree in SCAN_TREES:
        if not tree.exists():
            continue
        for p in tree.rglob("*"):
            if not p.is_file():
                continue
            rel = str(p.relative_to(ROOT)).replace("\\", "/")
            if any(part in rel for part in PROTECT_FILE_PARTS):
                continue
            if any(rel.startswith(d) for d in PROTECT_DIRS):
                continue
            if p.suffix.lower() in EXT or p.name in (".env", ".env.example"):
                if rel not in seen:
                    seen.add(rel)
                    yield p, rel
    for p in SCAN_FILES:
        if p.exists():
            rel = str(p.relative_to(ROOT)).replace("\\", "/")
            if rel not in seen:
                yield p, rel


def main() -> int:
    baseline_mode = "--baseline" in sys.argv
    deny_counts = {t: 0 for t in DENY}
    old_hits = []

    for p, rel in iter_files():
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for t in DENY:
            deny_counts[t] += text.count(t)
        if baseline_mode:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            for pat in OLD:
                if re.search(pat, line):
                    if any(m in line for m in ALLOW_LINE_MARKERS):
                        continue
                    old_hits.append(f"{rel}:{i}: [{pat}] {line.strip()[:120]}")
                    break

    if baseline_mode:
        BASELINE.write_text(json.dumps(deny_counts, indent=2))
        print("baseline written:", BASELINE)
        for t, c in deny_counts.items():
            print(f"  {t}: {c}")
        return 0

    rc = 0
    if BASELINE.exists():
        base = json.loads(BASELINE.read_text())
        for t, c in deny_counts.items():
            b = base.get(t, 0)
            if c != b:
                print(f"FAIL deny-list drift: {t}: baseline {b} -> now {c}")
                rc = 1
        if rc == 0:
            print("OK: deny-list counts match baseline")
    else:
        print("WARN: no baseline file; run with --baseline first")

    if old_hits:
        print(f"FAIL: {len(old_hits)} old-name occurrence(s):")
        for h in old_hits[:200]:
            print("  ", h.encode("ascii", "replace").decode("ascii"))
        rc = 1
    else:
        print("OK: no old-name tokens outside allowlist")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
