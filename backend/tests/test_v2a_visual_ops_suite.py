import io
import json
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import pytest
from starlette.testclient import TestClient

from app.core.database import get_db, get_session_factory
from app.core.security import encrypt_secret
from app.main import create_app
from app.models import (
    AccessMode,
    AuthType,
    Credential,
    EnvTag,
    ExecutionHostTask,
    ExecutionStatus,
    ExecutionType,
    Host,
    HostMetricSample,
    HostStatus,
    ITSMConnector,
    ITSMConnectorType,
    ITSMTicketType,
    JobExecution,
    MCPConnector,
    MCPConnectorCategory,
    MCPConnectorType,
    ConnectionMode,
    MockITSMTicket,
    OsFamily,
    ScriptAsset,
    ScriptCategory,
    ScriptLanguage,
    ScriptSourceType,
    ScriptStatus,
    ScriptVersion,
    TriggerSource,
    UnifiedAlert,
    AlertSeverity,
    AlertStatus,
    WorkflowStatus,
    WorkflowTemplate,
)
from app.services.command_guard import compute_version_sha256, scan_script_content
from app.services.executor.base import ExecutionResult
from app.services.itsm_adapter import ITSM_PRESET_TEMPLATES
from app.services.metric_sampler import parse_linux_metric_output, purge_expired_samples
from app.services.script_templates import SCRIPT_TEMPLATES
from app.services.workflow_templates import WORKFLOW_TEMPLATES


async def _login(client, username: str, password: str) -> str:
    resp = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _seed_v2a_fixtures(session_factory):
    async with session_factory() as db:
        cipher, nonce = encrypt_secret("OpsDemo!2026")
        cred = Credential(
            name="v2a-ssh-cred",
            auth_type=AuthType.PASSWORD.value,
            username="opsadmin",
            secret_ciphertext=cipher,
            secret_nonce=nonce,
        )
        db.add(cred)
        await db.flush()

        dev_host = Host(
            ci_id="ci-v2a-dev-01",
            hostname="target-dev-01",
            ip="10.10.0.11",
            port=22,
            os_family=OsFamily.LINUX.value,
            os_distro="Ubuntu 24.04",
            env_tag=EnvTag.DEV.value,
            credential_id=cred.id,
            tags={"app": "order-service"},
            status=HostStatus.ONLINE.value,
        )
        uat_host = Host(
            ci_id="ci-v2a-uat-01",
            hostname="target-uat-01",
            ip="10.10.0.12",
            port=22,
            os_family=OsFamily.LINUX.value,
            os_distro="Ubuntu 24.04",
            env_tag=EnvTag.UAT.value,
            credential_id=cred.id,
            tags={"app": "order-service"},
            status=HostStatus.ONLINE.value,
        )
        prd_host = Host(
            ci_id="ci-v2a-prd-01",
            hostname="target-prd-01",
            ip="10.10.0.21",
            port=22,
            os_family=OsFamily.LINUX.value,
            os_distro="Ubuntu 24.04",
            env_tag=EnvTag.PRD.value,
            credential_id=cred.id,
            tags={"app": "payment-gateway"},
            status=HostStatus.ONLINE.value,
        )
        db.add_all([dev_host, uat_host, prd_host])
        await db.flush()

        # Seed metric samples (1 fresh, 1 expired > 24h)
        now = datetime.now(timezone.utc)
        db.add_all(
            [
                HostMetricSample(
                    host_id=prd_host.id,
                    cpu_pct=52.3,
                    mem_pct=68.4,
                    disk_pct=79.1,
                    load_1m=1.42,
                    net_rx_kb=1024.0,
                    net_tx_kb=2048.0,
                    sampled_at=now - timedelta(minutes=5),
                ),
                HostMetricSample(
                    host_id=prd_host.id,
                    cpu_pct=11.0,
                    mem_pct=22.0,
                    disk_pct=33.0,
                    load_1m=0.1,
                    sampled_at=now - timedelta(hours=26),
                ),
            ]
        )

        # Seed Mock ITSM + approved ticket for ci-v2a-prd-01
        itsm_conn = ITSMConnector(
            name="v2a-mock-itsm",
            connector_type=ITSMConnectorType.MOCK_ITSM.value,
            base_url="internal://mock-itsm",
            field_mapping=ITSM_PRESET_TEMPLATES[ITSMConnectorType.MOCK_ITSM.value],
            is_default=True,
            enabled=True,
        )
        db.add(itsm_conn)
        db.add(
            MockITSMTicket(
                ticket_no="CHG-V2A-PRD-001",
                ticket_type=ITSMTicketType.CHANGE.value,
                title="V2A PRD SFTP Approved Change",
                status="SCHEDULED_FOR_IMPLEMENTATION",
                window_start=now - timedelta(hours=1),
                window_end=now + timedelta(hours=4),
                related_ci_ids=["ci-v2a-prd-01"],
                worklogs=[],
            )
        )

        # Seed MCP connectors (Zabbix, ES, BMC Discovery) + alert for topology & SSE
        ac, an = encrypt_secret(json.dumps({"token": "demo"}))
        zbx = MCPConnector(
            name="v2a-zabbix",
            category=MCPConnectorCategory.MONITORING.value,
            connector_type=MCPConnectorType.ZABBIX.value,
            connection_mode=ConnectionMode.DEMO_MOCK.value,
            base_url="https://zabbix.demo.local",
            auth_config_ciphertext=ac,
            auth_config_nonce=an,
            enabled=True,
        )
        es = MCPConnector(
            name="v2a-es",
            category=MCPConnectorCategory.LOGGING.value,
            connector_type=MCPConnectorType.ELASTICSEARCH.value,
            connection_mode=ConnectionMode.DEMO_MOCK.value,
            base_url="https://es.demo.local:9200",
            auth_config_ciphertext=ac,
            auth_config_nonce=an,
            enabled=True,
        )
        bmc = MCPConnector(
            name="v2a-bmc",
            category=MCPConnectorCategory.DISCOVERY.value,
            connector_type=MCPConnectorType.BMC_DISCOVERY.value,
            connection_mode=ConnectionMode.DEMO_MOCK.value,
            base_url="https://discovery.demo.local",
            auth_config_ciphertext=ac,
            auth_config_nonce=an,
            enabled=True,
        )
        db.add_all([zbx, es, bmc])
        await db.flush()

        db.add(
            UnifiedAlert(
                connector_id=zbx.id,
                source_type="zabbix",
                fingerprint="v2a-fp-prd-crit",
                title="Payment Gateway CPU Spike",
                severity=AlertSeverity.CRITICAL.value,
                status=AlertStatus.FIRING.value,
                host_ci_id=prd_host.ci_id,
                hostname=prd_host.hostname,
                env_tag=EnvTag.PRD.value,
                metric_summary={"cpu_pct": 92.1},
                fired_at=now - timedelta(minutes=3),
            )
        )

        # Seed PUBLISHED read-only script, PUBLISHED write_change script, and DRAFT script
        ro_content = "#!/usr/bin/env bash\necho 'health-ok'\n"
        ro_asset = ScriptAsset(
            name="v2a-ro-inspect",
            description="Read-only inspect",
            category=ScriptCategory.INSPECTION.value,
            language=ScriptLanguage.BASH.value,
            os_family=OsFamily.LINUX.value,
            access_mode=AccessMode.READ_ONLY.value,
        )
        db.add(ro_asset)
        await db.flush()
        ro_ver = ScriptVersion(
            asset_id=ro_asset.id,
            version="v1.0.0",
            content=ro_content,
            rollback_content="echo ok",
            params_schema={"parameters": []},
            source_type=ScriptSourceType.MANUAL.value,
            status=ScriptStatus.PUBLISHED.value,
            content_sha256=compute_version_sha256(ro_content, "echo ok"),
        )
        db.add(ro_ver)

        wr_content = "#!/usr/bin/env bash\necho 'apply change'\n"
        wr_asset = ScriptAsset(
            name="v2a-wr-change",
            description="Write change script",
            category=ScriptCategory.CHANGE.value,
            language=ScriptLanguage.BASH.value,
            os_family=OsFamily.LINUX.value,
            access_mode=AccessMode.WRITE_CHANGE.value,
        )
        db.add(wr_asset)
        await db.flush()
        wr_ver = ScriptVersion(
            asset_id=wr_asset.id,
            version="v1.0.0",
            content=wr_content,
            rollback_content="echo rb",
            params_schema={"parameters": []},
            source_type=ScriptSourceType.MANUAL.value,
            status=ScriptStatus.PUBLISHED.value,
            content_sha256=compute_version_sha256(wr_content, "echo rb"),
        )
        db.add(wr_ver)

        draft_content = "#!/usr/bin/env bash\necho 'draft sandbox test'\n"
        draft_asset = ScriptAsset(
            name="v2a-draft-script",
            description="Draft for sandbox",
            category=ScriptCategory.DIAGNOSIS.value,
            language=ScriptLanguage.BASH.value,
            os_family=OsFamily.LINUX.value,
            access_mode=AccessMode.READ_ONLY.value,
        )
        db.add(draft_asset)
        await db.flush()
        draft_ver = ScriptVersion(
            asset_id=draft_asset.id,
            version="v1.0.0",
            content=draft_content,
            rollback_content="echo rb",
            params_schema={"parameters": []},
            source_type=ScriptSourceType.MANUAL.value,
            status=ScriptStatus.DRAFT.value,
            content_sha256=compute_version_sha256(draft_content, "echo rb"),
        )
        db.add(draft_ver)

        # Seed a PUBLISHED write workflow (contains APPROVAL_NODE) and a DRAFT workflow
        pub_wr_wf = WorkflowTemplate(
            name="v2a-pub-write-wf",
            description="Contains approval + write",
            version="v1.0.0",
            status=WorkflowStatus.PUBLISHED.value,
            dag_definition={
                "nodes": [
                    {"id": "n1", "type": "SCRIPT_NODE", "position": {"x": 0, "y": 0}, "data": {"script_version_id": str(wr_ver.id)}},
                    {"id": "n2", "type": "APPROVAL_NODE", "position": {"x": 200, "y": 0}, "data": {"label": "Gate"}},
                ],
                "edges": [{"id": "e1", "source": "n1", "target": "n2"}],
            },
        )
        draft_wf = WorkflowTemplate(
            name="v2a-draft-wf",
            description="Draft workflow",
            version="v1.0.0",
            status=WorkflowStatus.DRAFT.value,
            dag_definition={
                "nodes": [{"id": "n1", "type": "SCRIPT_NODE", "position": {"x": 0, "y": 0}, "data": {"script_version_id": str(ro_ver.id)}}],
                "edges": [],
            },
        )
        db.add_all([pub_wr_wf, draft_wf])
        await db.commit()

        return {
            "dev_host_id": str(dev_host.id),
            "uat_host_id": str(uat_host.id),
            "prd_host_id": str(prd_host.id),
            "ro_asset_id": str(ro_asset.id),
            "ro_ver_id": str(ro_ver.id),
            "wr_ver_id": str(wr_ver.id),
            "draft_asset_id": str(draft_asset.id),
            "draft_ver_id": str(draft_ver.id),
            "pub_wr_wf_id": str(pub_wr_wf.id),
            "draft_wf_id": str(draft_wf.id),
        }


@pytest.mark.asyncio
async def test_metrics_sampler_parser_series_retention_dashboard_topology_and_logs(client, test_session_factory):
    ids = await _seed_v2a_fixtures(test_session_factory)
    token = await _login(client, "operator", "Operator!2026")

    # 1. Parser test
    parsed = parse_linux_metric_output("CPU=34.5 MEM=61.2 DISK=77.0 LOAD=1.25 NET=120.4 450.8")
    assert parsed is not None
    assert parsed["cpu_pct"] == 34.5
    assert parsed["mem_pct"] == 61.2
    assert parsed["disk_pct"] == 77.0
    assert parsed["load_1m"] == 1.25

    # 2. Retention purge removes > 24h sample and leaves recent sample
    purged = await purge_expired_samples(test_session_factory, retention_hours=24)
    assert purged == 1

    m_resp = await client.get(f"/api/v1/observability/hosts/{ids['prd_host_id']}/metrics?window=1h", headers=_auth(token))
    assert m_resp.status_code == 200, m_resp.text
    m_data = m_resp.json()
    assert len(m_data["points"]) == 1
    assert m_data["latest"]["cpu_pct"] == pytest.approx(52.3)

    # 3. Dashboard analytics fields
    d_resp = await client.get("/api/v1/dashboard/summary", headers=_auth(token))
    assert d_resp.status_code == 200
    d_json = d_resp.json()
    assert len(d_json["execution_trend_7d"]) == 7
    assert "blocked_commands" in d_json["security_guard_stats"]
    assert "firing_alerts" in d_json["security_guard_stats"]

    # 4. Topology API fuses hosts + CRITICAL alert + BMC software instances
    t_resp = await client.get("/api/v1/observability/topology", headers=_auth(token))
    assert t_resp.status_code == 200, t_resp.text
    topo = t_resp.json()
    prd_node = next(n for n in topo["nodes"] if n.get("host_id") == ids["prd_host_id"])
    assert prd_node["health_status"] == "critical"
    assert prd_node["latest_metrics"]["cpu_pct"] == pytest.approx(52.3)
    assert topo["summary"]["applications"] >= 1
    assert topo["summary"]["hosts"] == 3

    # 5. Logs search buckets include 3-level breakdown (error/warn/info)
    l_resp = await client.post("/api/v1/observability/logs/search", json={"level": "ALL"}, headers=_auth(token))
    assert l_resp.status_code == 200
    b0 = l_resp.json()["buckets"][0]
    assert {"label", "total", "errors", "error", "warn", "info"} <= set(b0.keys())


@pytest.mark.asyncio
async def test_copilot_sse_streaming_events_and_idor(client, test_session_factory):
    await _seed_v2a_fixtures(test_session_factory)
    op_token = await _login(client, "operator", "Operator!2026")
    aud_token = await _login(client, "auditor", "Auditor!2026")

    s_resp = await client.post(
        "/api/v1/ai-copilot/sessions",
        json={"title": "SSE Stream Test", "context_type": "general"},
        headers=_auth(op_token),
    )
    assert s_resp.status_code == 201
    sid = s_resp.json()["id"]

    # IDOR defense: auditor cannot stream operator's session
    idor_resp = await client.post(
        f"/api/v1/ai-copilot/sessions/{sid}/messages/stream",
        json={"content": "hello"},
        headers=_auth(aud_token),
    )
    assert idor_resp.status_code == 404

    # Real SSE streaming in offline real-tool mode
    stream_resp = await client.post(
        f"/api/v1/ai-copilot/sessions/{sid}/messages/stream",
        json={"content": "排查当前 target-prd-01 告警与日志异常"},
        headers=_auth(op_token),
    )
    assert stream_resp.status_code == 200
    assert "text/event-stream" in stream_resp.headers["content-type"]
    body = stream_resp.text
    assert "event: tool_start" in body
    assert "event: tool_done" in body
    assert "event: token" in body
    assert "event: cards" in body
    assert "event: done" in body

    # Legacy non-streaming /messages remains working
    leg_resp = await client.post(
        f"/api/v1/ai-copilot/sessions/{sid}/messages",
        json={"content": "总结一下结论"},
        headers=_auth(op_token),
    )
    assert leg_resp.status_code == 200
    assert leg_resp.json()["assistant_message"]["content"]


@pytest.mark.asyncio
async def test_webssh_ticket_rbac_prd_confirm_and_high_risk_block(client, test_session_factory, monkeypatch):
    ids = await _seed_v2a_fixtures(test_session_factory)
    op_token = await _login(client, "operator", "Operator!2026")
    aud_token = await _login(client, "auditor", "Auditor!2026")
    rev_token = await _login(client, "reviewer", "Reviewer!2026")

    # Redline 1a: auditor/reviewer forbidden from requesting WebSSH ticket
    assert (
        await client.post(f"/api/v1/hosts/{ids['dev_host_id']}/terminal-ticket", json={}, headers=_auth(aud_token))
    ).status_code == 403
    assert (
        await client.post(f"/api/v1/hosts/{ids['dev_host_id']}/terminal-ticket", json={}, headers=_auth(rev_token))
    ).status_code == 403

    # Redline 1b: PRD requires explicit confirm_prd_access=True
    prd_deny = await client.post(
        f"/api/v1/hosts/{ids['prd_host_id']}/terminal-ticket",
        json={"confirm_prd_access": False},
        headers=_auth(op_token),
    )
    assert prd_deny.status_code == 403

    prd_ok = await client.post(
        f"/api/v1/hosts/{ids['prd_host_id']}/terminal-ticket",
        json={"confirm_prd_access": True},
        headers=_auth(op_token),
    )
    assert prd_ok.status_code == 200
    prd_ticket = prd_ok.json()["ticket"]

    # Mock PTY for WebSocket test & verify single-use ticket + rm -rf / hard block
    sent_to_pty: list[str] = []

    class FakeStream:
        def __init__(self, initial: list[str]):
            self._items = list(initial)

        async def read(self, _n: int) -> str:
            if self._items:
                return self._items.pop(0)
            import asyncio

            await asyncio.sleep(1.5)
            return ""

    class FakeStdin:
        def write(self, data: str) -> None:
            sent_to_pty.append(data)

    class FakeProc:
        def __init__(self):
            self.stdout = FakeStream(["opsadmin@target-prd-01:~$ "])
            self.stderr = FakeStream([])
            self.stdin = FakeStdin()

        def change_terminal_size(self, _cols: int, _rows: int) -> None:
            pass

        def close(self) -> None:
            pass

    @asynccontextmanager
    async def fake_open_pty(*_args, **_kwargs):
        yield FakeProc()

    monkeypatch.setattr("app.api.v1.terminal.open_ssh_pty", fake_open_pty)

    sync_app = create_app()

    async def override_db():
        async with test_session_factory() as s:
            yield s

    sync_app.dependency_overrides[get_db] = override_db
    sync_app.dependency_overrides[get_session_factory] = lambda: test_session_factory

    with TestClient(sync_app) as tc:
        with tc.websocket_connect(f"/ws/v1/terminal/{ids['prd_host_id']}?ticket={prd_ticket}") as ws:
            ready = json.loads(ws.receive_text())
            assert ready["type"] == "ready"
            # Safe command
            ws.send_text(json.dumps({"type": "input", "data": "ls -la\r"}))
            # High-risk BLOCK command
            ws.send_text(json.dumps({"type": "input", "data": "rm -rf /\r"}))
            saw_alert = False
            for _ in range(10):
                msg = json.loads(ws.receive_text())
                if msg.get("type") == "security_alert":
                    saw_alert = True
                    assert "BLK_RM_ROOT" in msg.get("rule_ids", [])
                    break
            assert saw_alert

        # Ticket replay must fail (single-use)
        with pytest.raises(Exception):
            with tc.websocket_connect(f"/ws/v1/terminal/{ids['prd_host_id']}?ticket={prd_ticket}"):
                pass

    # Verify Ctrl+C (\x03) was sent instead of Enter for blocked command
    assert "\x03" in sent_to_pty

    # Verify terminal session & TERMINAL_HIGH_RISK_COMMAND audit recorded
    sess_list = (await client.get("/api/v1/terminal/sessions", headers=_auth(op_token))).json()
    assert len(sess_list) >= 1
    assert sess_list[0]["high_risk_hits"] >= 1
    assert sess_list[0]["command_count"] >= 1


@pytest.mark.asyncio
async def test_sftp_distribute_prd_gate_and_fetch_sensitive_path_block(client, test_session_factory, monkeypatch):
    ids = await _seed_v2a_fixtures(test_session_factory)
    op_token = await _login(client, "operator", "Operator!2026")
    aud_token = await _login(client, "auditor", "Auditor!2026")

    async def fake_upload(*, target, cred, remote_path, content, file_mode, backup_if_exists):
        import hashlib

        return {
            "backup_path": f"{remote_path}.bak" if backup_if_exists else None,
            "remote_sha256": hashlib.sha256(content).hexdigest(),
            "duration_ms": 12,
        }

    async def fake_fetch(*, target, cred, remote_path):
        import hashlib

        data = b"sample-log-line\n"
        return {"content": data, "sha256": hashlib.sha256(data).hexdigest(), "duration_ms": 8}

    monkeypatch.setattr("app.api.v1.file_transfer.sftp_upload_to_host", fake_upload)
    monkeypatch.setattr("app.api.v1.file_transfer.sftp_fetch_from_host", fake_fetch)

    # 1. Path traversal .. rejected
    bad_path = await client.post(
        "/api/v1/file-transfers/distribute",
        data={"host_ids": json.dumps([ids["dev_host_id"]]), "remote_path": "/tmp/../etc/passwd", "file_mode": "0644"},
        files={"file": ("app.conf", io.BytesIO(b"hello=1"), "text/plain")},
        headers=_auth(op_token),
    )
    assert bad_path.status_code == 400

    # 2. Invalid file_mode rejected
    bad_mode = await client.post(
        "/api/v1/file-transfers/distribute",
        data={"host_ids": json.dumps([ids["dev_host_id"]]), "remote_path": "/tmp/app.conf", "file_mode": "9999"},
        files={"file": ("app.conf", io.BytesIO(b"hello=1"), "text/plain")},
        headers=_auth(op_token),
    )
    assert bad_mode.status_code == 400

    # 2b. Size > MAX_TRANSFER_FILE_BYTES rejected with 413
    monkeypatch.setattr("app.api.v1.file_transfer.MAX_TRANSFER_FILE_BYTES", 16)
    oversize_resp = await client.post(
        "/api/v1/file-transfers/distribute",
        data={"host_ids": json.dumps([ids["dev_host_id"]]), "remote_path": "/tmp/big.bin", "file_mode": "0644"},
        files={"file": ("big.bin", io.BytesIO(b"x" * 32), "application/octet-stream")},
        headers=_auth(op_token),
    )
    assert oversize_resp.status_code == 413
    monkeypatch.setattr("app.api.v1.file_transfer.MAX_TRANSFER_FILE_BYTES", 20 * 1024 * 1024)

    # 3. Redline 2: PRD distribute without ITSM ticket blocked (403)
    prd_no_ticket = await client.post(
        "/api/v1/file-transfers/distribute",
        data={"host_ids": json.dumps([ids["prd_host_id"]]), "remote_path": "/tmp/app.conf", "file_mode": "0644"},
        files={"file": ("app.conf", io.BytesIO(b"hello=1"), "text/plain")},
        headers=_auth(op_token),
    )
    assert prd_no_ticket.status_code == 403

    # 4. PRD distribute WITH valid ITSM ticket passes & computes SHA-256
    prd_ok = await client.post(
        "/api/v1/file-transfers/distribute",
        data={
            "host_ids": json.dumps([ids["prd_host_id"]]),
            "remote_path": "/tmp/app.conf",
            "file_mode": "0644",
            "itsm_ticket_id": "CHG-V2A-PRD-001",
        },
        files={"file": ("app.conf", io.BytesIO(b"hello=1"), "text/plain")},
        headers=_auth(op_token),
    )
    assert prd_ok.status_code == 201, prd_ok.text
    assert prd_ok.json()["status"] == "SUCCESS"
    assert prd_ok.json()["host_tasks"][0]["remote_sha256"] == prd_ok.json()["file_sha256"]

    # 5. Redline 2: Sensitive paths blocked on fetch (403 + audit)
    for sensitive_path in ("/etc/shadow", "/root/.ssh/id_rsa", "/etc/ssl/server.key", "/etc/certs/ca.pem"):
        blk = await client.post(
            "/api/v1/file-transfers/fetch",
            json={"host_id": ids["dev_host_id"], "remote_path": sensitive_path},
            headers=_auth(op_token),
        )
        assert blk.status_code == 403, sensitive_path

    # Auditor forbidden
    assert (
        await client.post(
            "/api/v1/file-transfers/fetch",
            json={"host_id": ids["dev_host_id"], "remote_path": "/var/log/syslog"},
            headers=_auth(aud_token),
        )
    ).status_code == 403

    # Normal log fetch succeeds
    ok_fetch = await client.post(
        "/api/v1/file-transfers/fetch",
        json={"host_id": ids["dev_host_id"], "remote_path": "/var/log/syslog"},
        headers=_auth(op_token),
    )
    assert ok_fetch.status_code == 200
    assert ok_fetch.content == b"sample-log-line\n"
    assert ok_fetch.headers.get("x-file-sha256")


@pytest.mark.asyncio
async def test_schedules_prd_readonly_redline_and_inspection_report_export(client, test_session_factory, monkeypatch):
    ids = await _seed_v2a_fixtures(test_session_factory)
    op_token = await _login(client, "operator", "Operator!2026")

    async def fake_ssh_exec(self, target, cred, script, timeout_sec, stream_callback):
        return ExecutionResult(exit_code=0, stdout=f"{target.hostname}: OK", stderr="")

    monkeypatch.setattr("app.services.executor.ssh_executor.SSHExecutor.execute_script", fake_ssh_exec)

    # 1. Draft script rejected (400)
    r_draft = await client.post(
        "/api/v1/schedules",
        json={
            "name": "bad-draft-sched",
            "job_type": "script",
            "script_version_id": ids["draft_ver_id"],
            "host_ids": [ids["dev_host_id"]],
            "cron_expr": "0 8 * * *",
        },
        headers=_auth(op_token),
    )
    assert r_draft.status_code == 400

    # 2. Invalid cron rejected (400)
    r_bad_cron = await client.post(
        "/api/v1/schedules",
        json={
            "name": "bad-cron-sched",
            "job_type": "script",
            "script_version_id": ids["ro_ver_id"],
            "host_ids": [ids["dev_host_id"]],
            "cron_expr": "invalid cron",
        },
        headers=_auth(op_token),
    )
    assert r_bad_cron.status_code == 400

    # 3. Redline 3: PRD write_change script blocked (403)
    r_prd_wr = await client.post(
        "/api/v1/schedules",
        json={
            "name": "bad-prd-write-sched",
            "job_type": "script",
            "script_version_id": ids["wr_ver_id"],
            "host_ids": [ids["prd_host_id"]],
            "cron_expr": "0 8 * * *",
        },
        headers=_auth(op_token),
    )
    assert r_prd_wr.status_code == 403

    # 4. Redline 3: PRD write/approval workflow blocked (403)
    r_prd_wf = await client.post(
        "/api/v1/schedules",
        json={
            "name": "bad-prd-wf-sched",
            "job_type": "workflow",
            "workflow_template_id": ids["pub_wr_wf_id"],
            "host_ids": [ids["prd_host_id"]],
            "cron_expr": "0 8 * * *",
        },
        headers=_auth(op_token),
    )
    assert r_prd_wf.status_code == 403

    # 5. PRD read-only script succeeds & triggers inspection report + .md/.html exports
    r_ok = await client.post(
        "/api/v1/schedules",
        json={
            "name": "daily-prd-ro-inspect",
            "job_type": "script",
            "script_version_id": ids["ro_ver_id"],
            "host_ids": [ids["prd_host_id"], ids["dev_host_id"]],
            "cron_expr": "0 8 * * *",
            "is_inspection": True,
        },
        headers=_auth(op_token),
    )
    assert r_ok.status_code == 201, r_ok.text
    sj_id = r_ok.json()["id"]

    trig = await client.post(f"/api/v1/schedules/{sj_id}/trigger?wait=true", headers=_auth(op_token))
    assert trig.status_code == 200, trig.text
    rep = trig.json()["report"]
    assert rep is not None
    assert rep["total_hosts"] == 2
    assert rep["healthy_hosts"] == 2
    assert rep["health_score"] == 100

    md_exp = await client.get(f"/api/v1/inspection-reports/{rep['id']}/export?format=md", headers=_auth(op_token))
    assert md_exp.status_code == 200
    assert "系统健康巡检报告" in md_exp.text

    html_exp = await client.get(f"/api/v1/inspection-reports/{rep['id']}/export?format=html", headers=_auth(op_token))
    assert html_exp.status_code == 200
    assert "<html" in html_exp.text
    assert "https://" not in html_exp.text  # Strictly zero external links inside exported HTML report


@pytest.mark.asyncio
async def test_25_script_templates_4_workflow_templates_and_dev_sandbox_redline(client, test_session_factory, monkeypatch):
    ids = await _seed_v2a_fixtures(test_session_factory)
    op_token = await _login(client, "operator", "Operator!2026")
    adm_token = await _login(client, "admin", "Admin!2026")

    # 1. Verify all 25 built-in templates pass command_guard with 0 BLOCK
    assert len(SCRIPT_TEMPLATES) == 25
    for tpl in SCRIPT_TEMPLATES:
        sc = scan_script_content(tpl["content"], tpl["language"], tpl.get("rollback_content"))
        assert not sc["has_block"], f"Template {tpl['key']} hit BLOCK: {sc['findings']}"

    t_resp = await client.get("/api/v1/scripts/templates", headers=_auth(op_token))
    assert t_resp.status_code == 200
    assert len(t_resp.json()) == 25

    c_resp = await client.post(
        f"/api/v1/scripts/templates/{SCRIPT_TEMPLATES[0]['key']}/clone",
        json={},
        headers=_auth(op_token),
    )
    assert c_resp.status_code == 201
    assert c_resp.json()["versions"][0]["status"] == "DRAFT"

    # 2. Verify 4 workflow presets & clone
    assert len(WORKFLOW_TEMPLATES) == 4
    w_resp = await client.get("/api/v1/workflows/templates", headers=_auth(op_token))
    assert w_resp.status_code == 200
    assert len(w_resp.json()) == 4

    wc_resp = await client.post(
        f"/api/v1/workflows/templates/{WORKFLOW_TEMPLATES[0]['key']}/clone",
        headers=_auth(op_token),
    )
    assert wc_resp.status_code == 201
    assert wc_resp.json()["status"] == "DRAFT"

    # 3. Redline 4: DEV sandbox fast-run blocks PRD and UAT with 403
    for forbidden_hid in (ids["prd_host_id"], ids["uat_host_id"]):
        blk = await client.post(
            f"/api/v1/scripts/{ids['draft_asset_id']}/versions/{ids['draft_ver_id']}/dev-sandbox-run",
            json={"host_ids": [forbidden_hid]},
            headers=_auth(op_token),
        )
        assert blk.status_code == 403

    # 4. Sandbox succeeds on DEV host with trigger_source='dev_sandbox'
    async def fake_ssh_exec(self, target, cred, script, timeout_sec, stream_callback):
        return ExecutionResult(exit_code=0, stdout="sandbox ok", stderr="")

    monkeypatch.setattr("app.services.executor.ssh_executor.SSHExecutor.execute_script", fake_ssh_exec)

    sb_ok = await client.post(
        f"/api/v1/scripts/{ids['draft_asset_id']}/versions/{ids['draft_ver_id']}/dev-sandbox-run",
        json={"host_ids": [ids["dev_host_id"]]},
        headers=_auth(op_token),
    )
    assert sb_ok.status_code == 201, sb_ok.text
    sb_exec_id = sb_ok.json()["id"]
    assert sb_ok.json()["trigger_source"] == "dev_sandbox"

    # Wait briefly for background execution completion
    import asyncio

    await asyncio.sleep(0.2)

    # 5. Redline 4: dev_sandbox execution MUST be rejected as publish/non-prod evidence!
    # Advance draft_ver -> REVIEWING -> REVIEW_APPROVED by admin so we can test verify-non-prod rejection
    await client.post(
        f"/api/v1/ai/audit-script/{ids['draft_ver_id']}",
        headers=_auth(op_token),
    )
    sub = await client.post(
        f"/api/v1/scripts/{ids['draft_asset_id']}/versions/{ids['draft_ver_id']}/submit-review",
        headers=_auth(op_token),
    )
    assert sub.status_code == 200, sub.text
    rev = await client.post(
        f"/api/v1/scripts/{ids['draft_asset_id']}/versions/{ids['draft_ver_id']}/review",
        json={"decision": "approve", "comment": "ok"},
        headers=_auth(adm_token),
    )
    assert rev.status_code == 200, rev.text
    assert rev.json()["status"] == "REVIEW_APPROVED"

    # Attempt to bind dev_sandbox execution as non-prod verification evidence -> MUST FAIL 400!
    ev_reject = await client.post(
        f"/api/v1/scripts/{ids['draft_asset_id']}/versions/{ids['draft_ver_id']}/verify-non-prod",
        json={"execution_id": sb_exec_id},
        headers=_auth(adm_token),
    )
    assert ev_reject.status_code == 400
    assert "dev_sandbox" in ev_reject.text
