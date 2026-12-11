import asyncio
import copy
import json
import logging
import secrets
import time
import uuid
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import flag_modified

from app.core.database import AsyncSessionLocal
from app.core.redis import get_redis
from app.core.security import decrypt_secret, encrypt_secret
from app.models.asset import EnvTag, Host, OsFamily
from app.models.execution import ExecutionHostTask, ExecutionStatus, JobExecution, TriggerSource
from app.models.script import ScriptStatus, ScriptVersion
from app.models.workflow import WorkflowStatus, WorkflowTemplate
from app.services.audit_service import record_audit
from app.services.chatops_service import notify_event_async
from app.services.dag_engine import (
    compute_canary_batches,
    evaluate_branch_condition,
    extract_outputs_from_stdout,
    resolve_template_value,
    validate_dag_definition,
)
from app.services.execution_guard import redact_secrets, render_script_with_params, scan_rendered_script
from app.services.executor import (
    LocalVaultProvider,
    LogChunk,
    RenderedScript,
    SSHExecutor,
    TargetHost,
    UserContext,
    WinRMExecutor,
)
from app.services.executor.local_vault import CredentialResolutionError
from app.services.itsm_adapter import writeback_execution_worklog
from app.services.mcp.registry import mcp_registry
from app.services.script_lifecycle import verify_version_integrity

logger = logging.getLogger("aiops.runner")

# Running asyncio tasks registry for live cancellation
_running_tasks: dict[str, asyncio.Task] = {}
# Local in-memory pub/sub fallback (ensures seamless streaming even in unit tests without Redis)
_local_subscribers: dict[str, set[asyncio.Queue]] = defaultdict(set)
# Local fallback ticket store when Redis is unreachable in tests
_local_ws_tickets: dict[str, tuple[float, dict[str, str]]] = {}
# Local encrypted raw-inputs store for paused DAG executions when Redis is unreachable
_local_raw_inputs: dict[str, tuple[float, str, str]] = {}
# Short circuit-breaker timestamp when Redis is temporarily unreachable
_redis_down_until: float = 0.0


def _channel_name(execution_id: str) -> str:
    return f"exec:events:{execution_id}"


async def store_execution_raw_inputs(execution_id: str, raw_inputs: dict[str, Any] | None) -> None:
    if not raw_inputs:
        return
    now = time.time()
    for k in [ek for ek, (exp, _, _) in _local_raw_inputs.items() if exp < now]:
        _local_raw_inputs.pop(k, None)
    cipher, nonce = encrypt_secret(json.dumps(raw_inputs, ensure_ascii=False))
    payload = json.dumps({"c": cipher, "n": nonce})
    try:
        r = get_redis()
        await r.setex(f"exec:raw_inputs:{execution_id}", 86400, payload)
    except Exception:
        _local_raw_inputs[execution_id] = (now + 86400, cipher, nonce)


async def load_execution_raw_inputs(execution_id: str) -> dict[str, Any] | None:
    cipher = nonce = None
    try:
        r = get_redis()
        raw = await r.get(f"exec:raw_inputs:{execution_id}")
        if raw:
            parsed = json.loads(raw)
            cipher, nonce = parsed.get("c"), parsed.get("n")
    except Exception:
        pass
    if not cipher or not nonce:
        item = _local_raw_inputs.get(execution_id)
        if item and item[0] >= time.time():
            cipher, nonce = item[1], item[2]
    if not cipher or not nonce:
        return None
    try:
        data = json.loads(decrypt_secret(cipher, nonce))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


async def clear_execution_raw_inputs(execution_id: str) -> None:
    _local_raw_inputs.pop(execution_id, None)
    try:
        r = get_redis()
        await r.delete(f"exec:raw_inputs:{execution_id}")
    except Exception:
        pass


async def issue_ws_ticket(execution_id: str, user_id: str) -> str:
    now = time.time()
    for k in [tk for tk, (exp, _) in _local_ws_tickets.items() if exp < now]:
        _local_ws_tickets.pop(k, None)
    ticket = secrets.token_urlsafe(32)
    payload = {"execution_id": execution_id, "user_id": user_id}
    try:
        r = get_redis()
        await r.setex(f"ws:ticket:{ticket}", 60, json.dumps(payload))
    except Exception:
        _local_ws_tickets[ticket] = (now + 60, payload)
    return ticket


async def consume_ws_ticket(ticket: str, expected_execution_id: str) -> dict[str, str] | None:
    if not ticket:
        return None
    raw: str | None = None
    try:
        r = get_redis()
        key = f"ws:ticket:{ticket}"
        if hasattr(r, "getdel"):
            raw = await r.getdel(key)
        else:
            raw = await r.get(key)
            if raw:
                await r.delete(key)
    except Exception:
        raw = None

    if not raw:
        item = _local_ws_tickets.pop(ticket, None)
        if item and item[0] >= time.time():
            raw = json.dumps(item[1])

    if not raw:
        return None
    try:
        data = json.loads(raw)
        if data.get("execution_id") != expected_execution_id:
            return None
        return data
    except Exception:
        return None


async def publish_execution_event(execution_id: str, event: dict[str, Any]) -> None:
    global _redis_down_until
    event.setdefault("ts", datetime.now(timezone.utc).isoformat())
    serialized = json.dumps(event, ensure_ascii=False)
    for q in list(_local_subscribers.get(execution_id, ())):
        try:
            q.put_nowait(serialized)
        except asyncio.QueueFull:
            pass
    if time.monotonic() < _redis_down_until:
        return
    try:
        r = get_redis()
        await asyncio.wait_for(r.publish(_channel_name(execution_id), serialized), timeout=1.0)
    except Exception:
        _redis_down_until = time.monotonic() + 15.0


def subscribe_local(execution_id: str) -> asyncio.Queue:
    q: asyncio.Queue = asyncio.Queue(maxsize=2000)
    _local_subscribers[execution_id].add(q)
    return q


def unsubscribe_local(execution_id: str, q: asyncio.Queue) -> None:
    subs = _local_subscribers.get(execution_id)
    if subs is not None:
        subs.discard(q)
        if not subs:
            _local_subscribers.pop(execution_id, None)


def register_running_task(execution_id: str, task: asyncio.Task) -> None:
    _running_tasks[execution_id] = task

    def _cleanup(_: asyncio.Task) -> None:
        _running_tasks.pop(execution_id, None)

    task.add_done_callback(_cleanup)


async def cancel_running_execution(execution_id: str) -> bool:
    task = _running_tasks.get(execution_id)
    if task is not None and not task.done():
        task.cancel()
        return True
    return False


async def _execute_host_task(
    *,
    session_factory: async_sessionmaker[AsyncSession],
    execution_id: uuid.UUID,
    task_id: uuid.UUID,
    rendered_script: RenderedScript,
    timeout_sec: int,
    secret_values: list[str],
    operator_ctx: UserContext,
) -> tuple[bool, int | None, str, dict[str, Any]]:
    exec_id_str = str(execution_id)
    async with session_factory() as db:
        host_task = (
            await db.execute(select(ExecutionHostTask).where(ExecutionHostTask.id == task_id))
        ).scalar_one()
        host = (await db.execute(select(Host).where(Host.id == host_task.host_id))).scalar_one()

        host_task.status = ExecutionStatus.RUNNING.value
        host_task.started_at = datetime.now(timezone.utc)
        await db.commit()

        target = TargetHost(
            host_id=str(host.id),
            ci_id=host.ci_id,
            hostname=host.hostname,
            ip=host.ip,
            port=host.port,
            os_family=host.os_family,
            env_tag=host.env_tag,
        )

        await publish_execution_event(
            exec_id_str,
            {
                "type": "host_status",
                "task_id": str(task_id),
                "node_id": host_task.node_id,
                "host_id": str(host.id),
                "hostname": host.hostname,
                "status": ExecutionStatus.RUNNING.value,
            },
        )

        if host.credential_id is None:
            err_msg = "主机未绑定登录凭证，无法执行脚本"
            host_task.status = ExecutionStatus.FAILED.value
            host_task.exit_code = -1
            host_task.error_message = err_msg
            host_task.stderr_log = err_msg
            host_task.finished_at = datetime.now(timezone.utc)
            await db.commit()
            await publish_execution_event(
                exec_id_str,
                {
                    "type": "log",
                    "task_id": str(task_id),
                    "node_id": host_task.node_id,
                    "host_id": str(host.id),
                    "hostname": host.hostname,
                    "stream": "stderr",
                    "line": err_msg,
                },
            )
            await publish_execution_event(
                exec_id_str,
                {
                    "type": "host_status",
                    "task_id": str(task_id),
                    "node_id": host_task.node_id,
                    "host_id": str(host.id),
                    "hostname": host.hostname,
                    "status": ExecutionStatus.FAILED.value,
                    "exit_code": -1,
                },
            )
            return False, -1, "", {}

        vault = LocalVaultProvider(db)
        try:
            resolved_cred = await vault.resolve(str(host.credential_id), target, operator_ctx)
        except CredentialResolutionError as exc:
            err_msg = str(exc)
            host_task.status = ExecutionStatus.FAILED.value
            host_task.exit_code = -1
            host_task.error_message = err_msg
            host_task.stderr_log = err_msg
            host_task.finished_at = datetime.now(timezone.utc)
            await db.commit()
            return False, -1, "", {}

    # Execute network I/O outside DB transaction
    executor = WinRMExecutor() if target.os_family == OsFamily.WINDOWS.value else SSHExecutor()

    async def _on_chunk(chunk: LogChunk) -> None:
        safe_line = redact_secrets(chunk.line, secret_values)
        await publish_execution_event(
            exec_id_str,
            {
                "type": "log",
                "task_id": str(task_id),
                "node_id": host_task.node_id,
                "host_id": str(target.host_id),
                "hostname": target.hostname,
                "stream": chunk.stream,
                "line": safe_line,
            },
        )

    try:
        res = await executor.execute_script(
            target=target,
            cred=resolved_cred,
            script=rendered_script,
            timeout_sec=timeout_sec,
            stream_callback=_on_chunk,
        )
        safe_stdout = redact_secrets(res.stdout, secret_values)
        safe_stderr = redact_secrets(res.stderr, secret_values)
        outputs = extract_outputs_from_stdout(safe_stdout)
        ok = res.exit_code == 0
        final_status = ExecutionStatus.SUCCESS.value if ok else ExecutionStatus.FAILED.value
        exit_code = res.exit_code
        err_msg = None if ok else f"脚本退出码为 {exit_code}"
    except asyncio.CancelledError:
        async with session_factory() as db:
            ht = (await db.execute(select(ExecutionHostTask).where(ExecutionHostTask.id == task_id))).scalar_one()
            ht.status = ExecutionStatus.CANCELLED.value
            ht.error_message = "作业已被人工取消"
            ht.finished_at = datetime.now(timezone.utc)
            await db.commit()
        await publish_execution_event(
            exec_id_str,
            {
                "type": "host_status",
                "task_id": str(task_id),
                "node_id": host_task.node_id,
                "host_id": str(target.host_id),
                "hostname": target.hostname,
                "status": ExecutionStatus.CANCELLED.value,
            },
        )
        raise
    except Exception as exc:
        safe_stdout = ""
        safe_stderr = redact_secrets(f"执行通道异常：{type(exc).__name__}", secret_values)
        outputs = {}
        ok = False
        final_status = ExecutionStatus.FAILED.value
        exit_code = -1
        err_msg = safe_stderr
        await _on_chunk(LogChunk(stream="stderr", line=safe_stderr))

    async with session_factory() as db:
        ht = (await db.execute(select(ExecutionHostTask).where(ExecutionHostTask.id == task_id))).scalar_one()
        ht.status = final_status
        ht.exit_code = exit_code
        ht.stdout_log = safe_stdout
        ht.stderr_log = safe_stderr
        ht.error_message = err_msg
        ht.outputs_json = outputs
        ht.finished_at = datetime.now(timezone.utc)
        await db.commit()

    await publish_execution_event(
        exec_id_str,
        {
            "type": "host_status",
            "task_id": str(task_id),
            "node_id": host_task.node_id,
            "host_id": str(target.host_id),
            "hostname": target.hostname,
            "status": final_status,
            "exit_code": exit_code,
        },
    )
    return ok, exit_code, safe_stdout, outputs


async def run_single_script_execution(
    *,
    execution_id: uuid.UUID,
    rendered_script: RenderedScript,
    secret_values: list[str],
    operator_ctx: UserContext,
    session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
) -> None:
    exec_id_str = str(execution_id)
    try:
        async with session_factory() as db:
            execution = (
                await db.execute(
                    select(JobExecution)
                    .options(selectinload(JobExecution.host_tasks))
                    .where(JobExecution.id == execution_id)
                )
            ).scalar_one()
            execution.status = ExecutionStatus.RUNNING.value
            execution.started_at = datetime.now(timezone.utc)
            timeout_sec = execution.timeout_sec
            task_ids = [t.id for t in execution.host_tasks]
            await db.commit()

        await publish_execution_event(
            exec_id_str,
            {"type": "execution_status", "status": ExecutionStatus.RUNNING.value},
        )

        sem = asyncio.Semaphore(10)

        async def _bounded(tid: uuid.UUID):
            async with sem:
                return await _execute_host_task(
                    session_factory=session_factory,
                    execution_id=execution_id,
                    task_id=tid,
                    rendered_script=rendered_script,
                    timeout_sec=timeout_sec,
                    secret_values=secret_values,
                    operator_ctx=operator_ctx,
                )

        outcomes = await asyncio.gather(*[_bounded(tid) for tid in task_ids])
        all_ok = len(outcomes) > 0 and all(item[0] for item in outcomes)
        final_status = ExecutionStatus.SUCCESS.value if all_ok else ExecutionStatus.FAILED.value

        async with session_factory() as db:
            execution = (
                await db.execute(
                    select(JobExecution)
                    .options(selectinload(JobExecution.host_tasks))
                    .where(JobExecution.id == execution_id)
                )
            ).scalar_one()
            execution.status = final_status
            execution.finished_at = datetime.now(timezone.utc)

            # Auto-bind non-production verification evidence when REVIEW_APPROVED script succeeds on non-PRD hosts
            # Hard-exclude dev_sandbox runs so draft fast-runs NEVER impersonate formal verification evidence
            if (
                all_ok
                and execution.script_version_id is not None
                and execution.trigger_source != TriggerSource.DEV_SANDBOX.value
            ):
                all_non_prd = all(t.host_env_tag != EnvTag.PRD.value and t.exit_code == 0 for t in execution.host_tasks)
                if all_non_prd:
                    ver = (
                        await db.execute(
                            select(ScriptVersion)
                            .options(selectinload(ScriptVersion.asset))
                            .where(ScriptVersion.id == execution.script_version_id)
                        )
                    ).scalar_one_or_none()
                    if ver is not None and ver.status == ScriptStatus.REVIEW_APPROVED.value:
                        ver.non_prod_evidence_run_id = execution.id
                        ver.status = ScriptStatus.NON_PROD_VERIFIED.value
                        await record_audit(
                            db,
                            actor_id=execution.started_by,
                            actor_name=operator_ctx.username,
                            action="SCRIPT_NON_PROD_VERIFIED",
                            resource_type="script_version",
                            resource_id=str(ver.id),
                            env_tag=execution.target_env,
                            risk_level="LOW",
                            detail={
                                "asset_name": ver.asset.name if ver.asset else "",
                                "version": ver.version,
                                "execution_id": str(execution.id),
                            },
                        )

            # Writeback to ITSM ticket / callback if linked
            host_summary = "; ".join(
                f"{t.host_hostname}({t.host_env_tag}): exit={t.exit_code} [{t.status}]"
                for t in execution.host_tasks
            )
            await writeback_execution_worklog(
                db,
                execution=execution,
                summary=f"单脚本作业执行结束：{final_status}",
                detail=f"Execution ID: {execution.id}\n目标主机结果：{host_summary}",
            )
            await db.commit()

        await publish_execution_event(
            exec_id_str,
            {"type": "execution_finished", "status": final_status},
        )
    except asyncio.CancelledError:
        async with session_factory() as db:
            execution = (await db.execute(select(JobExecution).where(JobExecution.id == execution_id))).scalar_one()
            execution.status = ExecutionStatus.CANCELLED.value
            execution.finished_at = datetime.now(timezone.utc)
            await db.commit()
        await publish_execution_event(
            exec_id_str,
            {"type": "execution_finished", "status": ExecutionStatus.CANCELLED.value},
        )
    except Exception as exc:
        logger.exception("Execution runner error for %s: %s", execution_id, type(exc).__name__)
        async with session_factory() as db:
            execution = (await db.execute(select(JobExecution).where(JobExecution.id == execution_id))).scalar_one()
            execution.status = ExecutionStatus.FAILED.value
            execution.finished_at = datetime.now(timezone.utc)
            await db.commit()
        await publish_execution_event(
            exec_id_str,
            {"type": "execution_finished", "status": ExecutionStatus.FAILED.value},
        )


async def run_workflow_dag_execution(
    *,
    execution_id: uuid.UUID,
    operator_ctx: UserContext,
    raw_inputs: dict[str, Any],
    override_host_ids: list[uuid.UUID] | None = None,
    session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal,
) -> None:
    """Execute or resume a DAG workflow with parallel layer execution, branches, and approval gates."""
    exec_id_str = str(execution_id)
    try:
        async with session_factory() as db:
            execution = (
                await db.execute(
                    select(JobExecution)
                    .options(selectinload(JobExecution.host_tasks))
                    .where(JobExecution.id == execution_id)
                )
            ).scalar_one()
            wf = (
                await db.execute(
                    select(WorkflowTemplate).where(WorkflowTemplate.id == execution.workflow_template_id)
                )
            ).scalar_one()
            dag_def = wf.dag_definition or {"nodes": [], "edges": []}
            nodes, edges, topo_order = validate_dag_definition(dag_def)

            if execution.started_at is None:
                execution.started_at = datetime.now(timezone.utc)
            execution.status = ExecutionStatus.RUNNING.value

            node_states: dict[str, Any] = copy.deepcopy(execution.node_states or {})
            meta: dict[str, Any] = dict(node_states.get("_meta") or {})
            if override_host_ids is not None:
                meta["override_host_ids"] = [str(h) for h in override_host_ids]
            effective_override_ids: list[uuid.UUID] | None = (
                [uuid.UUID(str(h)) for h in meta["override_host_ids"]]
                if meta.get("override_host_ids")
                else None
            )
            skipped_edges: set[tuple[str, str]] = {
                (str(pair[0]), str(pair[1]))
                for pair in (meta.get("skipped_edges") or [])
                if isinstance(pair, (list, tuple)) and len(pair) == 2
            }
            canary_nodes: dict[str, Any] = copy.deepcopy(meta.get("canary_nodes") or {})
            launcher_id = str(meta.get("launcher_id") if "launcher_id" in meta else (operator_ctx.user_id or ""))
            launcher_username = str(meta.get("launcher_username") or operator_ctx.username)
            launcher_role = str(meta.get("launcher_role") or operator_ctx.role)
            meta["skipped_edges"] = [list(pair) for pair in sorted(skipped_edges)]
            meta["canary_nodes"] = canary_nodes
            meta["launcher_id"] = launcher_id
            meta["launcher_username"] = launcher_username
            meta["launcher_role"] = launcher_role
            node_states["_meta"] = meta

            for n in nodes:
                nid = str(n["id"])
                if nid not in node_states:
                    node_states[nid] = {
                        "id": nid,
                        "type": n["type"],
                        "label": n.get("label") or n.get("data", {}).get("label") or nid,
                        "status": ExecutionStatus.PENDING.value,
                        "exit_code": None,
                        "outputs": {},
                    }
            execution.node_states = copy.deepcopy(node_states)
            flag_modified(execution, "node_states")
            timeout_sec = execution.timeout_sec
            confirm_high_risk = execution.confirm_high_risk
            await db.commit()

        await publish_execution_event(
            exec_id_str,
            {"type": "execution_status", "status": ExecutionStatus.RUNNING.value, "node_states": node_states},
        )

        node_map = {str(n["id"]): n for n in nodes}
        incoming_edges: dict[str, list[dict[str, Any]]] = defaultdict(list)
        outgoing_edges: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for e in edges:
            incoming_edges[str(e["target"])].append(e)
            outgoing_edges[str(e["source"])].append(e)

        context: dict[str, Any] = {"inputs": raw_inputs or {}, "steps": {}}
        for nid, st in node_states.items():
            if nid == "_meta" or not isinstance(st, dict):
                continue
            if st.get("status") in (ExecutionStatus.SUCCESS.value, ExecutionStatus.FAILED.value):
                context["steps"][nid] = {
                    "exit_code": st.get("exit_code"),
                    "stdout": st.get("stdout", ""),
                    "outputs": st.get("outputs") or {},
                }

        def _is_node_ready(nid: str) -> bool:
            if node_states[nid]["status"] != ExecutionStatus.PENDING.value:
                return False
            inc = incoming_edges.get(nid, [])
            if not inc:
                return True
            active_inc = [e for e in inc if (str(e["source"]), nid) not in skipped_edges]
            if not active_inc:
                return False
            return all(
                node_states[str(e["source"])]["status"] in (ExecutionStatus.SUCCESS.value, "SKIPPED")
                or (
                    node_states[str(e["source"])]["status"] == ExecutionStatus.FAILED.value
                    and (node_map[str(e["source"])].get("data") or {}).get("on_failure") == "CONTINUE"
                )
                for e in active_inc
            )

        def _should_skip_node(nid: str) -> bool:
            if node_states[nid]["status"] != ExecutionStatus.PENDING.value:
                return False
            inc = incoming_edges.get(nid, [])
            if not inc:
                return False
            # All incoming edges were pruned by branch or upstream SKIPPED
            all_inactive = all(
                (str(e["source"]), nid) in skipped_edges
                or node_states[str(e["source"])]["status"] == "SKIPPED"
                for e in inc
            )
            return all_inactive

        async def _persist_node_states(exec_status: str | None = None) -> None:
            node_states["_meta"] = {
                "override_host_ids": [str(h) for h in effective_override_ids] if effective_override_ids else [],
                "skipped_edges": [list(pair) for pair in sorted(skipped_edges)],
                "canary_nodes": copy.deepcopy(canary_nodes),
                "launcher_id": launcher_id,
                "launcher_username": launcher_username,
                "launcher_role": launcher_role,
            }
            async with session_factory() as db:
                ex = (await db.execute(select(JobExecution).where(JobExecution.id == execution_id))).scalar_one()
                ex.node_states = copy.deepcopy(node_states)
                flag_modified(ex, "node_states")
                if exec_status is not None:
                    ex.status = exec_status
                await db.commit()
            await publish_execution_event(
                exec_id_str,
                {
                    "type": "node_states",
                    "status": exec_status or ExecutionStatus.RUNNING.value,
                    "node_states": node_states,
                },
            )

        async def _run_mcp_action_node(nid: str, node: dict[str, Any]) -> str:
            data = node.get("data") or {}
            cid_raw = data.get("connector_id")
            tool_name = str(data.get("tool_name") or "").strip()
            if not cid_raw or not tool_name:
                node_states[nid]["status"] = ExecutionStatus.FAILED.value
                node_states[nid]["error"] = "MCP 节点未配置 connector_id 或 tool_name"
                return "FAILED"

            node_states[nid]["status"] = ExecutionStatus.RUNNING.value
            await _persist_node_states()

            resolved_args = resolve_template_value(data.get("args_binding") or {}, context)
            if not isinstance(resolved_args, dict):
                resolved_args = {}

            try:
                async with session_factory() as db:
                    res = await mcp_registry.invoke_tool(
                        db,
                        connector_id=uuid.UUID(str(cid_raw)),
                        tool_name=tool_name,
                        arguments=resolved_args,
                        actor_id=uuid.UUID(launcher_id) if launcher_id else None,
                        actor_name=launcher_username,
                        actor_role=launcher_role or "operator",
                        source="workflow_dag",
                    )
                result_payload = res.get("result") or {}
                node_states[nid]["status"] = ExecutionStatus.SUCCESS.value
                node_states[nid]["exit_code"] = 0
                node_states[nid]["tool_id"] = res.get("tool_id")
                node_states[nid]["permission_level"] = res.get("permission_level")
                node_states[nid]["outputs"] = result_payload
                node_states[nid]["stdout"] = json.dumps(result_payload, ensure_ascii=False)[:4000]
                context["steps"][nid] = {
                    "exit_code": 0,
                    "stdout": node_states[nid]["stdout"],
                    "outputs": result_payload,
                }
                return "SUCCESS"
            except Exception as exc:
                err_txt = getattr(exc, "detail", None) or f"MCP 工具调用失败（{type(exc).__name__}）"
                node_states[nid]["status"] = ExecutionStatus.FAILED.value
                node_states[nid]["exit_code"] = 1
                node_states[nid]["error"] = str(err_txt)[:500]
                context["steps"][nid] = {"exit_code": 1, "stdout": "", "outputs": {}}
                return "FAILED"

        async def _trigger_auto_rollback(
            *,
            nid: str,
            ver: ScriptVersion,
            executed_hosts: list[Host],
            raw_bindings: dict[str, Any],
        ) -> None:
            if not (ver.rollback_content or "").strip() or not executed_hosts:
                return
            rb_node_id = f"{nid[:52]}__rollback"
            rb_text, rb_sha, _, rb_secrets = render_script_with_params(
                content=ver.rollback_content,
                language=ver.asset.language,
                params_schema=ver.params_schema,
                raw_params=raw_bindings,
            )
            rb_scan = scan_rendered_script(rb_text, ver.asset.language)
            if rb_scan["has_block"] or (rb_scan["has_confirm"] and not confirm_high_risk):
                reason = (
                    "AUTO_ROLLBACK 回滚脚本渲染后命中 BLOCK 级高危命令，已熔断阻断"
                    if rb_scan["has_block"]
                    else "AUTO_ROLLBACK 回滚脚本渲染后命中 CONFIRM 级敏感命令且未授权高风险确认"
                )
                async with session_factory() as db:
                    for h in executed_hosts:
                        db.add(
                            ExecutionHostTask(
                                execution_id=execution_id,
                                node_id=rb_node_id,
                                host_id=h.id,
                                host_ci_id=h.ci_id,
                                host_hostname=h.hostname,
                                host_env_tag=h.env_tag,
                                rendered_script_sha256=rb_sha,
                                status=ExecutionStatus.BLOCKED.value,
                                error_message=reason,
                                finished_at=datetime.now(timezone.utc),
                            )
                        )
                    await record_audit(
                        db,
                        actor_id=uuid.UUID(operator_ctx.user_id) if operator_ctx.user_id else None,
                        actor_name=operator_ctx.username,
                        action="COMMAND_BLOCKED",
                        resource_type="job_execution",
                        resource_id=exec_id_str,
                        risk_level="CRITICAL",
                        detail={
                            "node_id": rb_node_id,
                            "phase": "auto_rollback",
                            "findings": rb_scan["findings"],
                        },
                    )
                    await db.commit()
                node_states[nid]["status"] = ExecutionStatus.BLOCKED.value
                node_states[nid]["error"] = reason
                node_states[nid]["rollback"] = {
                    "triggered": True,
                    "status": ExecutionStatus.BLOCKED.value,
                    "node_id": rb_node_id,
                    "host_count": len(executed_hosts),
                    "error": reason,
                }
                return

            async with session_factory() as db:
                rb_task_ids: list[uuid.UUID] = []
                for h in executed_hosts:
                    ht = ExecutionHostTask(
                        execution_id=execution_id,
                        node_id=rb_node_id,
                        host_id=h.id,
                        host_ci_id=h.ci_id,
                        host_hostname=h.hostname,
                        host_env_tag=h.env_tag,
                        rendered_script_sha256=rb_sha,
                        status=ExecutionStatus.PENDING.value,
                    )
                    db.add(ht)
                    await db.flush()
                    rb_task_ids.append(ht.id)
                await db.commit()

            rb_rendered = RenderedScript(language=ver.asset.language, content=rb_text, sha256=rb_sha)
            rb_sem = asyncio.Semaphore(10)

            async def _run_rb_one(tid: uuid.UUID):
                async with rb_sem:
                    return await _execute_host_task(
                        session_factory=session_factory,
                        execution_id=execution_id,
                        task_id=tid,
                        rendered_script=rb_rendered,
                        timeout_sec=timeout_sec,
                        secret_values=rb_secrets,
                        operator_ctx=operator_ctx,
                    )

            rb_outcomes = await asyncio.gather(*[_run_rb_one(tid) for tid in rb_task_ids])
            rb_ok = len(rb_outcomes) > 0 and all(o[0] for o in rb_outcomes)
            async with session_factory() as db:
                await record_audit(
                    db,
                    actor_id=uuid.UUID(operator_ctx.user_id) if operator_ctx.user_id else None,
                    actor_name=operator_ctx.username,
                    action="DAG_AUTO_ROLLBACK_EXECUTED",
                    resource_type="job_execution",
                    resource_id=exec_id_str,
                    risk_level="HIGH",
                    detail={
                        "node_id": nid,
                        "rollback_node_id": rb_node_id,
                        "host_count": len(executed_hosts),
                        "rollback_ok": rb_ok,
                    },
                )
                await db.commit()
            node_states[nid]["rollback"] = {
                "triggered": True,
                "status": ExecutionStatus.SUCCESS.value if rb_ok else ExecutionStatus.FAILED.value,
                "node_id": rb_node_id,
                "host_count": len(executed_hosts),
            }

        async def _run_script_node(nid: str, node: dict[str, Any]) -> str:
            data = node.get("data") or {}
            ver_id_raw = data.get("script_version_id")
            if not ver_id_raw:
                node_states[nid]["status"] = ExecutionStatus.FAILED.value
                node_states[nid]["error"] = "脚本节点未绑定 script_version_id"
                return "FAILED"

            node_states[nid]["status"] = ExecutionStatus.RUNNING.value
            await _persist_node_states()

            async with session_factory() as db:
                ver = (
                    await db.execute(
                        select(ScriptVersion)
                        .options(selectinload(ScriptVersion.asset))
                        .where(ScriptVersion.id == uuid.UUID(str(ver_id_raw)))
                    )
                ).scalar_one_or_none()
                if ver is None or ver.asset is None:
                    node_states[nid]["status"] = ExecutionStatus.FAILED.value
                    node_states[nid]["error"] = "绑定的脚本版本不存在"
                    return "FAILED"

                # Enforce SHA-256 content + rollback integrity before every DAG script node run
                try:
                    verify_version_integrity(ver)
                except Exception:
                    node_states[nid]["status"] = ExecutionStatus.BLOCKED.value
                    node_states[nid]["error"] = "脚本内容 SHA-256 完整性校验失败，疑似发生篡改，已阻断执行"
                    await record_audit(
                        db,
                        actor_id=uuid.UUID(operator_ctx.user_id) if operator_ctx.user_id else None,
                        actor_name=operator_ctx.username,
                        action="SCRIPT_INTEGRITY_FAILED",
                        resource_type="script_version",
                        resource_id=str(ver.id),
                        risk_level="CRITICAL",
                        detail={"execution_id": exec_id_str, "node_id": nid, "asset_name": ver.asset.name},
                    )
                    await db.commit()
                    return "BLOCKED"

                node_host_ids = list(dict.fromkeys(uuid.UUID(str(h)) for h in (data.get("host_ids") or [])))
                if not node_host_ids and effective_override_ids:
                    node_host_ids = list(dict.fromkeys(effective_override_ids))
                if not node_host_ids:
                    node_states[nid]["status"] = ExecutionStatus.FAILED.value
                    node_states[nid]["error"] = "脚本节点未指定目标主机"
                    return "FAILED"

                hosts = list((await db.execute(select(Host).where(Host.id.in_(node_host_ids)))).scalars().all())
                host_by_id = {str(h.id): h for h in hosts}
                ordered_hosts = [host_by_id[str(hid)] for hid in node_host_ids if str(hid) in host_by_id]

                raw_bindings = resolve_template_value(data.get("params_binding") or {}, context)
                rendered_text, rendered_sha, _, secret_vals = render_script_with_params(
                    content=ver.content,
                    language=ver.asset.language,
                    params_schema=ver.params_schema,
                    raw_params=raw_bindings,
                )
                post_scan = scan_rendered_script(rendered_text, ver.asset.language)
                if post_scan["has_block"]:
                    node_states[nid]["status"] = ExecutionStatus.BLOCKED.value
                    node_states[nid]["error"] = "渲染后命中 BLOCK 级高危命令，已熔断"
                    await record_audit(
                        db,
                        actor_id=uuid.UUID(operator_ctx.user_id) if operator_ctx.user_id else None,
                        actor_name=operator_ctx.username,
                        action="COMMAND_BLOCKED",
                        resource_type="job_execution",
                        resource_id=exec_id_str,
                        risk_level="CRITICAL",
                        detail={"node_id": nid, "findings": post_scan["findings"]},
                    )
                    await db.commit()
                    return "BLOCKED"
                if post_scan["has_confirm"] and not confirm_high_risk:
                    node_states[nid]["status"] = ExecutionStatus.BLOCKED.value
                    node_states[nid]["error"] = "渲染后命中 CONFIRM 级敏感命令且未开启高风险确认"
                    return "BLOCKED"

            rendered_obj = RenderedScript(
                language=ver.asset.language,
                content=rendered_text,
                sha256=rendered_sha,
            )

            batch_cfg = data.get("batch_strategy") if isinstance(data.get("batch_strategy"), dict) else None
            use_canary = bool(
                batch_cfg
                and batch_cfg.get("enabled", True)
                and isinstance(batch_cfg.get("batches"), list)
                and len(batch_cfg["batches"]) > 0
            )

            merged_outputs: dict[str, Any] = dict(node_states[nid].get("outputs") or {})
            merged_stdout_parts: list[str] = (
                [node_states[nid]["stdout"]] if node_states[nid].get("stdout") else []
            )
            last_exit = node_states[nid].get("exit_code")
            executed_host_ids: list[str] = []
            node_ok = True

            if use_canary:
                c_state = canary_nodes.get(nid)
                if c_state is None:
                    batches = compute_canary_batches(
                        [str(h.id) for h in ordered_hosts],
                        batch_cfg["batches"],
                    )
                    c_state = {
                        "batches": batches,
                        "current_batch_index": 0,
                        "completed_host_ids": [],
                        "executed_host_ids": [],
                        "pause_between_batches": bool(batch_cfg.get("pause_between_batches", True)),
                        "total_batches": len(batches),
                        "total_hosts": len(ordered_hosts),
                    }
                    canary_nodes[nid] = c_state

                executed_host_ids = list(c_state.get("executed_host_ids") or [])
                batches_list: list[list[str]] = c_state["batches"]
                total_batches = len(batches_list)

                while int(c_state.get("current_batch_index", 0)) < total_batches:
                    idx = int(c_state["current_batch_index"])
                    batch_id_strs = batches_list[idx]
                    batch_hosts = [host_by_id[hid] for hid in batch_id_strs if hid in host_by_id]

                    node_states[nid]["canary"] = {
                        "current_batch_index": idx,
                        "total_batches": total_batches,
                        "completed_count": len(c_state.get("completed_host_ids") or []),
                        "total_hosts": int(c_state.get("total_hosts") or len(ordered_hosts)),
                        "pause_between_batches": bool(c_state.get("pause_between_batches", True)),
                        "batch_sizes": [len(b) for b in batches_list],
                    }
                    await _persist_node_states()

                    async with session_factory() as db:
                        task_ids: list[uuid.UUID] = []
                        for h in batch_hosts:
                            ht = ExecutionHostTask(
                                execution_id=execution_id,
                                node_id=nid,
                                host_id=h.id,
                                host_ci_id=h.ci_id,
                                host_hostname=h.hostname,
                                host_env_tag=h.env_tag,
                                rendered_script_sha256=rendered_sha,
                                status=ExecutionStatus.PENDING.value,
                            )
                            db.add(ht)
                            await db.flush()
                            task_ids.append(ht.id)
                        await db.commit()

                    dag_sem = asyncio.Semaphore(10)

                    async def _run_batch_one(tid: uuid.UUID):
                        async with dag_sem:
                            return await _execute_host_task(
                                session_factory=session_factory,
                                execution_id=execution_id,
                                task_id=tid,
                                rendered_script=rendered_obj,
                                timeout_sec=timeout_sec,
                                secret_values=secret_vals,
                                operator_ctx=operator_ctx,
                            )

                    outcomes = await asyncio.gather(*[_run_batch_one(tid) for tid in task_ids])
                    for hid in batch_id_strs:
                        if hid not in executed_host_ids:
                            executed_host_ids.append(hid)
                    c_state["executed_host_ids"] = executed_host_ids

                    batch_ok = len(outcomes) > 0 and all(o[0] for o in outcomes)
                    for o in outcomes:
                        if o[2]:
                            merged_stdout_parts.append(o[2])
                        merged_outputs.update(o[3])
                    if outcomes:
                        last_exit = 0 if all(o[1] == 0 for o in outcomes) else next(o[1] for o in outcomes if o[1] != 0)

                    if not batch_ok:
                        node_ok = False
                        break

                    completed = list(c_state.get("completed_host_ids") or [])
                    for hid in batch_id_strs:
                        if hid not in completed:
                            completed.append(hid)
                    c_state["completed_host_ids"] = completed
                    node_states[nid]["canary"]["completed_count"] = len(completed)

                    if idx + 1 < total_batches:
                        if c_state.get("pause_between_batches", True):
                            combined_stdout = "\n".join(merged_stdout_parts)
                            node_states[nid]["status"] = ExecutionStatus.WAITING_APPROVAL.value
                            node_states[nid]["waiting_reason"] = "canary_gate"
                            node_states[nid]["exit_code"] = last_exit
                            node_states[nid]["stdout"] = combined_stdout[:4000]
                            node_states[nid]["outputs"] = merged_outputs
                            await _persist_node_states(exec_status=ExecutionStatus.WAITING_APPROVAL.value)
                            notify_event_async(
                                session_factory,
                                event_type="DAG_WAITING_APPROVAL",
                                title=f"编排 [{wf.name}] 灰度批次挂起等待审批",
                                lines=[
                                    f"执行 ID：{exec_id_str}",
                                    f"挂起节点：{node_states[nid].get('label') or nid} (Canary Gate)",
                                    f"目标环境：{execution.target_env}",
                                ],
                                link_path=f"/executions?executionId={exec_id_str}",
                                severity="WARNING",
                            )
                            return "PAUSED"
                        c_state["current_batch_index"] = idx + 1
                    else:
                        node_ok = True
                        break
            else:
                async with session_factory() as db:
                    task_ids = []
                    for h in ordered_hosts:
                        ht = ExecutionHostTask(
                            execution_id=execution_id,
                            node_id=nid,
                            host_id=h.id,
                            host_ci_id=h.ci_id,
                            host_hostname=h.hostname,
                            host_env_tag=h.env_tag,
                            rendered_script_sha256=rendered_sha,
                            status=ExecutionStatus.PENDING.value,
                        )
                        db.add(ht)
                        await db.flush()
                        task_ids.append(ht.id)
                    await db.commit()
                executed_host_ids = [str(h.id) for h in ordered_hosts]

                dag_sem = asyncio.Semaphore(10)

                async def _run_node_one(tid: uuid.UUID):
                    async with dag_sem:
                        return await _execute_host_task(
                            session_factory=session_factory,
                            execution_id=execution_id,
                            task_id=tid,
                            rendered_script=rendered_obj,
                            timeout_sec=timeout_sec,
                            secret_values=secret_vals,
                            operator_ctx=operator_ctx,
                        )

                outcomes = await asyncio.gather(*[_run_node_one(tid) for tid in task_ids])
                node_ok = len(outcomes) > 0 and all(o[0] for o in outcomes)
                for o in outcomes:
                    if o[2]:
                        merged_stdout_parts.append(o[2])
                    merged_outputs.update(o[3])
                if outcomes:
                    last_exit = 0 if all(o[1] == 0 for o in outcomes) else next(o[1] for o in outcomes if o[1] != 0)
                else:
                    last_exit = -1

            merged_stdout = "\n".join(merged_stdout_parts)
            node_states[nid]["status"] = ExecutionStatus.SUCCESS.value if node_ok else ExecutionStatus.FAILED.value
            node_states[nid]["waiting_reason"] = None
            node_states[nid]["exit_code"] = last_exit
            node_states[nid]["stdout"] = merged_stdout[:4000]
            node_states[nid]["outputs"] = merged_outputs
            context["steps"][nid] = {
                "exit_code": last_exit,
                "stdout": merged_stdout,
                "outputs": merged_outputs,
            }

            if not node_ok and data.get("on_failure") == "AUTO_ROLLBACK":
                executed_hosts = [host_by_id[hid] for hid in executed_host_ids if hid in host_by_id]
                await _trigger_auto_rollback(
                    nid=nid,
                    ver=ver,
                    executed_hosts=executed_hosts,
                    raw_bindings=raw_bindings,
                )
                if node_states[nid].get("status") == ExecutionStatus.BLOCKED.value:
                    return "BLOCKED"

            return "SUCCESS" if node_ok else "FAILED"

        # Main DAG scheduling loop
        aborted = False
        paused_for_approval = False

        while True:
            # Propagate skips
            progressed_skip = False
            for nid in topo_order:
                if _should_skip_node(nid):
                    node_states[nid]["status"] = "SKIPPED"
                    progressed_skip = True
            if progressed_skip:
                await _persist_node_states()

            ready_nodes = [nid for nid in topo_order if _is_node_ready(nid)]
            if not ready_nodes:
                break

            # Handle BRANCH_NODEs immediately
            branch_nodes = [nid for nid in ready_nodes if node_map[nid]["type"] == "BRANCH_NODE"]
            if branch_nodes:
                for nid in branch_nodes:
                    data = node_map[nid].get("data") or {}
                    cond_ok = evaluate_branch_condition(data, context)
                    node_states[nid]["status"] = ExecutionStatus.SUCCESS.value
                    node_states[nid]["outputs"] = {"branch_result": cond_ok}
                    for e in outgoing_edges.get(nid, []):
                        edge_label = str(e.get("label") or e.get("sourceHandle") or "").strip().lower()
                        if edge_label in ("true", "yes", "on_success") and not cond_ok:
                            skipped_edges.add((nid, str(e["target"])))
                        elif edge_label in ("false", "no", "on_failure") and cond_ok:
                            skipped_edges.add((nid, str(e["target"])))
                await _persist_node_states()
                continue

            # Handle APPROVAL_NODE suspension
            approval_nodes = [nid for nid in ready_nodes if node_map[nid]["type"] == "APPROVAL_NODE"]
            if approval_nodes:
                for nid in approval_nodes:
                    node_states[nid]["status"] = ExecutionStatus.WAITING_APPROVAL.value
                paused_for_approval = True
                await _persist_node_states(exec_status=ExecutionStatus.WAITING_APPROVAL.value)
                notify_event_async(
                    session_factory,
                    event_type="DAG_WAITING_APPROVAL",
                    title=f"编排 [{wf.name}] 等待人工变更确认",
                    lines=[
                        f"执行 ID：{exec_id_str}",
                        f"待审批节点：{', '.join(approval_nodes)}",
                        f"目标环境：{execution.target_env}",
                    ],
                    link_path=f"/executions?executionId={exec_id_str}",
                    severity="WARNING",
                )
                break

            # Run all ready SCRIPT_NODEs and MCP_ACTION_NODEs concurrently!
            script_nodes = [nid for nid in ready_nodes if node_map[nid]["type"] == "SCRIPT_NODE"]
            mcp_nodes = [nid for nid in ready_nodes if node_map[nid]["type"] == "MCP_ACTION_NODE"]

            coros = [_run_script_node(nid, node_map[nid]) for nid in script_nodes] + [
                _run_mcp_action_node(nid, node_map[nid]) for nid in mcp_nodes
            ]
            ordered_nids = [*script_nodes, *mcp_nodes]
            outcomes_list = await asyncio.gather(*coros)
            await _persist_node_states()

            for nid, outcome in zip(ordered_nids, outcomes_list, strict=True):
                if outcome == "PAUSED":
                    paused_for_approval = True
                elif outcome != "SUCCESS":
                    on_failure = (node_map[nid].get("data") or {}).get("on_failure", "ABORT")
                    if on_failure != "CONTINUE":
                        aborted = True
                        break
            if aborted or paused_for_approval:
                break

        if paused_for_approval:
            return

        # Determine final DAG execution status (exclude _meta key)
        real_node_states = {k: v for k, v in node_states.items() if k != "_meta" and isinstance(v, dict)}
        has_blocked = any(s.get("status") == ExecutionStatus.BLOCKED.value for s in real_node_states.values())
        has_failed = any(s.get("status") == ExecutionStatus.FAILED.value for s in real_node_states.values())
        final_status = (
            ExecutionStatus.BLOCKED.value
            if has_blocked
            else (ExecutionStatus.FAILED.value if (aborted or has_failed) else ExecutionStatus.SUCCESS.value)
        )

        node_states["_meta"] = {
            "override_host_ids": [str(h) for h in effective_override_ids] if effective_override_ids else [],
            "skipped_edges": [list(pair) for pair in sorted(skipped_edges)],
            "canary_nodes": copy.deepcopy(canary_nodes),
            "launcher_id": launcher_id,
            "launcher_username": launcher_username,
            "launcher_role": launcher_role,
        }

        async with session_factory() as db:
            execution = (
                await db.execute(
                    select(JobExecution)
                    .options(selectinload(JobExecution.host_tasks))
                    .where(JobExecution.id == execution_id)
                )
            ).scalar_one()
            execution.status = final_status
            execution.node_states = copy.deepcopy(node_states)
            flag_modified(execution, "node_states")
            execution.finished_at = datetime.now(timezone.utc)

            # Auto-mark DRAFT workflow as NON_PROD_VERIFIED ONLY if real non-PRD host or MCP task succeeded
            if final_status == ExecutionStatus.SUCCESS.value and execution.workflow_template_id:
                has_script_nodes = any(n["type"] == "SCRIPT_NODE" for n in nodes)
                has_mcp_nodes = any(n["type"] == "MCP_ACTION_NODE" for n in nodes)
                if has_script_nodes:
                    has_real_tasks = len(execution.host_tasks) > 0
                    all_non_prd_ok = has_real_tasks and all(
                        t.host_env_tag != EnvTag.PRD.value
                        and t.exit_code == 0
                        and t.status == ExecutionStatus.SUCCESS.value
                        for t in execution.host_tasks
                    )
                elif has_mcp_nodes:
                    all_non_prd_ok = execution.target_env != EnvTag.PRD.value and any(
                        st.get("type") == "MCP_ACTION_NODE" and st.get("status") == ExecutionStatus.SUCCESS.value
                        for st in real_node_states.values()
                    )
                else:
                    all_non_prd_ok = False
                if all_non_prd_ok:
                    wf_obj = (
                        await db.execute(
                            select(WorkflowTemplate).where(WorkflowTemplate.id == execution.workflow_template_id)
                        )
                    ).scalar_one_or_none()
                    if wf_obj is not None and wf_obj.status == WorkflowStatus.DRAFT.value:
                        wf_obj.status = WorkflowStatus.NON_PROD_VERIFIED.value
                        wf_obj.non_prod_evidence_run_id = execution.id

            node_summary = "; ".join(f"{nid}: {st.get('status')}" for nid, st in real_node_states.items())
            await writeback_execution_worklog(
                db,
                execution=execution,
                summary=f"DAG 编排作业执行结束：{final_status}",
                detail=f"Execution ID: {execution.id}\n节点状态：{node_summary}",
            )
            await db.commit()

        await publish_execution_event(
            exec_id_str,
            {"type": "execution_finished", "status": final_status, "node_states": node_states},
        )
        await clear_execution_raw_inputs(exec_id_str)
    except asyncio.CancelledError:
        async with session_factory() as db:
            ex = (await db.execute(select(JobExecution).where(JobExecution.id == execution_id))).scalar_one()
            ex.status = ExecutionStatus.CANCELLED.value
            ex.finished_at = datetime.now(timezone.utc)
            await db.commit()
        await clear_execution_raw_inputs(exec_id_str)
        await publish_execution_event(exec_id_str, {"type": "execution_finished", "status": ExecutionStatus.CANCELLED.value})
    except Exception as exc:
        logger.exception("DAG runner error for %s: %s", execution_id, type(exc).__name__)
        async with session_factory() as db:
            ex = (await db.execute(select(JobExecution).where(JobExecution.id == execution_id))).scalar_one()
            ex.status = ExecutionStatus.FAILED.value
            ex.finished_at = datetime.now(timezone.utc)
            await db.commit()
        await clear_execution_raw_inputs(exec_id_str)
        await publish_execution_event(exec_id_str, {"type": "execution_finished", "status": ExecutionStatus.FAILED.value})
