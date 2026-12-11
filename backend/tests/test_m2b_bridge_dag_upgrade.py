import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from sqlalchemy import select

from app.models.asset import Host
from app.models.audit import AuditLog
from app.models.execution import ExecutionHostTask
from app.services.dag_engine import compute_canary_batches
from app.services.executor.base import ExecutionResult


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


async def _publish_script(client, op_h, rev_h, *, name: str, content: str, rollback_content: str, access_mode: str, dev_host_id: str):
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
                "rollback_content": rollback_content,
                "params_schema": {"parameters": [{"name": "TARGET", "type": "string", "required": False, "default": "/tmp/app"}]},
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

    with patch("app.services.execution_runner.SSHExecutor.execute_script", new_callable=AsyncMock) as mock_exec:
        mock_exec.return_value = ExecutionResult(exit_code=0, stdout="ok\n", stderr="")
        ex = (
            await client.post(
                "/api/v1/executions",
                json={"script_version_id": vid, "host_ids": [dev_host_id]},
                headers=op_h,
            )
        ).json()
        await _wait_for_status(client, op_h, ex["id"], {"SUCCESS"})

    pub = await client.post(f"/api/v1/scripts/{aid}/versions/{vid}/publish", headers=rev_h)
    assert pub.status_code == 200, pub.text
    return aid, vid


@pytest.mark.asyncio
async def test_asset_bridge_etl_prd_protection_rbac_and_push_ingest(client, test_session_factory):
    admin_h = _auth(await _login(client, "admin", "Admin!2026"))
    op_h = _auth(await _login(client, "operator", "Operator!2026"))

    # Seed existing PRD host ci-prd-01
    await client.post(
        "/api/v1/hosts",
        json={"ci_id": "ci-prd-01", "hostname": "target-prd-01", "ip": "10.0.1.10", "port": 22, "os_family": "linux", "env_tag": "PRD"},
        headers=admin_h,
    )

    bmc_conn = (
        await client.post(
            "/api/v1/mcp/connectors",
            json={
                "name": "bridge-bmc",
                "category": "discovery",
                "connector_type": "bmc_discovery",
                "connection_mode": "demo_mock",
                "base_url": "https://discovery.demo.local",
                "webhook_secret": "push-secret-2026",
            },
            headers=admin_h,
        )
    ).json()

    pipe = (
        await client.post(
            "/api/v1/asset-bridge/pipelines",
            json={
                "name": "bmc-sync-test",
                "source_connector_id": bmc_conn["id"],
                "target_type": "local_hosts",
                "field_mapping": {
                    "ci_id": "key",
                    "hostname": "name",
                    "ip": "ip_addr",
                    "os_family": "os",
                    "os_distro": "os_version",
                },
                "env_tag_rules": [
                    {"match_field": "hostname", "regex": "(?i)prd|prod", "env_tag": "PRD"},
                    {"match_field": "hostname", "regex": "(?i)uat", "env_tag": "UAT"},
                ],
                "conflict_policy": "protect_prd_downgrade",
            },
            headers=admin_h,
        )
    ).json()

    # 1. Dry-Run detects ci-prd-01 downgrade attempt -> CONFLICT_PRD_DOWNGRADE + creates UAT/DEV hosts
    dry = await client.post(f"/api/v1/asset-bridge/pipelines/{pipe['id']}/dry-run", headers=op_h)
    assert dry.status_code == 200, dry.text
    dry_data = dry.json()
    assert dry_data["status"] == "PREVIEW_READY"
    assert dry_data["conflict_count"] == 1
    assert dry_data["created_count"] == 2
    conflict_item = next(d for d in dry_data["diff_snapshot"] if d["ci_id"] == "ci-prd-01")
    assert conflict_item["action"] == "CONFLICT_PRD_DOWNGRADE"

    # Commit succeeds for non-PRD items while PRD host stays untouched!
    committed = await client.post(f"/api/v1/asset-bridge/runs/{dry_data['id']}/commit", headers=op_h)
    assert committed.status_code == 200, committed.text
    assert committed.json()["status"] == "PARTIAL_CONFLICT"
    assert committed.json()["created_count"] == 2
    assert committed.json()["conflict_count"] == 1

    async with test_session_factory() as db:
        prd_host = (await db.execute(select(Host).where(Host.ci_id == "ci-prd-01"))).scalar_one()
        assert prd_host.env_tag == "PRD"
        assert prd_host.hostname == "target-prd-01"
        uat_host = (await db.execute(select(Host).where(Host.ci_id == "ci-uat-app-01"))).scalar_one()
        assert uat_host.env_tag == "UAT"
        prd_audit = (
            await db.execute(select(AuditLog).where(AuditLog.action == "ASSET_SYNC_PRD_PROTECTED"))
        ).scalar_one_or_none()
        assert prd_audit is not None
        assert prd_audit.risk_level == "HIGH"

    # 2. Discovery Push Ingestion API: operator forbidden to commit new PRD host, admin allowed
    bad_tok = await client.post(
        f"/api/v1/asset-bridge/ingest/{bmc_conn['id']}",
        json={"assets": [{"key": "ci-prd-new", "name": "prd-web-99", "ip_addr": "10.0.9.99", "os": "linux"}]},
        headers={"X-Discovery-Token": "wrong"},
    )
    assert bad_tok.status_code == 401

    push_ok = await client.post(
        f"/api/v1/asset-bridge/ingest/{bmc_conn['id']}",
        json={
            "auto_commit": False,
            "assets": [
                {"key": "ci-prd-new", "name": "prd-web-99", "ip_addr": "10.0.9.99", "os": "linux"},
                {"key": "ci-prd-01", "name": "dev-dirty-push", "ip_addr": "10.0.1.10", "os": "linux"},
            ],
        },
        headers={"X-Discovery-Token": "push-secret-2026"},
    )
    assert push_ok.status_code == 202, push_ok.text
    push_run = push_ok.json()
    assert push_run["conflict_count"] == 1

    # Operator CANNOT commit run creating/modifying PRD host (403)
    op_commit = await client.post(f"/api/v1/asset-bridge/runs/{push_run['id']}/commit", headers=op_h)
    assert op_commit.status_code == 403

    # Admin CAN commit run creating ci-prd-new while still blocking ci-prd-01 downgrade!
    adm_commit = await client.post(f"/api/v1/asset-bridge/runs/{push_run['id']}/commit", headers=admin_h)
    assert adm_commit.status_code == 200
    assert adm_commit.json()["created_count"] == 1
    assert adm_commit.json()["conflict_count"] == 1


@pytest.mark.asyncio
async def test_dag_mcp_node_write_change_gate_and_template_binding(client):
    admin_h = _auth(await _login(client, "admin", "Admin!2026"))
    op_h = _auth(await _login(client, "operator", "Operator!2026"))
    rev_h = _auth(await _login(client, "reviewer", "Reviewer!2026"))

    cred = (
        await client.post(
            "/api/v1/credentials",
            json={"name": "m2-dag-ssh", "auth_type": "password", "username": "opsadmin", "secret": "OpsDemo!2026"},
            headers=admin_h,
        )
    ).json()
    dev_h = (
        await client.post(
            "/api/v1/hosts",
            json={"ci_id": "ci-dev-m2", "hostname": "dev-m2-01", "ip": "10.1.0.11", "port": 22, "os_family": "linux", "env_tag": "DEV", "credential_id": cred["id"]},
            headers=admin_h,
        )
    ).json()
    prd_h = (
        await client.post(
            "/api/v1/hosts",
            json={"ci_id": "ci-prd-m2", "hostname": "prd-m2-01", "ip": "10.1.0.21", "port": 22, "os_family": "linux", "env_tag": "PRD", "credential_id": cred["id"]},
            headers=admin_h,
        )
    ).json()

    await client.post(
        "/api/v1/itsm/connectors",
        json={"name": "m2-mock-itsm", "connector_type": "mock_itsm", "is_default": True, "enabled": True},
        headers=admin_h,
    )
    now = datetime.now(timezone.utc)
    await client.post(
        "/api/v1/itsm/mock-tickets",
        json={
            "ticket_no": "CHG-M2-PRD-01",
            "ticket_type": "CHANGE",
            "title": "PRD MCP Write Change",
            "status": "SCHEDULED_FOR_IMPLEMENTATION",
            "window_start": (now - timedelta(hours=1)).isoformat(),
            "window_end": (now + timedelta(hours=4)).isoformat(),
            "related_ci_ids": ["ci-prd-m2"],
        },
        headers=rev_h,
    )

    gl = (
        await client.post(
            "/api/v1/mcp/connectors",
            json={"name": "dag-gitlab", "category": "cicd", "connector_type": "gitlab", "connection_mode": "demo_mock", "base_url": "https://gitlab.demo.local"},
            headers=admin_h,
        )
    ).json()

    _, ro_vid = await _publish_script(
        client,
        op_h,
        rev_h,
        name="m2-ro-emit",
        content='#!/usr/bin/env bash\necho "::set-output name=release_ref::release-v9"\n',
        rollback_content="echo ok\n",
        access_mode="read_only",
        dev_host_id=dev_h["id"],
    )

    # DAG has READ_ONLY script + WRITE MCP_ACTION_NODE (trigger_pipeline)
    wf = (
        await client.post(
            "/api/v1/workflows",
            json={
                "name": "m2-mcp-write-dag",
                "dag_definition": {
                    "nodes": [
                        {
                            "id": "step1",
                            "type": "SCRIPT_NODE",
                            "position": {"x": 0, "y": 0},
                            "data": {"label": "Emit Ref", "script_version_id": ro_vid, "host_ids": [dev_h["id"]]},
                        },
                        {
                            "id": "step2_mcp",
                            "type": "MCP_ACTION_NODE",
                            "position": {"x": 240, "y": 0},
                            "data": {
                                "label": "Trigger GitLab",
                                "connector_id": gl["id"],
                                "tool_name": "trigger_pipeline",
                                "args_binding": {"project_id": "101", "ref": "{{steps.step1.outputs.release_ref}}"},
                            },
                        },
                    ],
                    "edges": [{"id": "e1", "source": "step1", "target": "step2_mcp"}],
                },
            },
            headers=op_h,
        )
    ).json()

    # Run in DEV -> auto-marks NON_PROD_VERIFIED and verifies template substitution {{steps.step1.outputs.release_ref}}
    with patch("app.services.execution_runner.SSHExecutor.execute_script", new_callable=AsyncMock) as mock_exec:
        mock_exec.return_value = ExecutionResult(
            exit_code=0,
            stdout='::set-output name=release_ref::release-v9\n',
            stderr="",
        )
        ex_dev = (await client.post(f"/api/v1/workflows/{wf['id']}/execute", json={}, headers=op_h)).json()
        done_dev = await _wait_for_status(client, op_h, ex_dev["id"], {"SUCCESS"})
        assert done_dev["node_states"]["step2_mcp"]["outputs"]["ref"] == "release-v9"

    assert (await client.post(f"/api/v1/workflows/{wf['id']}/publish", headers=rev_h)).status_code == 200

    # PRD execution MUST require ITSM Change Gate because step2_mcp is a WRITE MCP tool!
    blocked_prd = await client.post(
        f"/api/v1/workflows/{wf['id']}/execute",
        json={"override_host_ids": [prd_h["id"]]},
        headers=op_h,
    )
    assert blocked_prd.status_code == 403

    with patch("app.services.execution_runner.SSHExecutor.execute_script", new_callable=AsyncMock) as mock_exec:
        mock_exec.return_value = ExecutionResult(
            exit_code=0,
            stdout='::set-output name=release_ref::release-prd\n',
            stderr="",
        )
        ok_prd = await client.post(
            f"/api/v1/workflows/{wf['id']}/execute",
            json={"override_host_ids": [prd_h["id"]], "itsm_ticket_id": "CHG-M2-PRD-01"},
            headers=op_h,
        )
        assert ok_prd.status_code == 201, ok_prd.text
        done_prd = await _wait_for_status(client, op_h, ok_prd.json()["id"], {"SUCCESS"})
        assert done_prd["node_states"]["step2_mcp"]["outputs"]["ref"] == "release-prd"


@pytest.mark.asyncio
async def test_dag_canary_batch_persistence_and_auto_rollback_guard(client, test_session_factory):
    assert compute_canary_batches(["h1", "h2", "h3", "h4"], [1, "50%", "100%"]) == [["h1"], ["h2"], ["h3", "h4"]]

    admin_h = _auth(await _login(client, "admin", "Admin!2026"))
    op_h = _auth(await _login(client, "operator", "Operator!2026"))
    rev_h = _auth(await _login(client, "reviewer", "Reviewer!2026"))

    cred = (
        await client.post(
            "/api/v1/credentials",
            json={"name": "canary-ssh", "auth_type": "password", "username": "opsadmin", "secret": "OpsDemo!2026"},
            headers=admin_h,
        )
    ).json()
    dev_hosts = []
    for idx in range(1, 4):
        h = (
            await client.post(
                "/api/v1/hosts",
                json={"ci_id": f"ci-can-{idx}", "hostname": f"dev-can-0{idx}", "ip": f"10.2.0.{idx}", "port": 22, "os_family": "linux", "env_tag": "DEV", "credential_id": cred["id"]},
                headers=admin_h,
            )
        ).json()
        dev_hosts.append(h)

    _, safe_vid = await _publish_script(
        client,
        op_h,
        rev_h,
        name="canary-safe-script",
        content="#!/usr/bin/env bash\necho deploying\n",
        rollback_content="#!/usr/bin/env bash\necho rolling-back $TARGET\n",
        access_mode="read_only",
        dev_host_id=dev_hosts[0]["id"],
    )

    wf_canary = (
        await client.post(
            "/api/v1/workflows",
            json={
                "name": "canary-3-host-dag",
                "dag_definition": {
                    "nodes": [
                        {
                            "id": "deploy",
                            "type": "SCRIPT_NODE",
                            "position": {"x": 0, "y": 0},
                            "data": {
                                "label": "Canary Deploy",
                                "script_version_id": safe_vid,
                                "host_ids": [h["id"] for h in dev_hosts],
                                "batch_strategy": {"enabled": True, "batches": [1, "50%", "100%"], "pause_between_batches": True},
                                "on_failure": "AUTO_ROLLBACK",
                            },
                        }
                    ],
                    "edges": [],
                },
            },
            headers=op_h,
        )
    ).json()

    # 1. Canary Gate pause -> persisted in node_states._meta.canary_nodes -> reviewer approves -> finishes all 3 batches!
    with patch("app.services.execution_runner.SSHExecutor.execute_script", new_callable=AsyncMock) as mock_exec:
        mock_exec.return_value = ExecutionResult(exit_code=0, stdout="ok\n", stderr="")
        ex_can = (await client.post(f"/api/v1/workflows/{wf_canary['id']}/execute", json={}, headers=op_h)).json()

        # Paused after batch 0 (1 host)
        paused_1 = await _wait_for_status(client, op_h, ex_can["id"], {"WAITING_APPROVAL"})
        assert paused_1["node_states"]["deploy"]["waiting_reason"] == "canary_gate"
        assert paused_1["node_states"]["_meta"]["canary_nodes"]["deploy"]["current_batch_index"] == 0
        assert len(paused_1["host_tasks"]) == 1

        # Approve batch 1 (next 1 host -> pauses again before batch 2)
        assert (
            await client.post(f"/api/v1/executions/{ex_can['id']}/nodes/deploy/approve", json={"decision": "approve"}, headers=rev_h)
        ).status_code == 200
        paused_2 = await _wait_for_status(client, op_h, ex_can["id"], {"WAITING_APPROVAL"})
        assert paused_2["node_states"]["_meta"]["canary_nodes"]["deploy"]["current_batch_index"] == 1
        assert len(paused_2["host_tasks"]) == 2

        # Approve batch 2 (final host -> SUCCESS)
        assert (
            await client.post(f"/api/v1/executions/{ex_can['id']}/nodes/deploy/approve", json={"decision": "approve"}, headers=rev_h)
        ).status_code == 200
        done_can = await _wait_for_status(client, op_h, ex_can["id"], {"SUCCESS"})
        assert len(done_can["host_tasks"]) == 3

    # 2. Batch 0 failure stops remaining batches & automatically triggers safe AUTO_ROLLBACK ONLY on executed hosts!
    call_log = []

    async def _fail_main_then_ok_rollback(*, target, cred, script, timeout_sec, stream_callback):
        call_log.append((target.hostname, script.content))
        if "rolling-back" in script.content:
            return ExecutionResult(exit_code=0, stdout="rollback ok\n", stderr="")
        return ExecutionResult(exit_code=1, stdout="", stderr="boom\n")

    with patch("app.services.execution_runner.SSHExecutor.execute_script", side_effect=_fail_main_then_ok_rollback):
        ex_rb = (await client.post(f"/api/v1/workflows/{wf_canary['id']}/execute", json={}, headers=op_h)).json()
        done_rb = await _wait_for_status(client, op_h, ex_rb["id"], {"FAILED"})
        # Batch 0 had 1 host; batch 1 and 2 must NOT run -> 1 primary task + 1 rollback task
        assert len(done_rb["host_tasks"]) == 2
        rb_tasks = [t for t in done_rb["host_tasks"] if t["node_id"] == "deploy__rollback"]
        assert len(rb_tasks) == 1
        assert rb_tasks[0]["status"] == "SUCCESS"
        assert done_rb["node_states"]["deploy"]["rollback"]["status"] == "SUCCESS"

    # 3. RED LINE: AUTO_ROLLBACK rendered with BLOCK command (e.g., rm -rf / via param) MUST be blocked & NEVER executed!
    _, inj_vid = await _publish_script(
        client,
        op_h,
        rev_h,
        name="canary-rollback-inject-test",
        content="#!/usr/bin/env bash\necho fail_step\n",
        rollback_content="#!/usr/bin/env bash\nrm -rf {{TARGET}}\n",
        access_mode="read_only",
        dev_host_id=dev_hosts[0]["id"],
    )
    wf_rb_block = (
        await client.post(
            "/api/v1/workflows",
            json={
                "name": "rollback-block-dag",
                "dag_definition": {
                    "nodes": [
                        {
                            "id": "bad_rb_node",
                            "type": "SCRIPT_NODE",
                            "position": {"x": 0, "y": 0},
                            "data": {
                                "label": "Fail Then Dangerous Rollback",
                                "script_version_id": inj_vid,
                                "host_ids": [dev_hosts[0]["id"]],
                                "params_binding": {"TARGET": "{{inputs.rb_path}}"},
                                "on_failure": "AUTO_ROLLBACK",
                            },
                        }
                    ],
                    "edges": [],
                },
            },
            headers=op_h,
        )
    ).json()

    executed_scripts = []

    async def _fail_main_capture(*, target, cred, script, timeout_sec, stream_callback):
        executed_scripts.append(script.content)
        return ExecutionResult(exit_code=1, stdout="", stderr="failed\n")

    with patch("app.services.execution_runner.SSHExecutor.execute_script", side_effect=_fail_main_capture):
        ex_blk = (
            await client.post(
                f"/api/v1/workflows/{wf_rb_block['id']}/execute",
                json={"inputs": {"rb_path": "/"}},
                headers=op_h,
            )
        ).json()
        done_blk = await _wait_for_status(client, op_h, ex_blk["id"], {"BLOCKED"})
        assert done_blk["node_states"]["bad_rb_node"]["rollback"]["status"] == "BLOCKED"
        # SSHExecutor MUST only have been called once (for the main failing script), NEVER for `rm -rf /` rollback!
        assert len(executed_scripts) == 1

    async with test_session_factory() as db:
        blk_tasks = (
            await db.execute(
                select(ExecutionHostTask).where(ExecutionHostTask.node_id == "bad_rb_node__rollback")
            )
        ).scalars().all()
        assert len(blk_tasks) == 1
        assert blk_tasks[0].status == "BLOCKED"
        blk_audit = (
            await db.execute(
                select(AuditLog).where(
                    AuditLog.action == "COMMAND_BLOCKED",
                    AuditLog.resource_id == ex_blk["id"],
                )
            )
        ).scalar_one_or_none()
        assert blk_audit is not None
        assert blk_audit.risk_level == "CRITICAL"


@pytest.mark.asyncio
async def test_m2b_closeout_approval_resume_webhook_write_mcp_tags_and_pipeline_409(client, test_session_factory):
    admin_h = _auth(await _login(client, "admin", "Admin!2026"))
    op_h = _auth(await _login(client, "operator", "Operator!2026"))
    rev_h = _auth(await _login(client, "reviewer", "Reviewer!2026"))

    # 1. Existing CMDB tags preserved on Asset Bridge update + pipeline rename 409
    await client.post(
        "/api/v1/hosts",
        json={
            "ci_id": "ci-uat-app-01",
            "hostname": "uat-app-old",
            "ip": "10.30.12.101",
            "port": 22,
            "os_family": "linux",
            "env_tag": "UAT",
            "tags": {"owner": "dba-team", "tier": "gold"},
        },
        headers=admin_h,
    )
    bmc = (
        await client.post(
            "/api/v1/mcp/connectors",
            json={"name": "closeout-bmc", "category": "discovery", "connector_type": "bmc_discovery", "connection_mode": "demo_mock", "base_url": "https://discovery.demo.local"},
            headers=admin_h,
        )
    ).json()
    p1 = (
        await client.post(
            "/api/v1/asset-bridge/pipelines",
            json={
                "name": "closeout-pipe-1",
                "source_connector_id": bmc["id"],
                "field_mapping": {"ci_id": "key", "hostname": "name", "ip": "ip_addr", "os_family": "os", "os_distro": "os_version"},
                "env_tag_rules": [{"match_field": "hostname", "regex": "(?i)uat", "env_tag": "UAT"}],
            },
            headers=admin_h,
        )
    ).json()
    p2 = (
        await client.post(
            "/api/v1/asset-bridge/pipelines",
            json={"name": "closeout-pipe-2", "source_connector_id": bmc["id"]},
            headers=admin_h,
        )
    ).json()
    dup_rename = await client.patch(
        f"/api/v1/asset-bridge/pipelines/{p2['id']}",
        json={"name": "closeout-pipe-1"},
        headers=admin_h,
    )
    assert dup_rename.status_code == 409

    dry = (await client.post(f"/api/v1/asset-bridge/pipelines/{p1['id']}/dry-run", headers=op_h)).json()
    assert (await client.post(f"/api/v1/asset-bridge/runs/{dry['id']}/commit", headers=op_h)).status_code == 200

    async with test_session_factory() as db:
        uat_host = (await db.execute(select(Host).where(Host.ci_id == "ci-uat-app-01"))).scalar_one()
        assert uat_host.hostname == "uat-app-01"
        assert uat_host.tags["owner"] == "dba-team"
        assert uat_host.tags["tier"] == "gold"
        assert uat_host.tags["app"] == "billing-core"

    # 2. P0: Operator launches DAG with APPROVAL_NODE -> WRITE MCP_ACTION_NODE; Reviewer approves -> WRITE MCP succeeds!
    gl = (
        await client.post(
            "/api/v1/mcp/connectors",
            json={"name": "closeout-gitlab", "category": "cicd", "connector_type": "gitlab", "connection_mode": "demo_mock", "base_url": "https://gitlab.demo.local"},
            headers=admin_h,
        )
    ).json()
    cred = (
        await client.post(
            "/api/v1/credentials",
            json={"name": "closeout-ssh", "auth_type": "password", "username": "opsadmin", "secret": "OpsDemo!2026"},
            headers=admin_h,
        )
    ).json()
    prd_h = (
        await client.post(
            "/api/v1/hosts",
            json={"ci_id": "ci-prd-co", "hostname": "prd-co-01", "ip": "10.9.0.21", "port": 22, "os_family": "linux", "env_tag": "PRD", "credential_id": cred["id"]},
            headers=admin_h,
        )
    ).json()

    wf_resume = (
        await client.post(
            "/api/v1/workflows",
            json={
                "name": "approve-then-write-mcp-dag",
                "dag_definition": {
                    "nodes": [
                        {"id": "gate", "type": "APPROVAL_NODE", "position": {"x": 0, "y": 0}, "data": {"label": "Gate"}},
                        {
                            "id": "mcp_write",
                            "type": "MCP_ACTION_NODE",
                            "position": {"x": 200, "y": 0},
                            "data": {
                                "label": "Trigger GitLab",
                                "connector_id": gl["id"],
                                "tool_name": "trigger_pipeline",
                                "args_binding": {"project_id": "101", "ref": "main"},
                            },
                        },
                    ],
                    "edges": [{"id": "e_gw", "source": "gate", "target": "mcp_write"}],
                },
            },
            headers=op_h,
        )
    ).json()

    ex = (await client.post(f"/api/v1/workflows/{wf_resume['id']}/execute", json={}, headers=op_h)).json()
    paused = await _wait_for_status(client, op_h, ex["id"], {"WAITING_APPROVAL"})
    assert paused["node_states"]["_meta"]["launcher_role"] == "operator"

    # Reviewer approves -> resumed DAG MUST preserve launcher_role='operator' so WRITE MCP succeeds!
    assert (
        await client.post(f"/api/v1/executions/{ex['id']}/nodes/gate/approve", json={"decision": "approve"}, headers=rev_h)
    ).status_code == 200
    resumed_done = await _wait_for_status(client, op_h, ex["id"], {"SUCCESS"})
    assert resumed_done["node_states"]["mcp_write"]["status"] == "SUCCESS"
    assert resumed_done["node_states"]["mcp_write"]["outputs"]["triggered"] is True

    # 3. P0: ITSM Webhook triggering PUBLISHED PRD workflow with WRITE MCP_ACTION_NODE succeeds!
    itsm_conn = (
        await client.post(
            "/api/v1/itsm/connectors",
            json={"name": "closeout-itsm", "connector_type": "mock_itsm", "webhook_secret": "co-wh-tok", "is_default": True, "enabled": True},
            headers=admin_h,
        )
    ).json()
    now = datetime.now(timezone.utc)
    await client.post(
        "/api/v1/itsm/mock-tickets",
        json={
            "ticket_no": "CHG-CO-001",
            "ticket_type": "CHANGE",
            "title": "Webhook PRD Write MCP",
            "status": "SCHEDULED_FOR_IMPLEMENTATION",
            "window_start": (now - timedelta(hours=1)).isoformat(),
            "window_end": (now + timedelta(hours=4)).isoformat(),
            "related_ci_ids": ["ci-prd-co"],
        },
        headers=rev_h,
    )

    assert (await client.post(f"/api/v1/workflows/{wf_resume['id']}/publish", headers=rev_h)).status_code == 200
    wh_trig = await client.post(
        f"/api/v1/integrations/itsm/{itsm_conn['id']}/trigger",
        json={
            "external_ticket_id": "CHG-CO-001",
            "ticket_type": "CHANGE",
            "target_workflow_id": wf_resume["id"],
            "targets": {"ci_ids": [prd_h["ci_id"]]},
            "requested_by": "itsm-bot",
        },
        headers={"X-ITSM-Token": "co-wh-tok"},
    )
    assert wh_trig.status_code == 202, wh_trig.text
    wh_exec_id = wh_trig.json()["execution_id"]
    await _wait_for_status(client, op_h, wh_exec_id, {"WAITING_APPROVAL"})
    assert (
        await client.post(f"/api/v1/executions/{wh_exec_id}/nodes/gate/approve", json={"decision": "approve"}, headers=rev_h)
    ).status_code == 200
    wh_done = await _wait_for_status(client, op_h, wh_exec_id, {"SUCCESS"})
    assert wh_done["node_states"]["mcp_write"]["status"] == "SUCCESS"
    assert wh_done["node_states"]["_meta"]["launcher_role"] == "itsm_webhook"
