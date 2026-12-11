import io
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.core.security import encrypt_secret
from app.models import (
    AccessMode,
    AuthType,
    Credential,
    EnvTag,
    Host,
    HostStatus,
    ITSMConnector,
    ITSMConnectorType,
    ITSMTicketType,
    MockITSMTicket,
    OsFamily,
    ScriptAsset,
    ScriptCategory,
    ScriptLanguage,
    ScriptSourceType,
    ScriptStatus,
    ScriptVersion,
    WorkflowStatus,
    WorkflowTemplate,
)
from app.services.command_guard import compute_version_sha256
from app.services.executor.base import ExecutionResult
from app.services.itsm_adapter import ITSM_PRESET_TEMPLATES, verify_change_gate, writeback_execution_worklog
from app.services.rag_service import ensure_builtin_knowledge_base


async def _login(client, username: str, password: str) -> str:
    resp = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _seed_v2b_fixtures(session_factory):
    async with session_factory() as db:
        cipher, nonce = encrypt_secret("OpsDemo!2026")
        cred = Credential(
            name="v2b-ssh-cred",
            auth_type=AuthType.PASSWORD.value,
            username="opsadmin",
            secret_ciphertext=cipher,
            secret_nonce=nonce,
        )
        db.add(cred)
        await db.flush()

        dev_host = Host(
            ci_id="ci-v2b-dev-01",
            hostname="target-dev-01",
            ip="10.20.0.11",
            port=22,
            os_family=OsFamily.LINUX.value,
            os_distro="Ubuntu 24.04",
            env_tag=EnvTag.DEV.value,
            credential_id=cred.id,
            status=HostStatus.ONLINE.value,
        )
        prd_host = Host(
            ci_id="ci-v2b-prd-01",
            hostname="target-prd-01",
            ip="10.20.0.21",
            port=22,
            os_family=OsFamily.LINUX.value,
            os_distro="Ubuntu 24.04",
            env_tag=EnvTag.PRD.value,
            credential_id=cred.id,
            status=HostStatus.ONLINE.value,
        )
        db.add_all([dev_host, prd_host])
        await db.flush()

        ro_content = "#!/usr/bin/env bash\necho 'ok'\n"
        ro_asset = ScriptAsset(
            name="v2b-ro-script",
            description="Readonly diag",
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

        wr_content = "#!/usr/bin/env bash\necho \"apply ${NGINX_CONF:-/etc/nginx/nginx.conf}\"\n"
        wr_asset = ScriptAsset(
            name="v2b-wr-script",
            description="Write change",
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
        await db.flush()

        pub_wf = WorkflowTemplate(
            name="v2b-pub-change-wf",
            description="Published write workflow",
            version="v1.0.0",
            status=WorkflowStatus.PUBLISHED.value,
            dag_definition={
                "nodes": [
                    {
                        "id": "step1",
                        "type": "SCRIPT_NODE",
                        "position": {"x": 0, "y": 0},
                        "data": {"script_version_id": str(wr_ver.id)},
                    }
                ],
                "edges": [],
            },
        )
        draft_wf = WorkflowTemplate(
            name="v2b-draft-wf",
            description="Draft workflow",
            version="v1.0.0",
            status=WorkflowStatus.DRAFT.value,
            dag_definition={
                "nodes": [
                    {
                        "id": "step1",
                        "type": "SCRIPT_NODE",
                        "position": {"x": 0, "y": 0},
                        "data": {"script_version_id": str(ro_ver.id)},
                    }
                ],
                "edges": [],
            },
        )
        db.add_all([pub_wf, draft_wf])

        wh_cipher, wh_nonce = encrypt_secret("v2b-itsm-secret-2026")
        mock_conn = ITSMConnector(
            name="v2b-mock-itsm",
            connector_type=ITSMConnectorType.MOCK_ITSM.value,
            base_url="internal://mock-itsm",
            webhook_secret_ciphertext=wh_cipher,
            webhook_secret_nonce=wh_nonce,
            field_mapping=ITSM_PRESET_TEMPLATES[ITSMConnectorType.MOCK_ITSM.value],
            is_default=True,
            enabled=True,
        )
        db.add(mock_conn)

        now = datetime.now(timezone.utc)
        db.add(
            MockITSMTicket(
                ticket_no="CHG-V2B-001",
                ticket_type=ITSMTicketType.CHANGE.value,
                title="Approved PRD Change",
                status="SCHEDULED_FOR_IMPLEMENTATION",
                window_start=now - timedelta(hours=1),
                window_end=now + timedelta(hours=4),
                related_ci_ids=["ci-v2b-prd-01"],
                worklogs=[],
            )
        )

        await ensure_builtin_knowledge_base(db)
        await db.commit()
        return {
            "dev_host_id": str(dev_host.id),
            "prd_host_id": str(prd_host.id),
            "ro_ver_id": str(ro_ver.id),
            "pub_wf_id": str(pub_wf.id),
            "draft_wf_id": str(draft_wf.id),
            "mock_conn_id": str(mock_conn.id),
        }


@pytest.mark.asyncio
async def test_redline1_sftp_realpath_symlink_bypass_blocked(client, test_session_factory, monkeypatch):
    ids = await _seed_v2b_fixtures(test_session_factory)
    op_token = await _login(client, "operator", "Operator!2026")

    class FakeSFTP:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def realpath(self, path: str) -> str:
            # Simulate /tmp/innocent.log -> symlink pointing to /etc/shadow
            return "/etc/shadow"

        async def stat(self, path: str):
            raise AssertionError("stat() must NOT be reached when realpath points to /etc/shadow")

    class FakeConn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        def start_sftp_client(self):
            return FakeSFTP()

    monkeypatch.setattr("app.services.file_transfer_service.asyncssh.connect", lambda **kwargs: FakeConn())

    resp = await client.post(
        "/api/v1/file-transfers/fetch",
        json={"host_id": ids["dev_host_id"], "remote_path": "/tmp/innocent.log"},
        headers=_auth(op_token),
    )
    assert resp.status_code == 403, resp.text
    assert "软链接" in resp.text or "禁止" in resp.text

    adm_token = await _login(client, "admin", "Admin!2026")
    audits = (await client.get("/api/v1/audit/logs?action=FILE_FETCH_SENSITIVE_BLOCKED", headers=_auth(adm_token))).json()
    assert audits["total"] >= 1
    assert audits["items"][0]["detail"].get("resolved_real_path") == "/etc/shadow"


@pytest.mark.asyncio
async def test_redline3_rag_knowledge_upload_chunk_search_and_postmortem_review_gate(client, test_session_factory):
    await _seed_v2b_fixtures(test_session_factory)
    op_token = await _login(client, "operator", "Operator!2026")
    rev_token = await _login(client, "reviewer", "Reviewer!2026")

    bases = (await client.get("/api/v1/knowledge/bases", headers=_auth(op_token))).json()
    assert len(bases) >= 1
    kb_id = bases[0]["id"]
    assert bases[0]["published_doc_count"] == 5

    # Upload markdown doc -> PUBLISHED immediately
    md_bytes = "# Kubernetes CrashLoopBackOff 处置\n\n检查 OOMKilled 与探针配置，避免误重启。\n".encode("utf-8")
    up = await client.post(
        f"/api/v1/knowledge/bases/{kb_id}/documents/upload",
        files={"file": ("k8s_oom.md", io.BytesIO(md_bytes), "text/markdown")},
        headers=_auth(op_token),
    )
    assert up.status_code == 201, up.text
    assert up.json()["chunk_count"] >= 1

    # Search hits built-in Nginx SOP & uploaded K8S doc
    s1 = await client.post(
        "/api/v1/knowledge/search",
        json={"query": "Nginx 502 upstream timed out", "top_k": 3},
        headers=_auth(op_token),
    )
    assert s1.status_code == 200
    assert s1.json()["total_hits"] >= 1
    assert "Nginx" in s1.json()["items"][0]["doc_title"]

    # Postmortem feedback creates PENDING_REVIEW doc -> MUST NOT be recalled before review!
    unique_marker = "UNIQUE_ZETA_9981_CACHE_STAMPEDE"
    pm = await client.post(
        "/api/v1/knowledge/feedback/postmortem",
        json={
            "kb_id": kb_id,
            "title": f"复盘：{unique_marker}",
            "content": f"根因总结：{unique_marker} 导致 Redis 缓存击穿与连接打满，建议启用本地互斥锁。",
            "source_ref_id": "sess-001",
        },
        headers=_auth(op_token),
    )
    assert pm.status_code == 201, pm.text
    pm_id = pm.json()["id"]
    assert pm.json()["status"] == "PENDING_REVIEW"

    # Search before review -> 0 hits!
    s_before = await client.post(
        "/api/v1/knowledge/search",
        json={"query": unique_marker, "top_k": 5},
        headers=_auth(op_token),
    )
    assert s_before.status_code == 200
    assert s_before.json()["total_hits"] == 0

    # Reviewer publishes postmortem -> immediately recalled!
    pub = await client.post(
        f"/api/v1/knowledge/documents/{pm_id}/review",
        json={"decision": "publish"},
        headers=_auth(rev_token),
    )
    assert pub.status_code == 200
    assert pub.json()["status"] == "PUBLISHED"

    s_after = await client.post(
        "/api/v1/knowledge/search",
        json={"query": unique_marker, "top_k": 5},
        headers=_auth(op_token),
    )
    assert s_after.status_code == 200
    assert s_after.json()["total_hits"] >= 1
    assert unique_marker in s_after.json()["items"][0]["doc_title"]


@pytest.mark.asyncio
async def test_redline2_4_agents_studio_readonly_isolation_and_rag_citations(client, test_session_factory):
    ids = await _seed_v2b_fixtures(test_session_factory)
    adm_token = await _login(client, "admin", "Admin!2026")
    op_token = await _login(client, "operator", "Operator!2026")
    aud_token = await _login(client, "auditor", "Auditor!2026")

    agents = (await client.get("/api/v1/ai-agents", headers=_auth(op_token))).json()
    slugs = {a["slug"] for a in agents}
    assert {"incident-rca-expert", "os-troubleshooter", "db-middleware-expert", "compliance-auditor"} <= slugs

    os_agent = next(a for a in agents if a["slug"] == "os-troubleshooter")
    comp_agent = next(a for a in agents if a["slug"] == "compliance-auditor")

    # Only admin can create custom agents
    assert (
        await client.post(
            "/api/v1/ai-agents",
            json={
                "slug": "op-custom",
                "name": "OP",
                "system_prompt": "Test system prompt 12345",
            },
            headers=_auth(op_token),
        )
    ).status_code == 403

    custom = await client.post(
        "/api/v1/ai-agents",
        json={
            "slug": "custom-network-agent",
            "name": "网络排障专家",
            "system_prompt": "你是网络排障专家，仅调用只读工具分析链路故障。",
            "allowed_tool_categories": ["monitoring", "cmdb"],
            "allow_readonly_script_exec": False,
        },
        headers=_auth(adm_token),
    )
    assert custom.status_code == 201

    # Redline 2: auditor switching to os-troubleshooter MUST NOT see or execute readonly diagnostic script
    aud_tools = (
        await client.get(f"/api/v1/ai-copilot/readonly-tools?agent_id={os_agent['id']}", headers=_auth(aud_token))
    ).json()
    assert not any(t["tool_id"] == "platform.run_readonly_diagnostic_script" for t in aud_tools["tools"])

    # Direct dispatch check as auditor on os-troubleshooter -> 403
    from app.core.database import get_db
    from app.models import AIAgent, User
    from app.services.copilot_tools import readonly_dispatcher
    from sqlalchemy import select

    async with test_session_factory() as db:
        aud_user = (await db.execute(select(User).where(User.username == "auditor"))).scalar_one()
        op_user = (await db.execute(select(User).where(User.username == "operator"))).scalar_one()
        os_ag_obj = (await db.execute(select(AIAgent).where(AIAgent.slug == "os-troubleshooter"))).scalar_one()
        comp_ag_obj = (await db.execute(select(AIAgent).where(AIAgent.slug == "compliance-auditor"))).scalar_one()

        with pytest.raises(Exception) as exc_aud:
            await readonly_dispatcher.dispatch(
                db,
                tool_id="platform.run_readonly_diagnostic_script",
                arguments={"script_version_id": ids["ro_ver_id"], "host_ids": [ids["dev_host_id"]]},
                actor=aud_user,
                agent=os_ag_obj,
            )
        assert exc_aud.value.status_code == 403

        # Even operator cannot execute script inside compliance-auditor (allow_readonly_script_exec=False)
        with pytest.raises(Exception) as exc_comp:
            await readonly_dispatcher.dispatch(
                db,
                tool_id="platform.run_readonly_diagnostic_script",
                arguments={"script_version_id": ids["ro_ver_id"], "host_ids": [ids["dev_host_id"]]},
                actor=op_user,
                agent=comp_ag_obj,
            )
        assert exc_comp.value.status_code == 403

    # Copilot chat + SSE stream include kb_citations & event: citations
    sess = (
        await client.post(
            "/api/v1/ai-copilot/sessions",
            json={"title": "RCA RAG Test", "context_type": "general", "agent_id": os_agent["id"]},
            headers=_auth(op_token),
        )
    ).json()
    turn = await client.post(
        f"/api/v1/ai-copilot/sessions/{sess['id']}/messages",
        json={"content": "Linux /var/log 满盘如何应急清理？"},
        headers=_auth(op_token),
    )
    assert turn.status_code == 200
    cites = turn.json()["assistant_message"]["kb_citations"]
    assert len(cites) >= 1

    sse = await client.post(
        f"/api/v1/ai-copilot/sessions/{sess['id']}/messages/stream",
        json={"content": "Nginx 502 upstream timed out 排查规范"},
        headers=_auth(op_token),
    )
    assert sse.status_code == 200
    assert "event: citations" in sse.text


@pytest.mark.asyncio
async def test_redline4_chatops_encryption_masking_ssrf_and_events(client, test_session_factory):
    await _seed_v2b_fixtures(test_session_factory)
    adm_token = await _login(client, "admin", "Admin!2026")
    op_token = await _login(client, "operator", "Operator!2026")

    # 1. SSRF URLs blocked at creation
    for bad_url in ("http://127.0.0.1/hook", "http://169.254.169.254/latest/meta-data"):
        bad = await client.post(
            "/api/v1/notifications/channels",
            json={
                "name": f"bad-{uuid.uuid4().hex[:6]}",
                "channel_type": "feishu",
                "connection_mode": "live",
                "webhook_url": bad_url,
                "subscribed_events": ["ALERT_CRITICAL"],
            },
            headers=_auth(adm_token),
        )
        assert bad.status_code == 400

    # 2. Valid channel stores encrypted URL & returns masked **** URL only
    secret_hook = "https://open.feishu.cn/open-apis/bot/v2/hook/secret-token-xyz-999"
    ch_resp = await client.post(
        "/api/v1/notifications/channels",
        json={
            "name": "v2b-feishu-demo",
            "channel_type": "feishu",
            "connection_mode": "demo_mock",
            "webhook_url": secret_hook,
            "sign_secret": "feishu-sign-secret-abc",
            "subscribed_events": ["ALERT_CRITICAL", "INSPECTION_REPORT"],
        },
        headers=_auth(adm_token),
    )
    assert ch_resp.status_code == 201, ch_resp.text
    ch_data = ch_resp.json()
    assert "secret-token-xyz-999" not in json.dumps(ch_data)
    assert ch_data["webhook_url_masked"].endswith("/****")
    assert ch_data["has_sign_secret"] is True

    # 3. Send test card -> DEMO_SIMULATED log created
    test_resp = await client.post(f"/api/v1/notifications/channels/{ch_data['id']}/test", headers=_auth(op_token))
    assert test_resp.status_code == 200
    assert test_resp.json()["status"] == "DEMO_SIMULATED"

    logs = (await client.get("/api/v1/notifications/logs", headers=_auth(op_token))).json()
    assert len(logs) >= 1


@pytest.mark.asyncio
async def test_redline5_simple_trigger_and_bmc_helix_ivanti_protocols(client, test_session_factory, monkeypatch):
    ids = await _seed_v2b_fixtures(test_session_factory)
    op_token = await _login(client, "operator", "Operator!2026")

    async def fake_ssh_exec(self, target, cred, script, timeout_sec, stream_callback):
        return ExecutionResult(exit_code=0, stdout=f"{target.hostname}: OK", stderr="")

    monkeypatch.setattr("app.services.executor.ssh_executor.SSHExecutor.execute_script", fake_ssh_exec)

    # 1. Invalid token -> 401
    bad_tok = await client.post(
        f"/api/v1/integrations/itsm/{ids['mock_conn_id']}/simple-trigger",
        json={"ticket_no": "CHG-V2B-001", "workflow": "v2b-pub-change-wf", "hosts": "ci-v2b-prd-01"},
        headers={"X-ITSM-Token": "wrong-token"},
    )
    assert bad_tok.status_code == 401

    # 2. DRAFT workflow blocked -> 403 even with valid Bearer token
    draft_blk = await client.post(
        f"/api/v1/integrations/itsm/{ids['mock_conn_id']}/simple-trigger",
        json={"ticket_no": "CHG-V2B-001", "workflow": "v2b-draft-wf", "hosts": "target-dev-01"},
        headers={"Authorization": "Bearer v2b-itsm-secret-2026"},
    )
    assert draft_blk.status_code == 403

    # 3. PRD write without matching approved ticket -> 403
    prd_blk = await client.post(
        f"/api/v1/integrations/itsm/{ids['mock_conn_id']}/simple-trigger",
        json={"ticket_no": "CHG-UNKNOWN-999", "workflow": "v2b-pub-change-wf", "hosts": "ci-v2b-prd-01"},
        headers={"Authorization": "Bearer v2b-itsm-secret-2026"},
    )
    assert prd_blk.status_code == 403

    # 4. Valid flat simple-trigger with Bearer token, comma hosts & k=v params -> 202
    ok_trig = await client.post(
        f"/api/v1/integrations/itsm/{ids['mock_conn_id']}/simple-trigger",
        json={
            "ticket_no": "CHG-V2B-001",
            "workflow": "v2b-pub-change-wf",
            "hosts": "ci-v2b-prd-01,target-dev-01",
            "requester": "bmc-filter",
            "params": "NGINX_CONF=/etc/nginx/nginx.conf,API_SECRET=super_secret_123",
        },
        headers={"Authorization": "Bearer v2b-itsm-secret-2026"},
    )
    assert ok_trig.status_code == 202, ok_trig.text
    exec_id = ok_trig.json()["execution_id"]

    # Secret param sanitized in stored execution
    ex_det = (await client.get(f"/api/v1/executions/{exec_id}", headers=_auth(op_token))).json()
    assert ex_det["input_params"]["API_SECRET"] == "***REDACTED***"

    # 5. Test BMC Helix AR-JWT login + query + WorkLog auto-writeback AND Ivanti OData query + Journal writeback
    now = datetime.now(timezone.utc)
    http_calls: list[tuple[str, str, dict]] = []

    class FakeResp:
        def __init__(self, status_code: int, json_data=None, text: str = ""):
            self.status_code = status_code
            self._json = json_data
            self.text = text

        def json(self):
            return self._json

    class FakeHttpClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, **kwargs):
            http_calls.append(("POST", url, kwargs))
            if url.endswith("/api/jwt/login"):
                return FakeResp(200, text="ar-jwt-demo-token-777")
            return FakeResp(201, json_data={"ok": True})

        async def get(self, url: str, **kwargs):
            http_calls.append(("GET", url, kwargs))
            if "arsys" in url:
                return FakeResp(
                    200,
                    json_data={
                        "entries": [
                            {
                                "values": {
                                    "Infrastructure Change ID": "CHG000012345",
                                    "Change Request Status": "Scheduled",
                                    "Scheduled Start Date": (now - timedelta(hours=1)).isoformat(),
                                    "Scheduled End Date": (now + timedelta(hours=2)).isoformat(),
                                    "Associations": ["ci-v2b-prd-01"],
                                }
                            }
                        ]
                    },
                )
            return FakeResp(
                200,
                json_data={
                    "value": [
                        {
                            "ChangeNumber": "IVN-1001",
                            "Status": "Scheduled",
                            "ScheduledStartDate": (now - timedelta(hours=1)).isoformat(),
                            "ScheduledEndDate": (now + timedelta(hours=2)).isoformat(),
                            "LinkedCIIds": ["ci-v2b-prd-01"],
                        }
                    ]
                },
            )

    monkeypatch.setattr("app.services.itsm_adapter.create_safe_async_client", lambda timeout=10.0: FakeHttpClient())

    async with test_session_factory() as db:
        ac_bmc, an_bmc = encrypt_secret(json.dumps({"username": "aradmin", "password": "ArPassword!1"}))
        bmc_conn = ITSMConnector(
            name="v2b-bmc-helix",
            connector_type=ITSMConnectorType.BMC_HELIX.value,
            base_url="https://helix.corp.local/api/arsys/v1",
            auth_config_ciphertext=ac_bmc,
            auth_config_nonce=an_bmc,
            field_mapping=ITSM_PRESET_TEMPLATES[ITSMConnectorType.BMC_HELIX.value],
            enabled=True,
        )
        ac_ivn, an_ivn = encrypt_secret(json.dumps({"api_key": "ivn-key-999"}))
        ivn_conn = ITSMConnector(
            name="v2b-ivanti",
            connector_type=ITSMConnectorType.IVANTI.value,
            base_url="https://ivanti.corp.local",
            auth_config_ciphertext=ac_ivn,
            auth_config_nonce=an_ivn,
            field_mapping=ITSM_PRESET_TEMPLATES[ITSMConnectorType.IVANTI.value],
            enabled=True,
        )
        db.add_all([bmc_conn, ivn_conn])
        await db.flush()

        bmc_gate = await verify_change_gate(
            db, connector_id=bmc_conn.id, ticket_no="CHG000012345", target_ci_ids=["ci-v2b-prd-01"]
        )
        assert bmc_gate["passed"] is True

        ivn_gate = await verify_change_gate(
            db, connector_id=ivn_conn.id, ticket_no="IVN-1001", target_ci_ids=["ci-v2b-prd-01"]
        )
        assert ivn_gate["passed"] is True

        from app.models import JobExecution

        fake_exec = JobExecution(
            id=uuid.uuid4(),
            itsm_connector_id=bmc_conn.id,
            itsm_ticket_id="CHG000012345",
            status="SUCCESS",
        )
        assert await writeback_execution_worklog(db, execution=fake_exec, summary="OK", detail="Done") is True

        fake_exec_ivn = JobExecution(
            id=uuid.uuid4(),
            itsm_connector_id=ivn_conn.id,
            itsm_ticket_id="IVN-1001",
            status="SUCCESS",
        )
        assert await writeback_execution_worklog(db, execution=fake_exec_ivn, summary="OK", detail="Done") is True

    urls_called = [u for _, u, _ in http_calls]
    assert any(u.endswith("/api/jwt/login") for u in urls_called)
    assert any("CHG:Infrastructure Change" in u for u in urls_called)
    assert any("CHG:WorkLog" in u for u in urls_called)
    assert any("odata/businessobject/changes" in u for u in urls_called)
    assert any("journal__notess" in u for u in urls_called)
