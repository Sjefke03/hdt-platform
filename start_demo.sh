#!/usr/bin/env bash
# start_demo.sh — Bootstrap the full Human Digital Twin platform demo
#
# Usage: ./start_demo.sh [OPTIONS]
#
# Options:
#   --clean       Wipe the database before starting (drop + re-migrate + re-seed)
#   --no-build    Skip docker build (images must already be cached locally)
#   --skip-push   Skip push (model images must already be in the registry)
#   --skip-edes   Skip build + push of EDES container images
#   --skip-tm     Skip build + push of test_models container images
#   --rust        Run the platform services from code/rust instead of the Python ones
#
# Prerequisites: docker (with compose v2), curl

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CODE_DIR="$SCRIPT_DIR/code"
EDES_DIR="$SCRIPT_DIR/services/edes_service"
MODELS_DIR="$SCRIPT_DIR/services/test_service"
BASELINE_DIR="$SCRIPT_DIR/services/baseline_service"
FLATBASELINE_DIR="$SCRIPT_DIR/services/flat_baseline_service"

# ── Parse flags ────────────────────────────────────────────────────────────────
CLEAN=false
NO_BUILD=false
SKIP_PUSH=false
SKIP_EDES=false
SKIP_TM=false
RUST=false

for arg in "$@"; do
    case "$arg" in
        --clean)     CLEAN=true ;;
        --no-build)  NO_BUILD=true ;;
        --skip-push) SKIP_PUSH=true ;;
        --skip-edes) SKIP_EDES=true ;;
        --skip-tm)   SKIP_TM=true ;;
        --rust)      RUST=true ;;
        *) printf 'Unknown flag: %s\n' "$arg" >&2; exit 1 ;;
    esac
done

# ── Load .env ─────────────────────────────────────────────────────────────────
ENV_FILE="$CODE_DIR/.env"
[ -f "$ENV_FILE" ] && { set -a; source "$ENV_FILE"; set +a; }

# Every `docker compose` call below reads these; the separator is set because it differs on Windows.
if $RUST; then
    export COMPOSE_PATH_SEPARATOR=":" COMPOSE_FILE="docker-compose.yml:docker-compose.rust.yml"
fi

REGISTRY_PORT="${REGISTRY_PORT:-8005}"
REGISTRY="localhost:${REGISTRY_PORT}"
MGMT_API="http://localhost:18001"
USER_API="http://localhost:18000"
TAG="${EXECUTABLE_TAG:-1.0.0}"

# ── Helpers ───────────────────────────────────────────────────────────────────
G='\033[32m'; Y='\033[33m'; R='\033[31m'; C='\033[36m'; B='\033[1m'; X='\033[0m'

step()  { printf "\n${B}${C}═══ %s ═══${X}\n" "$*"; }
ok()    { printf "${G}[OK]${X}   %s\n" "$*"; }
warn()  { printf "${Y}[WARN]${X} %s\n" "$*"; }
err()   { printf "${R}[ERR]${X}  %s\n" "$*" >&2; exit 1; }
info()  { printf "       %s\n" "$*"; }

# ── Preflight ─────────────────────────────────────────────────────────────────
for cmd in docker curl; do
    command -v "$cmd" > /dev/null 2>&1 || err "Required tool not found: $cmd"
done
docker compose version > /dev/null 2>&1 || err "'docker compose' (v2) not available — upgrade Docker Desktop"

# ── Phase 0: Sync shared design system into the frontends ─────────────────────
# Vendors code/shared-ui/ into each app's src/design-system/ so it is present in
# the Docker build context (containers only see their own folder).
step "Phase 0 — Sync shared UI design system"
if command -v node > /dev/null 2>&1; then
    for app in user_interface management_interface; do
        node "$CODE_DIR/$app/scripts/sync-design.mjs" && ok "synced design system → $app"
    done
else
    warn "node not found on host — skipping design-system sync (frontends will use the committed/vendored copy)"
fi

# ── Phase 1: Database ─────────────────────────────────────────────────────────
step "Phase 1 — Database"
cd "$CODE_DIR"

info "Starting database + registry (persistent)..."
docker compose --profile storage up -d

info "Waiting for database to become healthy..."
for i in $(seq 1 30); do
    status=$(docker inspect -f '{{.State.Health.Status}}' hdt_db 2>/dev/null || echo "missing")
    [ "$status" = "healthy" ] && { ok "Database healthy"; break; }
    [ "$i" -eq 30 ] && err "Database did not become healthy after 60s"
    sleep 2
done

if $CLEAN; then
    # Pause the timer-driven DB writers before wiping the schema, so they don't error
    # writing to tables that briefly don't exist in the drop→migrate window. Only the
    # orchestrator writes to the DB on a timer (its liveness heartbeat + sweeper);
    # executable_runners drive runner_state via their status heartbeat (→ data-manager), so
    # stopping them silences that path too. Both are restarted fresh in Phase 3. (No-op
    # on a cold start — these containers don't exist yet.)
    info "Pausing heartbeat services before clean..."
    docker compose stop orchestrator executable_runners > /dev/null 2>&1 || true

    info "Dropping all schemas (--clean)..."
    docker compose --profile clean up --exit-code-from hdt_db_clean < /dev/null
    docker compose --profile clean rm -f 2>/dev/null || true
    ok "Schemas dropped"

    # Wipe any live RabbitMQ messages too, so stale request/response messages
    # don't survive a --clean (they can otherwise cross-wire RPC lookups). Purge
    # queue *contents* on the running broker — this keeps existing client
    # connections alive (unlike recreating the container, which forcibly closes
    # them and leaves services unable to publish/consume). On a cold start the
    # broker isn't up yet, so there's nothing to purge: Phase 3 starts an empty one.
    if docker compose exec -T rabbitmq rabbitmq-diagnostics -q ping > /dev/null 2>&1; then
        info "Purging RabbitMQ queues (--clean)..."
        docker compose exec -T rabbitmq sh -c \
            'for q in $(rabbitmqctl list_queues -q name 2>/dev/null); do rabbitmqctl purge_queue "$q" > /dev/null 2>&1 || true; done' \
            > /dev/null 2>&1 || true
        ok "RabbitMQ queues purged"
    else
        info "RabbitMQ not running yet — Phase 3 will start an empty broker"
    fi
fi

info "Applying migrations..."
docker compose --profile migrate up --exit-code-from hdt_db_migrate < /dev/null
docker compose --profile migrate rm -f 2>/dev/null || true
ok "Migrations applied"

# ── Phase 2: Build all images ─────────────────────────────────────────────────
if $NO_BUILD; then
    step "Phase 2 — Build skipped (--no-build)"
else
    step "Phase 2 — Build all images"
    cd "$CODE_DIR"

    info "Building platform service images..."
    docker compose --profile default build
    ok "Platform images built"

    if $SKIP_TM; then
        info "Skipping test_models build (--skip-tm)"
    else
        info "Building test_models container images..."
        docker build -t "$REGISTRY/lung-function-model:1.0.0"     "$MODELS_DIR/lung_model"
        docker build -t "$REGISTRY/blood-analysis-model:1.0.0"    "$MODELS_DIR/blood_model"
        docker build -t "$REGISTRY/heavy-respiratory-model:1.0.0" "$MODELS_DIR/heavy_respiratory_model"
        docker build -t "$REGISTRY/input-validator:1.0.0"         "$MODELS_DIR/input_validator"
        ok "test_models images built"
    fi

    if $RUST; then
        info "No EDES images to build: the Rust services run EDES as SBML"
    elif $SKIP_EDES; then
        info "Skipping EDES build (--skip-edes)"
    else
        info "Building EDES container images..."
        cd "$EDES_DIR"
        for model in edes-cgm-estimator  edes-ogtt3-estimator  edes-ogtt4-estimator \
                     edes-cgm-predictor  edes-ogtt3-predictor  edes-ogtt4-predictor \
                     edes-cgm-cumulative edes-ogtt3-cumulative edes-ogtt4-cumulative; do
            docker build -f "$model/Dockerfile" -t "$REGISTRY/$model:$TAG" .
        done
        cd "$CODE_DIR"
        ok "EDES images built"
    fi

    info "Building baseline model container images..."
    for model in baseline-estimator baseline-cumulative; do
        docker build -f "$BASELINE_DIR/$model/Dockerfile" -t "$REGISTRY/$model:$TAG" "$BASELINE_DIR"
    done
    ok "baseline images built"

    info "Building flat-baseline (no-skill floor) container image..."
    docker build -f "$FLATBASELINE_DIR/flat-cumulative/Dockerfile" -t "$REGISTRY/flat-cumulative:$TAG" "$FLATBASELINE_DIR"
    ok "flat-baseline image built"
fi

# ── Phase 3: Start platform stack ─────────────────────────────────────────────
step "Phase 3 — Start platform stack"
cd "$CODE_DIR"

info "Starting all platform services (executable_runners x${RUNNER_REPLICAS:-3}, orchestrator x${ORCH_REPLICAS:-3})..."
# Stateless competing consumers scale horizontally. Override with RUNNER_REPLICAS / ORCH_REPLICAS
# (e.g. RUNNER_REPLICAS=1 ORCH_REPLICAS=1 ./start_demo.sh for single-instance debugging).
docker compose --profile default up -d \
    --scale executable_runners="${RUNNER_REPLICAS:-3}" \
    --scale orchestrator="${ORCH_REPLICAS:-3}"
ok "Platform services started"

# ── Phase 4: Push model containers ────────────────────────────────────────────
if $SKIP_PUSH; then
    step "Phase 4 — Skipped (--skip-push)"
else
    step "Phase 4 — Push model containers → $REGISTRY"

    if $SKIP_TM; then
        info "Skipping test_models push (--skip-tm)"
    else
        info "Pushing test_models containers..."
        docker push "$REGISTRY/lung-function-model:1.0.0"
        docker push "$REGISTRY/blood-analysis-model:1.0.0"
        docker push "$REGISTRY/heavy-respiratory-model:1.0.0"
        docker push "$REGISTRY/input-validator:1.0.0"
    fi

    if $RUST; then
        info "No EDES images to push: the Rust services run EDES as SBML"
    elif $SKIP_EDES; then
        info "Skipping EDES push (--skip-edes)"
    else
        info "Pushing EDES containers..."
        for model in edes-cgm-estimator  edes-ogtt3-estimator  edes-ogtt4-estimator \
                     edes-cgm-predictor  edes-ogtt3-predictor  edes-ogtt4-predictor \
                     edes-cgm-cumulative edes-ogtt3-cumulative edes-ogtt4-cumulative; do
            docker push "$REGISTRY/$model:$TAG"
        done
    fi

    info "Pushing baseline containers..."
    for model in baseline-estimator baseline-cumulative; do
        docker push "$REGISTRY/$model:$TAG"
    done

    info "Pushing flat-baseline container..."
    docker push "$REGISTRY/flat-cumulative:$TAG"

    ok "Done pushing model containers to $REGISTRY"
fi

# ── Phase 5: Wait for APIs ────────────────────────────────────────────────────
step "Phase 5 — Wait for APIs"
cd "$CODE_DIR"

wait_for_api() {
    local base="$1" name="$2"
    info "Waiting for $name ($base/health)..."
    for i in $(seq 1 40); do
        if curl -sf "$base/health" > /dev/null 2>&1; then
            ok "$name ready"
            return 0
        fi
        sleep 3
    done
    err "$name did not become ready after 120s — check: docker compose logs $name"
}

wait_for_api "$MGMT_API" "management_api"
wait_for_api "$USER_API"  "user_api"

# ── Phase 6: Upload via API ───────────────────────────────────────────────────
# Rule: everything that has an API endpoint goes through the API.
# Seeds cover: data_types, visual_components, and the legacy EDES-HDT
# ontology/executables. The new HDT-EDES-1.0.0 and HDT-CARDIO-1.0.0 data goes via API.
step "Phase 6 — Upload via API"

upload() {
    local endpoint="$1" file="$2" wrap_key="$3"
    [ -f "$file" ] || { warn "Skipping (file not found): $file"; return 0; }

    # Build payload in a temp file: strip \r (Windows CRLF), wrap in the required key
    local body_file resp http body_text
    body_file=$(mktemp)
    resp=$(mktemp)
    printf '{"'"${wrap_key}"'": ' > "$body_file"
    tr -d '\r' < "$file"          >> "$body_file"
    printf '}'                    >> "$body_file"

    http=$(curl -s -o "$resp" -w "%{http_code}" \
        -X POST "$MGMT_API$endpoint" \
        -H "Content-Type: application/json" \
        --data-binary "@$body_file")
    body_text=$(head -c 160 "$resp")
    rm -f "$body_file" "$resp"

    if [ "$http" -ge 200 ] && [ "$http" -lt 300 ]; then
        ok "$(basename "$file") → $endpoint ($http)"
    elif [ "$http" -eq 409 ]; then
        # Service versions are immutable; an existing version is fine on re-run
        info "$(basename "$file") already registered at this version — skipping (409)"
    else
        warn "HTTP $http: $(basename "$file") — $body_text"
    fi
}

# 6a — Ontologies. Order matters: each cross-system relation resolves against
# terms already uploaded, so foundation vocabularies load bottom-up (units →
# quantities → devices → observation hub → codes), then the per-model domain
# extensions that reference them.
info "Uploading foundation ontologies..."
upload "/ontology/upload" "$SCRIPT_DIR/ontologies/foundation/ucum_ontology.json"   "ontology"
upload "/ontology/upload" "$SCRIPT_DIR/ontologies/foundation/qudt_ontology.json"   "ontology"
upload "/ontology/upload" "$SCRIPT_DIR/ontologies/foundation/saref_ontology.json"  "ontology"
upload "/ontology/upload" "$SCRIPT_DIR/ontologies/foundation/sosa_ontology.json"   "ontology"
upload "/ontology/upload" "$SCRIPT_DIR/ontologies/foundation/loinc_ontology.json"  "ontology"
upload "/ontology/upload" "$SCRIPT_DIR/ontologies/foundation/snomed_ontology.json" "ontology"

info "Uploading model domain ontologies..."
upload "/ontology/upload" "$SCRIPT_DIR/ontologies/domain/edes_ontology.json"    "ontology"
upload "/ontology/upload" "$SCRIPT_DIR/ontologies/domain/cardio_ontology.json"  "ontology"
# baseline domain (defines HDT-BASELINE-PARAMS; reuses the EDES/foundation observables) —
# upload after EDES so the baseline manifests' shared EDES term codes resolve cross-system.
upload "/ontology/upload" "$SCRIPT_DIR/ontologies/domain/baseline_ontology.json" "ontology"
# anatomy domain — the STRUCTURAL operational kind (HDT-ANATOMY): body-map render targets a
# widget rule can bind. Self-contained (only internal PART_OF relations), so order-independent.
upload "/ontology/upload" "$SCRIPT_DIR/ontologies/domain/anatomy_ontology.json" "ontology"

# 6b — Model manifests
# Upload input_validator first — the cardiorespiratory service pipeline lists it as step 1.
info "Uploading test_models manifests..."
for dir in input_validator lung_model blood_model heavy_respiratory_model; do
    upload "/executable/upload" "$MODELS_DIR/$dir/manifest.json" "manifest"
done

# EDES as SBML documents, which run inside executable_runners instead of a container. The Python
# runner has the single-meal predictors only: it can neither fit nor simulate a day of meals.
SBML_KINDS="predictor"
if $RUST; then
    SBML_KINDS="predictor cumulative estimator"
else
    info "Uploading EDES model manifests..."
    for dir in edes-cgm-estimator  edes-ogtt3-estimator  edes-ogtt4-estimator \
               edes-cgm-predictor  edes-ogtt3-predictor  edes-ogtt4-predictor \
               edes-cgm-cumulative edes-ogtt3-cumulative edes-ogtt4-cumulative; do
        upload "/executable/upload" "$EDES_DIR/$dir/manifest.json" "manifest"
    done
fi

# The API takes the document itself, not a path to it, so it goes in as base64. sed reads the
# replacement from a file: a day's document is too long for a command line.
info "Uploading EDES SBML manifests..."
for kind in $SBML_KINDS; do
for dir in edes-cgm-$kind-sbml edes-ogtt3-$kind-sbml edes-ogtt4-$kind-sbml; do
    inlined=$(mktemp -d)/$dir.json
    document=$(sed -n 's|.*"document_path": "\([^"]*\)".*|\1|p' "$EDES_DIR/sbml/$dir/manifest.json")
    {
        printf 's|"document_path": "[^"]*"|"document_base64": "'
        tr -d '\r' < "$EDES_DIR/sbml/$dir/$document" | base64 | tr -d '\n'
        printf '"|\n'
    } > "$inlined.sed"
    sed -f "$inlined.sed" "$EDES_DIR/sbml/$dir/manifest.json" > "$inlined"
    upload "/executable/upload" "$inlined" "manifest"
    rm -r "$(dirname "$inlined")"
done
done

info "Uploading baseline model manifests..."
for dir in baseline-estimator baseline-cumulative; do
    upload "/executable/upload" "$BASELINE_DIR/$dir/manifest.json" "manifest"
done

# flat-baseline: the no-skill floor. Reuses the HDT-EDES-1.0.0 ontology (no new terms of
# its own), so no ontology upload is needed — its I/O term codes resolve against EDES.
info "Uploading flat-baseline model manifest..."
upload "/executable/upload" "$FLATBASELINE_DIR/flat-cumulative/manifest.json" "manifest"

# Model uploads are async (queued via RabbitMQ). Give the executable_manager a moment
# to process them before uploading services that reference their model_ids.
info "Waiting for model uploads to settle..."
sleep 5

# 6c — Service manifests (reference model_ids stored in previous step)
info "Uploading service manifests..."
upload "/service/upload" "$MODELS_DIR/workflow/service_manifest.json" "service_manifest"
# Each EDES scenario is ONE consolidated service `edes-{scenario}` with a conditional
# chained workflow (calibrate when params missing → accumulate per verified meal), two
# triggers (OGTT/CGM panel completion + meal). The standalone single-meal prediction
# services are kept as what-if tools.
# With --rust they are one version up, on the SBML executables.
EDES_ON=""
if $RUST; then EDES_ON="_sbml"; fi
for f in "$EDES_DIR/workflow"/service_manifest_cgm$EDES_ON.json \
         "$EDES_DIR/workflow"/service_manifest_ogtt3$EDES_ON.json \
         "$EDES_DIR/workflow"/service_manifest_ogtt4$EDES_ON.json \
         "$EDES_DIR/workflow"/service_manifest_cgm_prediction.json \
         "$EDES_DIR/workflow"/service_manifest_ogtt3_prediction.json \
         "$EDES_DIR/workflow"/service_manifest_ogtt4_prediction.json; do
    upload "/service/upload" "$f" "service_manifest"
done
# baseline: ONE consolidated service (calibrate + accumulate), glucose-only — a cheap
# non-EDES comparator that competes in the same OGTT panel trigger + glucose tournament.
upload "/service/upload" "$BASELINE_DIR/workflow/service_manifest_baseline.json" "service_manifest"
# flat-baseline: ONE accumulate step, fired per verified meal via cumulative-predictor
# discovery — the no-skill floor (method "flat") in the glucose tournament.
upload "/service/upload" "$FLATBASELINE_DIR/workflow/service_manifest_flat.json" "service_manifest"

# ── Phase 7: Enroll test user ─────────────────────────────────────────────────
step "Phase 7 — Enroll test user"

enroll() {
    local user_id="$1" service_id="$2"
    local resp http body_text
    resp=$(mktemp)
    http=$(curl -s -o "$resp" -w "%{http_code}" \
        -X POST "$USER_API/user/enroll" \
        -H "Content-Type: application/json" \
        -d "{\"user_id\":\"$user_id\",\"service_id\":\"$service_id\"}")
    body_text=$(head -c 120 "$resp")
    rm -f "$resp"
    if [ "$http" -ge 200 ] && [ "$http" -lt 300 ]; then
        ok "Enrolled $user_id → $service_id"
    else
        warn "HTTP $http: enroll $user_id → $service_id — $body_text"
    fi
}

enroll "user-001" "cardiorespiratory-assessment"
# Consolidated per-scenario services (calibrate + accumulate); the OGTT panel fires
# both ogtt3 & ogtt4 calibration, CGM panel fires cgm — then each accumulates per meal.
enroll "user-001" "edes-cgm"
enroll "user-001" "edes-ogtt3"
enroll "user-001" "edes-ogtt4"
# baseline calibrates on the SAME OGTT panel (third subscriber) and accumulates per meal,
# competing in the glucose tournament as method "baseline" against ogtt3/ogtt4.
enroll "user-001" "baseline"
# flat-baseline: the no-skill floor — accumulates per meal (no calibration), competing in
# the glucose tournament as method "flat" against cgm/ogtt3/ogtt4/baseline.
enroll "user-001" "flat-baseline"
# Standalone single-meal predictors (what-if tools).
enroll "user-001" "edes-cgm-prediction"
enroll "user-001" "edes-ogtt3-prediction"
enroll "user-001" "edes-ogtt4-prediction"

# ── Phase 8: Upload dashboards ────────────────────────────────────────────────
step "Phase 8 — Upload dashboards"
for f in dashboard_cgm_calibration   dashboard_cgm_cumulative   dashboard_cgm_prediction \
         dashboard_ogtt3_calibration dashboard_ogtt3_cumulative dashboard_ogtt3_prediction \
         dashboard_ogtt4_calibration dashboard_ogtt4_cumulative dashboard_ogtt4_prediction; do
    upload "/dashboard/upload" "$EDES_DIR/workflow/$f.json" "dashboard"
done
upload "/dashboard/upload" "$MODELS_DIR/workflow/dashboard.json"     "dashboard"

# Notifications are declared per-service on workflow outputs in the service
# manifests and materialised during the Phase 6 service uploads — there is no separate
# notifiable-seeding phase. A user opts in/out per service from that service's page.

# ── Phase 9: Trigger sample runs ─────────────────────────────────────────────
step "Phase 9 — Trigger sample runs"

trigger_run() {
    local service_id="$1" inputs="$2"
    local resp http body_text
    resp=$(mktemp)
    http=$(curl -s -o "$resp" -w "%{http_code}" \
        -X POST "$USER_API/executable/run" \
        -H "Content-Type: application/json" \
        -d "{\"executable_id\":\"$service_id\",\"user_id\":\"user-001\",\"run_type\":\"simulation\",\"inputs\":$inputs}")
    body_text=$(cat "$resp")
    rm -f "$resp"
    if [ "$http" -ge 200 ] && [ "$http" -lt 300 ]; then
        ok "$service_id — queued ($(echo "$body_text" | grep -o '"run_id":"[^"]*"' || echo "$body_text"))"
    else
        warn "HTTP $http: $service_id — $body_text"
    fi
}

submit_group() {
    # POST a complete observation-group; the panel's GROUP_COMPLETE trigger fires
    # the matching calibration service (the headline of the split architecture).
    local panel="$1" members="$2" group_type="${3:-OGTT}"
    local resp http body_text
    resp=$(mktemp)
    http=$(curl -s -o "$resp" -w "%{http_code}" \
        -X POST "$USER_API/user/observation-group" \
        -H "Content-Type: application/json" \
        -d "{\"user_id\":\"user-001\",\"panel_term_code\":\"$panel\",\"group_type\":\"$group_type\",\"members\":$members}")
    body_text=$(cat "$resp")
    rm -f "$resp"
    if [ "$http" -ge 200 ] && [ "$http" -lt 300 ]; then
        ok "group $panel submitted ($(echo "$body_text" | grep -o '"status":"[^"]*"' | head -1))"
    else
        warn "HTTP $http: group $panel — $body_text"
    fi
}

trigger_run "cardiorespiratory-assessment" \
    '{"patient_weight":82.0,"breathing_rate":15.0,"heart_rate":72.0}'

# Group-completeness path (the headline of the architecture): a COMPLETE OGTT
# observation-group is submitted ONCE under the canonical OGTT panel (SNOMED
# 113076002). Its GROUP_COMPLETE trigger fires BOTH OGTT calibration methods
# (edes-ogtt3-calibration AND edes-ogtt4-calibration) — same input, two parameter
# estimations — each storing its own *real* fitted-parameter bundle, so a later meal
# log (HDT-EDES-MEAL-DOSE) fires each method's prediction on its own params. (A what-if
# "Calibrate" run from the UI is hypothetical and never feeds a real prediction.) The
# OGTT carries a plasma-insulin curve; the CGM session is glucose-stream + dose only —
# no insulin member (the estimator falls back to a fasting default).
submit_group "113076002" \
    '[{"loinc_code":"14749-6","unit":"mmol/L","t_min":0,"value":5.4},{"loinc_code":"14749-6","unit":"mmol/L","t_min":30,"value":8.6},{"loinc_code":"14749-6","unit":"mmol/L","t_min":60,"value":8.5},{"loinc_code":"14749-6","unit":"mmol/L","t_min":120,"value":6.6},{"loinc_code":"20448-7","unit":"mU/L","t_min":0,"value":7.9},{"loinc_code":"20448-7","unit":"mU/L","t_min":30,"value":64.8},{"loinc_code":"20448-7","unit":"mU/L","t_min":60,"value":79.6},{"loinc_code":"20448-7","unit":"mU/L","t_min":120,"value":68.7}]'

submit_group "HDT-LAB-CGM-PANEL" \
    '[{"loinc_code":"14749-6","unit":"mmol/L","t_min":0,"value":5.4},{"loinc_code":"14749-6","unit":"mmol/L","t_min":30,"value":7.2},{"loinc_code":"14749-6","unit":"mmol/L","t_min":60,"value":8.1},{"loinc_code":"14749-6","unit":"mmol/L","t_min":90,"value":7.6},{"loinc_code":"14749-6","unit":"mmol/L","t_min":120,"value":6.8},{"loinc_code":"14749-6","unit":"mmol/L","t_min":150,"value":6.0},{"loinc_code":"14749-6","unit":"mmol/L","t_min":180,"value":5.6},{"loinc_code":"HDT-EDES-MEAL-DOSE","unit":"g","t_min":0,"value":75}]' \
    "CGM_SESSION"

# The calibration panels above only fit PARAMS. A tournament also needs (a) verified ungrouped
# meals to fire the per-meal `accumulate` step (the panel's own MEAL-DOSE is a grouped member and
# is excluded), (b) a measured day-stream as ground truth, and (c) a scoring pass (auto-fires at
# accumulate-complete). Seed user-001 a full synthetic DAY (meals + measured glucose via cgm-batch
# + measured insulin via 20448-7) so BOTH VVUQ tournaments score: glucose (cgm/ogtt3/ogtt4/baseline)
# and insulin (cgm/ogtt3/ogtt4). `--stream-only` adds only the day — user-001 was enrolled (Phase 7)
# + calibrated (panels above) already. feed_cgm.py is pure stdlib, so it just needs a python3
# interpreter (no pip). Warn-and-skip if absent, so the platform still comes up without Python.
PY_BIN="$( command -v python || true)"
if [ -n "$PY_BIN" ]; then
    info "Seeding user-001 tournament day (feed_cgm.py --stream-only)..."
    if "$PY_BIN" "$SCRIPT_DIR/feed_cgm.py" --stream-only --base-url "$USER_API"; then
        ok "Tournament day seeded for user-001 (glucose + insulin tournaments)"
    else
        warn "feed_cgm.py --stream-only failed — tournaments may be empty (see output above)"
    fi
else
    warn "python not found on host — skipping tournament day-seed; user-001 will be calibration-only"
fi

# ── Done ──────────────────────────────────────────────────────────────────────
step "Done"
ok "Platform is ready!"
info ""
info "  Management UI:  http://localhost:5174"
info "  User UI:        http://localhost:5173"
info "  Management API: $MGMT_API"
info "  User API:       $USER_API"
info "  RabbitMQ:       http://localhost:15672"
info "  Model registry: http://$REGISTRY/v2/_catalog"
