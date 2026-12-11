#!/usr/bin/env bash
set -euo pipefail

SSH_USER="${SSH_USER:-opsadmin}"
SSH_PASSWORD="${SSH_PASSWORD:-OpsDemo!2026}"
ENV_TAG="${ENV_TAG:-DEV}"

if ! id -u "${SSH_USER}" >/dev/null 2>&1; then
    useradd -m -s /bin/bash "${SSH_USER}"
    usermod -aG sudo "${SSH_USER}"
    echo "${SSH_USER} ALL=(ALL) NOPASSWD:ALL" > "/etc/sudoers.d/${SSH_USER}"
    chmod 440 "/etc/sudoers.d/${SSH_USER}"
fi

echo "${SSH_USER}:${SSH_PASSWORD}" | chpasswd

# Mark environment metadata on target host for demo inspection
cat <<EOF > /etc/aiops-target-env
ENV_TAG=${ENV_TAG}
HOSTNAME=$(hostname)
EOF

ssh-keygen -A >/dev/null 2>&1 || true

exec /usr/sbin/sshd -D -e
