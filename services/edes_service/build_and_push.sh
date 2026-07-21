#!/usr/bin/env bash
# build_and_push.sh
# Builds and pushes all 6 EDES model containers from the EDES_container/ root context.
# Run from the EDES_container/ directory.

set -euo pipefail

REGISTRY="${1:-}"
TAG="${2:-1.0.0}"

# Auto-detect registry from parent .env if not specified
if [ -z "$REGISTRY" ]; then
    ENV_FILE="$(dirname "$0")/../human-digital-twin/Code/.env"
    if [ -f "$ENV_FILE" ]; then
        PORT=$(grep "^REGISTRY_PORT=" "$ENV_FILE" | cut -d= -f2 | tr -d '[:space:]')
        if [ -n "$PORT" ]; then
            REGISTRY="localhost:${PORT}"
            echo "[INFO] Auto-detected registry: $REGISTRY"
        fi
    fi
    REGISTRY="${REGISTRY:-localhost:5000}"
    echo "[INFO] Using registry: $REGISTRY"
fi

MODELS=(
    "edes-cgm-estimator"
    "edes-ogtt3-estimator"
    "edes-ogtt4-estimator"
    "edes-cgm-predictor"
    "edes-ogtt3-predictor"
    "edes-ogtt4-predictor"
)

FAILED=()

for MODEL in "${MODELS[@]}"; do
    IMAGE="${REGISTRY}/${MODEL}:${TAG}"
    echo ""
    echo "==> Building ${IMAGE}"
    if docker build -f "${MODEL}/Dockerfile" -t "${IMAGE}" .; then
        echo "==> Pushing ${IMAGE}"
        if ! docker push "${IMAGE}"; then
            echo "[ERROR] Push failed for ${MODEL}"
            FAILED+=("${MODEL}")
        fi
    else
        echo "[ERROR] Build failed for ${MODEL}"
        FAILED+=("${MODEL}")
    fi
done

echo ""
if [ ${#FAILED[@]} -eq 0 ]; then
    echo "[OK] All 6 EDES containers built and pushed successfully."
else
    echo "[WARN] Failed containers: ${FAILED[*]}"
    exit 1
fi

echo ""
echo "Next steps:"
echo "  1. POST ontology/ontology.json         to /ontology/upload"
echo "  2. POST each <model>/manifest.json     to /executable/upload  (x6)"
echo "  3. POST workflow/service_manifest_*.json to /service/upload  (x3)"
echo "     -- or use: ./start_demo.sh from the repo root"
