import asyncio
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from typing import Any

from openai import AsyncOpenAI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.models.agent import AIAgent
from app.models.asset import EnvTag, Host
from app.models.copilot import AIChatMessage, AIChatSession, ChatContextType, ChatMessageRole
from app.models.execution import JobExecution
from app.models.mcp import UnifiedAlert
from app.models.script import AccessMode, ScriptAsset, ScriptStatus, ScriptVersion
from app.models.user import User
from app.models.workflow import WorkflowStatus, WorkflowTemplate
from app.services.agent_service import ensure_builtin_agents
from app.services.ai_service import _extract_json_object, _get_active_provider, _resolve_provider_api_key
from app.services.audit_service import record_audit
from app.services.copilot_tools import MAX_AGENT_STEPS, readonly_dispatcher, sanitize_for_llm
from app.services.rag_service import retrieve_knowledge_chunks

logger = logging.getLogger("aiops.copilot")


async def build_context_snapshot(
    db: AsyncSession,
    *,
    context_type: str,
    context_id: str | None,
) -> dict[str, Any]:
    if not context_id or not context_id.strip():
        return {}
    cid = context_id.strip()
    try:
        obj_uuid = uuid.UUID(cid)
    except ValueError:
        return {"context_id": cid}

    if context_type == ChatContextType.ALERT.value:
        alert = (await db.execute(select(UnifiedAlert).where(UnifiedAlert.id == obj_uuid))).scalar_one_or_none()
        if alert is None:
            return {"context_id": cid}
        host_id = None
        if alert.host_ci_id or alert.hostname:
            h = (
                await db.execute(
                    select(Host).where(
                        (Host.ci_id == alert.host_ci_id) if alert.host_ci_id else (Host.hostname == alert.hostname)
                    ).limit(1)
                )
            ).scalar_one_or_none()
            if h is not None:
                host_id = str(h.id)
        return sanitize_for_llm(
            {
                "alert_id": str(alert.id),
                "title": alert.title,
                "severity": alert.severity,
                "status": alert.status,
                "source_type": alert.source_type,
                "hostname": alert.hostname,
                "host_ci_id": alert.host_ci_id,
                "matched_host_id": host_id,
                "env_tag": alert.env_tag,
                "metric_summary": alert.metric_summary or {},
                "fired_at": alert.fired_at.isoformat(),
            }
        )

    if context_type == ChatContextType.HOST.value:
        host = (await db.execute(select(Host).where(Host.id == obj_uuid))).scalar_one_or_none()
        if host is None:
            return {"context_id": cid}
        return sanitize_for_llm(
            {
                "host_id": str(host.id),
                "ci_id": host.ci_id,
                "hostname": host.hostname,
                "ip": host.ip,
                "os_family": host.os_family,
                "os_distro": host.os_distro,
                "env_tag": host.env_tag,
                "status": host.status,
                "tags": host.tags or {},
            }
        )

    if context_type == ChatContextType.EXECUTION.value:
        ex = (
            await db.execute(
                select(JobExecution).options(selectinload(JobExecution.host_tasks)).where(JobExecution.id == obj_uuid)
            )
        ).scalar_one_or_none()
        if ex is None:
            return {"context_id": cid}
        return sanitize_for_llm(
            {
                "execution_id": str(ex.id),
                "exec_type": ex.exec_type,
                "status": ex.status,
                "target_env": ex.target_env,
                "itsm_ticket_id": ex.itsm_ticket_id,
                "failed_tasks": [
                    {
                        "hostname": t.host_hostname,
                        "env_tag": t.host_env_tag,
                        "exit_code": t.exit_code,
                        "error": (t.error_message or t.stderr_log or "")[-400:],
                    }
                    for t in (ex.host_tasks or [])
                    if t.status in ("FAILED", "BLOCKED")
                ],
            }
        )

    return {"context_id": cid}


def _summarize_tool_output(tool_id: str, res_data: dict[str, Any]) -> str:
    if not isinstance(res_data, dict):
        return "已返回结构化数据"
    if tool_id == "platform.search_hosts":
        return f"查询到 {res_data.get('total', 0)} 台 CMDB 主机"
    if tool_id == "platform.list_unified_alerts":
        return f"查询到 {res_data.get('total', 0)} 条统一告警"
    if tool_id == "platform.list_published_scripts":
        return f"匹配到 {res_data.get('total', 0)} 个已定稿脚本"
    if tool_id == "platform.list_published_workflows":
        return f"匹配到 {res_data.get('total', 0)} 个已定稿编排"
    if tool_id == "platform.get_recent_executions":
        return f"查询到 {res_data.get('total', 0)} 条近期执行记录"
    if tool_id == "platform.list_audit_logs":
        return f"检索到 {res_data.get('total', 0)} 条合规审计记录"
    if "problems" in res_data:
        return f"Zabbix 返回 {len(res_data.get('problems') or [])} 条活跃问题"
    if "metrics" in res_data:
        m = res_data["metrics"]
        return f"CPU {m.get('cpu_usage_pct')}% / MEM {m.get('memory_usage_pct')}% / DISK {m.get('disk_usage_pct')}%"
    if "hits" in res_data:
        return f"ES 检索命中 {res_data.get('total', len(res_data.get('hits') or []))} 条日志"
    if "patterns" in res_data:
        return f"ES 聚类出 {len(res_data.get('patterns') or [])} 种高频错误模式"
    if "pipelines" in res_data:
        return f"GitLab 返回 {len(res_data.get('pipelines') or [])} 条近期流水线"
    if "jobs" in res_data:
        return f"Jenkins 返回 {len(res_data.get('jobs') or [])} 个发布 Job"
    if "alerts" in res_data:
        return f"Prometheus 返回 {len(res_data.get('alerts') or [])} 条告警"
    return "只读工具执行完成"


async def _build_dual_track_action_cards(
    db: AsyncSession,
    *,
    context_snapshot: dict[str, Any],
    user_message: str,
) -> list[dict[str, Any]]:
    cards: list[dict[str, Any]] = []
    combined_q = f"{user_message} {json.dumps(context_snapshot, ensure_ascii=False)}".lower()

    target_host_ids: list[str] = []
    target_env = str(context_snapshot.get("env_tag") or "").upper() or "DEV"
    target_host_id = context_snapshot.get("matched_host_id") or context_snapshot.get("host_id")
    if target_host_id:
        target_host_ids.append(str(target_host_id))
    elif context_snapshot.get("hostname"):
        h = (
            await db.execute(select(Host).where(Host.hostname == str(context_snapshot["hostname"])).limit(1))
        ).scalar_one_or_none()
        if h is not None:
            target_host_ids.append(str(h.id))
            target_env = h.env_tag

    # Track A: Recommend matching PUBLISHED workflow or script
    pub_wfs = list(
        (
            await db.execute(
                select(WorkflowTemplate)
                .where(WorkflowTemplate.status == WorkflowStatus.PUBLISHED.value)
                .order_by(WorkflowTemplate.published_at.desc())
                .limit(10)
            )
        )
        .scalars()
        .all()
    )
    if pub_wfs:
        chosen_wf = pub_wfs[0]
        for wf in pub_wfs:
            if any(k in (wf.name + " " + (wf.description or "")).lower() for k in ("nginx", "reload", "inspect", "change") if k in combined_q):
                chosen_wf = wf
                break
        cards.append(
            {
                "card_type": "RUN_PUBLISHED_WORKFLOW",
                "title": f"轨道 A 推荐：执行已定稿编排 [{chosen_wf.name}]",
                "reason": chosen_wf.description or "已通过非生产实测与定稿冻结，可点击进入编排执行确认（PRD 写操作自动触发 ITSM 变更窗口门禁）。",
                "workflow_id": str(chosen_wf.id),
                "workflow_name": chosen_wf.name,
                "target_host_ids": target_host_ids,
                "target_env": target_env,
                "requires_change_gate": target_env == EnvTag.PRD.value,
            }
        )
    else:
        pub_scripts = list(
            (
                await db.execute(
                    select(ScriptVersion)
                    .join(ScriptAsset, ScriptVersion.asset_id == ScriptAsset.id)
                    .options(selectinload(ScriptVersion.asset))
                    .where(ScriptVersion.status == ScriptStatus.PUBLISHED.value)
                    .order_by(ScriptVersion.published_at.desc())
                    .limit(10)
                )
            )
            .scalars()
            .all()
        )
        if pub_scripts:
            chosen_sv = pub_scripts[0]
            for sv in pub_scripts:
                if sv.asset and any(k in sv.asset.name.lower() for k in ("nginx", "inspect", "disk", "health") if k in combined_q):
                    chosen_sv = sv
                    break
            am = chosen_sv.asset.access_mode if chosen_sv.asset else AccessMode.READ_ONLY.value
            cards.append(
                {
                    "card_type": "RUN_PUBLISHED_SCRIPT",
                    "title": f"轨道 A 推荐：执行已定稿作业 [{chosen_sv.asset.name if chosen_sv.asset else chosen_sv.version}]",
                    "reason": (chosen_sv.asset.description if chosen_sv.asset else None) or "已定稿脚本版本，点击进入受控执行抽屉确认下发。",
                    "asset_id": str(chosen_sv.asset_id),
                    "version_id": str(chosen_sv.id),
                    "script_name": chosen_sv.asset.name if chosen_sv.asset else "",
                    "version": chosen_sv.version,
                    "access_mode": am,
                    "target_host_ids": target_host_ids,
                    "target_env": target_env,
                    "requires_change_gate": target_env == EnvTag.PRD.value and am == AccessMode.WRITE_CHANGE.value,
                }
            )

    # Track B: Always provide safe Draft Script creation path for custom remediation
    if any(k in combined_q for k in ("5xx", "nginx", "磁盘", "disk", "日志", "log", "修复", "清理", "内存", "告警", "故障", "timeout")):
        if "磁盘" in combined_q or "disk" in combined_q or "/var/log" in combined_q:
            req_text = "安全检查并清理 /var/log 下超过 14 天的过期归档日志（默认 DRY_RUN=true 演练，严禁误删活跃日志）"
        elif "nginx" in combined_q or "5xx" in combined_q or "upstream" in combined_q:
            req_text = "采集 Nginx 上游错误状态、校验配置语法并在备份后平滑重载 Nginx 服务"
        else:
            req_text = f"针对当前排障现象生成带预检与回滚的受控运维脚本：{user_message[:120]}"

        cards.append(
            {
                "card_type": "CREATE_SCRIPT_DRAFT",
                "title": "轨道 B 建议：生成新处置脚本草稿（须审计+非生产实测）",
                "reason": "任何新增或定制修复命令严禁由 AI 直接下发生产；点击将跳转脚本工作台生成 DRAFT 草稿，依次完成 AI 风险审计、人工评审与非生产靶机实测。",
                "draft_payload": {
                    "requirement": req_text,
                    "host_id": target_host_id,
                    "language": "bash",
                    "access_mode": "write_change",
                },
            }
        )

    return cards


def _build_openai_tool_bindings(
    catalog: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    """Deduplicate multi-connector tools (preferring live over demo_mock) and keep names <= 64 chars."""
    live_tool_ids = {
        str(it["tool_id"])
        for it in catalog
        if str(it.get("connection_mode") or "").lower() == "live"
    }
    ordered = sorted(
        catalog,
        key=lambda it: 0 if str(it.get("connection_mode") or "").lower() == "live" else 1,
    )
    tools_out: list[dict[str, Any]] = []
    fn_to_tool: dict[str, dict[str, Any]] = {}
    for item in ordered:
        tid = str(item["tool_id"])
        mode_str = str(item.get("connection_mode") or "").lower()
        if mode_str == "demo_mock" and tid in live_tool_ids:
            continue
        # OpenAI function names only allow [a-zA-Z0-9_-] and max 64 chars
        base_fn = re.sub(r"[^a-zA-Z0-9_-]", "__", tid)[:64]
        fn_name = base_fn
        idx = 2
        while fn_name in fn_to_tool:
            fn_name = f"{base_fn[:58]}__{idx}"
            idx += 1
        fn_to_tool[fn_name] = item
        tools_out.append(
            {
                "type": "function",
                "function": {
                    "name": fn_name,
                    "description": f"[{item.get('connector_name', '')}] {item.get('description', '')}"[:500],
                    "parameters": item.get("input_schema") or {"type": "object", "properties": {}},
                },
            }
        )
    return tools_out, fn_to_tool


_DSML_RE = re.compile(r"<[|｜]+DSML[|｜]+[\s\S]*$")
_CLOSING_SUMMARY_PROMPT = (
    "只读工具信息采集已全部结束。请勿再发起任何工具调用，严禁输出任何 XML/DSML 调用标签；"
    "请立即基于上述已获取的真实工具证据和企业知识库 SOP，输出完整清晰的中文 Markdown 根因诊断报告与安全处置建议。"
)


def _strip_dsml_artifacts(text: str) -> str:
    return _DSML_RE.sub("", text or "").strip()


def _to_openai_tools(catalog: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return _build_openai_tool_bindings(catalog)[0]


async def _resolve_session_agent(db: AsyncSession, session: AIChatSession) -> AIAgent | None:
    agents = await ensure_builtin_agents(db)
    if session.agent_id is not None:
        matched = next((a for a in agents if a.id == session.agent_id and a.enabled), None)
        if matched is not None:
            return matched
    return next((a for a in agents if a.slug == "incident-rca-expert"), agents[0] if agents else None)


async def _retrieve_agent_kb_citations(
    db: AsyncSession,
    *,
    agent: AIAgent | None,
    query: str,
    context_snapshot: dict[str, Any],
) -> list[dict[str, Any]]:
    ctx_hint = str(context_snapshot.get("title") or context_snapshot.get("hostname") or "").strip()
    combined_query = f"{query} {ctx_hint}".strip()
    kb_ids = list(agent.bound_kb_ids or []) if agent else None
    _, hits = await retrieve_knowledge_chunks(
        db,
        query=combined_query,
        kb_ids=kb_ids if kb_ids else None,
        top_k=3,
    )
    return [
        {
            "doc_id": h["doc_id"],
            "doc_title": h["doc_title"],
            "kb_name": h["kb_name"],
            "score": h["score"],
            "excerpt": h["excerpt"],
        }
        for h in hits
    ]


async def _run_offline_real_tools(
    db: AsyncSession,
    *,
    session: AIChatSession,
    user_message: str,
    actor: User,
    catalog: list[dict[str, Any]],
    client_ip: str | None,
    agent: AIAgent | None = None,
    kb_citations: list[dict[str, Any]] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    available_ids = {t["tool_id"] for t in catalog}
    traces: list[dict[str, Any]] = []
    evidence: dict[str, Any] = {}

    snap = session.context_snapshot or {}
    q_lower = user_message.lower()
    target_hostname = str(snap.get("hostname") or "").strip()

    async def _call(tool_id: str, arguments: dict[str, Any]) -> None:
        if len(traces) >= MAX_AGENT_STEPS or tool_id not in available_ids:
            return
        try:
            res = await readonly_dispatcher.dispatch(
                db,
                tool_id=tool_id,
                arguments=arguments,
                actor=actor,
                client_ip=client_ip,
                agent=agent,
            )
            data = res.get("result") or {}
            evidence[tool_id] = data
            traces.append(
                {
                    "tool_id": res["tool_id"],
                    "connector_name": res.get("connector_name"),
                    "arguments": sanitize_for_llm(arguments),
                    "ok": True,
                    "duration_ms": res["duration_ms"],
                    "summary": _summarize_tool_output(tool_id, data),
                }
            )
        except Exception as exc:
            traces.append(
                {
                    "tool_id": tool_id,
                    "arguments": sanitize_for_llm(arguments),
                    "ok": False,
                    "duration_ms": 1,
                    "summary": f"只读工具调用受阻或失败（{getattr(exc, 'detail', type(exc).__name__)}）",
                }
            )

    # Step 1: Always inspect platform alerts & hosts for grounded context
    await _call(
        "platform.list_unified_alerts",
        {"hostname": target_hostname} if target_hostname else {"limit": 10},
    )
    await _call(
        "platform.search_hosts",
        {"keyword": target_hostname} if target_hostname else {"limit": 10},
    )

    # Step 2: Cross-query Zabbix metrics / problems
    if "zabbix.list_active_problems" in available_ids:
        await _call("zabbix.list_active_problems", {"hostname": target_hostname} if target_hostname else {})
    if "zabbix.get_host_metrics" in available_ids and (
        target_hostname or any(k in q_lower for k in ("cpu", "内存", "磁盘", "指标", "告警", "prd", "监控"))
    ):
        await _call("zabbix.get_host_metrics", {"hostname": target_hostname or "target-prd-01"})

    # Step 3: Query ELK logs / error patterns
    if "elasticsearch.search_logs" in available_ids and (
        session.context_type == ChatContextType.ALERT.value
        or any(k in q_lower for k in ("日志", "报错", "5xx", "nginx", "upstream", "timeout", "error", "排查", "根因", "磁盘"))
    ):
        kw = "nginx" if "nginx" in q_lower else ("upstream" if "5xx" in q_lower else "")
        await _call(
            "elasticsearch.search_logs",
            {"keyword": kw, "hostname": target_hostname, "level": "ERROR", "size": 10},
        )
    if "elasticsearch.aggregate_error_patterns" in available_ids and len(traces) < MAX_AGENT_STEPS:
        await _call("elasticsearch.aggregate_error_patterns", {"minutes": 60})

    # Step 4: Query GitLab pipelines for recent change correlation
    if "gitlab.list_recent_pipelines" in available_ids and len(traces) < MAX_AGENT_STEPS:
        await _call("gitlab.list_recent_pipelines", {"limit": 5})

    # Step 5: Audit logs for compliance-auditor
    if "platform.list_audit_logs" in available_ids and len(traces) < MAX_AGENT_STEPS:
        await _call("platform.list_audit_logs", {"limit": 10})

    # Build grounded Chinese Markdown report directly from collected real evidence
    alerts = (evidence.get("platform.list_unified_alerts") or {}).get("alerts") or []
    hosts = (evidence.get("platform.search_hosts") or {}).get("hosts") or []
    zbx_metrics = (evidence.get("zabbix.get_host_metrics") or {}).get("metrics") or {}
    zbx_problems = (evidence.get("zabbix.list_active_problems") or {}).get("problems") or []
    es_hits = (evidence.get("elasticsearch.search_logs") or {}).get("hits") or []
    es_patterns = (evidence.get("elasticsearch.aggregate_error_patterns") or {}).get("patterns") or []
    gl_pipelines = (evidence.get("gitlab.list_recent_pipelines") or {}).get("pipelines") or []
    audit_logs = (evidence.get("platform.list_audit_logs") or {}).get("audit_logs") or []

    header_title = f"### {agent.name} · 只读诊断报告\n" if agent else "### 跨系统只读排障诊断报告\n"
    lines: list[str] = [header_title]
    if snap:
        lines.append(
            f"- **关联上下文**：`{session.context_type}` · {snap.get('title') or snap.get('hostname') or snap.get('execution_id') or ''}"
            + (f"（环境：`{snap.get('env_tag')}`）" if snap.get("env_tag") else "")
        )
    lines.append(f"- **已调用只读工具**：共执行 **{len(traces)}** 步跨系统只读核查（所有 `WRITE` 写工具已被物理屏蔽）。\n")

    lines.append("#### 1. 监控告警与资源水位核查")
    if alerts:
        top_alerts = alerts[:3]
        for a in top_alerts:
            lines.append(
                f"- `[{a.get('severity')}]` **{a.get('title')}**（主机：`{a.get('hostname') or '-'}` / 状态：`{a.get('status')}`）"
            )
    elif zbx_problems:
        for p in zbx_problems[:3]:
            lines.append(f"- Zabbix 活跃问题：`[{p.get('severity')}]` {p.get('title')}（{p.get('hostname')}）")
    else:
        lines.append("- 当前未检测到未恢复的活跃告警事件。")

    if zbx_metrics:
        lines.append(
            f"- 目标主机实时水位：CPU **{zbx_metrics.get('cpu_usage_pct', '-')}%**，"
            f"内存 **{zbx_metrics.get('memory_usage_pct', '-')}%**，"
            f"磁盘 **{zbx_metrics.get('disk_usage_pct', '-')}%**，"
            f"1 分钟负载 **{zbx_metrics.get('load_1m', '-')}**。"
        )
    if hosts:
        h0 = hosts[0]
        lines.append(
            f"- CMDB 资产归属：`{h0.get('hostname')}` (`{h0.get('ci_id')}`) · 环境 **{h0.get('env_tag')}** · OS `{h0.get('os_distro') or h0.get('os_family')}`。"
        )

    sec_idx = 2
    if es_hits or es_patterns:
        lines.append(f"\n#### {sec_idx}. ELK 错误日志与模式聚类")
        sec_idx += 1
        for hit in es_hits[:2]:
            lines.append(f"- `[{hit.get('level')}]` `{hit.get('service')}`: `{str(hit.get('message', ''))[:160]}`")
        for pat in es_patterns[:2]:
            lines.append(f"- 高频模式：**{pat.get('pattern')}**（服务 `{pat.get('service')}`，累计 {pat.get('count')} 次）")

    if gl_pipelines:
        lines.append(f"\n#### {sec_idx}. CI/CD 近期变更关联")
        sec_idx += 1
        for pl in gl_pipelines[:2]:
            lines.append(
                f"- GitLab `{pl.get('project')}` 分支 `{pl.get('ref')}` 流水线 `#{pl.get('id')}` 状态：**{pl.get('status')}**"
            )

    if audit_logs:
        lines.append(f"\n#### {sec_idx}. 安全审计与门禁拦截摘要")
        sec_idx += 1
        for al in audit_logs[:3]:
            lines.append(f"- `[{al.get('risk_level')}]` `{al.get('action')}`（操作人：`{al.get('actor_name')}`）")

    if kb_citations:
        lines.append(f"\n#### {sec_idx}. 企业知识库 SOP 匹配参考")
        sec_idx += 1
        for cite in kb_citations:
            lines.append(f"- 《{cite['doc_title']}》（相关度 `{cite['score']}`）：{cite['excerpt'][:140]}")

    lines.append(
        f"\n#### {sec_idx}. 安全处置建议（受控读写分离）\n"
        "- 如需执行配置重载、日志清理或流水线重跑等变更动作，请点击下方**安全行动卡片**，"
        "由人工核对参数并通过非生产实测或 **ITSM 变更窗口门禁** 放行。"
    )
    return "\n".join(lines), traces


async def run_copilot_turn(
    db: AsyncSession,
    *,
    session: AIChatSession,
    user_message: str,
    actor: User,
    client_ip: str | None = None,
) -> tuple[AIChatMessage, AIChatMessage]:
    clean_user_msg = user_message.strip()
    user_msg_obj = AIChatMessage(
        session_id=session.id,
        role=ChatMessageRole.USER.value,
        content=clean_user_msg,
        tool_calls=[],
        action_cards=[],
        mode="user",
        model_name="user",
    )
    db.add(user_msg_obj)
    await db.flush()

    active_agent = await _resolve_session_agent(db, session)
    catalog, _ = await readonly_dispatcher.list_readonly_tools(
        db, actor_role=actor.role, agent=active_agent
    )
    kb_citations = await _retrieve_agent_kb_citations(
        db,
        agent=active_agent,
        query=clean_user_msg,
        context_snapshot=session.context_snapshot or {},
    )
    provider = await _get_active_provider(db)

    mode = "mock"
    model_name = "builtin-copilot-v1"
    assistant_text = ""
    tool_traces: list[dict[str, Any]] = []
    llm_cards: list[dict[str, Any]] | None = None

    if provider is not None:
        openai_tools, fn_to_tool = _build_openai_tool_bindings(catalog)
        history_rows = list(
            (
                await db.execute(
                    select(AIChatMessage)
                    .where(AIChatMessage.session_id == session.id, AIChatMessage.id != user_msg_obj.id)
                    .order_by(AIChatMessage.created_at.desc())
                    .limit(8)
                )
            )
            .scalars()
            .all()
        )
        history_rows.reverse()

        agent_role_prompt = active_agent.system_prompt if active_agent else "你是全局排障副驾驶 (OpsPilot Copilot)。"
        sys_prompt = (
            f"{agent_role_prompt}\n"
            "安全铁律：\n"
            "1. 你当前仅被授予【只读查询与只读诊断】工具，绝不允许声称自己修改了生产系统或触发了写操作。\n"
            "2. 优先调用只读工具获取真实证据（告警、指标、日志、流水线、CMDB），禁止编造数据。\n"
            "3. 所有输出必须客观引用工具返回及企业知识库 SOP 证据，并在最终回答末尾给出中文排障结论与处置建议。\n"
            "4. 最终回复请返回 JSON 对象：{\"answer_markdown\": \"...\", \"needs_remediation\": true/false}，如无法输出 JSON 也可直接输出中文 Markdown。"
        )
        messages: list[dict[str, Any]] = [{"role": "system", "content": sys_prompt}]
        if kb_citations:
            rag_ctx = "\n".join(
                f"- 《{c['doc_title']}》({c['kb_name']}): {c['excerpt']}" for c in kb_citations
            )
            messages.append({"role": "system", "content": f"企业运维知识库参考切片（已审核发布）：\n{rag_ctx}"})
        if session.context_snapshot:
            messages.append(
                {
                    "role": "system",
                    "content": f"当前会话关联上下文（已脱敏）：{json.dumps(sanitize_for_llm(session.context_snapshot), ensure_ascii=False)}",
                }
            )
        for hm in history_rows:
            messages.append({"role": hm.role, "content": str(sanitize_for_llm(hm.content))[:1500]})
        messages.append({"role": "user", "content": str(sanitize_for_llm(clean_user_msg))})

        client = None
        try:
            client = AsyncOpenAI(
                base_url=provider.base_url.rstrip("/"),
                api_key=_resolve_provider_api_key(provider),
                timeout=float(settings.LLM_TIMEOUT_SEC),
                max_retries=1,
            )
            steps = 0
            final_raw = ""
            while steps < MAX_AGENT_STEPS:
                resp = await client.chat.completions.create(
                    model=provider.model_name,
                    messages=messages,
                    tools=openai_tools or None,
                    temperature=0.1,
                )
                choice_msg = resp.choices[0].message
                tcalls = getattr(choice_msg, "tool_calls", None) or []
                if not tcalls:
                    final_raw = choice_msg.content or ""
                    break

                tcalls = list(tcalls)[: max(1, MAX_AGENT_STEPS - steps)]
                messages.append(
                    {
                        "role": "assistant",
                        "content": choice_msg.content or "",
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                            }
                            for tc in tcalls
                        ],
                    }
                )
                for tc in tcalls:
                    steps += 1
                    meta = fn_to_tool.get(tc.function.name)
                    real_tool_id = meta["tool_id"] if meta else tc.function.name.replace("__", ".")
                    try:
                        parsed_args = json.loads(tc.function.arguments or "{}")
                        if not isinstance(parsed_args, dict):
                            parsed_args = {}
                    except Exception:
                        parsed_args = {}
                    try:
                        cid_uuid = (
                            uuid.UUID(str(meta["connector_id"]))
                            if meta and meta.get("connector_id") not in (None, "platform")
                            else None
                        )
                        res = await readonly_dispatcher.dispatch(
                            db,
                            tool_id=real_tool_id,
                            arguments=parsed_args,
                            actor=actor,
                            connector_id=cid_uuid,
                            client_ip=client_ip,
                            agent=active_agent,
                        )
                        safe_out = sanitize_for_llm(res.get("result") or {})
                        tool_traces.append(
                            {
                                "tool_id": res["tool_id"],
                                "connector_name": res.get("connector_name"),
                                "arguments": sanitize_for_llm(parsed_args),
                                "ok": True,
                                "duration_ms": res["duration_ms"],
                                "summary": _summarize_tool_output(res["tool_id"], safe_out),
                            }
                        )
                        tool_msg_content = json.dumps(safe_out, ensure_ascii=False)[:4000]
                    except Exception as tool_exc:
                        err_msg = getattr(tool_exc, "detail", None) or type(tool_exc).__name__
                        tool_traces.append(
                            {
                                "tool_id": real_tool_id,
                                "arguments": sanitize_for_llm(parsed_args),
                                "ok": False,
                                "duration_ms": 1,
                                "summary": str(err_msg)[:200],
                            }
                        )
                        tool_msg_content = json.dumps({"error": str(err_msg)}, ensure_ascii=False)

                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": tool_msg_content})

            if not final_raw and steps >= MAX_AGENT_STEPS:
                messages.append({"role": "user", "content": _CLOSING_SUMMARY_PROMPT})
                final_kwargs: dict[str, Any] = {
                    "model": provider.model_name,
                    "messages": messages,
                    "temperature": 0.1,
                }
                if openai_tools:
                    final_kwargs["tools"] = openai_tools
                    final_kwargs["tool_choice"] = "none"
                final_resp = await client.chat.completions.create(**final_kwargs)
                final_raw = final_resp.choices[0].message.content or ""

            final_raw = _strip_dsml_artifacts(final_raw)
            try:
                parsed_final = _extract_json_object(final_raw)
                assistant_text = _strip_dsml_artifacts(str(parsed_final.get("answer_markdown") or final_raw))
            except Exception:
                assistant_text = final_raw

            if not assistant_text:
                raise ValueError("Empty assistant response from LLM")
            mode = "llm"
            model_name = provider.model_name
        except Exception as exc:
            logger.warning("LLM copilot failed (%s), falling back to offline real-tool mode", type(exc).__name__)
            mode = "mock_fallback"
            model_name = f"builtin-copilot-v1 (fallback from {provider.model_name})"
            tool_traces = []
        finally:
            if client is not None and hasattr(client, "close"):
                try:
                    await client.close()
                except Exception:
                    pass

    if mode != "llm":
        assistant_text, tool_traces = await _run_offline_real_tools(
            db,
            session=session,
            user_message=clean_user_msg,
            actor=actor,
            catalog=catalog,
            client_ip=client_ip,
            agent=active_agent,
            kb_citations=kb_citations,
        )

    action_cards = llm_cards or await _build_dual_track_action_cards(
        db,
        context_snapshot=session.context_snapshot or {},
        user_message=clean_user_msg,
    )

    sanitized_traces = sanitize_for_llm(tool_traces)
    assistant_msg_obj = AIChatMessage(
        session_id=session.id,
        role=ChatMessageRole.ASSISTANT.value,
        content=assistant_text,
        tool_calls=sanitized_traces if isinstance(sanitized_traces, list) else [],
        action_cards=action_cards,
        kb_citations=kb_citations,
        mode=mode,
        model_name=model_name,
    )
    db.add(assistant_msg_obj)
    session.updated_at = datetime.now(timezone.utc)

    await record_audit(
        db,
        actor_id=actor.id,
        actor_name=actor.username,
        action="AI_COPILOT_CHAT",
        resource_type="ai_chat_session",
        resource_id=str(session.id),
        env_tag=(session.context_snapshot or {}).get("env_tag"),
        risk_level="LOW",
        detail={
            "mode": mode,
            "model_name": model_name,
            "tool_count": len(tool_traces),
            "tools": [t.get("tool_id") for t in tool_traces],
            "card_count": len(action_cards),
        },
        client_ip=client_ip,
    )
    await db.commit()
    await db.refresh(user_msg_obj)
    await db.refresh(assistant_msg_obj)
    await db.refresh(session)
    return user_msg_obj, assistant_msg_obj


_TOOL_STEP_LABELS = {
    "platform.list_unified_alerts": "正在检索平台统一告警中心活跃事件...",
    "platform.search_hosts": "正在检索 CMDB 纳管主机资产...",
    "platform.list_published_scripts": "正在匹配已定稿受控脚本资产...",
    "platform.list_published_workflows": "正在匹配已定稿 DAG 编排模板...",
    "platform.get_recent_executions": "正在查询近期作业执行历史...",
    "platform.list_audit_logs": "正在检索合规安全审计事件...",
    "zabbix.list_active_problems": "正在调用 Zabbix 查询活跃告警问题...",
    "zabbix.get_host_metrics": "正在调用 Zabbix 查询主机实时指标...",
    "prometheus.list_firing_alerts": "正在调用 Prometheus 查询 Firing 告警...",
    "elasticsearch.search_logs": "正在检索 Elasticsearch 错误日志...",
    "elasticsearch.aggregate_error_patterns": "正在聚类分析高频报错日志模式...",
    "gitlab.list_recent_pipelines": "正在关联查询 GitLab 近期交付流水线...",
    "jenkins.list_jobs": "正在查询 Jenkins 发布构建任务...",
}


def _sse_frame(event_name: str, payload: dict[str, Any]) -> str:
    return f"event: {event_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _tool_start_label(tool_id: str) -> str:
    return _TOOL_STEP_LABELS.get(tool_id, f"正在调用只读工具 {tool_id}...")


async def stream_copilot_turn(
    db: AsyncSession,
    *,
    session: AIChatSession,
    user_message: str,
    actor: User,
    client_ip: str | None = None,
) -> AsyncGenerator[str, None]:
    """Stream structured SSE events (tool_start, tool_done, token, cards, done) for OpsPilot."""
    clean_user_msg = user_message.strip()
    user_msg_obj = AIChatMessage(
        session_id=session.id,
        role=ChatMessageRole.USER.value,
        content=clean_user_msg,
        tool_calls=[],
        action_cards=[],
        mode="user",
        model_name="user",
    )
    db.add(user_msg_obj)
    await db.flush()

    active_agent = await _resolve_session_agent(db, session)
    catalog, _ = await readonly_dispatcher.list_readonly_tools(
        db, actor_role=actor.role, agent=active_agent
    )
    kb_citations = await _retrieve_agent_kb_citations(
        db,
        agent=active_agent,
        query=clean_user_msg,
        context_snapshot=session.context_snapshot or {},
    )
    provider = await _get_active_provider(db)

    mode = "mock"
    model_name = "builtin-copilot-v1"
    assistant_text = ""
    tool_traces: list[dict[str, Any]] = []
    streamed_from_llm = False

    if provider is not None:
        openai_tools, fn_to_tool = _build_openai_tool_bindings(catalog)
        history_rows = list(
            (
                await db.execute(
                    select(AIChatMessage)
                    .where(AIChatMessage.session_id == session.id, AIChatMessage.id != user_msg_obj.id)
                    .order_by(AIChatMessage.created_at.desc())
                    .limit(8)
                )
            )
            .scalars()
            .all()
        )
        history_rows.reverse()

        agent_role_prompt = active_agent.system_prompt if active_agent else "你是全局排障副驾驶 (OpsPilot Copilot)。"
        sys_prompt = (
            f"{agent_role_prompt}\n"
            "安全铁律：\n"
            "1. 你当前仅被授予【只读查询与只读诊断】工具，绝不允许声称自己修改了生产系统或触发了写操作。\n"
            "2. 优先调用只读工具获取真实证据（告警、指标、日志、流水线、CMDB），禁止编造数据。\n"
            "3. 所有输出必须客观引用工具返回与企业知识库 SOP 证据，并在最终回答末尾给出中文排障结论与处置建议。\n"
            "4. 请直接输出清晰的中文 Markdown 诊断报告。"
        )
        messages: list[dict[str, Any]] = [{"role": "system", "content": sys_prompt}]
        if kb_citations:
            rag_ctx = "\n".join(
                f"- 《{c['doc_title']}》({c['kb_name']}): {c['excerpt']}" for c in kb_citations
            )
            messages.append({"role": "system", "content": f"企业运维知识库参考切片（已审核发布）：\n{rag_ctx}"})
        if session.context_snapshot:
            messages.append(
                {
                    "role": "system",
                    "content": f"当前会话关联上下文（已脱敏）：{json.dumps(sanitize_for_llm(session.context_snapshot), ensure_ascii=False)}",
                }
            )
        for hm in history_rows:
            messages.append({"role": hm.role, "content": str(sanitize_for_llm(hm.content))[:1500]})
        messages.append({"role": "user", "content": str(sanitize_for_llm(clean_user_msg))})

        client = None
        try:
            client = AsyncOpenAI(
                base_url=provider.base_url.rstrip("/"),
                api_key=_resolve_provider_api_key(provider),
                timeout=float(settings.LLM_TIMEOUT_SEC),
                max_retries=1,
            )
            steps = 0
            direct_reply = ""
            while steps < MAX_AGENT_STEPS:
                resp = await client.chat.completions.create(
                    model=provider.model_name,
                    messages=messages,
                    tools=openai_tools or None,
                    temperature=0.1,
                )
                choice_msg = resp.choices[0].message
                tcalls = getattr(choice_msg, "tool_calls", None) or []
                if not tcalls:
                    direct_reply = choice_msg.content or ""
                    break

                tcalls = list(tcalls)[: max(1, MAX_AGENT_STEPS - steps)]
                messages.append(
                    {
                        "role": "assistant",
                        "content": choice_msg.content or "",
                        "tool_calls": [
                            {
                                "id": tc.id,
                                "type": "function",
                                "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                            }
                            for tc in tcalls
                        ],
                    }
                )
                for tc in tcalls:
                    steps += 1
                    meta = fn_to_tool.get(tc.function.name)
                    real_tool_id = meta["tool_id"] if meta else tc.function.name.replace("__", ".")
                    yield _sse_frame(
                        "tool_start",
                        {"step": steps, "tool_id": real_tool_id, "label": _tool_start_label(real_tool_id)},
                    )
                    try:
                        parsed_args = json.loads(tc.function.arguments or "{}")
                        if not isinstance(parsed_args, dict):
                            parsed_args = {}
                    except Exception:
                        parsed_args = {}
                    try:
                        cid_uuid = (
                            uuid.UUID(str(meta["connector_id"]))
                            if meta and meta.get("connector_id") not in (None, "platform")
                            else None
                        )
                        res = await readonly_dispatcher.dispatch(
                            db,
                            tool_id=real_tool_id,
                            arguments=parsed_args,
                            actor=actor,
                            connector_id=cid_uuid,
                            client_ip=client_ip,
                            agent=active_agent,
                        )
                        safe_out = sanitize_for_llm(res.get("result") or {})
                        summary = _summarize_tool_output(res["tool_id"], safe_out)
                        trace_item = {
                            "tool_id": res["tool_id"],
                            "connector_name": res.get("connector_name"),
                            "arguments": sanitize_for_llm(parsed_args),
                            "ok": True,
                            "duration_ms": res["duration_ms"],
                            "summary": summary,
                        }
                        tool_traces.append(trace_item)
                        tool_msg_content = json.dumps(safe_out, ensure_ascii=False)[:4000]
                        yield _sse_frame(
                            "tool_done",
                            {
                                "step": steps,
                                "tool_id": res["tool_id"],
                                "ok": True,
                                "duration_ms": res["duration_ms"],
                                "summary": summary,
                            },
                        )
                    except Exception as tool_exc:
                        err_msg = str(getattr(tool_exc, "detail", None) or type(tool_exc).__name__)[:200]
                        tool_traces.append(
                            {
                                "tool_id": real_tool_id,
                                "arguments": sanitize_for_llm(parsed_args),
                                "ok": False,
                                "duration_ms": 1,
                                "summary": err_msg,
                            }
                        )
                        tool_msg_content = json.dumps({"error": err_msg}, ensure_ascii=False)
                        yield _sse_frame(
                            "tool_done",
                            {
                                "step": steps,
                                "tool_id": real_tool_id,
                                "ok": False,
                                "duration_ms": 1,
                                "summary": err_msg,
                            },
                        )

                    messages.append({"role": "tool", "tool_call_id": tc.id, "content": tool_msg_content})

            chunks: list[str] = []
            if direct_reply:
                direct_reply = _strip_dsml_artifacts(direct_reply)
                for idx in range(0, len(direct_reply), 24):
                    delta = direct_reply[idx : idx + 24]
                    chunks.append(delta)
                    yield _sse_frame("token", {"delta": delta})
            else:
                messages.append({"role": "user", "content": _CLOSING_SUMMARY_PROMPT})
                stream_kwargs: dict[str, Any] = {
                    "model": provider.model_name,
                    "messages": messages,
                    "temperature": 0.1,
                    "stream": True,
                }
                if openai_tools:
                    stream_kwargs["tools"] = openai_tools
                    stream_kwargs["tool_choice"] = "none"
                stream_resp = await client.chat.completions.create(**stream_kwargs)
                dsml_cut = False
                async for part in stream_resp:
                    delta = ""
                    if getattr(part, "choices", None):
                        delta = getattr(part.choices[0].delta, "content", None) or ""
                    if not delta or dsml_cut:
                        continue
                    prev_len = sum(len(c) for c in chunks)
                    chunks.append(delta)
                    combined_now = "".join(chunks)
                    m_dsml = _DSML_RE.search(combined_now)
                    if m_dsml:
                        dsml_cut = True
                        clean_prefix_delta = combined_now[prev_len : m_dsml.start()]
                        if clean_prefix_delta:
                            yield _sse_frame("token", {"delta": clean_prefix_delta})
                    elif "<｜DSML" not in combined_now and "<|DSML" not in combined_now:
                        yield _sse_frame("token", {"delta": delta})
                    else:
                        dsml_cut = True

            assistant_text = _strip_dsml_artifacts("".join(chunks))
            if not assistant_text:
                raise ValueError("Empty streaming response from LLM")
            mode = "llm"
            model_name = provider.model_name
            streamed_from_llm = True
        except Exception as exc:
            logger.warning("LLM stream copilot failed (%s), falling back to offline real-tool stream", type(exc).__name__)
            mode = "mock_fallback"
            model_name = f"builtin-copilot-v1 (fallback from {provider.model_name})"
            tool_traces = []
        finally:
            if client is not None and hasattr(client, "close"):
                try:
                    await client.close()
                except Exception:
                    pass

    if not streamed_from_llm:
        # Execute real read-only tools step by step and emit live progress events
        available_ids = {t["tool_id"] for t in catalog}
        snap = session.context_snapshot or {}
        q_lower = clean_user_msg.lower()
        target_hostname = str(snap.get("hostname") or "").strip()

        planned_calls: list[tuple[str, dict[str, Any]]] = [
            ("platform.list_unified_alerts", {"hostname": target_hostname} if target_hostname else {"limit": 10}),
            ("platform.search_hosts", {"keyword": target_hostname} if target_hostname else {"limit": 10}),
        ]
        if "zabbix.list_active_problems" in available_ids:
            planned_calls.append(("zabbix.list_active_problems", {"hostname": target_hostname} if target_hostname else {}))
        if "zabbix.get_host_metrics" in available_ids and (
            target_hostname or any(k in q_lower for k in ("cpu", "内存", "磁盘", "指标", "告警", "prd", "监控"))
        ):
            planned_calls.append(("zabbix.get_host_metrics", {"hostname": target_hostname or "target-prd-01"}))
        if "elasticsearch.search_logs" in available_ids and (
            session.context_type == ChatContextType.ALERT.value
            or any(k in q_lower for k in ("日志", "报错", "5xx", "nginx", "upstream", "timeout", "error", "排查", "根因", "磁盘"))
        ):
            kw = "nginx" if "nginx" in q_lower else ("upstream" if "5xx" in q_lower else "")
            planned_calls.append(
                ("elasticsearch.search_logs", {"keyword": kw, "hostname": target_hostname, "level": "ERROR", "size": 10})
            )
        if "elasticsearch.aggregate_error_patterns" in available_ids:
            planned_calls.append(("elasticsearch.aggregate_error_patterns", {"minutes": 60}))
        if "gitlab.list_recent_pipelines" in available_ids:
            planned_calls.append(("gitlab.list_recent_pipelines", {"limit": 5}))
        if "platform.list_audit_logs" in available_ids:
            planned_calls.append(("platform.list_audit_logs", {"limit": 10}))

        evidence: dict[str, Any] = {}
        step_idx = 0
        for tid, targs in planned_calls:
            if step_idx >= MAX_AGENT_STEPS or tid not in available_ids:
                continue
            step_idx += 1
            yield _sse_frame("tool_start", {"step": step_idx, "tool_id": tid, "label": _tool_start_label(tid)})
            t0 = time.perf_counter()
            try:
                res = await readonly_dispatcher.dispatch(
                    db,
                    tool_id=tid,
                    arguments=targs,
                    actor=actor,
                    client_ip=client_ip,
                    agent=active_agent,
                )
                data = res.get("result") or {}
                evidence[tid] = data
                summary = _summarize_tool_output(tid, data)
                dur_ms = res["duration_ms"]
                tool_traces.append(
                    {
                        "tool_id": res["tool_id"],
                        "connector_name": res.get("connector_name"),
                        "arguments": sanitize_for_llm(targs),
                        "ok": True,
                        "duration_ms": dur_ms,
                        "summary": summary,
                    }
                )
                yield _sse_frame(
                    "tool_done",
                    {"step": step_idx, "tool_id": res["tool_id"], "ok": True, "duration_ms": dur_ms, "summary": summary},
                )
            except Exception as exc:
                dur_ms = max(1, int((time.perf_counter() - t0) * 1000))
                err_summary = f"只读工具调用受阻或失败（{getattr(exc, 'detail', type(exc).__name__)}）"
                tool_traces.append(
                    {
                        "tool_id": tid,
                        "arguments": sanitize_for_llm(targs),
                        "ok": False,
                        "duration_ms": dur_ms,
                        "summary": err_summary,
                    }
                )
                yield _sse_frame(
                    "tool_done",
                    {"step": step_idx, "tool_id": tid, "ok": False, "duration_ms": dur_ms, "summary": err_summary},
                )

        # Build grounded report using the same evidence structure as _run_offline_real_tools
        alerts = (evidence.get("platform.list_unified_alerts") or {}).get("alerts") or []
        hosts = (evidence.get("platform.search_hosts") or {}).get("hosts") or []
        zbx_metrics = (evidence.get("zabbix.get_host_metrics") or {}).get("metrics") or {}
        zbx_problems = (evidence.get("zabbix.list_active_problems") or {}).get("problems") or []
        es_hits = (evidence.get("elasticsearch.search_logs") or {}).get("hits") or []
        es_patterns = (evidence.get("elasticsearch.aggregate_error_patterns") or {}).get("patterns") or []
        gl_pipelines = (evidence.get("gitlab.list_recent_pipelines") or {}).get("pipelines") or []
        audit_logs = (evidence.get("platform.list_audit_logs") or {}).get("audit_logs") or []

        header_title = f"### {active_agent.name} · 只读诊断报告\n" if active_agent else "### 跨系统只读排障诊断报告\n"
        lines: list[str] = [header_title]
        if snap:
            lines.append(
                f"- **关联上下文**：`{session.context_type}` · {snap.get('title') or snap.get('hostname') or snap.get('execution_id') or ''}"
                + (f"（环境：`{snap.get('env_tag')}`）" if snap.get("env_tag") else "")
            )
        lines.append(f"- **已调用只读工具**：共执行 **{len(tool_traces)}** 步跨系统只读核查（所有 `WRITE` 写工具已被物理屏蔽）。\n")
        lines.append("#### 1. 监控告警与资源水位核查")
        if alerts:
            for a in alerts[:3]:
                lines.append(
                    f"- `[{a.get('severity')}]` **{a.get('title')}**（主机：`{a.get('hostname') or '-'}` / 状态：`{a.get('status')}`）"
                )
        elif zbx_problems:
            for p in zbx_problems[:3]:
                lines.append(f"- Zabbix 活跃问题：`[{p.get('severity')}]` {p.get('title')}（{p.get('hostname')}）")
        else:
            lines.append("- 当前未检测到未恢复的活跃告警事件。")
        if zbx_metrics:
            lines.append(
                f"- 目标主机实时水位：CPU **{zbx_metrics.get('cpu_usage_pct', '-')}%**，"
                f"内存 **{zbx_metrics.get('memory_usage_pct', '-')}%**，"
                f"磁盘 **{zbx_metrics.get('disk_usage_pct', '-')}%**，"
                f"1 分钟负载 **{zbx_metrics.get('load_1m', '-')}**。"
            )
        if hosts:
            h0 = hosts[0]
            lines.append(
                f"- CMDB 资产归属：`{h0.get('hostname')}` (`{h0.get('ci_id')}`) · 环境 **{h0.get('env_tag')}** · OS `{h0.get('os_distro') or h0.get('os_family')}`。"
            )
        sec_idx = 2
        if es_hits or es_patterns:
            lines.append(f"\n#### {sec_idx}. ELK 错误日志与模式聚类")
            sec_idx += 1
            for hit in es_hits[:2]:
                lines.append(f"- `[{hit.get('level')}]` `{hit.get('service')}`: `{str(hit.get('message', ''))[:160]}`")
            for pat in es_patterns[:2]:
                lines.append(f"- 高频模式：**{pat.get('pattern')}**（服务 `{pat.get('service')}`，累计 {pat.get('count')} 次）")
        if gl_pipelines:
            lines.append(f"\n#### {sec_idx}. CI/CD 近期变更关联")
            sec_idx += 1
            for pl in gl_pipelines[:2]:
                lines.append(
                    f"- GitLab `{pl.get('project')}` 分支 `{pl.get('ref')}` 流水线 `#{pl.get('id')}` 状态：**{pl.get('status')}**"
                )
        if audit_logs:
            lines.append(f"\n#### {sec_idx}. 安全审计与门禁拦截摘要")
            sec_idx += 1
            for al in audit_logs[:3]:
                lines.append(f"- `[{al.get('risk_level')}]` `{al.get('action')}`（操作人：`{al.get('actor_name')}`）")
        if kb_citations:
            lines.append(f"\n#### {sec_idx}. 企业知识库 SOP 匹配参考")
            sec_idx += 1
            for cite in kb_citations:
                lines.append(f"- 《{cite['doc_title']}》（相关度 `{cite['score']}`）：{cite['excerpt'][:140]}")
        lines.append(
            f"\n#### {sec_idx}. 安全处置建议（受控读写分离）\n"
            "- 如需执行配置重载、日志清理或流水线重跑等变更动作，请点击下方**安全行动卡片**，"
            "由人工核对参数并通过非生产实测或 **ITSM 变更窗口门禁** 放行。"
        )
        assistant_text = "\n".join(lines)

        chunk_size = 24
        for idx in range(0, len(assistant_text), chunk_size):
            yield _sse_frame("token", {"delta": assistant_text[idx : idx + chunk_size]})
            await asyncio.sleep(0.01)

    yield _sse_frame("citations", {"kb_citations": kb_citations})

    action_cards = await _build_dual_track_action_cards(
        db,
        context_snapshot=session.context_snapshot or {},
        user_message=clean_user_msg,
    )
    yield _sse_frame("cards", {"action_cards": action_cards})

    sanitized_traces = sanitize_for_llm(tool_traces)
    assistant_msg_obj = AIChatMessage(
        session_id=session.id,
        role=ChatMessageRole.ASSISTANT.value,
        content=assistant_text,
        tool_calls=sanitized_traces if isinstance(sanitized_traces, list) else [],
        action_cards=action_cards,
        kb_citations=kb_citations,
        mode=mode,
        model_name=model_name,
    )
    db.add(assistant_msg_obj)
    session.updated_at = datetime.now(timezone.utc)

    await record_audit(
        db,
        actor_id=actor.id,
        actor_name=actor.username,
        action="AI_COPILOT_CHAT",
        resource_type="ai_chat_session",
        resource_id=str(session.id),
        env_tag=(session.context_snapshot or {}).get("env_tag"),
        risk_level="LOW",
        detail={
            "mode": mode,
            "model_name": model_name,
            "streaming": True,
            "tool_count": len(tool_traces),
            "tools": [t.get("tool_id") for t in tool_traces],
            "card_count": len(action_cards),
        },
        client_ip=client_ip,
    )
    await db.commit()
    await db.refresh(user_msg_obj)
    await db.refresh(assistant_msg_obj)

    yield _sse_frame(
        "done",
        {
            "user_message_id": str(user_msg_obj.id),
            "assistant_message_id": str(assistant_msg_obj.id),
            "mode": mode,
            "model_name": model_name,
            "created_at": assistant_msg_obj.created_at.isoformat(),
        },
    )
