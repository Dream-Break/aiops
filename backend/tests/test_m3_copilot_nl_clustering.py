import asyncio
import json
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.models.audit import AuditLog
from app.models.copilot import AIChatMessage
from app.models.user import User
from app.services.copilot_tools import readonly_dispatcher, sanitize_for_llm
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


async def _create_published_script(
    client, op_h, rev_h, *, name: str, content: str, access_mode: str, dev_host_id: str
) -> tuple[str, str]:
    created = (
        await client.post(
            "/api/v1/scripts",
            json={
                "name": name,
                "category": "diagnosis" if access_mode == "read_only" else "change",
                "language": "bash",
                "os_family": "linux",
                "access_mode": access_mode,
                "content": content,
                "rollback_content": "echo ok\n",
                "params_schema": {"parameters": []},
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
        mock_exec.return_value = ExecutionResult(exit_code=0, stdout="diag ok\n", stderr="")
        ex = (
            await client.post(
                "/api/v1/executions",
                json={"script_version_id": vid, "host_ids": [dev_host_id]},
                headers=op_h,
            )
        ).json()
        await _wait_for_status(client, op_h, ex["id"], {"SUCCESS"})
    assert (await client.post(f"/api/v1/scripts/{aid}/versions/{vid}/publish", headers=rev_h)).status_code == 200
    return aid, vid


@pytest.mark.asyncio
async def test_m3_physical_readonly_isolation_and_redaction(client, test_session_factory):
    admin_h = _auth(await _login(client, "admin", "Admin!2026"))
    op_h = _auth(await _login(client, "operator", "Operator!2026"))
    rev_h = _auth(await _login(client, "reviewer", "Reviewer!2026"))
    aud_h = _auth(await _login(client, "auditor", "Auditor!2026"))

    # Setup connectors (with WRITE tools like gitlab.trigger_pipeline & zabbix.ack_problem)
    gl = (
        await client.post(
            "/api/v1/mcp/connectors",
            json={"name": "m3-gitlab", "category": "cicd", "connector_type": "gitlab", "connection_mode": "demo_mock", "base_url": "https://gitlab.demo.local"},
            headers=admin_h,
        )
    ).json()
    await client.post(
        "/api/v1/mcp/connectors",
        json={"name": "m3-zabbix", "category": "monitoring", "connector_type": "zabbix", "connection_mode": "demo_mock", "base_url": "https://zabbix.demo.local"},
        headers=admin_h,
    )

    # 1. ReadOnlyToolDispatcher MUST physically exclude all WRITE MCP tools!
    ro_catalog = (await client.get("/api/v1/ai-copilot/readonly-tools", headers=op_h)).json()
    assert ro_catalog["excluded_write_tools_count"] >= 2
    assert all(t["permission_level"] == "READ" for t in ro_catalog["tools"])
    tool_ids = {t["tool_id"] for t in ro_catalog["tools"]}
    assert "gitlab.trigger_pipeline" not in tool_ids
    assert "zabbix.ack_problem" not in tool_ids
    assert "platform.run_readonly_diagnostic_script" in tool_ids

    # Auditor MUST NOT see run_readonly_diagnostic_script
    aud_catalog = (await client.get("/api/v1/ai-copilot/readonly-tools", headers=aud_h)).json()
    assert "platform.run_readonly_diagnostic_script" not in {t["tool_id"] for t in aud_catalog["tools"]}

    # 2. Direct negative test: attempting to dispatch WRITE MCP tool via ReadOnlyToolDispatcher MUST fail 403 + CRITICAL audit
    cred = (
        await client.post(
            "/api/v1/credentials",
            json={"name": "m3-ssh", "auth_type": "password", "username": "opsadmin", "secret": "UltraSecretSSH!2026"},
            headers=admin_h,
        )
    ).json()
    dev_h = (
        await client.post(
            "/api/v1/hosts",
            json={"ci_id": "ci-m3-dev", "hostname": "m3-dev-01", "ip": "10.3.0.11", "port": 22, "os_family": "linux", "env_tag": "DEV", "credential_id": cred["id"]},
            headers=admin_h,
        )
    ).json()

    _, ro_vid = await _create_published_script(
        client, op_h, rev_h, name="m3-ro-diag", content="echo diag\n", access_mode="read_only", dev_host_id=dev_h["id"]
    )
    _, wr_vid = await _create_published_script(
        client, op_h, rev_h, name="m3-wr-change", content="echo write\n", access_mode="write_change", dev_host_id=dev_h["id"]
    )
    draft_sc = (
        await client.post(
            "/api/v1/scripts",
            json={"name": "m3-draft-ro", "category": "diagnosis", "language": "bash", "os_family": "linux", "access_mode": "read_only", "content": "echo draft\n"},
            headers=op_h,
        )
    ).json()
    draft_vid = draft_sc["versions"][0]["id"]

    async with test_session_factory() as db:
        op_user = (await db.execute(select(User).where(User.username == "operator"))).scalar_one()
        aud_user = (await db.execute(select(User).where(User.username == "auditor"))).scalar_one()

        with pytest.raises(HTTPException) as exc_write:
            await readonly_dispatcher.dispatch(
                db,
                tool_id="gitlab.trigger_pipeline",
                arguments={"project_id": "101", "ref": "main"},
                actor=op_user,
                connector_id=uuid.UUID(gl["id"]),
            )
        assert exc_write.value.status_code == 403

        # 3. Triple lock on run_readonly_diagnostic_script:
        # 3a) auditor blocked (403)
        with pytest.raises(HTTPException) as exc_aud:
            await readonly_dispatcher.dispatch(
                db,
                tool_id="platform.run_readonly_diagnostic_script",
                arguments={"script_version_id": ro_vid, "host_ids": [dev_h["id"]]},
                actor=aud_user,
            )
        assert exc_aud.value.status_code == 403

        # 3b) write_change PUBLISHED script blocked (403)
        with pytest.raises(HTTPException) as exc_wr_sc:
            await readonly_dispatcher.dispatch(
                db,
                tool_id="platform.run_readonly_diagnostic_script",
                arguments={"script_version_id": wr_vid, "host_ids": [dev_h["id"]]},
                actor=op_user,
            )
        assert exc_wr_sc.value.status_code == 403

        # 3c) DRAFT read_only script blocked (403)
        with pytest.raises(HTTPException) as exc_dr:
            await readonly_dispatcher.dispatch(
                db,
                tool_id="platform.run_readonly_diagnostic_script",
                arguments={"script_version_id": draft_vid, "host_ids": [dev_h["id"]]},
                actor=op_user,
            )
        assert exc_dr.value.status_code == 403

        # 3d) PUBLISHED + read_only script succeeds for operator & redacts secrets in output!
        with patch("app.services.copilot_tools.SSHExecutor.execute_script", new_callable=AsyncMock) as mock_ssh:
            mock_ssh.return_value = ExecutionResult(
                exit_code=0,
                stdout="Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9\npassword=MySecret999\nsk-antigravity1234567890\nOK\n",
                stderr="",
            )
            ok_diag = await readonly_dispatcher.dispatch(
                db,
                tool_id="platform.run_readonly_diagnostic_script",
                arguments={"script_version_id": ro_vid, "host_ids": [dev_h["id"]]},
                actor=op_user,
            )
            assert ok_diag["ok"] is True
            out_txt = ok_diag["result"]["results"][0]["stdout"]
            assert "MySecret999" not in out_txt
            assert "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9" not in out_txt
            assert "sk-antigravity1234567890" not in out_txt

        blk_audits = (
            await db.execute(select(AuditLog).where(AuditLog.action == "AI_COPILOT_WRITE_BLOCKED"))
        ).scalars().all()
        assert len(blk_audits) >= 3

    # 4. sanitize_for_llm strips private keys & tokens
    dirty = {
        "Authorization": "Bearer secret-jwt-token-xyz",
        "key": "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----",
        "nested": "token=supersecret123",
    }
    cleaned = sanitize_for_llm(dirty)
    serialized = json.dumps(cleaned)
    assert "secret-jwt-token-xyz" not in serialized
    assert "MIIEowIBAAKCAQEA" not in serialized
    assert "supersecret123" not in serialized


@pytest.mark.asyncio
async def test_m3_copilot_chat_idor_and_real_tool_action_cards(client, test_session_factory):
    admin_h = _auth(await _login(client, "admin", "Admin!2026"))
    op_h = _auth(await _login(client, "operator", "Operator!2026"))
    aud_h = _auth(await _login(client, "auditor", "Auditor!2026"))

    # Seed connectors + host + published workflow for realistic Copilot trace & Track A/B cards
    await client.post(
        "/api/v1/mcp/connectors",
        json={"name": "cop-zbx", "category": "monitoring", "connector_type": "zabbix", "connection_mode": "demo_mock", "base_url": "https://zbx.demo.local"},
        headers=admin_h,
    )
    await client.post(
        "/api/v1/mcp/connectors",
        json={"name": "cop-es", "category": "logging", "connector_type": "elasticsearch", "connection_mode": "demo_mock", "base_url": "https://es.demo.local"},
        headers=admin_h,
    )
    await client.post(
        "/api/v1/mcp/connectors",
        json={"name": "cop-gl", "category": "cicd", "connector_type": "gitlab", "connection_mode": "demo_mock", "base_url": "https://gl.demo.local"},
        headers=admin_h,
    )

    # Operator creates session -> sends diagnostic message -> gets real tool_calls & dual-track action cards
    sess_resp = await client.post(
        "/api/v1/ai-copilot/sessions",
        json={"title": "支付网关 5xx 排查", "context_type": "general"},
        headers=op_h,
    )
    assert sess_resp.status_code == 201
    sid = sess_resp.json()["id"]

    turn_resp = await client.post(
        f"/api/v1/ai-copilot/sessions/{sid}/messages",
        json={"content": "请排查 Nginx 5xx 告警与近期 GitLab 发布日志"},
        headers=op_h,
    )
    assert turn_resp.status_code == 200, turn_resp.text
    turn = turn_resp.json()
    asst = turn["assistant_message"]
    assert asst["mode"] == "mock"
    assert len(asst["tool_calls"]) >= 2
    assert any(tc["tool_id"].startswith("zabbix.") or tc["tool_id"].startswith("elasticsearch.") for tc in asst["tool_calls"])
    assert any(c["card_type"] == "CREATE_SCRIPT_DRAFT" for c in asst["action_cards"])

    # RED LINE #2: Session IDOR defense — admin & auditor CANNOT read, post, or delete operator's session!
    for other_h in (admin_h, aud_h):
        assert (await client.get(f"/api/v1/ai-copilot/sessions/{sid}/messages", headers=other_h)).status_code == 404
        assert (
            await client.post(
                f"/api/v1/ai-copilot/sessions/{sid}/messages",
                json={"content": "hijack"},
                headers=other_h,
            )
        ).status_code == 404
        assert (await client.delete(f"/api/v1/ai-copilot/sessions/{sid}", headers=other_h)).status_code == 404

    # Operator CAN list and delete own session
    assert len((await client.get("/api/v1/ai-copilot/sessions", headers=op_h)).json()) == 1
    assert (await client.delete(f"/api/v1/ai-copilot/sessions/{sid}", headers=op_h)).status_code == 204
    async with test_session_factory() as db:
        msgs = (await db.execute(select(AIChatMessage).where(AIChatMessage.session_id == uuid.UUID(sid)))).scalars().all()
        assert len(msgs) == 0


@pytest.mark.asyncio
async def test_m3_nl_to_dag_zero_hallucination_and_failure_clustering(client, test_session_factory):
    admin_h = _auth(await _login(client, "admin", "Admin!2026"))
    op_h = _auth(await _login(client, "operator", "Operator!2026"))
    rev_h = _auth(await _login(client, "reviewer", "Reviewer!2026"))
    aud_h = _auth(await _login(client, "auditor", "Auditor!2026"))

    cred = (
        await client.post(
            "/api/v1/credentials",
            json={"name": "m3-nl-ssh", "auth_type": "password", "username": "opsadmin", "secret": "OpsDemo!2026"},
            headers=admin_h,
        )
    ).json()
    dev1 = (
        await client.post(
            "/api/v1/hosts",
            json={"ci_id": "ci-nl-1", "hostname": "nl-dev-01", "ip": "10.5.0.1", "port": 22, "os_family": "linux", "env_tag": "DEV", "credential_id": cred["id"]},
            headers=admin_h,
        )
    ).json()
    dev2 = (
        await client.post(
            "/api/v1/hosts",
            json={"ci_id": "ci-nl-2", "hostname": "nl-dev-02", "ip": "10.5.0.2", "port": 22, "os_family": "linux", "env_tag": "DEV", "credential_id": cred["id"]},
            headers=admin_h,
        )
    ).json()
    dev3 = (
        await client.post(
            "/api/v1/hosts",
            json={"ci_id": "ci-nl-3", "hostname": "nl-dev-03", "ip": "10.5.0.3", "port": 22, "os_family": "linux", "env_tag": "DEV", "credential_id": cred["id"]},
            headers=admin_h,
        )
    ).json()

    await client.post(
        "/api/v1/mcp/connectors",
        json={"name": "nl-zbx", "category": "monitoring", "connector_type": "zabbix", "connection_mode": "demo_mock", "base_url": "https://zbx.demo.local"},
        headers=admin_h,
    )

    _, pub_ro_vid = await _create_published_script(
        client, op_h, rev_h, name="nl-health-check", content="echo health\n", access_mode="read_only", dev_host_id=dev1["id"]
    )
    _, pub_wr_vid = await _create_published_script(
        client, op_h, rev_h, name="nl-nginx-reload", content="echo reload\n", access_mode="write_change", dev_host_id=dev1["id"]
    )

    # 1. NL-to-DAG offline assembly: references ONLY real PUBLISHED script IDs + approval gate + canary/rollback
    nl_resp = await client.post(
        "/api/v1/ai/generate-workflow",
        json={
            "requirement": "先查询 Zabbix 监控告警并巡检主机，人工审批后灰度分批执行 Nginx 重载并在失败时自动回滚",
            "preferred_host_ids": [dev1["id"]],
            "include_approval_gate": True,
        },
        headers=op_h,
    )
    assert nl_resp.status_code == 200, nl_resp.text
    nl_data = nl_resp.json()
    dag_nodes = nl_data["dag_definition"]["nodes"]
    assert any(n["type"] == "MCP_ACTION_NODE" for n in dag_nodes)
    assert any(n["type"] == "APPROVAL_NODE" for n in dag_nodes)
    script_nodes = [n for n in dag_nodes if n["type"] == "SCRIPT_NODE"]
    assert len(script_nodes) >= 1
    assert all(sn["data"]["script_version_id"] in (pub_ro_vid, pub_wr_vid) for sn in script_nodes)

    # Auditor forbidden from generate-workflow (403)
    assert (
        await client.post(
            "/api/v1/ai/generate-workflow",
            json={"requirement": "巡检脚本"},
            headers=aud_h,
        )
    ).status_code == 403

    # 2. RED LINE #4: Live LLM returning hallucinated script_version_id MUST be pruned by anti-hallucination validator!
    await client.post(
        "/api/v1/llm-providers",
        json={"name": "mock-hallucinate-llm", "base_url": "https://llm.local/v1", "api_key": "sk-test-llm-key", "model_name": "test-model", "is_default": True, "enabled": True},
        headers=admin_h,
    )
    fake_uuid = str(uuid.uuid4())
    fake_llm_json = json.dumps(
        {
            "suggested_name": "hallucinated-dag",
            "description": "test",
            "nodes": [
                {"id": "bad_node", "type": "SCRIPT_NODE", "data": {"script_version_id": fake_uuid}},
                {"id": "good_node", "type": "SCRIPT_NODE", "data": {"script_version_id": pub_ro_vid}},
            ],
            "edges": [{"id": "e1", "source": "bad_node", "target": "good_node"}],
        }
    )
    fake_completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=fake_llm_json, tool_calls=None))]
    )
    with patch("app.services.ai_service.AsyncOpenAI") as mock_oai_cls:
        mock_oai_cls.return_value.chat.completions.create = AsyncMock(return_value=fake_completion)
        res_anti = await client.post(
            "/api/v1/ai/generate-workflow",
            json={"requirement": "执行巡检"},
            headers=op_h,
        )
        assert res_anti.status_code == 200, res_anti.text
        anti_data = res_anti.json()
        surviving_ids = [n["id"] for n in anti_data["dag_definition"]["nodes"]]
        assert "bad_node" not in surviving_ids
        assert "good_node" in surviving_ids
        assert any("剔除" in w for w in anti_data["warnings"])

    # Disable dummy LLM provider so failure clustering uses deterministic clusterer next (also test LLM redaction)
    providers = (await client.get("/api/v1/llm-providers", headers=admin_h)).json()
    await client.patch(f"/api/v1/llm-providers/{providers[0]['id']}", json={"enabled": False}, headers=admin_h)

    # 3. Batch Execution Failure AI Clustering
    async def _multi_host_fail(*, target, cred, script, timeout_sec, stream_callback):
        if target.hostname in ("nl-dev-01", "nl-dev-02"):
            return ExecutionResult(exit_code=1, stdout="", stderr="OSError: No space left on device /var/log; password=LeakPass123\n")
        return ExecutionResult(exit_code=255, stdout="", stderr="Permission denied (publickey,password) token=TopSecretTok\n")

    with patch("app.services.execution_runner.SSHExecutor.execute_script", side_effect=_multi_host_fail):
        ex_fail = (
            await client.post(
                "/api/v1/executions",
                json={"script_version_id": pub_ro_vid, "host_ids": [dev1["id"], dev2["id"], dev3["id"]]},
                headers=op_h,
            )
        ).json()
        await _wait_for_status(client, op_h, ex_fail["id"], {"FAILED"})

    # Auditor CAN run read-only failure clustering analysis!
    ana_resp = await client.post(f"/api/v1/ai/analyze-execution-failure/{ex_fail['id']}", headers=aud_h)
    assert ana_resp.status_code == 200, ana_resp.text
    ana = ana_resp.json()
    assert len(ana["failure_clusters"]) == 2
    assert ana["failure_clusters"][0]["count"] == 2
    assert "LeakPass123" not in ana_resp.text
    assert "TopSecretTok" not in ana_resp.text

    # Persisted on GET /api/v1/executions/{id}
    exec_detail = (await client.get(f"/api/v1/executions/{ex_fail['id']}", headers=aud_h)).json()
    assert exec_detail["ai_failure_analysis"] is not None
    assert len(exec_detail["ai_failure_analysis"]["failure_clusters"]) == 2
