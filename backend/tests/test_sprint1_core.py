from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.core.config import Settings, settings
from app.core.security import decrypt_secret, encrypt_secret
from app.main import create_app
from app.models.asset import Credential, EnvTag, Host
from app.models.audit import AuditLog
from app.services.executor.base import HealthResult, ResolvedCredential


async def _login(client, username: str, password: str) -> str:
    resp = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _auth_header(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_aes_gcm_encryption_and_redaction():
    plaintext = "SuperSecret!SSH#2026"
    c1, n1 = encrypt_secret(plaintext)
    c2, n2 = encrypt_secret(plaintext)

    assert c1 != plaintext
    assert c1 != c2  # unique random nonce every encryption
    assert n1 != n2
    assert decrypt_secret(c1, n1) == plaintext
    assert decrypt_secret(c2, n2) == plaintext

    resolved = ResolvedCredential(
        credential_id="cred-1",
        auth_type="password",
        username="opsadmin",
        secret=plaintext,
    )
    assert plaintext not in repr(resolved)
    assert "***REDACTED***" in repr(resolved)


@pytest.mark.asyncio
async def test_unauthenticated_rejected(client):
    for path in ("/api/v1/hosts", "/api/v1/credentials", "/api/v1/dashboard/summary", "/api/v1/auth/me"):
        resp = await client.get(path)
        assert resp.status_code == 401


@pytest.mark.asyncio
async def test_rbac_enforcement(client):
    auditor_token = await _login(client, "auditor", "Auditor!2026")
    reviewer_token = await _login(client, "reviewer", "Reviewer!2026")
    operator_token = await _login(client, "operator", "Operator!2026")

    # Read allowed for auditor & reviewer
    assert (await client.get("/api/v1/hosts", headers=_auth_header(auditor_token))).status_code == 200
    assert (await client.get("/api/v1/credentials", headers=_auth_header(reviewer_token))).status_code == 200

    # Write forbidden for auditor & reviewer (backend enforced)
    cred_payload = {
        "name": "forbidden-cred",
        "auth_type": "password",
        "username": "ops",
        "secret": "Password!123",
    }
    assert (await client.post("/api/v1/credentials", json=cred_payload, headers=_auth_header(auditor_token))).status_code == 403
    assert (await client.post("/api/v1/credentials", json=cred_payload, headers=_auth_header(reviewer_token))).status_code == 403

    host_payload = {
        "ci_id": "ci-denied-01",
        "hostname": "denied-01",
        "ip": "10.0.0.99",
        "port": 22,
        "env_tag": "PRD",
    }
    assert (await client.post("/api/v1/hosts", json=host_payload, headers=_auth_header(auditor_token))).status_code == 403
    assert (await client.post("/api/v1/hosts", json=host_payload, headers=_auth_header(reviewer_token))).status_code == 403

    # User management forbidden for operator
    assert (await client.get("/api/v1/users", headers=_auth_header(operator_token))).status_code == 403


@pytest.mark.asyncio
async def test_credential_vault_no_plaintext_and_reference_guard(client, test_session_factory):
    admin_token = await _login(client, "admin", "Admin!2026")
    operator_token = await _login(client, "operator", "Operator!2026")
    secret_plain = "MyUltraSecretPass!999"

    # Create credential
    create_resp = await client.post(
        "/api/v1/credentials",
        json={
            "name": "prod-linux-ssh",
            "description": "Production SSH",
            "auth_type": "password",
            "username": "opsadmin",
            "secret": secret_plain,
        },
        headers=_auth_header(operator_token),
    )
    assert create_resp.status_code == 201, create_resp.text
    assert secret_plain not in create_resp.text
    assert "secret_ciphertext" not in create_resp.text
    cred_id = create_resp.json()["id"]

    # Verify DB stores ciphertext, not plaintext
    async with test_session_factory() as db:
        cred_row = (await db.execute(select(Credential).where(Credential.name == "prod-linux-ssh"))).scalar_one()
        assert cred_row.secret_ciphertext != secret_plain
        assert secret_plain not in cred_row.secret_ciphertext
        old_ciphertext = cred_row.secret_ciphertext

    # Overwrite secret rotates ciphertext
    patch_resp = await client.patch(
        f"/api/v1/credentials/{cred_id}",
        json={"secret": "RotatedSecret!888"},
        headers=_auth_header(operator_token),
    )
    assert patch_resp.status_code == 200
    assert "RotatedSecret!888" not in patch_resp.text
    async with test_session_factory() as db:
        cred_row = (await db.execute(select(Credential).where(Credential.name == "prod-linux-ssh"))).scalar_one()
        assert cred_row.secret_ciphertext != old_ciphertext

    # Bind credential to a host
    host_resp = await client.post(
        "/api/v1/hosts",
        json={
            "ci_id": "ci-prd-01",
            "hostname": "prd-web-01",
            "ip": "10.10.1.10",
            "port": 22,
            "os_family": "linux",
            "env_tag": "PRD",
            "credential_id": cred_id,
            "tags": {"app": "gateway"},
        },
        headers=_auth_header(operator_token),
    )
    assert host_resp.status_code == 201
    host_id = host_resp.json()["id"]

    # Operator cannot delete credentials (admin only)
    assert (await client.delete(f"/api/v1/credentials/{cred_id}", headers=_auth_header(operator_token))).status_code == 403

    # Admin cannot delete credential while bound to a host -> 409
    del_blocked = await client.delete(f"/api/v1/credentials/{cred_id}", headers=_auth_header(admin_token))
    assert del_blocked.status_code == 409

    # Unbind host and delete credential
    unbind_resp = await client.patch(
        f"/api/v1/hosts/{host_id}",
        json={"clear_credential": True},
        headers=_auth_header(admin_token),
    )
    assert unbind_resp.status_code == 200
    assert (await client.delete(f"/api/v1/credentials/{cred_id}", headers=_auth_header(admin_token))).status_code == 204


@pytest.mark.asyncio
async def test_host_ssh_probe_and_dashboard_summary(client):
    admin_token = await _login(client, "admin", "Admin!2026")

    cred_resp = await client.post(
        "/api/v1/credentials",
        json={"name": "dev-ssh", "auth_type": "password", "username": "opsadmin", "secret": "OpsDemo!2026"},
        headers=_auth_header(admin_token),
    )
    cred_id = cred_resp.json()["id"]

    h1 = (
        await client.post(
            "/api/v1/hosts",
            json={
                "ci_id": "ci-dev-01",
                "hostname": "target-dev-01",
                "ip": "target-dev-01",
                "port": 22,
                "env_tag": "DEV",
                "credential_id": cred_id,
            },
            headers=_auth_header(admin_token),
        )
    ).json()

    # Duplicate ci_id rejected
    dup = await client.post(
        "/api/v1/hosts",
        json={"ci_id": "ci-dev-01", "hostname": "dup", "ip": "1.2.3.4", "env_tag": "DEV"},
        headers=_auth_header(admin_token),
    )
    assert dup.status_code == 409

    mock_health = HealthResult(
        ok=True,
        latency_ms=18,
        remote_hostname="target-dev-01",
        os_distro="Ubuntu 24.04.1 LTS",
        message="SSH 连通正常（耗时 18ms）",
    )
    with patch("app.api.v1.assets.SSHExecutor.test_connection", new=AsyncMock(return_value=mock_health)):
        probe_resp = await client.post(
            f"/api/v1/hosts/{h1['id']}/test-connection",
            headers=_auth_header(admin_token),
        )
        assert probe_resp.status_code == 200, probe_resp.text
        data = probe_resp.json()
        assert data["ok"] is True
        assert data["status"] == "online"
        assert data["detected_os_distro"] == "Ubuntu 24.04.1 LTS"

    summary = (await client.get("/api/v1/dashboard/summary", headers=_auth_header(admin_token))).json()
    assert summary["total_hosts"] == 1
    assert summary["online_hosts"] == 1
    assert summary["online_rate"] == 100.0
    assert summary["total_credentials"] == 1


@pytest.mark.asyncio
async def test_prd_env_downgrade_and_delete_guard_admin_only(client, test_session_factory):
    admin_token = await _login(client, "admin", "Admin!2026")
    operator_token = await _login(client, "operator", "Operator!2026")

    prd_host = (
        await client.post(
            "/api/v1/hosts",
            json={"ci_id": "ci-prd-guard", "hostname": "prd-core-01", "ip": "10.0.10.1", "env_tag": "PRD"},
            headers=_auth_header(admin_token),
        )
    ).json()
    dev_host = (
        await client.post(
            "/api/v1/hosts",
            json={"ci_id": "ci-dev-guard", "hostname": "dev-app-01", "ip": "10.0.20.1", "env_tag": "DEV"},
            headers=_auth_header(admin_token),
        )
    ).json()

    # Operator CANNOT downgrade PRD -> DEV
    r1 = await client.patch(
        f"/api/v1/hosts/{prd_host['id']}",
        json={"env_tag": "DEV"},
        headers=_auth_header(operator_token),
    )
    assert r1.status_code == 403

    # Operator CANNOT edit PRD host even without env change
    r2 = await client.patch(
        f"/api/v1/hosts/{prd_host['id']}",
        json={"hostname": "prd-core-renamed"},
        headers=_auth_header(operator_token),
    )
    assert r2.status_code == 403

    # Operator CANNOT change DEV -> UAT or DEV -> PRD
    r3 = await client.patch(
        f"/api/v1/hosts/{dev_host['id']}",
        json={"env_tag": "UAT"},
        headers=_auth_header(operator_token),
    )
    assert r3.status_code == 403
    r4 = await client.patch(
        f"/api/v1/hosts/{dev_host['id']}",
        json={"env_tag": "PRD"},
        headers=_auth_header(operator_token),
    )
    assert r4.status_code == 403

    # Operator CANNOT delete PRD host
    r5 = await client.delete(f"/api/v1/hosts/{prd_host['id']}", headers=_auth_header(operator_token))
    assert r5.status_code == 403

    # Operator CAN edit non-PRD host when env_tag unchanged
    r6 = await client.patch(
        f"/api/v1/hosts/{dev_host['id']}",
        json={"hostname": "dev-app-01-updated"},
        headers=_auth_header(operator_token),
    )
    assert r6.status_code == 200

    # Admin CAN transition DEV -> PRD and audit_logs records old_env_tag -> new_env_tag
    r7 = await client.patch(
        f"/api/v1/hosts/{dev_host['id']}",
        json={"env_tag": "PRD"},
        headers=_auth_header(admin_token),
    )
    assert r7.status_code == 200
    assert r7.json()["env_tag"] == "PRD"

    async with test_session_factory() as db:
        logs = (
            await db.execute(
                select(AuditLog).where(AuditLog.resource_id == dev_host["id"]).order_by(AuditLog.created_at.desc())
            )
        ).scalars().all()
        update_log = next(log for log in logs if log.action == "HOST_UPDATE" and log.detail.get("new_env_tag") == "PRD")
        assert update_log.detail["old_env_tag"] == "DEV"
        assert update_log.detail["new_env_tag"] == "PRD"
        assert update_log.detail["env_transition"] == "DEV -> PRD"

        blocked_del = (
            await db.execute(select(AuditLog).where(AuditLog.action == "HOST_DELETE_BLOCKED"))
        ).scalar_one_or_none()
        assert blocked_del is not None

    # Admin CAN delete PRD host
    assert (await client.delete(f"/api/v1/hosts/{prd_host['id']}", headers=_auth_header(admin_token))).status_code == 204


@pytest.mark.asyncio
async def test_credential_auth_type_change_requires_secret(client):
    admin_token = await _login(client, "admin", "Admin!2026")
    created = (
        await client.post(
            "/api/v1/credentials",
            json={"name": "switch-type-cred", "auth_type": "password", "username": "ops", "secret": "InitPass!2026"},
            headers=_auth_header(admin_token),
        )
    ).json()

    # Switching auth_type without secret rejected with 400
    r_no_secret = await client.patch(
        f"/api/v1/credentials/{created['id']}",
        json={"auth_type": "ssh_key"},
        headers=_auth_header(admin_token),
    )
    assert r_no_secret.status_code == 400

    # Switching auth_type with blank secret rejected with 400
    r_blank = await client.patch(
        f"/api/v1/credentials/{created['id']}",
        json={"auth_type": "ssh_key", "secret": "   "},
        headers=_auth_header(admin_token),
    )
    assert r_blank.status_code == 400

    # Switching auth_type with new secret succeeds
    r_ok = await client.patch(
        f"/api/v1/credentials/{created['id']}",
        json={"auth_type": "ssh_key", "secret": "-----BEGIN OPENSSH PRIVATE KEY-----\nMOCK\n-----END OPENSSH PRIVATE KEY-----"},
        headers=_auth_header(admin_token),
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["auth_type"] == "ssh_key"


@pytest.mark.asyncio
async def test_disabled_user_login_writes_audit(client, test_session_factory):
    admin_token = await _login(client, "admin", "Admin!2026")
    created = await client.post(
        "/api/v1/users",
        json={
            "username": "disabled_ops",
            "password": "Disabled!2026",
            "display_name": "Disabled Ops",
            "role": "operator",
            "is_active": False,
        },
        headers=_auth_header(admin_token),
    )
    assert created.status_code == 201

    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"username": "disabled_ops", "password": "Disabled!2026"},
    )
    assert login_resp.status_code == 403

    async with test_session_factory() as db:
        audit_row = (
            await db.execute(
                select(AuditLog).where(
                    AuditLog.action == "USER_LOGIN_DISABLED",
                    AuditLog.actor_name == "disabled_ops",
                )
            )
        ).scalar_one_or_none()
        assert audit_row is not None
        assert audit_row.risk_level == "MEDIUM"


def test_cors_whitelist_and_api_docs_toggle(monkeypatch):
    cfg = Settings(CORS_ORIGINS="https://ops.corp.local, *, http://localhost:8090")
    origins = cfg.cors_origins_list()
    assert "*" not in origins
    assert origins == ["https://ops.corp.local", "http://localhost:8090"]

    monkeypatch.setattr(settings, "ENABLE_API_DOCS", False)
    app_no_docs = create_app()
    assert app_no_docs.docs_url is None
    assert app_no_docs.openapi_url is None


@pytest.mark.asyncio
async def test_batch_probe_empty_ids_capped_at_100(client, test_session_factory):
    admin_token = await _login(client, "admin", "Admin!2026")
    async with test_session_factory() as db:
        db.add_all(
            [
                Host(
                    ci_id=f"ci-bulk-{i:03d}",
                    hostname=f"bulk-host-{i:03d}",
                    ip=f"10.10.0.{i % 250 + 1}",
                    port=22,
                    os_family="linux",
                    env_tag=EnvTag.DEV.value,
                )
                for i in range(105)
            ]
        )
        await db.commit()

    res = await client.post(
        "/api/v1/hosts/batch-test-connection",
        json={"host_ids": []},
        headers=_auth_header(admin_token),
    )
    assert res.status_code == 200
    assert res.json()["total"] == 100
