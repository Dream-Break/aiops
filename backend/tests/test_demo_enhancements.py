import base64
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.core.security import encrypt_secret
from app.models import AuthType, Credential, EnvTag, Host, HostStatus, OsFamily
from app.services import metric_sampler
from app.services.execution_guard import render_script_with_params
from app.services.executor.base import RenderedScript, ResolvedCredential, TargetHost
from app.services.executor.winrm_executor import WinRMExecutor


def test_powershell_param_block_and_python_future_import_header_placement():
    ps_script = (
        "# Header comment\n"
        "[CmdletBinding()]\n"
        "param(\n"
        "    [string]$Target = 'localhost'\n"
        ")\n"
        "Write-Output \"$env:TARGET_SVC -> $Target\"\n"
    )
    rendered_ps, _, sanitized_ps, _ = render_script_with_params(
        content=ps_script,
        language="powershell",
        params_schema={"parameters": [{"name": "TARGET_SVC", "type": "string", "required": True}]},
        raw_params={"TARGET_SVC": "nginx"},
    )
    assert sanitized_ps["TARGET_SVC"] == "nginx"
    lines_ps = rendered_ps.splitlines()
    param_end_idx = next(i for i, ln in enumerate(lines_ps) if ln.strip() == ")")
    env_idx = next(i for i, ln in enumerate(lines_ps) if ln.startswith("$env:TARGET_SVC ="))
    assert env_idx > param_end_idx

    py_script = (
        "#!/usr/bin/env python3\n"
        '"""Module doc"""\n'
        "from __future__ import annotations\n"
        "import os\n"
        "print(os.environ.get('ENV_MODE'))\n"
    )
    rendered_py, _, _, _ = render_script_with_params(
        content=py_script,
        language="python",
        params_schema={"parameters": [{"name": "ENV_MODE", "type": "string", "required": True}]},
        raw_params={"ENV_MODE": "dev"},
    )
    lines_py = rendered_py.splitlines()
    future_idx = next(i for i, ln in enumerate(lines_py) if ln.startswith("from __future__ import"))
    inject_idx = next(i for i, ln in enumerate(lines_py) if ln == "import os as _aiops_os")
    assert inject_idx > future_idx

    # Invalid schema parameter name rejected
    with pytest.raises(HTTPException) as exc:
        render_script_with_params(
            content="echo ok",
            language="bash",
            params_schema={"parameters": [{"name": "BAD;PARAM", "type": "string"}]},
            raw_params={},
        )
    assert exc.value.status_code == 400


@pytest.mark.asyncio
async def test_winrm_multiline_bat_and_python_execution(monkeypatch):
    calls: list[tuple[str, str]] = []

    class FakeSession:
        def __init__(self, endpoint, **kwargs):
            self.endpoint = endpoint

        def run_cmd(self, cmd):
            calls.append(("cmd", cmd))
            return SimpleNamespace(status_code=0, std_out=b"single-ok\n", std_err=b"")

        def run_ps(self, ps):
            calls.append(("ps", ps))
            return SimpleNamespace(status_code=0, std_out=b"multi-ok\n", std_err=b"")

    monkeypatch.setattr("app.services.executor.winrm_executor.winrm.Session", FakeSession)

    executor = WinRMExecutor()
    target = TargetHost(
        host_id="h1",
        ci_id="ci-win-1",
        hostname="win-01",
        ip="10.20.0.50",
        port=5985,
        os_family="windows",
        env_tag="DEV",
    )
    cred = ResolvedCredential(credential_id="c1", auth_type="password", username="Administrator", secret="WinPass!1")
    chunks: list[str] = []

    async def _cb(chunk):
        chunks.append(chunk.line)

    # Multi-line bat runs via temporary .cmd inside PowerShell wrapper
    bat_script = RenderedScript(language="bat", content="@echo off\r\nset A=1\r\necho %A%", sha256="x")
    res_bat = await executor.execute_script(target, cred, bat_script, 30, _cb)
    assert res_bat.exit_code == 0
    assert calls[-1][0] == "ps"
    assert "cmd.exe /c" in calls[-1][1]
    encoded_bat = base64.b64encode(bat_script.content.encode("utf-8")).decode("ascii")
    assert encoded_bat in calls[-1][1]

    # Python runs via python - inside PowerShell wrapper
    py_script = RenderedScript(language="python", content="print('win-py')", sha256="y")
    res_py = await executor.execute_script(target, cred, py_script, 30, _cb)
    assert res_py.exit_code == 0
    assert calls[-1][0] == "ps"
    assert "python -" in calls[-1][1]


@pytest.mark.asyncio
async def test_metric_sampler_auto_offline_recovery_and_net_rate(test_session_factory, monkeypatch):
    metric_sampler._consecutive_failures.clear()
    metric_sampler._prev_net_counters.clear()

    async with test_session_factory() as db:
        c, n = encrypt_secret("OpsDemo!2026")
        cred = Credential(name="ms-cred", auth_type=AuthType.PASSWORD.value, username="ops", secret_ciphertext=c, secret_nonce=n)
        db.add(cred)
        await db.flush()
        host = Host(
            ci_id="ci-ms-01",
            hostname="ms-host-01",
            ip="10.30.0.10",
            port=22,
            os_family=OsFamily.LINUX.value,
            env_tag=EnvTag.DEV.value,
            credential_id=cred.id,
            status=HostStatus.ONLINE.value,
        )
        db.add(host)
        await db.commit()
        hid = host.id

    def _fail_connect(**kwargs):
        raise OSError("Connection timed out")

    monkeypatch.setattr("app.services.metric_sampler.asyncssh.connect", _fail_connect)

    # 1st failure stays ONLINE; 2nd consecutive failure transitions to OFFLINE
    assert await metric_sampler.sample_single_host(test_session_factory, hid) is None
    async with test_session_factory() as db:
        assert (await db.execute(select(Host).where(Host.id == hid))).scalar_one().status == HostStatus.ONLINE.value

    assert await metric_sampler.sample_single_host(test_session_factory, hid) is None
    async with test_session_factory() as db:
        h_row = (await db.execute(select(Host).where(Host.id == hid))).scalar_one()
        assert h_row.status == HostStatus.OFFLINE.value
        assert "离线" in (h_row.last_check_message or "")

    # Recovery: 1st sample returns baseline 0.0 KB/s rate & transitions OFFLINE -> ONLINE; 2nd computes delta rate
    outputs = [
        "CPU=15.0 MEM=40.0 DISK=50.0 LOAD=0.50 NET=1000.0 2000.0\n",
        "CPU=20.0 MEM=42.0 DISK=50.0 LOAD=0.60 NET=1100.0 2200.0\n",
    ]
    mono_times = iter([100.0, 110.0])

    class FakeConn:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def run(self, cmd, check=False, timeout=6):
            return SimpleNamespace(stdout=outputs.pop(0))

    monkeypatch.setattr("app.services.metric_sampler.asyncssh.connect", lambda **kwargs: FakeConn())
    monkeypatch.setattr(metric_sampler, "time", SimpleNamespace(monotonic=lambda: next(mono_times)))

    s1 = await metric_sampler.sample_single_host(test_session_factory, hid)
    assert s1 is not None
    assert s1.net_rx_kb == 0.0
    assert s1.net_tx_kb == 0.0
    async with test_session_factory() as db:
        assert (await db.execute(select(Host).where(Host.id == hid))).scalar_one().status == HostStatus.ONLINE.value

    s2 = await metric_sampler.sample_single_host(test_session_factory, hid)
    assert s2 is not None
    assert s2.net_rx_kb == pytest.approx(10.0)  # (1100 - 1000) / 10s
    assert s2.net_tx_kb == pytest.approx(20.0)  # (2200 - 2000) / 10s


def test_linux_metric_sample_cmd_shell_quoting_valid():
    cmd = metric_sampler.LINUX_METRIC_SAMPLE_CMD
    assert "'''" not in cmd
    assert "export LC_ALL=C;" in cmd
    assert cmd.count("'") % 2 == 0


@pytest.mark.asyncio
async def test_health_exposes_demo_mode_flag(client):
    resp = await client.get("/api/v1/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["sprint"] == "V2.0-B"
    assert isinstance(data.get("demo_mode"), bool)


def test_copilot_openai_tools_unique_names_and_prefer_live_connector():
    from app.services.copilot_service import _build_openai_tool_bindings

    catalog_mixed = [
        {
            "tool_id": "prometheus.query_instant",
            "connector_id": "demo-conn",
            "connector_name": "demo-prometheus-k8s",
            "connection_mode": "demo_mock",
            "description": "demo",
            "input_schema": {"type": "object", "properties": {}},
        },
        {
            "tool_id": "prometheus.query_instant",
            "connector_id": "live-conn",
            "connector_name": "live-prometheus-131",
            "connection_mode": "live",
            "description": "live",
            "input_schema": {"type": "object", "properties": {}},
        },
    ]
    tools, bindings = _build_openai_tool_bindings(catalog_mixed)
    assert len(tools) == 1
    assert tools[0]["function"]["name"] == "prometheus__query_instant"
    assert bindings["prometheus__query_instant"]["connector_id"] == "live-conn"

    catalog_two_live = [
        {
            "tool_id": "prometheus.query_instant",
            "connector_id": "live-conn-1",
            "connector_name": "live-prom-1",
            "connection_mode": "live",
            "description": "live1",
            "input_schema": {"type": "object", "properties": {}},
        },
        {
            "tool_id": "prometheus.query_instant",
            "connector_id": "live-conn-2",
            "connector_name": "live-prom-2",
            "connection_mode": "live",
            "description": "live2",
            "input_schema": {"type": "object", "properties": {}},
        },
    ]
    tools2, bindings2 = _build_openai_tool_bindings(catalog_two_live)
    names2 = [t["function"]["name"] for t in tools2]
    assert len(names2) == 2
    assert len(set(names2)) == 2
    assert all(len(n) <= 64 for n in names2)
    assert {b["connector_id"] for b in bindings2.values()} == {"live-conn-1", "live-conn-2"}


@pytest.mark.asyncio
async def test_copilot_tool_loop_never_leaves_orphaned_tool_call_ids_and_strips_dsml(test_session_factory, monkeypatch):
    from app.core.security import hash_password
    from app.models.copilot import AIChatSession, ChatContextType
    from app.models.llm import LLMProvider
    from app.models.user import User, UserRole
    from app.services import copilot_service

    assert copilot_service._strip_dsml_artifacts("结论如下\n<｜DSML｜ calls><｜DSML｜ invoke/>") == "结论如下"

    async with test_session_factory() as db:
        user = User(username="dsml-admin", display_name="DSML Admin", password_hash=hash_password("Pass!1234"), role=UserRole.ADMIN.value)
        db.add(user)
        await db.flush()
        c, n = encrypt_secret("sk-fake-test")
        prov = LLMProvider(
            name="fake-deepseek",
            base_url="https://api.deepseek.com",
            model_name="deepseek-flash",
            api_key_ciphertext=c,
            api_key_nonce=n,
            is_default=True,
            enabled=True,
        )
        db.add(prov)
        sess = AIChatSession(title="orphan test", context_type=ChatContextType.GENERAL.value, user_id=user.id)
        db.add(sess)
        await db.commit()
        await db.refresh(user)
        await db.refresh(sess)

        captured_calls = []

        class _FakeCompletions:
            async def create(self, **kwargs):
                captured_calls.append(kwargs)
                if len(captured_calls) == 1:
                    tcalls = [
                        SimpleNamespace(id=f"call_{i}", function=SimpleNamespace(name="platform__search_hosts", arguments="{}"))
                        for i in range(8)
                    ]
                    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="", tool_calls=tcalls))])
                if kwargs.get("stream"):
                    async def _gen():
                        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="诊断总结完成"))])
                        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="\n<｜DSML｜ calls>"))])
                    return _gen()
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content="诊断总结完成\n<｜DSML｜ calls>", tool_calls=[]))])

        class _FakeOpenAI:
            def __init__(self, **kwargs):
                self.chat = SimpleNamespace(completions=_FakeCompletions())

            async def close(self):
                return None

        monkeypatch.setattr(copilot_service, "AsyncOpenAI", _FakeOpenAI)

        frames = []
        async for frame in copilot_service.stream_copilot_turn(
            db, session=sess, user_message="检查主机状态", actor=user
        ):
            frames.append(frame)

        assert len(captured_calls) == 2
        final_call = captured_calls[1]
        assert final_call.get("tool_choice") == "none"
        msgs = final_call["messages"]
        assistant_tc_ids = [
            tc["id"] for m in msgs if m.get("role") == "assistant" for tc in (m.get("tool_calls") or [])
        ]
        tool_reply_ids = [m["tool_call_id"] for m in msgs if m.get("role") == "tool"]
        assert len(assistant_tc_ids) == copilot_service.MAX_AGENT_STEPS
        assert assistant_tc_ids == tool_reply_ids
        assert any('event: done' in f and '"mode": "llm"' in f for f in frames)
        assert not any("DSML" in f for f in frames if "event: token" in f)
