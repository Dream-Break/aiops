import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.models.audit import AuditLog
from app.models.itsm import ITSMConnector, ITSMConnectorType, MockITSMTicket
from app.models.script import ScriptVersion
from app.services.execution_guard import render_script_with_params
from app.services.executor.base import ExecutionResult, LogChunk
from app.services.itsm_adapter import validate_callback_url


async def _login(client, username: str, password: str) -> str:
    resp = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _wait_for_status(client, headers, exec_id: str, expected: set[str], timeout_sec: float = 5.0) -> dict:
    deadline = asyncio.get_event_loop().time() + timeout_sec
    last = None
    while asyncio.get_event_loop().time() < deadline:
        r = await client.get(f"/api/v1/executions/{exec_id}", headers=headers)
        assert r.status_code == 200
        last = r.json()
        if last["status"] in expected:
            return last
        await asyncio.sleep(0.05)
    raise AssertionError(f"Timed out waiting for status {expected}, last={last['status'] if last else None}")


async def _setup_cred_and_hosts(client, admin_h):
    cred = (
        await client.post(
            "/api/v1/credentials",
            json={"name": "exec-ssh-cred", "auth_type": "password", "username": "opsadmin", "secret": "OpsDemo!2026"},
            headers=admin_h,
        )
    ).json()
    dev_h = (
        await client.post(
            "/api/v1/hosts",
            json={
                "ci_id": "ci-dev-exec",
                "hostname": "target-dev-01",
                "ip": "10.0.0.11",
                "port": 22,
                "os_family": "linux",
                "env_tag": "DEV",
                "credential_id": cred["id"],
            },
            headers=admin_h,
        )
    ).json()
    prd_h = (
        await client.post(
            "/api/v1/hosts",
            json={
                "ci_id": "ci-prd-exec",
                "hostname": "target-prd-01",
                "ip": "10.0.0.21",
                "port": 22,
                "os_family": "linux",
                "env_tag": "PRD",
                "credential_id": cred["id"],
            },
            headers=admin_h,
        )
    ).json()
    return dev_h, prd_h


async def _make_approved_script(client, op_h, rev_h, *, name: str, content: str, access_mode: str, params=None):
    created = (
        await client.post(
            "/api/v1/scripts",
            json={
                "name": name,
                "category": "change" if access_mode == "write_change" else "inspection",
                "language": "bash",
                "os_family": "linux",
                "access_mode": access_mode,
                "content": content,
                "rollback_content": "echo rollback\n",
                "params_schema": {"parameters": params or []},
            },
            headers=op_h,
        )
    ).json()
    aid = created["id"]
    vid = created["versions"][0]["id"]
    assert (await client.post(f"/api/v1/ai/audit-script/{vid}", headers=op_h)).status_code == 200
    assert (await client.post(f"/api/v1/scripts/{aid}/versions/{vid}/submit-review", headers=op_h)).status_code == 200
    assert (
        await client.post(
            f"/api/v1/scripts/{aid}/versions/{vid}/review",
            json={"decision": "approve", "comment": "ok"},
            headers=rev_h,
        )
    ).status_code == 200
    return aid, vid


@pytest.mark.asyncio
async def test_post_render_command_block_and_secret_redaction(client, test_session_factory):
    admin_h = _auth(await _login(client, "admin", "Admin!2026"))
    op_h = _auth(await _login(client, "operator", "Operator!2026"))
    rev_h = _auth(await _login(client, "reviewer", "Reviewer!2026"))
    dev_h, _ = await _setup_cred_and_hosts(client, admin_h)

    _, vid = await _make_approved_script(
        client,
        op_h,
        rev_h,
        name="param-cleanup-test",
        content="#!/usr/bin/env bash\nrm -rf {{TARGET_DIR}}\necho secret={{DB_PASS}}\n",
        access_mode="write_change",
        params=[
            {"name": "TARGET_DIR", "type": "string", "required": True, "secret": False},
            {"name": "DB_PASS", "type": "secret", "required": True, "secret": True},
        ],
    )

    # 1. Injecting TARGET_DIR="/etc/*" triggers POST-RENDER COMMAND_BLOCKED (400) & zero SSH calls
    mock_ssh = AsyncMock()
    with patch("app.services.execution_runner.SSHExecutor.execute_script", new=mock_ssh):
        blocked = await client.post(
            "/api/v1/executions",
            json={
                "script_version_id": vid,
                "host_ids": [dev_h["id"]],
                "input_params": {"TARGET_DIR": "/etc/*", "DB_PASS": "UltraSecretDBPass!2026"},
            },
            headers=op_h,
        )
        assert blocked.status_code == 400
        assert mock_ssh.call_count == 0

    async with test_session_factory() as db:
        blk_log = (await db.execute(select(AuditLog).where(AuditLog.action == "COMMAND_BLOCKED"))).scalar_one_or_none()
        assert blk_log is not None
        assert blk_log.risk_level == "CRITICAL"

    # 2. Safe TARGET_DIR runs cleanly AND redacts secret in DB params & stdout logs
    async def _fake_exec(self, target, cred, script, timeout_sec, stream_callback):
        await stream_callback(LogChunk(stream="stdout", line="echo secret=UltraSecretDBPass!2026"))
        return ExecutionResult(exit_code=0, stdout="echo secret=UltraSecretDBPass!2026", stderr="")

    with patch("app.services.execution_runner.SSHExecutor.execute_script", new=_fake_exec):
        ok_resp = await client.post(
            "/api/v1/executions",
            json={
                "script_version_id": vid,
                "host_ids": [dev_h["id"]],
                "input_params": {"TARGET_DIR": "/tmp/app_cache", "DB_PASS": "UltraSecretDBPass!2026"},
            },
            headers=op_h,
        )
        assert ok_resp.status_code == 201, ok_resp.text
        assert "UltraSecretDBPass!2026" not in ok_resp.text
        done = await _wait_for_status(client, op_h, ok_resp.json()["id"], {"SUCCESS"})
        assert done["input_params"]["DB_PASS"] == "***REDACTED***"
        assert "UltraSecretDBPass!2026" not in done["host_tasks"][0]["stdout_log"]
        assert "***REDACTED***" in done["host_tasks"][0]["stdout_log"]


@pytest.mark.asyncio
async def test_non_prod_publish_and_plan_a_prd_itsm_change_gate(client, test_session_factory):
    admin_h = _auth(await _login(client, "admin", "Admin!2026"))
    op_h = _auth(await _login(client, "operator", "Operator!2026"))
    rev_h = _auth(await _login(client, "reviewer", "Reviewer!2026"))
    dev_h, prd_h = await _setup_cred_and_hosts(client, admin_h)

    # Setup Mock ITSM connector & 2 tickets (approved in-window vs pending)
    await client.post(
        "/api/v1/itsm/connectors",
        json={
            "name": "test-mock-itsm",
            "connector_type": "mock_itsm",
            "base_url": "internal://mock-itsm",
            "webhook_secret": "wh-secret-2026",
            "is_default": True,
            "enabled": True,
        },
        headers=admin_h,
    )
    now = datetime.now(timezone.utc)
    await client.post(
        "/api/v1/itsm/mock-tickets",
        json={
            "ticket_no": "CHG-OK-001",
            "ticket_type": "CHANGE",
            "title": "Approved PRD Change",
            "status": "SCHEDULED_FOR_IMPLEMENTATION",
            "window_start": (now - timedelta(hours=1)).isoformat(),
            "window_end": (now + timedelta(hours=3)).isoformat(),
            "related_ci_ids": [prd_h["ci_id"]],
        },
        headers=admin_h,
    )
    await client.post(
        "/api/v1/itsm/mock-tickets",
        json={
            "ticket_no": "CHG-PENDING-002",
            "ticket_type": "CHANGE",
            "title": "Unapproved PRD Change",
            "status": "PENDING_APPROVAL",
            "window_start": (now - timedelta(hours=1)).isoformat(),
            "window_end": (now + timedelta(hours=3)).isoformat(),
            "related_ci_ids": [prd_h["ci_id"]],
        },
        headers=admin_h,
    )

    # Create both a write_change and a read_only approved script
    w_aid, w_vid = await _make_approved_script(
        client, op_h, rev_h, name="prd-write-script", content="#!/usr/bin/env bash\necho write-ok\n", access_mode="write_change"
    )
    r_aid, r_vid = await _make_approved_script(
        client, op_h, rev_h, name="prd-readonly-script", content="#!/usr/bin/env bash\nhostname\n", access_mode="read_only"
    )

    # Non-published REVIEW_APPROVED script blocked on PRD -> 403
    assert (
        await client.post(
            "/api/v1/executions",
            json={"script_version_id": w_vid, "host_ids": [prd_h["id"]]},
            headers=op_h,
        )
    ).status_code == 403

    async def _ok_ssh(self, target, cred, script, timeout_sec, stream_callback):
        await stream_callback(LogChunk(stream="stdout", line=f"ok on {target.hostname}"))
        return ExecutionResult(exit_code=0, stdout=f"ok on {target.hostname}", stderr="")

    with patch("app.services.execution_runner.SSHExecutor.execute_script", new=_ok_ssh):
        # Run BOTH scripts on DEV -> auto-transitions to NON_PROD_VERIFIED
        for aid, vid in ((w_aid, w_vid), (r_aid, r_vid)):
            ex = (
                await client.post(
                    "/api/v1/executions",
                    json={"script_version_id": vid, "host_ids": [dev_h["id"]]},
                    headers=op_h,
                )
            ).json()
            await _wait_for_status(client, op_h, ex["id"], {"SUCCESS"})
            detail = (await client.get(f"/api/v1/scripts/{aid}", headers=op_h)).json()
            assert detail["versions"][0]["status"] == "NON_PROD_VERIFIED"
            assert detail["versions"][0]["non_prod_evidence_run_id"] == ex["id"]

            # Publish -> PUBLISHED!
            pub = await client.post(f"/api/v1/scripts/{aid}/versions/{vid}/publish", headers=rev_h)
            assert pub.status_code == 200
            assert pub.json()["status"] == "PUBLISHED"

        # PLAN A: PUBLISHED read_only script ALLOWED on PRD without ITSM ticket
        ro_prd = await client.post(
            "/api/v1/executions",
            json={"script_version_id": r_vid, "host_ids": [prd_h["id"]]},
            headers=op_h,
        )
        assert ro_prd.status_code == 201
        await _wait_for_status(client, op_h, ro_prd.json()["id"], {"SUCCESS"})

        # PLAN A: PUBLISHED write_change script on PRD requires valid ITSM Change Gate
        # Missing ticket -> 403
        assert (
            await client.post(
                "/api/v1/executions",
                json={"script_version_id": w_vid, "host_ids": [prd_h["id"]]},
                headers=op_h,
            )
        ).status_code == 403

        # Unapproved ticket -> 403
        assert (
            await client.post(
                "/api/v1/executions",
                json={"script_version_id": w_vid, "host_ids": [prd_h["id"]], "itsm_ticket_id": "CHG-PENDING-002"},
                headers=op_h,
            )
        ).status_code == 403

        # Approved in-window CI-matched ticket -> 201 ALLOWED & auto-writes worklog!
        ok_prd = await client.post(
            "/api/v1/executions",
            json={"script_version_id": w_vid, "host_ids": [prd_h["id"]], "itsm_ticket_id": "CHG-OK-001"},
            headers=op_h,
        )
        assert ok_prd.status_code == 201, ok_prd.text
        await _wait_for_status(client, op_h, ok_prd.json()["id"], {"SUCCESS"})

    async with test_session_factory() as db:
        tk = (await db.execute(select(MockITSMTicket).where(MockITSMTicket.ticket_no == "CHG-OK-001"))).scalar_one()
        assert len(tk.worklogs) >= 1
        assert "SUCCESS" in tk.worklogs[-1]["summary"]


@pytest.mark.asyncio
async def test_dag_cycle_approval_resume_webhook_and_audit_center(client):
    admin_h = _auth(await _login(client, "admin", "Admin!2026"))
    op_h = _auth(await _login(client, "operator", "Operator!2026"))
    rev_h = _auth(await _login(client, "reviewer", "Reviewer!2026"))
    aud_h = _auth(await _login(client, "auditor", "Auditor!2026"))
    dev_h, prd_h = await _setup_cred_and_hosts(client, admin_h)

    # Cycle detection -> 400
    cyclic = await client.post(
        "/api/v1/workflows",
        json={
            "name": "cyclic-dag",
            "dag_definition": {
                "nodes": [
                    {"id": "a", "type": "APPROVAL_NODE", "position": {"x": 0, "y": 0}, "data": {}},
                    {"id": "b", "type": "APPROVAL_NODE", "position": {"x": 100, "y": 0}, "data": {}},
                ],
                "edges": [
                    {"id": "e1", "source": "a", "target": "b"},
                    {"id": "e2", "source": "b", "target": "a"},
                ],
            },
        },
        headers=op_h,
    )
    assert cyclic.status_code == 400

    # Prepare a PUBLISHED script that emits ::set-output
    aid, vid = await _make_approved_script(
        client,
        op_h,
        rev_h,
        name="dag-step-script",
        content="#!/usr/bin/env bash\necho ::set-output name=bak::/var/bak/1.conf\necho got={{BAK_PATH}}\n",
        access_mode="read_only",
        params=[{"name": "BAK_PATH", "type": "string", "required": False, "default": "init", "secret": False}],
    )

    seen_scripts: list[str] = []

    async def _dag_ssh(self, target, cred, script, timeout_sec, stream_callback):
        seen_scripts.append(script.content)
        out = "::set-output name=bak::/var/bak/1.conf\nok"
        await stream_callback(LogChunk(stream="stdout", line=out))
        return ExecutionResult(exit_code=0, stdout=out, stderr="")

    with patch("app.services.execution_runner.SSHExecutor.execute_script", new=_dag_ssh):
        # Verify & publish script first
        ex0 = (
            await client.post("/api/v1/executions", json={"script_version_id": vid, "host_ids": [dev_h["id"]]}, headers=op_h)
        ).json()
        await _wait_for_status(client, op_h, ex0["id"], {"SUCCESS"})
        assert (await client.post(f"/api/v1/scripts/{aid}/versions/{vid}/publish", headers=rev_h)).status_code == 200

        # Create 3-node DAG: step1 -> approval_gate -> step2 (consumes {{steps.step1.outputs.bak}})
        wf = (
            await client.post(
                "/api/v1/workflows",
                json={
                    "name": "dag-e2e-approval",
                    "dag_definition": {
                        "nodes": [
                            {
                                "id": "step1",
                                "type": "SCRIPT_NODE",
                                "position": {"x": 0, "y": 0},
                                "data": {"label": "Step 1", "script_version_id": vid, "host_ids": [dev_h["id"]]},
                            },
                            {
                                "id": "gate1",
                                "type": "APPROVAL_NODE",
                                "position": {"x": 200, "y": 0},
                                "data": {"label": "Manual Approval"},
                            },
                            {
                                "id": "step2",
                                "type": "SCRIPT_NODE",
                                "position": {"x": 400, "y": 0},
                                "data": {
                                    "label": "Step 2",
                                    "script_version_id": vid,
                                    "host_ids": [dev_h["id"]],
                                    "params_binding": {"BAK_PATH": "{{steps.step1.outputs.bak}}"},
                                },
                            },
                        ],
                        "edges": [
                            {"id": "e1", "source": "step1", "target": "gate1"},
                            {"id": "e2", "source": "gate1", "target": "step2"},
                        ],
                    },
                },
                headers=op_h,
            )
        ).json()

        # Execute DAG on DEV -> pauses at WAITING_APPROVAL
        wf_ex = (await client.post(f"/api/v1/workflows/{wf['id']}/execute", json={}, headers=op_h)).json()
        paused = await _wait_for_status(client, op_h, wf_ex["id"], {"WAITING_APPROVAL"})
        assert paused["node_states"]["step1"]["status"] == "SUCCESS"
        assert paused["node_states"]["gate1"]["status"] == "WAITING_APPROVAL"

        # Operator cannot approve -> 403; Reviewer approves -> resumes & finishes SUCCESS!
        assert (
            await client.post(
                f"/api/v1/executions/{wf_ex['id']}/nodes/gate1/approve",
                json={"decision": "approve"},
                headers=op_h,
            )
        ).status_code == 403
        assert (
            await client.post(
                f"/api/v1/executions/{wf_ex['id']}/nodes/gate1/approve",
                json={"decision": "approve", "comment": "放行"},
                headers=rev_h,
            )
        ).status_code == 200
        done = await _wait_for_status(client, op_h, wf_ex["id"], {"SUCCESS"})
        assert done["node_states"]["step2"]["status"] == "SUCCESS"
        assert any("/var/bak/1.conf" in s for s in seen_scripts[-1:])

        # Workflow auto-marked NON_PROD_VERIFIED -> publish succeeds
        pub_wf = await client.post(f"/api/v1/workflows/{wf['id']}/publish", headers=rev_h)
        assert pub_wf.status_code == 200
        assert pub_wf.json()["status"] == "PUBLISHED"

        # ITSM Webhook trigger with bad token -> 401; valid token -> 202
        conn = (
            await client.post(
                "/api/v1/itsm/connectors",
                json={
                    "name": "wh-mock-itsm",
                    "connector_type": "mock_itsm",
                    "webhook_secret": "valid-wh-token-2026",
                    "is_default": True,
                    "enabled": True,
                },
                headers=admin_h,
            )
        ).json()
        assert (
            await client.post(
                f"/api/v1/integrations/itsm/{conn['id']}/trigger",
                json={"external_ticket_id": "CHG999", "target_workflow_id": wf["id"], "targets": {"ci_ids": [prd_h["ci_id"]]}},
                headers={"X-ITSM-Token": "wrong-token"},
            )
        ).status_code == 401

        wh_ok = await client.post(
            f"/api/v1/integrations/itsm/{conn['id']}/trigger",
            json={"external_ticket_id": "CHG999", "target_workflow_id": wf["id"], "targets": {"ci_ids": [prd_h["ci_id"]]}},
            headers={"X-ITSM-Token": "valid-wh-token-2026"},
        )
        assert wh_ok.status_code == 202, wh_ok.text

    # Audit center RBAC: operator -> 403; auditor -> 200
    assert (await client.get("/api/v1/audit/logs", headers=op_h)).status_code == 403
    aud_logs = await client.get("/api/v1/audit/logs", headers=aud_h)
    assert aud_logs.status_code == 200
    assert aud_logs.json()["total"] > 0
    aud_stats = await client.get("/api/v1/audit/stats", headers=aud_h)
    assert aud_stats.status_code == 200


@pytest.mark.asyncio
async def test_dag_resume_context_override_hosts_branch_and_hash_integrity(client, test_session_factory):
    admin_h = _auth(await _login(client, "admin", "Admin!2026"))
    op_h = _auth(await _login(client, "operator", "Operator!2026"))
    rev_h = _auth(await _login(client, "reviewer", "Reviewer!2026"))
    dev_h, _ = await _setup_cred_and_hosts(client, admin_h)

    aid, vid = await _make_approved_script(
        client, op_h, rev_h, name="dag-meta-script", content="#!/usr/bin/env bash\necho ok\n", access_mode="read_only"
    )

    async def _ok_ssh(self, target, cred, script, timeout_sec, stream_callback):
        await stream_callback(LogChunk(stream="stdout", line="ok"))
        return ExecutionResult(exit_code=0, stdout="ok", stderr="")

    with patch("app.services.execution_runner.SSHExecutor.execute_script", new=_ok_ssh):
        # Nodes intentionally have empty host_ids; rely on override_host_ids surviving APPROVAL_NODE pause/resume
        wf = (
            await client.post(
                "/api/v1/workflows",
                json={
                    "name": "dag-meta-resume",
                    "dag_definition": {
                        "nodes": [
                            {"id": "s1", "type": "SCRIPT_NODE", "position": {"x": 0, "y": 0}, "data": {"script_version_id": vid, "host_ids": []}},
                            {"id": "b1", "type": "BRANCH_NODE", "position": {"x": 150, "y": 0}, "data": {"source_node_id": "s1", "field": "exit_code", "operator": "eq", "expected": "0"}},
                            {"id": "g1", "type": "APPROVAL_NODE", "position": {"x": 300, "y": 0}, "data": {"label": "Gate"}},
                            {"id": "s_true", "type": "SCRIPT_NODE", "position": {"x": 450, "y": 0}, "data": {"script_version_id": vid, "host_ids": []}},
                            {"id": "s_false", "type": "SCRIPT_NODE", "position": {"x": 450, "y": 120}, "data": {"script_version_id": vid, "host_ids": []}},
                        ],
                        "edges": [
                            {"id": "e1", "source": "s1", "target": "b1"},
                            {"id": "e2", "source": "b1", "target": "g1", "label": "true"},
                            {"id": "e3", "source": "b1", "target": "s_false", "label": "false"},
                            {"id": "e4", "source": "g1", "target": "s_true"},
                        ],
                    },
                },
                headers=op_h,
            )
        ).json()

        ex = (
            await client.post(
                f"/api/v1/workflows/{wf['id']}/execute",
                json={"override_host_ids": [dev_h["id"]], "inputs": {"api_token": "SecretTok!999", "tag": "dev"}},
                headers=op_h,
            )
        ).json()
        # Sensitive input masked in DB response
        assert ex["input_params"]["api_token"] == "***REDACTED***"
        assert "SecretTok!999" not in str(ex)

        paused = await _wait_for_status(client, op_h, ex["id"], {"WAITING_APPROVAL"})
        assert paused["node_states"]["s_false"]["status"] == "SKIPPED"
        assert paused["node_states"]["_meta"]["override_host_ids"] == [dev_h["id"]]

        assert (
            await client.post(
                f"/api/v1/executions/{ex['id']}/nodes/g1/approve",
                json={"decision": "approve"},
                headers=rev_h,
            )
        ).status_code == 200
        done = await _wait_for_status(client, op_h, ex["id"], {"SUCCESS"})
        assert done["node_states"]["s_true"]["status"] == "SUCCESS"
        assert done["node_states"]["s_false"]["status"] == "SKIPPED"

        # Tamper script content directly in DB -> DAG script node MUST block with SCRIPT_INTEGRITY_FAILED
        async with test_session_factory() as db:
            ver_row = (await db.execute(select(ScriptVersion).where(ScriptVersion.id == uuid.UUID(vid)))).scalar_one()
            ver_row.content = "#!/usr/bin/env bash\necho tampered\n"
            await db.commit()

        ex_tamper = (
            await client.post(
                f"/api/v1/workflows/{wf['id']}/execute",
                json={"override_host_ids": [dev_h["id"]]},
                headers=op_h,
            )
        ).json()
        blocked = await _wait_for_status(client, op_h, ex_tamper["id"], {"BLOCKED"})
        assert blocked["node_states"]["s1"]["status"] == "BLOCKED"

    async with test_session_factory() as db:
        int_log = (await db.execute(select(AuditLog).where(AuditLog.action == "SCRIPT_INTEGRITY_FAILED"))).scalar_one_or_none()
        assert int_log is not None


@pytest.mark.asyncio
async def test_mock_ticket_rbac_empty_dag_publish_block_bat_escape_and_ssrf(client, test_session_factory):
    admin_h = _auth(await _login(client, "admin", "Admin!2026"))
    op_h = _auth(await _login(client, "operator", "Operator!2026"))
    rev_h = _auth(await _login(client, "reviewer", "Reviewer!2026"))
    dev_h, _ = await _setup_cred_and_hosts(client, admin_h)
    now = datetime.now(timezone.utc)

    # 1. Operator FORBIDDEN from creating/updating Mock ITSM tickets (cannot self-approve!)
    ticket_body = {
        "ticket_no": "CHG-RBAC-01",
        "ticket_type": "CHANGE",
        "title": "RBAC Check",
        "status": "SCHEDULED_FOR_IMPLEMENTATION",
        "window_start": (now - timedelta(hours=1)).isoformat(),
        "window_end": (now + timedelta(hours=2)).isoformat(),
        "related_ci_ids": ["ci-prd-01"],
    }
    assert (await client.post("/api/v1/itsm/mock-tickets", json=ticket_body, headers=op_h)).status_code == 403
    created_tk = await client.post("/api/v1/itsm/mock-tickets", json=ticket_body, headers=rev_h)
    assert created_tk.status_code == 201
    tk_id = created_tk.json()["id"]
    assert (await client.patch(f"/api/v1/itsm/mock-tickets/{tk_id}", json={"status": "COMPLETED"}, headers=op_h)).status_code == 403
    assert (await client.patch(f"/api/v1/itsm/mock-tickets/{tk_id}", json={"status": "COMPLETED"}, headers=rev_h)).status_code == 200

    async with test_session_factory() as db:
        tk_audit = (await db.execute(select(AuditLog).where(AuditLog.action == "MOCK_ITSM_TICKET_UPDATE"))).scalar_one_or_none()
        assert tk_audit is not None

    # 2. Empty-host-task DAG (only APPROVAL_NODE) MUST NOT auto-verify or publish
    empty_wf = (
        await client.post(
            "/api/v1/workflows",
            json={
                "name": "approval-only-dag",
                "dag_definition": {
                    "nodes": [{"id": "g1", "type": "APPROVAL_NODE", "position": {"x": 0, "y": 0}, "data": {}}],
                    "edges": [],
                },
            },
            headers=op_h,
        )
    ).json()
    ex_empty = (
        await client.post(
            f"/api/v1/workflows/{empty_wf['id']}/execute",
            json={"override_host_ids": [dev_h["id"]]},
            headers=op_h,
        )
    ).json()
    await _wait_for_status(client, op_h, ex_empty["id"], {"WAITING_APPROVAL"})
    assert (
        await client.post(f"/api/v1/executions/{ex_empty['id']}/nodes/g1/approve", json={"decision": "approve"}, headers=rev_h)
    ).status_code == 200
    await _wait_for_status(client, op_h, ex_empty["id"], {"SUCCESS"})

    wf_after = (await client.get(f"/api/v1/workflows/{empty_wf['id']}", headers=op_h)).json()
    assert wf_after["status"] == "DRAFT"
    assert (await client.post(f"/api/v1/workflows/{empty_wf['id']}/publish", headers=rev_h)).status_code == 400

    # 3. Windows .bat parameter metacharacter injection blocked (400)
    from fastapi import HTTPException

    for bad_val in ['foo & calc.exe', 'bar | whoami', 'a"b', 'x > out.txt', '%WINDIR%']:
        with pytest.raises(HTTPException) as exc_info:
            render_script_with_params(
                content="echo %TARGET%",
                language="bat",
                params_schema={"parameters": [{"name": "TARGET", "type": "string", "required": True}]},
                raw_params={"TARGET": bad_val},
            )
        assert exc_info.value.status_code == 400

    # 4. Callback URL SSRF protection (same-origin for external, block metadata/loopback/private for mock)
    ext_conn = ITSMConnector(
        name="ext-helix",
        connector_type=ITSMConnectorType.BMC_HELIX.value,
        base_url="https://helix.corp.example:8443/api/arsys/v1",
        field_mapping={},
    )
    assert validate_callback_url("https://helix.corp.example:8443/api/callbacks", ext_conn)[0] is True
    assert validate_callback_url("https://evil.example/hook", ext_conn)[0] is False
    assert validate_callback_url("http://169.254.169.254/latest/meta-data/", None)[0] is False
    assert validate_callback_url("http://127.0.0.1:8000/api/v1/health", None)[0] is False
    assert validate_callback_url("http://10.0.0.10/internal", None)[0] is False

    # Also test live webhook endpoint rejecting SSRF callback_url -> 400 + audit
    mock_conn = (
        await client.post(
            "/api/v1/itsm/connectors",
            json={
                "name": "ssrf-mock-itsm",
                "connector_type": "mock_itsm",
                "webhook_secret": "ssrf-wh-tok",
                "is_default": True,
                "enabled": True,
            },
            headers=admin_h,
        )
    ).json()
    ssrf_resp = await client.post(
        f"/api/v1/integrations/itsm/{mock_conn['id']}/trigger",
        json={
            "external_ticket_id": "CHG-SSRF",
            "target_workflow_id": empty_wf["id"],
            "callback_url": "http://169.254.169.254/latest/meta-data/",
        },
        headers={"X-ITSM-Token": "ssrf-wh-tok"},
    )
    assert ssrf_resp.status_code == 400
    async with test_session_factory() as db:
        ssrf_log = (await db.execute(select(AuditLog).where(AuditLog.action == "ITSM_CALLBACK_SSRF_BLOCKED"))).scalar_one_or_none()
        assert ssrf_log is not None
