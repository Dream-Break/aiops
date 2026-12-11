#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# AI Ops Hub V1.0 - Commercial Air-Gapped / Offline Bundle Builder
# Usage:
#   ./deploy/build-offline-bundle.sh [--platform linux/amd64|linux/arm64|linux/amd64,linux/arm64] [--version v1.0.0] [--include-demo] [--output-dir ./dist-offline]
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

PLATFORM="linux/amd64"
VERSION="v1.0.0"
INCLUDE_DEMO="false"
OUTPUT_DIR="${PROJECT_ROOT}/dist-offline"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --platform)
      PLATFORM="$2"
      shift 2
      ;;
    --version)
      VERSION="$2"
      shift 2
      ;;
    --include-demo)
      INCLUDE_DEMO="true"
      shift
      ;;
    --output-dir)
      OUTPUT_DIR="$2"
      shift 2
      ;;
    *)
      echo "[ERROR] Unknown argument: $1" >&2
      exit 1
      ;;
  esac
done

ARCH_TAG="$(echo "${PLATFORM}" | tr '/,' '-')"
BUNDLE_NAME="aiops-hub-${VERSION}-offline-${ARCH_TAG}"
WORK_DIR="${OUTPUT_DIR}/${BUNDLE_NAME}"
ARCHIVE_PATH="${OUTPUT_DIR}/${BUNDLE_NAME}.tar.gz"

echo "[1/5] Preparing offline staging directory: ${WORK_DIR}"
rm -rf "${WORK_DIR}"
mkdir -p "${WORK_DIR}/images" "${WORK_DIR}/deploy"

if [[ -f "${PROJECT_ROOT}/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "${PROJECT_ROOT}/.env"
  set +a
fi

POSTGRES_IMAGE="${POSTGRES_IMAGE:-pgvector/pgvector:pg16}"
REDIS_IMAGE="${REDIS_IMAGE:-redis:7-alpine}"
BACKEND_IMAGE="aiops-backend:${VERSION}"
NGINX_IMAGE="aiops-nginx:${VERSION}"

echo "[2/5] Building application images for platform(s): ${PLATFORM}"
cd "${PROJECT_ROOT}"
if [[ "${PLATFORM}" == *","* ]]; then
  echo "[INFO] Multi-arch buildx detected; pushing/exporting OCI tarball..."
  docker buildx build --platform "${PLATFORM}" \
    -t "${BACKEND_IMAGE}" \
    -f backend/Dockerfile backend \
    --output "type=oci,dest=${WORK_DIR}/images/aiops-backend-${ARCH_TAG}.oci.tar"
  docker buildx build --platform "${PLATFORM}" \
    -t "${NGINX_IMAGE}" \
    -f frontend/Dockerfile . \
    --output "type=oci,dest=${WORK_DIR}/images/aiops-nginx-${ARCH_TAG}.oci.tar"
else
  if docker buildx version >/dev/null 2>&1; then
    docker buildx build --platform "${PLATFORM}" --load -t "${BACKEND_IMAGE}" -f backend/Dockerfile backend
    docker buildx build --platform "${PLATFORM}" --load -t "${NGINX_IMAGE}" -f frontend/Dockerfile .
  else
    docker build -t "${BACKEND_IMAGE}" -f backend/Dockerfile backend
    docker build -t "${NGINX_IMAGE}" -f frontend/Dockerfile .
  fi
fi

echo "[3/5] Pulling base middleware images (${POSTGRES_IMAGE}, ${REDIS_IMAGE})..."
docker pull --platform "${PLATFORM%%,*}" "${POSTGRES_IMAGE}"
docker pull --platform "${PLATFORM%%,*}" "${REDIS_IMAGE}"

IMAGE_LIST=("${POSTGRES_IMAGE}" "${REDIS_IMAGE}")
if [[ "${PLATFORM}" != *","* ]]; then
  IMAGE_LIST+=("${BACKEND_IMAGE}" "${NGINX_IMAGE}")
fi

if [[ "${INCLUDE_DEMO}" == "true" ]]; then
  SANDBOX_IMAGE="aiops-sandbox-host:${VERSION}"
  docker build -t "${SANDBOX_IMAGE}" -f deploy/sandbox-host/Dockerfile deploy/sandbox-host
  IMAGE_LIST+=("${SANDBOX_IMAGE}")
fi

echo "[4/5] Exporting compressed Docker images..."
docker save "${IMAGE_LIST[@]}" | gzip -1 > "${WORK_DIR}/images/aiops-images.tar.gz"

cp "${PROJECT_ROOT}/docker-compose.yml" "${WORK_DIR}/docker-compose.yml"
cp "${PROJECT_ROOT}/.env.example" "${WORK_DIR}/.env.example"
cp "${PROJECT_ROOT}/deploy/nginx.conf" "${WORK_DIR}/deploy/nginx.conf"
cp "${PROJECT_ROOT}/deploy/install-offline.sh" "${WORK_DIR}/install-offline.sh"
chmod +x "${WORK_DIR}/install-offline.sh"

if [[ "${INCLUDE_DEMO}" == "true" ]]; then
  cp "${PROJECT_ROOT}/docker-compose.demo.yml" "${WORK_DIR}/docker-compose.demo.yml"
fi

echo "[5/5] Creating final bundle & SHA-256 checksum..."
tar -czf "${ARCHIVE_PATH}" -C "${OUTPUT_DIR}" "${BUNDLE_NAME}"
if command -v sha256sum >/dev/null 2>&1; then
  (cd "${OUTPUT_DIR}" && sha256sum "${BUNDLE_NAME}.tar.gz" > "${BUNDLE_NAME}.tar.gz.sha256")
else
  (cd "${OUTPUT_DIR}" && shasum -a 256 "${BUNDLE_NAME}.tar.gz" > "${BUNDLE_NAME}.tar.gz.sha256")
fi

echo "[DONE] Offline bundle created: ${ARCHIVE_PATH}"
echo "[DONE] Checksum file: ${ARCHIVE_PATH}.sha256"
