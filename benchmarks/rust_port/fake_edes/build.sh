#!/usr/bin/env bash
# Builds the nine stand-in EDES images as localhost:8005/edes-*:1.0.0. This SHADOWS the real
# images in the local Docker cache; re-run start_demo.sh (or docker build) to restore them.
set -euo pipefail
cd "$(dirname "$0")"
for v in cgm ogtt3 ogtt4; do for m in estimator predictor cumulative; do
  printf 'FROM python:3.12-slim\nCOPY model.py /m.py\nENV MODE=%s VARIANT=%s\nENTRYPOINT ["python","/m.py"]\n' "$m" "$v" \
    | docker build -q -t "localhost:8005/edes-$v-$m:1.0.0" -f - .
done; done
