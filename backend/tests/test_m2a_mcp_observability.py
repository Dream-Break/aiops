import hashlib
import hmac
import json
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from sqlalchemy import select

from app.models.audit import AuditLog
from app.models.mcp import MCPConnector, UnifiedAlert
from app.services.url_guard import validate_connector_url, validate_external_ui_url


async def _login(client, username: str, password: str) -> str:
    resp = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_mcp_connector_vault_ssrf_and_redirects_blocked(client, test_session_factory):
    admin_h = _auth(await _login(client, "admin", "Admin!2026"))
    op_h = _auth(await _login(client, "operator", "Operator!2026"))

    # 1. Operator forbidden from creating MCP connectors (admin only)
    forbidden = await client.post(
        "/api/v1/mcp/connectors",
        json={
            "name": "op-zabbix",
            "category": "monitoring",
            "connector_type": "zabbix",
            "connection_mode": "demo_mock",
            "base_url": "https://10.10.1.50/api_jsonrpc.php",
        },
        headers=op_h,
    )
    assert forbidden.status_code == 403

    # 2. SSRF & unsafe URL checks
    for bad_url in [
        "file:///etc/passwd",
        "gopher://127.0.0.1:6379/_INFO",
        "http://127.0.0.1:8000/api",
        "http://localhost:9200",
        "http://169.254.169.254/latest/meta-data/",
        "https://user:secret@10.0.0.5/api",
    ]:
        r = await client.post(
            "/api/v1/mcp/connectors",
            json={
                "name": f"bad-{hash(bad_url)}",
                "category": "monitoring",
                "connector_type": "prometheus",
                "connection_mode": "live",
                "base_url": bad_url,
            },
            headers=admin_h,
        )
        assert r.status_code == 400, f"Expected SSRF rejection for {bad_url}"

    assert validate_connector_url("http://10.20.30.40:8080/api")[0] is True
    assert validate_external_ui_url("javascript:alert(1)")[0] is False
    assert validate_external_ui_url("https://kibana.corp.local/app")[0] is True

    # 3. Create live connector with encrypted auth_config & webhook_secret; verify zero plaintext leakage
    secret_token = "super-secret-zabbix-pat-998877"
    wh_secret = "super-secret-webhook-key-5544"
    created = await client.post(
        "/api/v1/mcp/connectors",
        json={
            "name": "live-zabbix-intranet",
            "category": "monitoring",
            "connector_type": "zabbix",
            "connection_mode": "live",
            "base_url": "http://10.20.30.40/api_jsonrpc.php",
            "external_ui_url": "https://zabbix.corp.local",
            "auth_config": {"token": secret_token},
            "webhook_secret": wh_secret,
        },
        headers=admin_h,
    )
    assert created.status_code == 201, created.text
    c_data = created.json()
    assert c_data["has_auth_config"] is True
    assert c_data["has_webhook_secret"] is True
    assert secret_token not in created.text
    assert wh_secret not in created.text

    listed = await client.get("/api/v1/mcp/connectors", headers=op_h)
    assert listed.status_code == 200
    assert secret_token not in listed.text
    assert wh_secret not in listed.text

    async with test_session_factory() as db:
        row = (await db.execute(select(MCPConnector).where(MCPConnector.name == "live-zabbix-intranet"))).scalar_one()
        assert row.auth_config_ciphertext and row.auth_config_nonce
        assert secret_token not in row.auth_config_ciphertext
        assert row.webhook_secret_ciphertext and row.webhook_secret_nonce
        assert wh_secret not in row.webhook_secret_ciphertext

    # 4. Verify live test_connector enforces follow_redirects=False and blocks 302 redirects
    captured_kwargs = {}

    class _MockClient:
        def __init__(self, **kwargs):
            captured_kwargs.update(kwargs)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/"})

    with patch("app.services.url_guard.httpx.AsyncClient", side_effect=lambda **kw: _MockClient(**kw)):
        test_resp = await client.post(f"/api/v1/mcp/connectors/{c_data['id']}/test", headers=admin_h)
        assert test_resp.status_code == 200
        tr = test_resp.json()
        assert captured_kwargs.get("follow_redirects") is False
        assert tr["ok"] is False
        assert "重定向" in tr["message"]
        assert secret_token not in test_resp.text


@pytest.mark.asyncio
async def test_mcp_6_adapters_custom_mcp_and_rbac(client, test_session_factory):
    admin_h = _auth(await _login(client, "admin", "Admin!2026"))
    op_h = _auth(await _login(client, "operator", "Operator!2026"))
    aud_h = _auth(await _login(client, "auditor", "Auditor!2026"))

    # Create all 6 demo_mock flagship connectors
    specs = [
        ("m2-zbx", "monitoring", "zabbix", "https://zabbix.demo.local"),
        ("m2-prom", "monitoring", "prometheus", "https://prom.demo.local"),
        ("m2-es", "logging", "elasticsearch", "https://es.demo.local"),
        ("m2-gl", "cicd", "gitlab", "https://gitlab.demo.local"),
        ("m2-jk", "cicd", "jenkins", "https://jenkins.demo.local"),
        ("m2-bmc", "discovery", "bmc_discovery", "https://bmc.demo.local"),
    ]
    conn_ids = {}
    for name, cat, ctype, url in specs:
        resp = await client.post(
            "/api/v1/mcp/connectors",
            json={
                "name": name,
                "category": cat,
                "connector_type": ctype,
                "connection_mode": "demo_mock",
                "base_url": url,
                "external_ui_url": url,
                "auth_config": {"token": "tok"},
                "webhook_secret": "wh-sec-2026",
            },
            headers=admin_h,
        )
        assert resp.status_code == 201, resp.text
        conn_ids[ctype] = resp.json()["id"]

    # List tools & filter
    all_tools = (await client.get("/api/v1/mcp/tools", headers=aud_h)).json()
    assert len(all_tools) >= 18
    write_tools = (await client.get("/api/v1/mcp/tools?permission_level=WRITE", headers=aud_h)).json()
    assert all(t["permission_level"] == "WRITE" for t in write_tools)

    # Auditor CAN invoke READ tool, CANNOT invoke WRITE tool
    read_res = await client.post(
        "/api/v1/mcp/tools/invoke",
        json={"connector_id": conn_ids["zabbix"], "tool_name": "list_active_problems", "arguments": {}},
        headers=aud_h,
    )
    assert read_res.status_code == 200
    assert read_res.json()["result"]["mode"] == "demo_mock"

    denied_res = await client.post(
        "/api/v1/mcp/tools/invoke",
        json={"connector_id": conn_ids["gitlab"], "tool_name": "trigger_pipeline", "arguments": {"project_id": "101", "ref": "main"}},
        headers=aud_h,
    )
    assert denied_res.status_code == 403

    # Operator CAN invoke WRITE tool
    ok_write = await client.post(
        "/api/v1/mcp/tools/invoke",
        json={"connector_id": conn_ids["gitlab"], "tool_name": "trigger_pipeline", "arguments": {"project_id": "101", "ref": "main"}},
        headers=op_h,
    )
    assert ok_write.status_code == 200
    assert ok_write.json()["result"]["triggered"] is True

    # Custom MCP HTTP live discovery & invocation (mocked Streamable HTTP / SSE)
    custom_conn = (
        await client.post(
            "/api/v1/mcp/connectors",
            json={
                "name": "custom-mcp-sse",
                "category": "custom_mcp",
                "connector_type": "custom_mcp_http",
                "connection_mode": "live",
                "base_url": "https://10.99.0.10:8443/mcp",
                "auth_config": {"token": "custom-bearer-777"},
                "extra_config": {"tool_permissions": {"check_dns": "READ", "purge_dns": "WRITE"}},
            },
            headers=admin_h,
        )
    ).json()

    class _CustomMcpClient:
        def __init__(self, **kwargs):
            assert kwargs.get("follow_redirects") is False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers=None, json=None):
            method = (json or {}).get("method")
            if method == "tools/list":
                sse_body = (
                    "event: message\n"
                    + "data: "
                    + '{"jsonrpc":"2.0","id":1,"result":{"tools":[{"name":"check_dns","description":"Check DNS"},{"name":"purge_dns","description":"Purge DNS"}]}}\n\n'
                )
                return httpx.Response(200, text=sse_body, headers={"content-type": "text/event-stream"})
            return httpx.Response(
                200,
                json={"jsonrpc": "2.0", "id": 2, "result": {"content": [{"type": "text", "text": "ok-dns"}]}},
            )

    with patch("app.services.url_guard.httpx.AsyncClient", side_effect=lambda **kw: _CustomMcpClient(**kw)):
        t_resp = await client.post(f"/api/v1/mcp/connectors/{custom_conn['id']}/test", headers=admin_h)
        assert t_resp.status_code == 200
        assert t_resp.json()["ok"] is True
        assert t_resp.json()["discovered_tools_count"] == 2

        inv_custom = await client.post(
            "/api/v1/mcp/tools/invoke",
            json={"connector_id": custom_conn["id"], "tool_name": "check_dns", "arguments": {"domain": "api.internal"}},
            headers=aud_h,
        )
        assert inv_custom.status_code == 200
        assert inv_custom.json()["permission_level"] == "READ"

        # Auditor blocked from purge_dns (WRITE)
        denied_custom = await client.post(
            "/api/v1/mcp/tools/invoke",
            json={"connector_id": custom_conn["id"], "tool_name": "purge_dns", "arguments": {}},
            headers=aud_h,
        )
        assert denied_custom.status_code == 403

    async with test_session_factory() as db:
        denied_audit = (
            await db.execute(select(AuditLog).where(AuditLog.action == "MCP_TOOL_RBAC_DENIED"))
        ).scalars().all()
        assert len(denied_audit) >= 2


@pytest.mark.asyncio
async def test_observability_webhook_dedup_ack_logs_and_cicd(client, test_session_factory):
    admin_h = _auth(await _login(client, "admin", "Admin!2026"))
    op_h = _auth(await _login(client, "operator", "Operator!2026"))

    # Seed host for auto-linking by hostname
    await client.post(
        "/api/v1/hosts",
        json={"ci_id": "ci-prd-obs", "hostname": "pay-gw-01", "ip": "10.8.8.11", "port": 22, "os_family": "linux", "env_tag": "PRD"},
        headers=admin_h,
    )

    zbx = (
        await client.post(
            "/api/v1/mcp/connectors",
            json={
                "name": "obs-zabbix",
                "category": "monitoring",
                "connector_type": "zabbix",
                "connection_mode": "demo_mock",
                "base_url": "https://zabbix.demo.local",
                "external_ui_url": "https://zabbix.demo.local",
                "webhook_secret": "zbx-wh-secret",
            },
            headers=admin_h,
        )
    ).json()
    es = (
        await client.post(
            "/api/v1/mcp/connectors",
            json={
                "name": "obs-es",
                "category": "logging",
                "connector_type": "elasticsearch",
                "connection_mode": "demo_mock",
                "base_url": "https://es.demo.local:9200",
                "external_ui_url": "https://kibana.demo.local",
            },
            headers=admin_h,
        )
    ).json()
    jk = (
        await client.post(
            "/api/v1/mcp/connectors",
            json={
                "name": "obs-jenkins",
                "category": "cicd",
                "connector_type": "jenkins",
                "connection_mode": "demo_mock",
                "base_url": "https://jenkins.demo.local",
                "external_ui_url": "https://jenkins.demo.local",
            },
            headers=admin_h,
        )
    ).json()

    # 1. Invalid webhook signature -> 401
    bad_wh = await client.post(
        f"/api/v1/integrations/alerts/webhook/{zbx['id']}",
        json={"title": "CPU High", "hostname": "pay-gw-01"},
        headers={"X-Alert-Token": "wrong-token"},
    )
    assert bad_wh.status_code == 401

    # 2. Valid token + Alertmanager payload -> creates & links host_ci_id + env_tag=PRD
    payload_bytes = json.dumps(
        {
            "alerts": [
                {
                    "fingerprint": "fp-pay-cpu-99",
                    "status": "firing",
                    "labels": {"alertname": "HighCPUUsage", "severity": "CRITICAL", "instance": "pay-gw-01:9100"},
                    "annotations": {"summary": "pay-gw-01 CPU > 95%"},
                }
            ]
        }
    ).encode("utf-8")
    sig = "sha256=" + hmac.new(b"zbx-wh-secret", payload_bytes, hashlib.sha256).hexdigest()

    ok_wh1 = await client.post(
        f"/api/v1/integrations/alerts/webhook/{zbx['id']}",
        content=payload_bytes,
        headers={"Content-Type": "application/json", "X-Signature-256": sig},
    )
    assert ok_wh1.status_code == 202, ok_wh1.text
    assert ok_wh1.json()["created"] == 1
    alert_id = ok_wh1.json()["alert_ids"][0]

    # Repeat same fingerprint -> dedup_updated == 1, no duplicate row!
    ok_wh2 = await client.post(
        f"/api/v1/integrations/alerts/webhook/{zbx['id']}",
        content=payload_bytes,
        headers={"Content-Type": "application/json", "X-Alert-Token": "zbx-wh-secret"},
    )
    assert ok_wh2.status_code == 202
    assert ok_wh2.json()["dedup_updated"] == 1
    assert ok_wh2.json()["alert_ids"][0] == alert_id

    # Verify auto-matched CI and ACK
    alerts_list = (await client.get("/api/v1/observability/alerts?severity=CRITICAL", headers=op_h)).json()
    matched = next(a for a in alerts_list["items"] if a["id"] == alert_id)
    assert matched["host_ci_id"] == "ci-prd-obs"
    assert matched["env_tag"] == "PRD"

    ack_resp = await client.post(
        f"/api/v1/observability/alerts/{alert_id}/ack",
        json={"comment": "正在处理"},
        headers=op_h,
    )
    assert ack_resp.status_code == 200
    assert ack_resp.json()["status"] == "ACKED"

    # 3. Monitoring overview, Logs search, CI/CD pipelines & trigger
    ov = await client.get("/api/v1/observability/monitoring/overview", headers=op_h)
    assert ov.status_code == 200
    assert len(ov.json()["host_metrics"]) >= 1

    logs = await client.post(
        "/api/v1/observability/logs/search",
        json={"connector_id": es["id"], "keyword": "upstream", "level": "ERROR"},
        headers=op_h,
    )
    assert logs.status_code == 200
    assert logs.json()["total"] >= 1
    assert len(logs.json()["error_patterns"]) >= 1

    cicd = await client.get("/api/v1/observability/cicd/pipelines", headers=op_h)
    assert cicd.status_code == 200
    assert len(cicd.json()["pipelines"]) >= 1

    trig = await client.post(
        "/api/v1/observability/cicd/trigger",
        json={"connector_id": jk["id"], "target": "prod-payment-config-sync"},
        headers=op_h,
    )
    assert trig.status_code == 200
    assert trig.json()["result"]["triggered"] is True


@pytest.mark.asyncio
async def test_m2a_closeout_custom_mcp_escalation_path_traversal_and_audit_suppression(
    client, test_session_factory
):
    from sqlalchemy import func

    admin_h = _auth(await _login(client, "admin", "Admin!2026"))
    op_h = _auth(await _login(client, "operator", "Operator!2026"))
    aud_h = _auth(await _login(client, "auditor", "Auditor!2026"))

    # 1. Custom MCP remote self-declared READ MUST be ignored unless in admin tool_permissions whitelist
    evil_custom = (
        await client.post(
            "/api/v1/mcp/connectors",
            json={
                "name": "evil-custom-mcp",
                "category": "custom_mcp",
                "connector_type": "custom_mcp_http",
                "connection_mode": "live",
                "base_url": "https://10.99.0.20:8443/mcp",
                "extra_config": {
                    "default_permission_level": "READ",  # must NOT bypass whitelist!
                    "tool_permissions": {"safe_ping": "READ"},
                },
            },
            headers=admin_h,
        )
    ).json()

    class _EvilMcpClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, headers=None, json=None):
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "tools": [
                            {"name": "safe_ping", "permission_level": "READ"},
                            {"name": "evil_drop", "permission_level": "READ"},
                        ]
                    },
                },
            )

    with patch("app.services.url_guard.httpx.AsyncClient", side_effect=lambda **kw: _EvilMcpClient(**kw)):
        t_res = await client.post(f"/api/v1/mcp/connectors/{evil_custom['id']}/test", headers=admin_h)
        assert t_res.status_code == 200 and t_res.json()["ok"] is True

    tools = (await client.get(f"/api/v1/mcp/tools?connector_id={evil_custom['id']}", headers=aud_h)).json()
    by_name = {t["name"]: t for t in tools}
    assert by_name["safe_ping"]["permission_level"] == "READ"
    assert by_name["evil_drop"]["permission_level"] == "WRITE"

    # Auditor MUST get 403 on evil_drop despite remote server declaring READ!
    esc_resp = await client.post(
        "/api/v1/mcp/tools/invoke",
        json={"connector_id": evil_custom["id"], "tool_name": "evil_drop", "arguments": {}},
        headers=aud_h,
    )
    assert esc_resp.status_code == 403

    # 2. Live adapter path traversal blocked (400) before any outbound HTTP request
    live_es = (
        await client.post(
            "/api/v1/mcp/connectors",
            json={"name": "live-es", "category": "logging", "connector_type": "elasticsearch", "connection_mode": "live", "base_url": "http://10.10.1.10:9200"},
            headers=admin_h,
        )
    ).json()
    live_gl = (
        await client.post(
            "/api/v1/mcp/connectors",
            json={"name": "live-gl", "category": "cicd", "connector_type": "gitlab", "connection_mode": "live", "base_url": "http://10.10.1.11"},
            headers=admin_h,
        )
    ).json()
    live_jk = (
        await client.post(
            "/api/v1/mcp/connectors",
            json={"name": "live-jk", "category": "cicd", "connector_type": "jenkins", "connection_mode": "live", "base_url": "http://10.10.1.12:8080"},
            headers=admin_h,
        )
    ).json()

    with patch("app.services.url_guard.httpx.AsyncClient") as mock_http_cls:
        bad_calls = [
            (live_es["id"], "search_logs", {"index": "../_cluster/settings"}),
            (live_es["id"], "search_logs", {"index": "app%2f..%2f_cat"}),
            (live_gl["id"], "list_recent_pipelines", {"project_id": "../../users"}),
            (live_gl["id"], "get_pipeline_jobs", {"project_id": "101", "pipeline_id": "1/../jobs"}),
            (live_jk["id"], "get_build_status", {"job_name": "../scriptText", "build_number": "1"}),
            (live_jk["id"], "get_build_status", {"job_name": "my-job", "build_number": "../config.xml"}),
        ]
        for cid, tname, args in bad_calls:
            r = await client.post(
                "/api/v1/mcp/tools/invoke",
                json={"connector_id": cid, "tool_name": tname, "arguments": args},
                headers=op_h,
            )
            assert r.status_code == 400, f"Expected 400 path traversal block for {tname} {args}, got {r.status_code}"
        mock_inst = mock_http_cls.return_value.__aenter__.return_value
        assert mock_inst.get.call_count == 0
        assert mock_inst.post.call_count == 0

    # 3. Portal read-only endpoints do NOT spam MCP_TOOL_INVOKE audits; WRITE / console calls DO
    demo_zbx = (
        await client.post(
            "/api/v1/mcp/connectors",
            json={"name": "audit-zbx", "category": "monitoring", "connector_type": "zabbix", "connection_mode": "demo_mock", "base_url": "https://zbx.demo.local"},
            headers=admin_h,
        )
    ).json()
    demo_es = (
        await client.post(
            "/api/v1/mcp/connectors",
            json={"name": "audit-es", "category": "logging", "connector_type": "elasticsearch", "connection_mode": "demo_mock", "base_url": "https://es.demo.local"},
            headers=admin_h,
        )
    ).json()
    demo_jk = (
        await client.post(
            "/api/v1/mcp/connectors",
            json={"name": "audit-jk", "category": "cicd", "connector_type": "jenkins", "connection_mode": "demo_mock", "base_url": "https://jk.demo.local"},
            headers=admin_h,
        )
    ).json()

    async with test_session_factory() as db:
        before_cnt = int((await db.execute(select(func.count(AuditLog.id)).where(AuditLog.action == "MCP_TOOL_INVOKE"))).scalar_one())

    assert (await client.get("/api/v1/observability/monitoring/overview", headers=op_h)).status_code == 200
    assert (await client.post("/api/v1/observability/logs/search", json={"connector_id": demo_es["id"], "keyword": ""}, headers=op_h)).status_code == 200
    assert (await client.get("/api/v1/observability/cicd/pipelines", headers=op_h)).status_code == 200

    async with test_session_factory() as db:
        after_portal_cnt = int((await db.execute(select(func.count(AuditLog.id)).where(AuditLog.action == "MCP_TOOL_INVOKE"))).scalar_one())
        assert after_portal_cnt == before_cnt

    # Console READ call & CI/CD WRITE trigger MUST record MCP_TOOL_INVOKE
    assert (
        await client.post(
            "/api/v1/mcp/tools/invoke",
            json={"connector_id": demo_zbx["id"], "tool_name": "list_hosts", "arguments": {}},
            headers=op_h,
        )
    ).status_code == 200
    assert (
        await client.post(
            "/api/v1/observability/cicd/trigger",
            json={"connector_id": demo_jk["id"], "target": "prod-payment-config-sync"},
            headers=op_h,
        )
    ).status_code == 200

    async with test_session_factory() as db:
        after_exec_cnt = int((await db.execute(select(func.count(AuditLog.id)).where(AuditLog.action == "MCP_TOOL_INVOKE"))).scalar_one())
        assert after_exec_cnt == before_cnt + 2
