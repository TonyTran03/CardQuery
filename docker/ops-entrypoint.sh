#!/usr/bin/env bash
# `ops` container: MLflow server + one-shot training bootstrap + drift worker + first normal traffic.
set -euo pipefail
cd /app

python -m integration.check_contracts --role ops

# MLflow >= 3.5 validates the Host header; allow the Compose service names.
export MLFLOW_SERVER_ALLOWED_HOSTS="${MLFLOW_SERVER_ALLOWED_HOSTS:-*}"
export MLFLOW_SERVER_DISABLE_SECURITY_MIDDLEWARE="${MLFLOW_SERVER_DISABLE_SECURITY_MIDDLEWARE:-true}"
mlflow server --host 0.0.0.0 --port 5000 \
  --backend-store-uri sqlite:////mlflow/mlflow.db \
  --default-artifact-root /mlflow/artifacts &
MLFLOW_PID=$!
trap 'kill $(jobs -p) 2>/dev/null || true' TERM INT

until python -c "import urllib.request as u; u.urlopen('http://localhost:5000/health', timeout=2)" 2>/dev/null; do
  sleep 2
done

MLFLOW_TRACKING_URI=http://localhost:5000 python -m integration.bootstrap_training

python -m monitoring.drift --reference data/reference_traffic.jsonl --watch-seconds 60 &
DRIFT_PID=$!

# Initial normal traffic once the API is ready (one-shot; does not stop the container when done).
(
  until python -c "import urllib.request as u; u.urlopen('http://api:8000/health', timeout=2)" 2>/dev/null; do
    sleep 3
  done
  python -m monitoring.simulator --mode normal --count 100 --api-url http://api:8000 \
    || echo "[ops] initial simulator run failed"
) &

# Exit (and let Compose restart us) if MLflow or the drift worker dies.
wait -n "$MLFLOW_PID" "$DRIFT_PID"
