#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# AI Ops Hub V1.0 - Air-Gapped / Offline One-Click Installer
# Usage:
#   ./install-offline.sh [--with-demo] [--port 8090]
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WITH_DEMO="false"
APP_PORT_OVERRIDE=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --with-demo)
      WITH_DEMO="true"
      shift
      ;;
    --port)
      APP_PORT_OVERRIDE="$2"
      shift 2
      ;;
    *)
      echo "[ERROR] Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

cd "${SCRIPT_DIR}"

if ! command -v docker >/dev/null 2>&1; then
  echo "[ERROR] Docker is required but not installed." >&2
  exit 1
fi

echo "[1/5] Verifying bundle integrity..."
if [[ -f "${SCRIPT_DIR}.tar.gz.sha256" ]] && command -v sha256sum >/dev/null 2>&1; then
  (cd "$(dirname "${SCRIPT_DIR}")" && sha256sum -c "$(basename "${SCRIPT_DIR}").tar.gz.sha256")
fi

echo "[2/5] Loading offline Docker images..."
if [[ -f "${SCRIPT_DIR}/images/aiops-images.tar.gz" ]]; then
  gunzip -c "${SCRIPT_DIR}/images/aiops-images.tar.gz" | docker load
fi
for oci_tar in "${SCRIPT_DIR}"/images/*.oci.tar; do
  if [[ -f "${oci_tar}" ]]; then
    docker load -i "${oci_tar}"
  fi
done

echo "[3/5] Generating hardened production .env secrets (if absent)..."
_rand_hex() {
  if command -v openssl >/dev/null 2>&1; then
    openssl rand -hex 32
  else
    python3 -c "import secrets; print(secrets.token_hex(32))"
  fi
}

if [[ ! -f "${SCRIPT_DIR}/.env" ]]; then
  cp "${SCRIPT_DIR}/.env.example" "${SCRIPT_DIR}/.env"
  chmod 600 "${SCRIPT_DIR}/.env"
  JWT_RAND="$(_rand_hex)"
  VAULT_RAND="$(_rand_hex)"
  PG_RAND="$(_rand_hex | cut -c1-24)"
  sed -i "s|^JWT_SECRET_KEY=.*|JWT_SECRET_KEY=${JWT_RAND}|" "${SCRIPT_DIR}/.env"
  sed -i "s|^VAULT_MASTER_KEY=.*|VAULT_MASTER_KEY=${VAULT_RAND}|" "${SCRIPT_DIR}/.env"
  sed -i "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=${PG_RAND}|" "${SCRIPT_DIR}/.env"
  if [[ -n "${APP_PORT_OVERRIDE}" ]]; then
    sed -i "s|^APP_PORT=.*|APP_PORT=${APP_PORT_OVERRIDE}|" "${SCRIPT_DIR}/.env"
  fi
  echo "[INFO] Generated unique random secrets in .env (template defaults replaced)."
else
  echo "[INFO] Existing .env preserved."
fi

set -a
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/.env"
set +a
TARGET_PORT="${APP_PORT_OVERRIDE:-${APP_PORT:-8080}}"

echo "[4/5] Starting AI Ops Hub containers..."
if [[ "${WITH_DEMO}" == "true" && -f "${SCRIPT_DIR}/docker-compose.demo.yml" ]]; then
  docker compose -f docker-compose.yml -f docker-compose.demo.yml up -d --no-build
else
  docker compose -f docker-compose.yml up -d --no-build
fi

echo "[5/5] Waiting for health endpoint on http://127.0.0.1:${TARGET_PORT}/api/v1/health ..."
for i in $(seq 1 40); do
  if curl -fsS "http://127.0.0.1:${TARGET_PORT}/api/v1/health" >/dev/null 2>&1; then
    echo ""
    echo "[SUCCESS] AI Ops Hub V1.0 is online!"
    curl -sS "http://127.0.0.1:${TARGET_PORT}/api/v1/health"
    echo ""
    exit 0
  fi
  sleep 3
done

echo "[ERROR] Health check timed out. Inspect logs with: docker compose logs --tail=80 backend" >&2
exit 1
