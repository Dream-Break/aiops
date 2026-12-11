#!/usr/bin/env bash
set -euo pipefail

echo "[aiops-backend] Running Alembic database migrations..."
alembic upgrade head

echo "[aiops-backend] Running idempotent seed..."
python -m app.seed

echo "[aiops-backend] Starting Uvicorn server..."
exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
