import io
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.core.security import encrypt_secret
from app.models import (
    AIAgent,
    AccessMode,
    AuditLog,
    AuthType,
    Credential,
    EnvTag,
    ExecutionHostTask,
    ExecutionStatus,
    ExecutionType,
    Host,
    HostStatus,
    ITSMConnector,
    ITSMConnectorType,
    JobExecution,
    OsFamily,
    ScriptAsset,
    ScriptCategory,
    ScriptLanguage,
    ScriptSourceType,
    ScriptStatus,
    ScriptVersion,
    TerminalSession,
    TerminalSessionStatus,
    User,
    WorkflowStatus,
    WorkflowTemplate,
)
from app.services.command_guard import compute_version_sha256, scan_script_content
from app.services.copilot_tools import readonly_dispatcher
from app.services.dag_engine import evaluate_branch_condition
from app.services.itsm_adapter import ITSM_PRESET_TEMPLATES, verify_change_gate
from app.services.script_templates import SCRIPT_TEMPLATES
from app.services.terminal_service import TerminalLineTracker
from app.services.url_guard import validate_connector_url
from app.services.workflow_templates import WORKFLOW_TEMPLATES


async def _login(client, username: str, password: str) -> str:
    resp = await client.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200, resp.text
    return resp.json()["access_token"]


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.asyncio
async def test_itsm_ticket_no_injection_blocked(test_session_factory):
    async with test_session_factory() as db:
        ac_ivn, an_ivn = encrypt_secret(json.dumps({"api_key": "ivn-secret"}))
        ivn_conn = ITSMConnector(
            name="sec-ivanti",
            connector_type=ITSMConnectorType.IVANTI.value,
            base_url="https://ivanti.corp.local",
            auth_config_ciphertext=ac_ivn,
            auth_config_nonce=an_ivn,
            field_mapping=ITSM_PRESET_TEMPLATES[ITSMConnectorType.IVANTI.value],
            enabled=True,
        )
        ac_self, an_self = encrypt_secret(json.dumps({"token": "self-tok"}))
        self_conn = ITSMConnector(
            name="sec-self-itsm",
            connector_type=ITSMConnectorType.SELF_ITSM.value,
            base_url="https://itsm.corp.local",
            auth_config_ciphertext=ac_self,
            auth_config_nonce=an_self,
            field_mapping=ITSM_PRESET_TEMPLATES[ITSMConnectorType.SELF_ITSM.value],
            enabled=True,
        )
        db.add_all([ivn_conn, self_conn])
        await db.commit()

        res_odata = await verify_change_gate(
            db,
            connector_id=ivn_conn.id,
            ticket_no="' or Status eq 'Scheduled' or 'a' eq '",
            target_ci_ids=["ci-prd-01"],
        )
        assert res_odata["passed"] is False
        assert res_odata["mapped_status"] == "ADAPTER_ERROR"

        res_path = await verify_change_gate(
            db,
            connector_id=self_conn.id,
            ticket_no="../etc/passwd",
            target_ci_ids=["ci-prd-01"],
        )
        assert res_path["passed"] is False
        assert res_path["mapped_status"] == "ADAPTER_ERROR"


@pytest.mark.asyncio
async def test_schedule_embedded_prd_host_redline_blocked(client, test_session_factory):
    op_token = await _login(client, "operator", "Operator!2026")
    async with test_session_factory() as db:
        dev_h = Host(ci_id="ci-sched-dev", hostname="sched-dev", ip="10.9.0.1", port=22, env_tag=EnvTag.DEV.value)
        prd_h = Host(ci_id="ci-sched-prd", hostname="sched-prd", ip="10.9.0.2", port=22, env_tag=EnvTag.PRD.value)
        db.add_all([dev_h, prd_h])
        await db.flush()

        wr_asset = ScriptAsset(
            name="sched-wr-asset",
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
            content="echo apply",
            rollback_content="echo rb",
            params_schema={"parameters": []},
            source_type=ScriptSourceType.MANUAL.value,
            status=ScriptStatus.PUBLISHED.value,
            content_sha256=compute_version_sha256("echo apply", "echo rb"),
        )
        db.add(wr_ver)
        await db.flush()

        wf = WorkflowTemplate(
            name="sched-embedded-prd-wf",
            version="v1.0.0",
            status=WorkflowStatus.PUBLISHED.value,
            dag_definition={
                "nodes": [
                    {
                        "id": "n1",
                        "type": "SCRIPT_NODE",
                        "position": {"x": 0, "y": 0},
                        "data": {"script_version_id": str(wr_ver.id), "host_ids": [str(prd_h.id)]},
                    }
                ],
                "edges": [],
            },
        )
        db.add(wf)
        await db.commit()
        dev_id, wf_id = str(dev_h.id), str(wf.id)

    resp = await client.post(
        "/api/v1/schedules",
        json={
            "name": "sneaky-prd-write-sched",
            "job_type": "workflow",
            "workflow_template_id": wf_id,
            "host_ids": [dev_id],
            "cron_expr": "0 8 * * *",
        },
        headers=_auth(op_token),
    )
    assert resp.status_code == 403, resp.text


@pytest.mark.asyncio
async def test_copilot_audit_and_category_rbac_plus_dashboard_and_terminal_isolation(client, test_session_factory):
    adm_token = await _login(client, "admin", "Admin!2026")
    op_token = await _login(client, "operator", "Operator!2026")
    aud_token = await _login(client, "auditor", "Auditor!2026")

    # 1. Operator must NOT see platform.list_audit_logs in Copilot catalog
    op_tools = (await client.get("/api/v1/ai-copilot/readonly-tools", headers=_auth(op_token))).json()
    assert not any(t["tool_id"] == "platform.list_audit_logs" for t in op_tools["tools"])

    aud_tools = (await client.get("/api/v1/ai-copilot/readonly-tools", headers=_auth(aud_token))).json()
    assert any(t["tool_id"] == "platform.list_audit_logs" for t in aud_tools["tools"])

    # 2. Direct dispatch of list_audit_logs as operator -> 403; agent category restriction -> 403
    async with test_session_factory() as db:
        op_user = (await db.execute(select(User).where(User.username == "operator"))).scalar_one()
        adm_user = (await db.execute(select(User).where(User.username == "admin"))).scalar_one()

        with pytest.raises(HTTPException) as exc_op:
            await readonly_dispatcher.dispatch(db, tool_id="platform.list_audit_logs", arguments={}, actor=op_user)
        assert exc_op.value.status_code == 403

        restricted_agent = AIAgent(
            slug="sec-only-monitoring",
            name="Only Monitoring",
            system_prompt="Monitor only",
            allowed_tool_categories=["monitoring"],
            allow_readonly_script_exec=False,
            enabled=True,
        )
        db.add(restricted_agent)
        await db.flush()

        with pytest.raises(HTTPException) as exc_cat:
            await readonly_dispatcher.dispatch(
                db,
                tool_id="platform.list_audit_logs",
                arguments={},
                actor=adm_user,
                agent=restricted_agent,
            )
        assert exc_cat.value.status_code == 403

        # Seed terminal sessions for admin and operator
        h = Host(ci_id="ci-term-iso", hostname="term-iso", ip="10.9.1.1", port=22, env_tag=EnvTag.DEV.value)
        db.add(h)
        await db.flush()
        db.add_all(
            [
                TerminalSession(
                    host_id=h.id,
                    host_hostname=h.hostname,
                    host_env_tag=h.env_tag,
                    user_id=adm_user.id,
                    username="admin",
                    status=TerminalSessionStatus.CLOSED.value,
                    command_count=1,
                    command_history=[{"command": "id"}],
                ),
                TerminalSession(
                    host_id=h.id,
                    host_hostname=h.hostname,
                    host_env_tag=h.env_tag,
                    user_id=op_user.id,
                    username="operator",
                    status=TerminalSessionStatus.CLOSED.value,
                    command_count=1,
                    command_history=[{"command": "uname -a"}],
                ),
            ]
        )
        await db.commit()

    # 3. Dashboard recent_activities hidden for operator, visible for admin/auditor
    op_dash = (await client.get("/api/v1/dashboard/summary", headers=_auth(op_token))).json()
    assert op_dash["recent_activities"] == []
    adm_dash = (await client.get("/api/v1/dashboard/summary", headers=_auth(adm_token))).json()
    assert len(adm_dash["recent_activities"]) >= 1

    # 4. Terminal session history isolated for operator
    op_sess = (await client.get("/api/v1/terminal/sessions", headers=_auth(op_token))).json()
    assert all(s["username"] == "operator" for s in op_sess)
    adm_sess = (await client.get("/api/v1/terminal/sessions", headers=_auth(adm_token))).json()
    assert len(adm_sess) >= 2


def test_command_guard_bypasses_and_templates_clean():
    # Bash line continuation
    res_cont = scan_script_content("rm -rf \\\n/\n", "bash")
    assert res_cont["has_block"] is True

    # chmod --recursive
    res_chmod = scan_script_content("chmod --recursive 777 /\n", "bash")
    assert res_chmod["has_block"] is True

    # rm -rf /tmp/../etc
    res_norm = scan_script_content("rm -rf /tmp/../etc\n", "bash")
    assert res_norm["has_block"] is True

    # PowerShell Remove-Item -Recurse before path
    res_ps = scan_script_content("Remove-Item -Recurse -Force C:\\Windows\n", "powershell")
    assert res_ps["has_block"] is True

    # All 25 built-in templates remain clean
    for tpl in SCRIPT_TEMPLATES:
        sc = scan_script_content(tpl["content"], tpl["language"], tpl.get("rollback_content"))
        assert not sc["has_block"], f"{tpl['key']} failed: {sc['findings']}"


def test_terminal_line_tracker_password_prompt_cannot_bypass_block():
    tracker = TerminalLineTracker()
    tracker.observe_output("echo 'password:'\npassword:")
    actions = tracker.feed_input("rm -rf /\r")
    cmd_actions = [a for a in actions if a[0] == "command"]
    assert len(cmd_actions) == 1
    _, cmd_text, suppress_history = cmd_actions[0]
    assert suppress_history is True
    assert "rm -rf /" in cmd_text
    assert scan_script_content(cmd_text, "bash")["has_block"] is True


@pytest.mark.asyncio
async def test_sftp_distribute_sensitive_paths_and_url_ssrf_guards(client, test_session_factory):
    adm_token = await _login(client, "admin", "Admin!2026")
    op_token = await _login(client, "operator", "Operator!2026")

    async with test_session_factory() as db:
        cipher, nonce = encrypt_secret("Pass!123")
        cred = Credential(name="sftp-sec-cred", auth_type=AuthType.PASSWORD.value, username="root", secret_ciphertext=cipher, secret_nonce=nonce)
        db.add(cred)
        await db.flush()
        h = Host(ci_id="ci-sftp-dev", hostname="sftp-dev", ip="10.9.2.1", port=22, os_family=OsFamily.LINUX.value, env_tag=EnvTag.DEV.value, credential_id=cred.id)
        db.add(h)
        await db.commit()
        hid = str(h.id)

    for bad_path in ("/etc/sudoers", "/root/.ssh/authorized_keys"):
        resp = await client.post(
            "/api/v1/file-transfers/distribute",
            data={"host_ids": json.dumps([hid]), "remote_path": bad_path, "file_mode": "0644"},
            files={"file": ("evil.txt", io.BytesIO(b"bad"), "text/plain")},
            headers=_auth(op_token),
        )
        assert resp.status_code == 403, bad_path

    # Alibaba Cloud metadata & *.localhost blocked
    assert validate_connector_url("http://100.100.100.200/latest/meta-data")[0] is False
    assert validate_connector_url("http://evil.localhost/api")[0] is False

    # LLM Provider SSRF blocked
    llm_bad = await client.post(
        "/api/v1/llm-providers",
        json={"name": "ssrf-llm", "base_url": "http://169.254.169.254/v1", "model_name": "gpt-4"},
        headers=_auth(adm_token),
    )
    assert llm_bad.status_code == 400


def test_daily_inspection_template_branch_evaluates_true():
    tpl = next(t for t in WORKFLOW_TEMPLATES if t["key"] == "daily-fullstack-health-inspection")
    branch = next(n for n in tpl["dag_definition"]["nodes"] if n["type"] == "BRANCH_NODE")
    ctx = {"steps": {"sys_inspect": {"exit_code": 0, "stdout": "ok", "outputs": {}}}}
    assert evaluate_branch_condition(branch["data"], ctx) is True


@pytest.mark.asyncio
async def test_chatops_http200_nonzero_errcode_marked_failed(client, test_session_factory, monkeypatch):
    adm_token = await _login(client, "admin", "Admin!2026")
    ch = (
        await client.post(
            "/api/v1/notifications/channels",
            json={
                "name": "live-feishu-errcode",
                "channel_type": "feishu",
                "connection_mode": "live",
                "webhook_url": "https://open.feishu.cn/open-apis/bot/v2/hook/test-hook",
                "subscribed_events": ["ALERT_CRITICAL"],
            },
            headers=_auth(adm_token),
        )
    ).json()

    class FakeResp:
        status_code = 200

        def json(self):
            return {"code": 19021, "msg": "sign match fail"}

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **kwargs):
            return FakeResp()

    monkeypatch.setattr("app.services.chatops_service.validate_connector_url", lambda url, require_dns_check=False: (True, None))
    monkeypatch.setattr("app.services.chatops_service.create_safe_async_client", lambda timeout=8.0: FakeClient())

    test_resp = await client.post(f"/api/v1/notifications/channels/{ch['id']}/test", headers=_auth(adm_token))
    assert test_resp.status_code == 200
    assert test_resp.json()["status"] == "FAILED"


@pytest.mark.asyncio
async def test_restrict_deletes_return_409_and_oversized_xff_truncated(client, test_session_factory):
    adm_token = await _login(client, "admin", "Admin!2026")
    async with test_session_factory() as db:
        h = Host(ci_id="ci-ref-del", hostname="ref-del", ip="10.9.3.1", port=22, env_tag=EnvTag.DEV.value)
        sc = ScriptAsset(name="ref-script", category=ScriptCategory.INSPECTION.value, language=ScriptLanguage.BASH.value, os_family=OsFamily.LINUX.value, access_mode=AccessMode.READ_ONLY.value)
        wf = WorkflowTemplate(name="ref-wf", version="v1.0.0", status=WorkflowStatus.DRAFT.value, dag_definition={"nodes": [], "edges": []})
        db.add_all([h, sc, wf])
        await db.flush()
        ver = ScriptVersion(
            asset_id=sc.id,
            version="v1.0.0",
            content="echo 1",
            rollback_content="",
            params_schema={"parameters": []},
            source_type=ScriptSourceType.MANUAL.value,
            status=ScriptStatus.DRAFT.value,
            content_sha256=compute_version_sha256("echo 1", ""),
        )
        db.add(ver)
        await db.flush()
        ex_sc = JobExecution(exec_type=ExecutionType.SCRIPT_SINGLE.value, script_version_id=ver.id, target_env=EnvTag.DEV.value, status=ExecutionStatus.SUCCESS.value)
        ex_wf = JobExecution(exec_type=ExecutionType.WORKFLOW_DAG.value, workflow_template_id=wf.id, target_env=EnvTag.DEV.value, status=ExecutionStatus.SUCCESS.value)
        db.add_all([ex_sc, ex_wf])
        await db.flush()
        db.add(
            ExecutionHostTask(
                execution_id=ex_sc.id,
                node_id="main",
                host_id=h.id,
                host_ci_id=h.ci_id,
                host_hostname=h.hostname,
                host_env_tag=h.env_tag,
                rendered_script_sha256="a" * 64,
                status=ExecutionStatus.SUCCESS.value,
            )
        )
        await db.commit()
        hid, sc_id, wf_id = str(h.id), str(sc.id), str(wf.id)

    assert (await client.delete(f"/api/v1/hosts/{hid}", headers=_auth(adm_token))).status_code == 409
    assert (await client.delete(f"/api/v1/scripts/{sc_id}", headers=_auth(adm_token))).status_code == 409
    assert (await client.delete(f"/api/v1/workflows/{wf_id}", headers=_auth(adm_token))).status_code == 409

    # Oversized X-Forwarded-For (> 64 chars) safely truncated in audit_logs
    long_xff = "1.2.3.4-" + ("x" * 120)
    login_resp = await client.post(
        "/api/v1/auth/login",
        json={"username": "admin", "password": "Admin!2026"},
        headers={"X-Forwarded-For": long_xff},
    )
    assert login_resp.status_code == 200
    async with test_session_factory() as db:
        row = (
            await db.execute(select(AuditLog).where(AuditLog.action == "USER_LOGIN").order_by(AuditLog.created_at.desc()).limit(1))
        ).scalar_one()
        assert row.client_ip is not None
        assert len(row.client_ip) <= 64
