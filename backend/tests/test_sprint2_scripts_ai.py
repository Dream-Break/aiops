import uuid

import pytest
from sqlalchemy import select

from app.models.audit import AuditLog
from app.models.llm import LLMProvider
from app.models.script import ScriptVersion
from app.services.command_guard import scan_script_content


async def _login(client, username: str, password: str) -> str:
    resp = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_command_guard_block_and_confirm_rules():
    # BLOCK rules caught
    bad_linux = "#!/usr/bin/env bash\n# rm -rf / in comment should be ignored\nrm -rf /\nmkfs.ext4 /dev/sdb\ndd if=/dev/zero of=/dev/sda bs=1M\n"
    res = scan_script_content(bad_linux, "bash")
    assert res["passed"] is False
    assert res["has_block"] is True
    assert res["block_count"] == 3
    assert [f["line_no"] for f in res["findings"]] == [3, 4, 5]

    bad_win = "Format-Volume -DriveLetter C\nRemove-Item 'C:\\*' -Recurse -Force\n"
    res_win = scan_script_content(bad_win, "powershell")
    assert res_win["has_block"] is True
    assert res_win["block_count"] >= 2

    # Safe scoped cleanup is NOT false-positive blocked
    safe_cleanup = "#!/usr/bin/env bash\nrm -rf /tmp/aiops_cache\necho ok\n"
    res_safe = scan_script_content(safe_cleanup, "bash")
    assert res_safe["passed"] is True
    assert res_safe["has_block"] is False

    # CONFIRM rules caught without blocking
    confirm_script = "#!/usr/bin/env bash\nsystemctl stop nginx\nreboot\n"
    res_cfm = scan_script_content(confirm_script, "bash")
    assert res_cfm["passed"] is True
    assert res_cfm["has_block"] is False
    assert res_cfm["has_confirm"] is True
    assert res_cfm["confirm_count"] == 2


@pytest.mark.asyncio
async def test_script_lifecycle_immutability_sod_and_guards(client, test_session_factory):
    admin_token = await _login(client, "admin", "Admin!2026")
    operator_token = await _login(client, "operator", "Operator!2026")
    reviewer_token = await _login(client, "reviewer", "Reviewer!2026")
    auditor_token = await _login(client, "auditor", "Auditor!2026")

    # Auditor cannot create scripts
    assert (
        await client.post(
            "/api/v1/scripts",
            json={"name": "denied-script", "content": "echo hi"},
            headers=_auth(auditor_token),
        )
    ).status_code == 403

    # Operator creates a DRAFT containing a BLOCK command
    created = await client.post(
        "/api/v1/scripts",
        json={
            "name": "nginx-reload-test",
            "description": "Test governance flow",
            "category": "change",
            "language": "bash",
            "os_family": "linux",
            "access_mode": "write_change",
            "content": "#!/usr/bin/env bash\nrm -rf /\n",
            "rollback_content": "echo rollback\n",
        },
        headers=_auth(operator_token),
    )
    assert created.status_code == 201, created.text
    asset_id = created.json()["id"]
    ver = created.json()["versions"][0]
    ver_id = ver["id"]
    assert ver["status"] == "DRAFT"
    assert ver["static_scan_result"]["has_block"] is True

    # Run AI audit on BLOCK script -> risk_level forced to CRITICAL
    audit_bad = await client.post(f"/api/v1/ai/audit-script/{ver_id}", headers=_auth(operator_token))
    assert audit_bad.status_code == 200
    assert audit_bad.json()["ai_audit_report"]["risk_level"] == "CRITICAL"

    # Submit for review MUST be rejected (BLOCK command)
    sub_blocked = await client.post(
        f"/api/v1/scripts/{asset_id}/versions/{ver_id}/submit-review",
        headers=_auth(operator_token),
    )
    assert sub_blocked.status_code == 400

    # Operator fixes script to clean code -> old ai_audit_report automatically invalidated
    fixed = await client.put(
        f"/api/v1/scripts/{asset_id}/versions/{ver_id}",
        json={
            "content": "#!/usr/bin/env bash\nset -euo pipefail\nnginx -t && systemctl reload nginx\n",
            "rollback_content": "#!/usr/bin/env bash\nsystemctl reload nginx\n",
        },
        headers=_auth(operator_token),
    )
    assert fixed.status_code == 200
    assert fixed.json()["ai_audit_report"] is None
    assert fixed.json()["static_scan_result"]["has_block"] is False

    # Submitting without fresh AI audit report rejected -> 400
    sub_no_audit = await client.post(
        f"/api/v1/scripts/{asset_id}/versions/{ver_id}/submit-review",
        headers=_auth(operator_token),
    )
    assert sub_no_audit.status_code == 400

    # Generate fresh AI audit report -> then submit succeeds
    audit_ok = await client.post(f"/api/v1/ai/audit-script/{ver_id}", headers=_auth(operator_token))
    assert audit_ok.status_code == 200
    assert audit_ok.json()["ai_audit_report"]["risk_level"] in ("LOW", "MEDIUM", "HIGH")

    sub_ok = await client.post(
        f"/api/v1/scripts/{asset_id}/versions/{ver_id}/submit-review",
        headers=_auth(operator_token),
    )
    assert sub_ok.status_code == 200
    assert sub_ok.json()["status"] == "REVIEWING"

    # Immutability guard: editing REVIEWING version returns 409
    edit_locked = await client.put(
        f"/api/v1/scripts/{asset_id}/versions/{ver_id}",
        json={"content": "echo tampered"},
        headers=_auth(operator_token),
    )
    assert edit_locked.status_code == 409

    # Reject without comment -> 400; reject with comment -> returns to DRAFT
    rej_no_comment = await client.post(
        f"/api/v1/scripts/{asset_id}/versions/{ver_id}/review",
        json={"decision": "reject", "comment": ""},
        headers=_auth(reviewer_token),
    )
    assert rej_no_comment.status_code == 400

    rej_ok = await client.post(
        f"/api/v1/scripts/{asset_id}/versions/{ver_id}/review",
        json={"decision": "reject", "comment": "请增加配置文件存在性预检"},
        headers=_auth(reviewer_token),
    )
    assert rej_ok.status_code == 200
    assert rej_ok.json()["status"] == "DRAFT"

    # Re-submit & approve by reviewer -> REVIEW_APPROVED
    assert (
        await client.post(
            f"/api/v1/scripts/{asset_id}/versions/{ver_id}/submit-review",
            headers=_auth(operator_token),
        )
    ).status_code == 200
    approved = await client.post(
        f"/api/v1/scripts/{asset_id}/versions/{ver_id}/review",
        json={"decision": "approve", "comment": "逻辑清晰，批准进入非生产实测"},
        headers=_auth(reviewer_token),
    )
    assert approved.status_code == 200
    assert approved.json()["status"] == "REVIEW_APPROVED"

    # Immutability guard on REVIEW_APPROVED -> 409
    assert (
        await client.put(
            f"/api/v1/scripts/{asset_id}/versions/{ver_id}",
            json={"content": "echo illegal"},
            headers=_auth(admin_token),
        )
    ).status_code == 409

    # Publishing without Sprint 3 non-prod execution snapshot MUST be hard blocked -> 400
    pub_blocked = await client.post(
        f"/api/v1/scripts/{asset_id}/versions/{ver_id}/publish",
        headers=_auth(admin_token),
    )
    assert pub_blocked.status_code == 400

    # Derive new version -> v1.1.0 DRAFT
    derived = await client.post(
        f"/api/v1/scripts/{asset_id}/versions",
        json={"base_version_id": ver_id},
        headers=_auth(operator_token),
    )
    assert derived.status_code == 201
    assert derived.json()["version"] == "v1.1.0"
    assert derived.json()["status"] == "DRAFT"

    # Separation of Duties (SoD): admin cannot self-approve their own script
    admin_script = (
        await client.post(
            "/api/v1/scripts",
            json={"name": "admin-sod-test", "content": "#!/usr/bin/env bash\nhostname\n"},
            headers=_auth(admin_token),
        )
    ).json()
    a_id = admin_script["id"]
    a_vid = admin_script["versions"][0]["id"]
    await client.post(f"/api/v1/ai/audit-script/{a_vid}", headers=_auth(admin_token))
    await client.post(f"/api/v1/scripts/{a_id}/versions/{a_vid}/submit-review", headers=_auth(admin_token))

    self_approve = await client.post(
        f"/api/v1/scripts/{a_id}/versions/{a_vid}/review",
        json={"decision": "approve"},
        headers=_auth(admin_token),
    )
    assert self_approve.status_code == 403

    # Verify tamper detection on SHA-256 mismatch
    async with test_session_factory() as db:
        v_row = (
            await db.execute(select(ScriptVersion).where(ScriptVersion.id == uuid.UUID(derived.json()["id"])))
        ).scalar_one()
        v_row.content = "echo tampered-directly-in-db"
        await db.commit()

    tampered_resp = await client.post(
        f"/api/v1/ai/audit-script/{derived.json()['id']}",
        headers=_auth(operator_token),
    )
    assert tampered_resp.status_code == 409

    # Verify audit records exist for SoD block & publish block
    async with test_session_factory() as db:
        sod_log = (
            await db.execute(select(AuditLog).where(AuditLog.action == "SCRIPT_REVIEW_SOD_BLOCKED"))
        ).scalar_one_or_none()
        pub_log = (
            await db.execute(select(AuditLog).where(AuditLog.action == "SCRIPT_PUBLISH_BLOCKED"))
        ).scalar_one_or_none()
        assert sod_log is not None
        assert pub_log is not None


@pytest.mark.asyncio
async def test_ai_context_generation_and_llm_provider_vault(client, test_session_factory):
    admin_token = await _login(client, "admin", "Admin!2026")
    operator_token = await _login(client, "operator", "Operator!2026")

    # Create host for context injection
    host = (
        await client.post(
            "/api/v1/hosts",
            json={
                "ci_id": "ci-ai-ctx-01",
                "hostname": "dev-nginx-01",
                "ip": "10.0.1.50",
                "os_family": "linux",
                "os_distro": "Kylin V10 SP3",
                "env_tag": "DEV",
            },
            headers=_auth(admin_token),
        )
    ).json()

    # Generate script in offline mock mode with host context
    gen = await client.post(
        "/api/v1/ai/generate-script",
        json={
            "requirement": "生成 Nginx 配置安全备份与平滑重载脚本",
            "host_id": host["id"],
            "language": "bash",
            "os_family": "linux",
            "access_mode": "write_change",
        },
        headers=_auth(operator_token),
    )
    assert gen.status_code == 200, gen.text
    gdata = gen.json()
    assert gdata["mode"] == "mock"
    assert "Kylin V10 SP3" in gdata["content"]
    assert gdata["rollback_content"]
    assert gdata["static_scan_result"]["passed"] is True

    # LLM Provider RBAC & zero-plaintext AES-256-GCM storage
    assert (
        await client.post(
            "/api/v1/llm-providers",
            json={
                "name": "denied-llm",
                "base_url": "https://api.deepseek.com/v1",
                "model_name": "deepseek-chat",
                "api_key": "sk-secret",
            },
            headers=_auth(operator_token),
        )
    ).status_code == 403

    secret_key = "sk-deepseek-ultra-secret-2026"
    p1 = await client.post(
        "/api/v1/llm-providers",
        json={
            "name": "DeepSeek-Corp",
            "base_url": "https://api.deepseek.com/v1",
            "model_name": "deepseek-chat",
            "api_key": secret_key,
            "is_default": True,
            "enabled": True,
        },
        headers=_auth(admin_token),
    )
    assert p1.status_code == 201, p1.text
    assert secret_key not in p1.text
    assert "api_key_ciphertext" not in p1.text
    assert p1.json()["has_api_key"] is True

    async with test_session_factory() as db:
        row = (await db.execute(select(LLMProvider).where(LLMProvider.name == "DeepSeek-Corp"))).scalar_one()
        assert row.api_key_ciphertext != secret_key
        assert secret_key not in (row.api_key_ciphertext or "")

    # Adding second default provider unsets first default
    p2 = await client.post(
        "/api/v1/llm-providers",
        json={
            "name": "Internal-Ollama",
            "base_url": "http://127.0.0.1:11434/v1",
            "model_name": "qwen2.5-coder:14b",
            "is_default": True,
            "enabled": True,
        },
        headers=_auth(admin_token),
    )
    assert p2.status_code == 201
    all_providers = (await client.get("/api/v1/llm-providers", headers=_auth(admin_token))).json()
    defaults = [p["name"] for p in all_providers if p["is_default"]]
    assert defaults == ["Internal-Ollama"]


def test_command_guard_rm_bypass_variants():
    bypass_samples = [
        "rm -r -f /",
        "rm --recursive --force /",
        "rm -rf /etc/*",
        "rm -rf /var/*",
        "rm -rf /usr/*",
        "sudo rm --force --recursive /etc/*",
        "echo ok && rm -f -r /var/*",
    ]
    for cmd in bypass_samples:
        res = scan_script_content(f"#!/usr/bin/env bash\n{cmd}\n", "bash")
        assert res["has_block"] is True, f"Expected BLOCK for: {cmd}"
        assert any(f["rule_id"] == "BLK_RM_ROOT" and f["target"] == "main" for f in res["findings"])

    # Safe scoped cleanup remains allowed
    safe = scan_script_content("#!/usr/bin/env bash\nrm -rf /tmp/aiops_cache\n", "bash")
    assert safe["has_block"] is False


@pytest.mark.asyncio
async def test_rollback_scan_and_unified_hash_invalidation(client):
    operator_token = await _login(client, "operator", "Operator!2026")

    # Main is safe, but rollback has a BLOCK command
    created = await client.post(
        "/api/v1/scripts",
        json={
            "name": "rollback-guard-test",
            "category": "change",
            "language": "bash",
            "os_family": "linux",
            "access_mode": "write_change",
            "content": "#!/usr/bin/env bash\necho safe-main\n",
            "rollback_content": "#!/usr/bin/env bash\nrm -r -f /etc/*\n",
        },
        headers=_auth(operator_token),
    )
    assert created.status_code == 201
    aid = created.json()["id"]
    ver = created.json()["versions"][0]
    vid = ver["id"]
    assert ver["static_scan_result"]["has_block"] is True
    assert any(f["target"] == "rollback" and f["rule_id"] == "BLK_RM_ROOT" for f in ver["static_scan_result"]["findings"])

    # Run audit & attempt submit -> MUST block because rollback has BLOCK command
    audit1 = await client.post(f"/api/v1/ai/audit-script/{vid}", headers=_auth(operator_token))
    assert audit1.status_code == 200
    assert audit1.json()["ai_audit_report"]["risk_level"] == "CRITICAL"

    sub_blocked = await client.post(
        f"/api/v1/scripts/{aid}/versions/{vid}/submit-review",
        headers=_auth(operator_token),
    )
    assert sub_blocked.status_code == 400

    # Fix rollback, audit -> ok
    fixed = await client.put(
        f"/api/v1/scripts/{aid}/versions/{vid}",
        json={
            "content": "#!/usr/bin/env bash\necho safe-main\n",
            "rollback_content": "#!/usr/bin/env bash\necho safe-rollback-v1\n",
        },
        headers=_auth(operator_token),
    )
    assert fixed.status_code == 200
    sha_v1 = fixed.json()["content_sha256"]

    assert (await client.post(f"/api/v1/ai/audit-script/{vid}", headers=_auth(operator_token))).status_code == 200

    # Edit ONLY rollback_content -> MUST change content_sha256 & invalidate ai_audit_report
    edited_rb = await client.put(
        f"/api/v1/scripts/{aid}/versions/{vid}",
        json={
            "content": "#!/usr/bin/env bash\necho safe-main\n",
            "rollback_content": "#!/usr/bin/env bash\necho safe-rollback-v2\n",
        },
        headers=_auth(operator_token),
    )
    assert edited_rb.status_code == 200
    assert edited_rb.json()["content_sha256"] != sha_v1
    assert edited_rb.json()["ai_audit_report"] is None

    # Submit MUST fail until re-audited
    assert (
        await client.post(f"/api/v1/scripts/{aid}/versions/{vid}/submit-review", headers=_auth(operator_token))
    ).status_code == 400


@pytest.mark.asyncio
async def test_access_mode_lock_immutable_audit_last_editor_sod_and_publish_rbac(client, test_session_factory):
    admin_token = await _login(client, "admin", "Admin!2026")
    operator_token = await _login(client, "operator", "Operator!2026")
    reviewer_token = await _login(client, "reviewer", "Reviewer!2026")

    # Operator creates a write_change DRAFT
    created = (
        await client.post(
            "/api/v1/scripts",
            json={
                "name": "sod-access-mode-test",
                "category": "change",
                "language": "bash",
                "os_family": "linux",
                "access_mode": "write_change",
                "content": "#!/usr/bin/env bash\necho v1\n",
                "rollback_content": "echo rb\n",
            },
            headers=_auth(operator_token),
        )
    ).json()
    aid = created["id"]
    vid = created["versions"][0]["id"]

    # While only DRAFT exists, toggling access_mode is allowed
    assert (
        await client.patch(
            f"/api/v1/scripts/{aid}",
            json={"access_mode": "read_only"},
            headers=_auth(operator_token),
        )
    ).status_code == 200
    assert (
        await client.patch(
            f"/api/v1/scripts/{aid}",
            json={"access_mode": "write_change"},
            headers=_auth(operator_token),
        )
    ).status_code == 200

    # Admin edits operator's DRAFT -> last_edited_by becomes admin
    edited = await client.put(
        f"/api/v1/scripts/{aid}/versions/{vid}",
        json={"content": "#!/usr/bin/env bash\necho edited-by-admin\n", "rollback_content": "echo rb\n"},
        headers=_auth(admin_token),
    )
    assert edited.status_code == 200
    assert edited.json()["created_by"] != edited.json()["last_edited_by"]

    # Operator runs AI audit & submits -> REVIEWING
    assert (await client.post(f"/api/v1/ai/audit-script/{vid}", headers=_auth(operator_token))).status_code == 200
    assert (
        await client.post(f"/api/v1/scripts/{aid}/versions/{vid}/submit-review", headers=_auth(operator_token))
    ).status_code == 200

    # 1. Immutable audit protection: re-running AI audit on REVIEWING returns 409
    assert (await client.post(f"/api/v1/ai/audit-script/{vid}", headers=_auth(admin_token))).status_code == 409

    # 2. Access mode lock: cannot downgrade write_change -> read_only once non-DRAFT exists -> 409
    downgrade = await client.patch(
        f"/api/v1/scripts/{aid}",
        json={"access_mode": "read_only"},
        headers=_auth(admin_token),
    )
    assert downgrade.status_code == 409

    # 3. SoD catches last_edited_by: admin edited this version, so admin CANNOT approve -> 403
    admin_self_review = await client.post(
        f"/api/v1/scripts/{aid}/versions/{vid}/review",
        json={"decision": "approve"},
        headers=_auth(admin_token),
    )
    assert admin_self_review.status_code == 403

    # Independent reviewer approves -> REVIEW_APPROVED
    rev_ok = await client.post(
        f"/api/v1/scripts/{aid}/versions/{vid}/review",
        json={"decision": "approve", "comment": "独立评审通过"},
        headers=_auth(reviewer_token),
    )
    assert rev_ok.status_code == 200
    assert rev_ok.json()["status"] == "REVIEW_APPROVED"

    # 4. /publish tightened to admin/reviewer ONLY -> operator gets 403
    assert (
        await client.post(f"/api/v1/scripts/{aid}/versions/{vid}/publish", headers=_auth(operator_token))
    ).status_code == 403
    # Reviewer/Admin reaches the non-prod evidence hard guard -> 400
    assert (
        await client.post(f"/api/v1/scripts/{aid}/versions/{vid}/publish", headers=_auth(reviewer_token))
    ).status_code == 400

    async with test_session_factory() as db:
        am_log = (
            await db.execute(select(AuditLog).where(AuditLog.action == "SCRIPT_ACCESS_MODE_BLOCKED"))
        ).scalar_one_or_none()
        assert am_log is not None
