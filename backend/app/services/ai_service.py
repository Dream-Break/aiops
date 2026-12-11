import json
import logging
import re
import time
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException, status
from openai import AsyncOpenAI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlalchemy.orm.attributes import flag_modified

from app.core.config import settings
from app.core.security import decrypt_secret
from app.models.asset import Host
from app.models.execution import ExecutionStatus, JobExecution
from app.models.llm import LLMProvider
from app.models.script import AccessMode, ScriptAsset, ScriptCategory, ScriptLanguage, ScriptStatus, ScriptVersion
from app.services.command_guard import scan_script_content
from app.services.copilot_tools import sanitize_for_llm
from app.services.dag_engine import validate_dag_definition
from app.services.mcp.registry import mcp_registry

logger = logging.getLogger("aiops.ai_service")

RISK_RANK = {"LOW": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}


async def _get_active_provider(db: AsyncSession) -> LLMProvider | None:
    default_stmt = (
        select(LLMProvider)
        .where(LLMProvider.enabled.is_(True), LLMProvider.is_default.is_(True))
        .limit(1)
    )
    provider = (await db.execute(default_stmt)).scalar_one_or_none()
    if provider is not None:
        return provider

    fallback_stmt = (
        select(LLMProvider)
        .where(LLMProvider.enabled.is_(True))
        .order_by(LLMProvider.created_at.asc())
        .limit(1)
    )
    return (await db.execute(fallback_stmt)).scalar_one_or_none()


def _resolve_provider_api_key(provider: LLMProvider) -> str:
    if provider.api_key_ciphertext and provider.api_key_nonce:
        return decrypt_secret(provider.api_key_ciphertext, provider.api_key_nonce)
    # Local OpenAI-compatible runtimes (e.g. Ollama/vLLM without auth) accept a placeholder token
    return "no-key-required"


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = raw_text.strip()
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence_match:
        text = fence_match.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("LLM output JSON root is not an object")
    return data


async def test_llm_provider_connection(provider: LLMProvider) -> dict[str, Any]:
    start = time.perf_counter()
    client = None
    try:
        api_key = _resolve_provider_api_key(provider)
        client = AsyncOpenAI(
            base_url=provider.base_url.rstrip("/"),
            api_key=api_key,
            timeout=15.0,
            max_retries=0,
        )
        completion = await client.chat.completions.create(
            model=provider.model_name,
            messages=[{"role": "user", "content": "Reply with OK only."}],
            max_tokens=8,
            temperature=0,
        )
        elapsed = int((time.perf_counter() - start) * 1000)
        reply = (completion.choices[0].message.content or "").strip()[:60]
        return {
            "ok": True,
            "latency_ms": elapsed,
            "message": f"模型网关连通正常（耗时 {elapsed}ms，响应：{reply or 'OK'}）",
        }
    except Exception as exc:
        elapsed = int((time.perf_counter() - start) * 1000)
        # Never expose api_key or raw auth headers in error messages
        return {
            "ok": False,
            "latency_ms": elapsed,
            "message": f"模型网关连接失败（{type(exc).__name__}）：请检查 Base URL、模型名称与 API Key 配置",
        }
    finally:
        if client is not None and hasattr(client, "close"):
            try:
                await client.close()
            except Exception:
                pass


def _build_mock_generated_script(
    *,
    requirement: str,
    language: str,
    os_family: str,
    access_mode: str,
    host: Host | None,
) -> dict[str, Any]:
    req_lower = requirement.lower()
    host_label = f"{host.hostname} ({host.os_distro or host.os_family} / {host.env_tag})" if host else f"{os_family.upper()} 通用主机"

    if os_family == "windows" or language in ("powershell", "bat"):
        lang = "powershell" if language != "bat" else "bat"
        if lang == "bat":
            content = (
                "@echo off\r\n"
                f"REM Target Context: {host_label}\r\n"
                f"REM Requirement: {requirement}\r\n"
                "echo [PRE-CHECK] Verifying Windows host status...\r\n"
                "hostname\r\n"
                "systeminfo | findstr /B /C:\"OS Name\" /C:\"OS Version\"\r\n"
                "wmic logicaldisk get caption,freespace,size\r\n"
                "echo [DONE] Inspection completed.\r\n"
            )
            rollback = "@echo off\r\necho Read-only or idempotent Windows task; no rollback action required.\r\n"
        else:
            content = (
                "$ErrorActionPreference = 'Stop'\n"
                f"# Target Context: {host_label}\n"
                f"# Requirement: {requirement}\n"
                "param(\n"
                "    [string]$ServiceName = 'Spooler'\n"
                ")\n\n"
                "Write-Host \"[PRE-CHECK] Host: $env:COMPUTERNAME | Target Service: $ServiceName\"\n"
                "$svc = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue\n"
                "if (-not $svc) {\n"
                "    Write-Error \"Service $ServiceName not found\"\n"
                "    exit 1\n"
                "}\n"
                "Write-Host \"[INFO] Current Status: $($svc.Status)\"\n"
                "Get-PSDrive -PSProvider FileSystem | Select-Object Name, @{N='FreeGB';E={[math]::Round($_.Free/1GB,2)}}\n"
            )
            rollback = (
                "$ErrorActionPreference = 'Stop'\n"
                "param([string]$ServiceName = 'Spooler')\n"
                "Write-Host \"[ROLLBACK] Verifying service $ServiceName status...\"\n"
                "Get-Service -Name $ServiceName | Format-Table Name, Status\n"
            )
        return {
            "name": f"win-ops-{int(time.time()) % 10000}",
            "description": f"[AI 上下文生成] {requirement[:120]}",
            "category": ScriptCategory.INSPECTION.value if access_mode == AccessMode.READ_ONLY.value else ScriptCategory.CHANGE.value,
            "language": lang,
            "os_family": "windows",
            "access_mode": access_mode,
            "content": content,
            "rollback_content": rollback,
            "params_schema": {
                "parameters": [
                    {
                        "name": "ServiceName",
                        "type": "string",
                        "required": False,
                        "default": "Spooler",
                        "secret": False,
                        "description": "目标 Windows 服务名称",
                    }
                ]
            },
            "explanation": f"已结合目标上下文 [{host_label}] 生成带预检逻辑的 Windows 脚本草稿（当前为内置离线 Mock 演示模式）。",
        }

    # Linux scenarios (nginx / disk / inspection / generic)
    if "nginx" in req_lower:
        content = (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n\n"
            f"# Target Context: {host_label}\n"
            f"# Requirement: {requirement}\n"
            "NGINX_CONF=\"${NGINX_CONF:-/etc/nginx/nginx.conf}\"\n"
            "BACKUP_DIR=\"${BACKUP_DIR:-/var/backups/aiops-nginx}\"\n"
            "TS=\"$(date +%Y%m%d%H%M%S)\"\n\n"
            "echo \"[1/4 PRE-CHECK] Checking nginx binary and config: ${NGINX_CONF}\"\n"
            "command -v nginx >/dev/null 2>&1 || { echo 'ERROR: nginx not installed'; exit 1; }\n"
            "test -f \"${NGINX_CONF}\" || { echo \"ERROR: config not found: ${NGINX_CONF}\"; exit 1; }\n\n"
            "echo \"[2/4 BACKUP] Creating idempotent config backup...\"\n"
            "mkdir -p \"${BACKUP_DIR}\"\n"
            "cp -a \"${NGINX_CONF}\" \"${BACKUP_DIR}/nginx.conf.${TS}.bak\"\n\n"
            "echo \"[3/4 VALIDATE] Running nginx -t syntax check...\"\n"
            "nginx -t -c \"${NGINX_CONF}\"\n\n"
            "echo \"[4/4 RELOAD] Gracefully reloading nginx...\"\n"
            "systemctl reload nginx || nginx -s reload\n"
            "echo \"[SUCCESS] Nginx reloaded cleanly. Backup: ${BACKUP_DIR}/nginx.conf.${TS}.bak\"\n"
        )
        rollback = (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            "NGINX_CONF=\"${NGINX_CONF:-/etc/nginx/nginx.conf}\"\n"
            "BACKUP_FILE=\"${BACKUP_FILE:?Must provide backup file path}\"\n"
            "test -f \"${BACKUP_FILE}\" || { echo 'ERROR: backup file missing'; exit 1; }\n"
            "cp -a \"${BACKUP_FILE}\" \"${NGINX_CONF}\"\n"
            "nginx -t -c \"${NGINX_CONF}\"\n"
            "systemctl reload nginx || nginx -s reload\n"
            "echo \"[ROLLBACK SUCCESS] Restored from ${BACKUP_FILE}\"\n"
        )
        params = [
            {"name": "NGINX_CONF", "type": "string", "required": True, "default": "/etc/nginx/nginx.conf", "secret": False, "description": "Nginx 主配置文件路径"},
            {"name": "BACKUP_DIR", "type": "string", "required": False, "default": "/var/backups/aiops-nginx", "secret": False, "description": "变更前配置备份目录"},
        ]
        category = ScriptCategory.CHANGE.value
        name_prefix = "nginx-safe-reload"
    elif "磁盘" in requirement or "disk" in req_lower or "日志" in requirement or "clean" in req_lower:
        content = (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n\n"
            f"# Target Context: {host_label}\n"
            f"# Requirement: {requirement}\n"
            "LOG_DIR=\"${LOG_DIR:-/var/log/app}\"\n"
            "RETENTION_DAYS=\"${RETENTION_DAYS:-14}\"\n"
            "DRY_RUN=\"${DRY_RUN:-true}\"\n\n"
            "echo \"[1/3 PRE-CHECK] Disk usage before cleanup:\"\n"
            "df -hP \"${LOG_DIR}\" 2>/dev/null || df -hP /\n"
            "test -d \"${LOG_DIR}\" || { echo \"[SKIP] Directory not present: ${LOG_DIR}\"; exit 0; }\n\n"
            "echo \"[2/3 SCAN] Finding .log/.gz files older than ${RETENTION_DAYS} days in ${LOG_DIR}...\"\n"
            "if [ \"${DRY_RUN}\" = \"true\" ]; then\n"
            "    find \"${LOG_DIR}\" -maxdepth 3 -type f \\( -name '*.log' -o -name '*.gz' \\) -mtime +\"${RETENTION_DAYS}\" -print\n"
            "    echo \"[DRY-RUN] No files deleted. Set DRY_RUN=false after non-prod verification.\"\n"
            "else\n"
            "    find \"${LOG_DIR}\" -maxdepth 3 -type f \\( -name '*.log' -o -name '*.gz' \\) -mtime +\"${RETENTION_DAYS}\" -delete -print\n"
            "fi\n\n"
            "echo \"[3/3 SUMMARY] Disk usage after operation:\"\n"
            "df -hP /\n"
        )
        rollback = (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            "echo \"[NOTICE] Expired log cleanup is non-reversible; verify DRY_RUN=true output before production execution.\"\n"
        )
        params = [
            {"name": "LOG_DIR", "type": "string", "required": True, "default": "/var/log/app", "secret": False, "description": "待清理业务日志目录（严禁传入根目录）"},
            {"name": "RETENTION_DAYS", "type": "number", "required": True, "default": "14", "secret": False, "description": "保留最近 N 天日志"},
            {"name": "DRY_RUN", "type": "boolean", "required": False, "default": "true", "secret": False, "description": "演练模式（true 仅打印不删除）"},
        ]
        category = ScriptCategory.REMEDIATION.value
        name_prefix = "disk-log-cleanup"
    else:
        content = (
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n\n"
            f"# Target Context: {host_label}\n"
            f"# Requirement: {requirement}\n"
            "THRESHOLD_PCT=\"${THRESHOLD_PCT:-80}\"\n\n"
            "echo \"=== [1/3] Host & OS Snapshot ===\"\n"
            "hostname && uname -srm\n"
            "uptime\n\n"
            "echo \"=== [2/3] Memory & Disk Inspection (Threshold: ${THRESHOLD_PCT}%) ===\"\n"
            "free -m\n"
            "df -hP | awk 'NR==1 || $5+0 >= 0 {print}'\n\n"
            "echo \"=== [3/3] Top 5 CPU Processes ===\"\n"
            "ps -eo pid,ppid,cmd,%mem,%cpu --sort=-%cpu | head -n 6\n"
            "echo \"[OK] Read-only health inspection finished.\"\n"
        )
        rollback = "#!/usr/bin/env bash\necho '[INFO] Read-only inspection script requires no rollback.'\n"
        params = [
            {"name": "THRESHOLD_PCT", "type": "number", "required": False, "default": "80", "secret": False, "description": "磁盘水位告警阈值（%）"},
        ]
        category = ScriptCategory.INSPECTION.value
        name_prefix = "linux-health-check"

    return {
        "name": f"{name_prefix}-{int(time.time()) % 10000}",
        "description": f"[AI 上下文生成] {requirement[:120]}",
        "category": category,
        "language": language if language in ("bash", "python") else ScriptLanguage.BASH.value,
        "os_family": "linux",
        "access_mode": access_mode,
        "content": content,
        "rollback_content": rollback,
        "params_schema": {"parameters": params},
        "explanation": f"已结合目标主机上下文 [{host_label}] 生成包含参数化入参、前置检查与回滚草稿的规范脚本（当前为内置离线 Mock 演示模式）。",
    }


async def generate_context_script(
    db: AsyncSession,
    *,
    requirement: str,
    language: str,
    os_family: str,
    access_mode: str,
    host: Host | None = None,
) -> dict[str, Any]:
    provider = await _get_active_provider(db)
    mode = "mock"
    model_name = "builtin-mock-ops-v1"
    fallback_reason: str | None = None
    generated: dict[str, Any] | None = None

    if provider is not None:
        host_ctx = (
            f"Target Host Context:\n"
            f"- hostname: {host.hostname}\n"
            f"- ci_id: {host.ci_id}\n"
            f"- os_family: {host.os_family}\n"
            f"- os_distro: {host.os_distro or 'unknown'}\n"
            f"- env_tag: {host.env_tag}\n"
            f"- tags: {json.dumps(host.tags or {}, ensure_ascii=False)}\n"
            if host
            else f"Target OS Family: {os_family}\n"
        )
        sys_prompt = (
            "You are a senior enterprise SRE & security engineer. Generate a production-grade, "
            "idempotent, parameterized operations script with pre-checks and a matching rollback script.\n"
            "STRICT RULES:\n"
            "1. NEVER emit catastrophic commands (rm -rf /, mkfs, dd to /dev/sd*, format C:, etc.).\n"
            "2. Always include pre-checks, safe defaults, and clear stdout step markers.\n"
            "3. Return ONLY a strict JSON object with keys: "
            "name (slug string), description (Chinese), category (inspection|diagnosis|change|remediation), "
            "language (bash|powershell|bat|python), os_family (linux|windows), access_mode (read_only|write_change), "
            "content (script string), rollback_content (rollback script string), "
            "params_schema ({\"parameters\": [{\"name\",\"type\",\"required\",\"default\",\"secret\",\"description\"}]}), "
            "explanation (concise Chinese summary)."
        )
        user_prompt = (
            f"{host_ctx}\n"
            f"Preferred language: {language}\n"
            f"Access mode: {access_mode}\n"
            f"User requirement:\n{requirement}\n"
        )
        client = None
        try:
            client = AsyncOpenAI(
                base_url=provider.base_url.rstrip("/"),
                api_key=_resolve_provider_api_key(provider),
                timeout=float(settings.LLM_TIMEOUT_SEC),
                max_retries=1,
            )
            resp = await client.chat.completions.create(
                model=provider.model_name,
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.2,
            )
            raw_content = resp.choices[0].message.content or ""
            parsed = _extract_json_object(raw_content)
            if not parsed.get("content"):
                raise ValueError("Missing script content in LLM response")
            generated = {
                "name": str(parsed.get("name") or f"ai-script-{int(time.time()) % 10000}")[:120],
                "description": str(parsed.get("description") or requirement[:120])[:500],
                "category": parsed.get("category")
                if parsed.get("category") in ("inspection", "diagnosis", "change", "remediation")
                else ScriptCategory.CHANGE.value,
                "language": parsed.get("language")
                if parsed.get("language") in ("bash", "powershell", "bat", "python")
                else language,
                "os_family": parsed.get("os_family")
                if parsed.get("os_family") in ("linux", "windows")
                else os_family,
                "access_mode": parsed.get("access_mode")
                if parsed.get("access_mode") in ("read_only", "write_change")
                else access_mode,
                "content": str(parsed["content"]),
                "rollback_content": str(parsed.get("rollback_content") or ""),
                "params_schema": parsed.get("params_schema")
                if isinstance(parsed.get("params_schema"), dict)
                else {"parameters": []},
                "explanation": str(parsed.get("explanation") or "已通过大模型结合主机上下文生成脚本草稿。"),
            }
            mode = "llm"
            model_name = provider.model_name
        except Exception as exc:
            logger.warning("LLM script generation failed (%s), falling back to mock mode", type(exc).__name__)
            mode = "mock_fallback"
            fallback_reason = f"模型网关调用失败（{type(exc).__name__}），已自动降级为内置离线上下文生成模式"
        finally:
            if client is not None and hasattr(client, "close"):
                try:
                    await client.close()
                except Exception:
                    pass

    if generated is None:
        generated = _build_mock_generated_script(
            requirement=requirement,
            language=language,
            os_family=os_family,
            access_mode=access_mode,
            host=host,
        )

    static_scan = scan_script_content(
        generated["content"],
        generated["language"],
        generated.get("rollback_content"),
    )
    generated["mode"] = mode
    generated["model_name"] = model_name
    generated["fallback_reason"] = fallback_reason
    generated["static_scan_result"] = static_scan
    return generated


def _build_rule_based_audit_report(
    *,
    asset: ScriptAsset,
    version: ScriptVersion,
    static_scan: dict[str, Any],
    mode: str,
    model_name: str,
    fallback_reason: str | None = None,
) -> dict[str, Any]:
    content = version.content
    affected_paths = sorted(
        set(re.findall(r"(/(?:etc|var|opt|usr|srv|tmp|home|app)[A-Za-z0-9_./-]*)", content))
    )[:12]
    win_paths = sorted(set(re.findall(r"([A-Za-z]:\\[A-Za-z0-9_.\\-]+)", content)))[:8]
    affected_paths.extend(win_paths)

    services = sorted(
        set(
            re.findall(
                r"(?:systemctl\s+(?:reload|restart|stop|start|status)|service|Get-Service|Stop-Service)\s+(?:-Name\s+)?([A-Za-z0-9_.-]+)",
                content,
            )
        )
    )[:10]

    has_write_ops = bool(
        re.search(r"\b(rm|mv|cp|sed\s+-i|tee|chmod|chown|systemctl\s+(restart|reload|stop)|kill|del|Remove-Item)\b", content)
    )
    if static_scan["has_block"]:
        risk_level = "CRITICAL"
        summary = (
            f"【高危阻断】检测到 {static_scan['block_count']} 处 BLOCK 级禁用命令，"
            "可能造成系统或数据不可逆损毁。引擎已强制阻止提交评审，必须先彻底移除危险指令。"
        )
    elif static_scan["has_confirm"]:
        risk_level = "HIGH"
        summary = (
            f"【高风险关注】脚本未命中硬禁用规则，但包含 {static_scan['confirm_count']} 处需人工重点复核的敏感操作"
            f"（涉及服务：{', '.join(services) or '系统级动作'}）。请评审人确认已配备回滚方案并完成非生产实测。"
        )
    elif asset.access_mode == AccessMode.WRITE_CHANGE.value or has_write_ops:
        risk_level = "MEDIUM"
        summary = (
            f"【常规变更脚本】脚本包含文件或服务配置操作（影响路径：{', '.join(affected_paths[:3]) or '未显式指定绝对路径'}），"
            "未命中高危黑名单规则，建议评审参数边界并在非生产靶机完成试跑验证。"
        )
    else:
        risk_level = "LOW"
        summary = (
            "【安全只读脚本】静态分析显示脚本以主机状态查询/巡检为主，未检测到系统破坏性命令或写盘高危行为，整体风险可控。"
        )

    recommendations: list[str] = []
    if static_scan["has_block"]:
        recommendations.append("立即删除所有 BLOCK 级禁用命令（如 rm -rf /、mkfs、dd 裸盘写入等），否则无法进入评审流。")
    if not (version.rollback_content and version.rollback_content.strip()) and asset.access_mode == AccessMode.WRITE_CHANGE.value:
        recommendations.append("当前脚本标记为写变更（write_change），建议补充配套回滚脚本以降低生产故障恢复时间（MTTR）。")
    if asset.language == ScriptLanguage.BASH.value and "set -e" not in content:
        recommendations.append("建议在 Bash 脚本头部增加 `set -euo pipefail`，避免中间步骤报错后继续向下误执行。")
    if not recommendations:
        recommendations.append("静态风险已受控，可提交人工评审，并在 Sprint 3 中通过非生产环境靶机实测留痕后定稿。")

    return {
        "mode": mode,
        "model_name": model_name,
        "fallback_reason": fallback_reason,
        "content_sha256": version.content_sha256,
        "risk_level": risk_level,
        "summary": summary,
        "affected_paths": affected_paths,
        "affected_services": services,
        "risky_commands": [
            {
                "rule_id": f["rule_id"],
                "level": f["level"],
                "target": f.get("target", "main"),
                "line_no": f["line_no"],
                "snippet": f["snippet"],
                "reason": f["reason"],
            }
            for f in static_scan["findings"]
        ],
        "recommendations": recommendations,
        "audited_at": datetime.now(timezone.utc).isoformat(),
    }


async def audit_script_version(
    db: AsyncSession,
    *,
    asset: ScriptAsset,
    version: ScriptVersion,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run deterministic static scan (main + rollback) + AI risk audit report with mandatory risk floor."""
    static_scan = scan_script_content(version.content, asset.language, version.rollback_content)
    provider = await _get_active_provider(db)

    mode = "mock"
    model_name = "builtin-rule-auditor-v1"
    fallback_reason: str | None = None
    report: dict[str, Any] | None = None

    if provider is not None:
        sys_prompt = (
            "You are an enterprise IT Change Manager & Security Auditor. Review the given operations script "
            "and translate its behavior into clear, plain Chinese so a non-coding change manager can understand "
            "its blast radius.\n"
            "Return ONLY a strict JSON object with keys:\n"
            "- risk_level: one of LOW, MEDIUM, HIGH, CRITICAL\n"
            "- summary: concise plain Chinese risk & behavior summary\n"
            "- affected_paths: array of modified/read filesystem paths\n"
            "- affected_services: array of services impacted\n"
            "- recommendations: array of actionable Chinese safety recommendations"
        )
        user_prompt = (
            f"Script Name: {asset.name}\n"
            f"Language: {asset.language} | OS: {asset.os_family} | Access Mode: {asset.access_mode}\n"
            f"Deterministic Static Scan Findings:\n{json.dumps(static_scan['findings'], ensure_ascii=False)}\n\n"
            f"Main Script:\n```\n{version.content}\n```\n\n"
            f"Rollback Script:\n```\n{version.rollback_content or '(none)'}\n```"
        )
        client = None
        try:
            client = AsyncOpenAI(
                base_url=provider.base_url.rstrip("/"),
                api_key=_resolve_provider_api_key(provider),
                timeout=float(settings.LLM_TIMEOUT_SEC),
                max_retries=1,
            )
            resp = await client.chat.completions.create(
                model=provider.model_name,
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.1,
            )
            parsed = _extract_json_object(resp.choices[0].message.content or "")
            llm_risk = str(parsed.get("risk_level") or "MEDIUM").upper()
            if llm_risk not in RISK_RANK:
                llm_risk = "MEDIUM"

            # Deterministic risk floor: LLM can NEVER downgrade deterministic security findings
            floor_risk = "CRITICAL" if static_scan["has_block"] else ("HIGH" if static_scan["has_confirm"] else "LOW")
            final_risk = llm_risk if RISK_RANK[llm_risk] >= RISK_RANK[floor_risk] else floor_risk

            mode = "llm"
            model_name = provider.model_name
            report = {
                "mode": mode,
                "model_name": model_name,
                "fallback_reason": None,
                "content_sha256": version.content_sha256,
                "risk_level": final_risk,
                "summary": str(parsed.get("summary") or "AI 已完成脚本行为与风险审计。"),
                "affected_paths": [str(p) for p in (parsed.get("affected_paths") or [])][:20],
                "affected_services": [str(s) for s in (parsed.get("affected_services") or [])][:20],
                "risky_commands": [
                    {
                        "rule_id": f["rule_id"],
                        "level": f["level"],
                        "target": f.get("target", "main"),
                        "line_no": f["line_no"],
                        "snippet": f["snippet"],
                        "reason": f["reason"],
                    }
                    for f in static_scan["findings"]
                ],
                "recommendations": [str(r) for r in (parsed.get("recommendations") or [])][:10],
                "audited_at": datetime.now(timezone.utc).isoformat(),
            }
        except Exception as exc:
            logger.warning("LLM audit failed (%s), falling back to rule-based auditor", type(exc).__name__)
            mode = "mock_fallback"
            fallback_reason = f"模型网关调用失败（{type(exc).__name__}），已自动切换为确定性规则增强审计模式"
        finally:
            if client is not None and hasattr(client, "close"):
                try:
                    await client.close()
                except Exception:
                    pass

    if report is None:
        report = _build_rule_based_audit_report(
            asset=asset,
            version=version,
            static_scan=static_scan,
            mode=mode,
            model_name=model_name,
            fallback_reason=fallback_reason,
        )

    return static_scan, report


def _auto_layout_dag(nodes: list[dict[str, Any]], edges: list[dict[str, Any]]) -> None:
    """Assign clean non-overlapping layered coordinates for React Flow."""
    indeg: dict[str, int] = {str(n["id"]): 0 for n in nodes}
    children: dict[str, list[str]] = {str(n["id"]): [] for n in nodes}
    for e in edges:
        src, tgt = str(e["source"]), str(e["target"])
        if src in children and tgt in indeg:
            children[src].append(tgt)
            indeg[tgt] += 1

    layer_of: dict[str, int] = {}
    queue = [nid for nid, d in indeg.items() if d == 0]
    for nid in queue:
        layer_of[nid] = 0
    idx = 0
    while idx < len(queue):
        curr = queue[idx]
        idx += 1
        for nxt in children.get(curr, []):
            layer_of[nxt] = max(layer_of.get(nxt, 0), layer_of.get(curr, 0) + 1)
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                queue.append(nxt)

    per_layer_count: dict[int, int] = {}
    for n in nodes:
        nid = str(n["id"])
        col = layer_of.get(nid, 0)
        row = per_layer_count.get(col, 0)
        per_layer_count[col] = row + 1
        n["position"] = {"x": 60 + col * 290, "y": 120 + row * 140}


def _build_offline_nl_dag(
    *,
    requirement: str,
    pub_versions: list[ScriptVersion],
    mcp_tools: list[dict[str, Any]],
    preferred_host_ids: list[str],
    include_approval_gate: bool,
) -> tuple[dict[str, Any], list[str]]:
    req_l = requirement.lower()
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    warnings: list[str] = []

    use_canary = any(k in req_l for k in ("灰度", "分批", "canary", "金丝雀"))
    use_rollback = any(k in req_l for k in ("回滚", "rollback"))

    # 1. Optional pre-check MCP node (READ only)
    read_mcp = [t for t in mcp_tools if str(t.get("permission_level") or "").upper() == "READ"]
    if any(k in req_l for k in ("告警", "监控", "zabbix", "prometheus", "日志", "巡检", "precheck")) and read_mcp:
        chosen_mcp = next(
            (t for t in read_mcp if t["connector_type"] in ("zabbix", "prometheus", "elasticsearch")),
            read_mcp[0],
        )
        nodes.append(
            {
                "id": "mcp_precheck",
                "type": "MCP_ACTION_NODE",
                "position": {"x": 60, "y": 120},
                "data": {
                    "label": f"前置只读检查 ({chosen_mcp['name']})",
                    "connector_id": chosen_mcp["connector_id"],
                    "tool_name": chosen_mcp["name"],
                    "args_binding": {},
                    "on_failure": "ABORT",
                },
            }
        )

    # 2. Match real PUBLISHED scripts (inspection/read_only first, then change/remediation)
    ro_scripts = [sv for sv in pub_versions if sv.asset and sv.asset.access_mode == AccessMode.READ_ONLY.value]
    wr_scripts = [sv for sv in pub_versions if sv.asset and sv.asset.access_mode == AccessMode.WRITE_CHANGE.value]

    def _pick_script(pool: list[ScriptVersion]) -> ScriptVersion | None:
        if not pool:
            return None
        for sv in pool:
            name_desc = f"{sv.asset.name if sv.asset else ''} {sv.asset.description if sv.asset else ''}".lower()
            if any(tok in name_desc for tok in ("nginx", "health", "inspect", "disk", "clean") if tok in req_l):
                return sv
        return pool[0]

    ro_pick = _pick_script(ro_scripts)
    wr_pick = _pick_script(wr_scripts)

    if ro_pick is not None:
        nodes.append(
            {
                "id": "script_precheck",
                "type": "SCRIPT_NODE",
                "position": {"x": 350, "y": 120},
                "data": {
                    "label": f"只读巡检：{ro_pick.asset.name}",
                    "script_asset_id": str(ro_pick.asset_id),
                    "script_version_id": str(ro_pick.id),
                    "host_ids": preferred_host_ids,
                    "params_binding": {},
                    "on_failure": "ABORT",
                },
            }
        )

    # 3. Approval gate before change/CI-CD steps
    if include_approval_gate or any(k in req_l for k in ("审批", "确认", "批准", "生产", "prd")):
        nodes.append(
            {
                "id": "manual_gate",
                "type": "APPROVAL_NODE",
                "position": {"x": 640, "y": 120},
                "data": {
                    "label": "变更经理人工确认",
                    "message": "请核验前置检查与变更影响范围后再放行下游步骤",
                },
            }
        )

    # 4. Change script node (if available and relevant) or fallback to another published script
    main_pick = wr_pick or (ro_pick if ro_pick and not nodes else None)
    if main_pick is not None and not any(
        n.get("type") == "SCRIPT_NODE" and n["data"].get("script_version_id") == str(main_pick.id) for n in nodes
    ):
        s_data: dict[str, Any] = {
            "label": f"受控变更：{main_pick.asset.name}",
            "script_asset_id": str(main_pick.asset_id),
            "script_version_id": str(main_pick.id),
            "host_ids": preferred_host_ids,
            "params_binding": {},
            "on_failure": "AUTO_ROLLBACK" if use_rollback else "ABORT",
        }
        if use_canary:
            s_data["batch_strategy"] = {
                "enabled": True,
                "batches": [1, "50%", "100%"],
                "pause_between_batches": True,
            }
        nodes.append(
            {
                "id": "script_execute",
                "type": "SCRIPT_NODE",
                "position": {"x": 930, "y": 120},
                "data": s_data,
            }
        )
    elif not any(n["type"] == "SCRIPT_NODE" for n in nodes):
        if not pub_versions:
            warnings.append(
                "当前脚本库尚无已定稿(PUBLISHED)脚本版本，已跳过 SCRIPT_NODE；请先前往「脚本工作台」完成审计、非生产实测并定稿脚本。"
            )

    # 5. Optional CI/CD WRITE MCP node if explicitly requested
    if any(k in req_l for k in ("gitlab", "jenkins", "流水线", "发布", "构建")):
        cicd_tool = next(
            (t for t in mcp_tools if t["name"] in ("trigger_pipeline", "trigger_build")),
            None,
        )
        if cicd_tool is not None:
            nodes.append(
                {
                    "id": "mcp_cicd_trigger",
                    "type": "MCP_ACTION_NODE",
                    "position": {"x": 1220, "y": 120},
                    "data": {
                        "label": f"触发发布 ({cicd_tool['connector_type']})",
                        "connector_id": cicd_tool["connector_id"],
                        "tool_name": cicd_tool["name"],
                        "args_binding": {"project_id": "101", "ref": "main"}
                        if cicd_tool["name"] == "trigger_pipeline"
                        else {"job_name": "prod-payment-config-sync"},
                        "on_failure": "ABORT",
                    },
                }
            )
            warnings.append("编排包含 WRITE 级 CI/CD MCP 节点，在 PRD 环境执行时将强制校验 ITSM 变更窗口门禁。")

    for i in range(len(nodes) - 1):
        edges.append({"id": f"e_{i + 1}", "source": nodes[i]["id"], "target": nodes[i + 1]["id"]})

    return {"nodes": nodes, "edges": edges}, warnings


async def generate_nl_workflow(
    db: AsyncSession,
    *,
    requirement: str,
    preferred_host_ids: list[str],
    include_approval_gate: bool,
) -> dict[str, Any]:
    """Assemble a verified DRAFT DAG strictly referencing real PUBLISHED scripts & enabled MCP tools."""
    pub_versions = list(
        (
            await db.execute(
                select(ScriptVersion)
                .join(ScriptAsset, ScriptVersion.asset_id == ScriptAsset.id)
                .options(selectinload(ScriptVersion.asset))
                .where(ScriptVersion.status == ScriptStatus.PUBLISHED.value)
                .order_by(ScriptVersion.published_at.desc())
            )
        )
        .scalars()
        .all()
    )
    pub_by_ver_id = {str(sv.id): sv for sv in pub_versions}

    mcp_tools = await mcp_registry.list_tools(db, enabled_only=True)
    mcp_by_key = {(str(t["connector_id"]), str(t["name"])): t for t in mcp_tools}

    if not pub_versions and not mcp_tools:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="暂无可用已定稿(PUBLISHED)脚本或已启用 MCP 工具，请先完成至少 1 个脚本定稿或注册 MCP 连接器后再组装编排",
        )

    provider = await _get_active_provider(db)
    mode = "mock"
    model_name = "builtin-nl-dag-v1"
    fallback_reason: str | None = None
    warnings: list[str] = []
    candidate_dag: dict[str, Any] | None = None
    suggested_name = f"ai-dag-{int(time.time()) % 10000}"
    description = f"[AI 自然语言组装] {requirement[:180]}"

    if provider is not None:
        script_catalog = [
            {
                "script_version_id": str(sv.id),
                "script_asset_id": str(sv.asset_id),
                "name": sv.asset.name if sv.asset else "",
                "version": sv.version,
                "access_mode": sv.asset.access_mode if sv.asset else "",
                "category": sv.asset.category if sv.asset else "",
                "description": sv.asset.description if sv.asset else "",
            }
            for sv in pub_versions
        ]
        mcp_catalog = [
            {
                "connector_id": t["connector_id"],
                "connector_name": t["connector_name"],
                "connector_type": t["connector_type"],
                "tool_name": t["name"],
                "permission_level": t["permission_level"],
                "description": t["description"],
            }
            for t in mcp_tools
        ]
        sys_prompt = (
            "You are an enterprise SRE Workflow Architect. Assemble a DAG workflow strictly using ONLY "
            "the provided PUBLISHED script_version_id values and enabled MCP tools.\n"
            "STRICT ANTI-HALLUCINATION RULES:\n"
            "1. Allowed node types: SCRIPT_NODE, MCP_ACTION_NODE, APPROVAL_NODE, BRANCH_NODE.\n"
            "2. Every SCRIPT_NODE MUST cite an exact `script_version_id` from `published_scripts`.\n"
            "3. Every MCP_ACTION_NODE MUST cite an exact `(connector_id, tool_name)` from `mcp_tools`.\n"
            "4. Never invent UUIDs. Return ONLY valid JSON: "
            "{\"suggested_name\": \"...\", \"description\": \"...\", \"nodes\": [...], \"edges\": [...]}"
        )
        user_prompt = (
            f"Requirement: {requirement}\n"
            f"Include Approval Gate: {include_approval_gate}\n"
            f"Preferred Host IDs: {json.dumps(preferred_host_ids)}\n"
            f"published_scripts:\n{json.dumps(script_catalog, ensure_ascii=False)}\n"
            f"mcp_tools:\n{json.dumps(mcp_catalog, ensure_ascii=False)}\n"
        )
        client = None
        try:
            client = AsyncOpenAI(
                base_url=provider.base_url.rstrip("/"),
                api_key=_resolve_provider_api_key(provider),
                timeout=float(settings.LLM_TIMEOUT_SEC),
                max_retries=1,
            )
            resp = await client.chat.completions.create(
                model=provider.model_name,
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.1,
            )
            parsed = _extract_json_object(resp.choices[0].message.content or "")
            if isinstance(parsed.get("nodes"), list):
                suggested_name = re.sub(r"[^a-zA-Z0-9._-]", "-", str(parsed.get("suggested_name") or suggested_name))[:100]
                description = str(parsed.get("description") or description)[:400]
                candidate_dag = {"nodes": parsed["nodes"], "edges": parsed.get("edges") or []}
                mode = "llm"
                model_name = provider.model_name
        except Exception as exc:
            logger.warning("LLM NL-to-DAG failed (%s), falling back to deterministic builder", type(exc).__name__)
            mode = "mock_fallback"
            fallback_reason = f"模型网关调用失败（{type(exc).__name__}），已自动切换为离线确定性编排组装模式"
        finally:
            if client is not None and hasattr(client, "close"):
                try:
                    await client.close()
                except Exception:
                    pass

    if candidate_dag is None:
        candidate_dag, offline_warns = _build_offline_nl_dag(
            requirement=requirement,
            pub_versions=pub_versions,
            mcp_tools=mcp_tools,
            preferred_host_ids=preferred_host_ids,
            include_approval_gate=include_approval_gate,
        )
        warnings.extend(offline_warns)

    # Anti-hallucination secondary validator: prune any non-PUBLISHED or non-existent IDs!
    verified_nodes: list[dict[str, Any]] = []
    ref_scripts: list[dict[str, Any]] = []
    ref_mcp: list[dict[str, Any]] = []

    for raw_n in candidate_dag.get("nodes") or []:
        if not isinstance(raw_n, dict):
            continue
        nid = str(raw_n.get("id") or f"node_{len(verified_nodes) + 1}").strip()
        ntype = str(raw_n.get("type") or "").strip()
        data = dict(raw_n.get("data") or {})

        if ntype == "SCRIPT_NODE":
            vid = str(data.get("script_version_id") or "").strip()
            sv = pub_by_ver_id.get(vid)
            if sv is None:
                warnings.append(f"已拦截并剔除未定稿或幻觉脚本节点 [{nid}] (script_version_id={vid or 'empty'})")
                continue
            data["script_asset_id"] = str(sv.asset_id)
            data["script_version_id"] = str(sv.id)
            if not data.get("host_ids") and preferred_host_ids:
                data["host_ids"] = preferred_host_ids
            data.setdefault("params_binding", {})
            data.setdefault("on_failure", "ABORT")
            data.setdefault("label", sv.asset.name if sv.asset else nid)
            ref_scripts.append(
                {
                    "asset_id": str(sv.asset_id),
                    "version_id": str(sv.id),
                    "name": sv.asset.name if sv.asset else "",
                    "version": sv.version,
                    "access_mode": sv.asset.access_mode if sv.asset else "",
                }
            )
            verified_nodes.append({"id": nid, "type": ntype, "position": raw_n.get("position") or {"x": 0, "y": 0}, "data": data})

        elif ntype == "MCP_ACTION_NODE":
            cid = str(data.get("connector_id") or "").strip()
            tname = str(data.get("tool_name") or "").strip()
            tmeta = mcp_by_key.get((cid, tname))
            if tmeta is None:
                warnings.append(f"已拦截并剔除无效 MCP 节点 [{nid}] ({cid}.{tname})")
                continue
            data.setdefault("args_binding", {})
            data.setdefault("on_failure", "ABORT")
            data.setdefault("label", f"{tmeta['connector_type']}.{tname}")
            if str(tmeta.get("permission_level") or "").upper() == "WRITE":
                warnings.append(f"节点 [{nid}] 引用 WRITE 级 MCP 工具 ({tname})，生产执行需提供已审批 ITSM 变更单。")
            ref_mcp.append(
                {
                    "connector_id": cid,
                    "connector_name": tmeta["connector_name"],
                    "tool_name": tname,
                    "permission_level": tmeta["permission_level"],
                }
            )
            verified_nodes.append({"id": nid, "type": ntype, "position": raw_n.get("position") or {"x": 0, "y": 0}, "data": data})

        elif ntype in ("APPROVAL_NODE", "BRANCH_NODE"):
            verified_nodes.append({"id": nid, "type": ntype, "position": raw_n.get("position") or {"x": 0, "y": 0}, "data": data})

    if not verified_nodes:
        # Fallback cleanly to deterministic offline assembly if LLM only hallucinated
        if mode == "llm":
            fallback_dag, fb_warns = _build_offline_nl_dag(
                requirement=requirement,
                pub_versions=pub_versions,
                mcp_tools=mcp_tools,
                preferred_host_ids=preferred_host_ids,
                include_approval_gate=include_approval_gate,
            )
            warnings.extend(fb_warns)
            return await generate_nl_workflow_from_verified(
                fallback_dag=fallback_dag,
                pub_by_ver_id=pub_by_ver_id,
                mcp_by_key=mcp_by_key,
                preferred_host_ids=preferred_host_ids,
                mode="mock_fallback",
                model_name=model_name,
                fallback_reason="模型生成的节点均未通过已定稿/真实连接器校核，已自动降级为确定性安全组装",
                suggested_name=suggested_name,
                description=description,
                warnings=warnings,
            )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="无法组装有效编排：请先发布至少 1 个脚本版本或启用至少 1 个 MCP 连接器",
        )

    valid_ids = {n["id"] for n in verified_nodes}
    verified_edges = [
        {
            "id": str(e.get("id") or f"e_{idx}"),
            "source": str(e["source"]),
            "target": str(e["target"]),
            **({"label": e["label"]} if e.get("label") else {}),
        }
        for idx, e in enumerate(candidate_dag.get("edges") or [], start=1)
        if isinstance(e, dict) and str(e.get("source")) in valid_ids and str(e.get("target")) in valid_ids and str(e.get("source")) != str(e.get("target"))
    ]
    if len(verified_nodes) > 1 and not verified_edges:
        verified_edges = [
            {"id": f"e_{i + 1}", "source": verified_nodes[i]["id"], "target": verified_nodes[i + 1]["id"]}
            for i in range(len(verified_nodes) - 1)
        ]

    _auto_layout_dag(verified_nodes, verified_edges)
    final_dag = {"nodes": verified_nodes, "edges": verified_edges}
    validate_dag_definition(final_dag)

    return {
        "mode": mode,
        "model_name": model_name,
        "fallback_reason": fallback_reason,
        "suggested_name": suggested_name,
        "description": description,
        "dag_definition": final_dag,
        "warnings": list(dict.fromkeys(warnings)),
        "referenced_published_scripts": ref_scripts,
        "referenced_mcp_tools": ref_mcp,
    }


async def generate_nl_workflow_from_verified(
    *,
    fallback_dag: dict[str, Any],
    pub_by_ver_id: dict[str, ScriptVersion],
    mcp_by_key: dict[tuple[str, str], dict[str, Any]],
    preferred_host_ids: list[str],
    mode: str,
    model_name: str,
    fallback_reason: str,
    suggested_name: str,
    description: str,
    warnings: list[str],
) -> dict[str, Any]:
    nodes = fallback_dag.get("nodes") or []
    edges = fallback_dag.get("edges") or []
    if not nodes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="无法组装有效编排：当前尚无已定稿(PUBLISHED)脚本或已启用 MCP 工具",
        )
    ref_scripts = []
    ref_mcp = []
    for n in nodes:
        d = n.get("data") or {}
        if n["type"] == "SCRIPT_NODE":
            sv = pub_by_ver_id.get(str(d.get("script_version_id") or ""))
            if sv:
                if not d.get("host_ids") and preferred_host_ids:
                    d["host_ids"] = preferred_host_ids
                ref_scripts.append(
                    {
                        "asset_id": str(sv.asset_id),
                        "version_id": str(sv.id),
                        "name": sv.asset.name if sv.asset else "",
                        "version": sv.version,
                        "access_mode": sv.asset.access_mode if sv.asset else "",
                    }
                )
        elif n["type"] == "MCP_ACTION_NODE":
            tm = mcp_by_key.get((str(d.get("connector_id") or ""), str(d.get("tool_name") or "")))
            if tm:
                ref_mcp.append(
                    {
                        "connector_id": str(d["connector_id"]),
                        "connector_name": tm["connector_name"],
                        "tool_name": str(d["tool_name"]),
                        "permission_level": tm["permission_level"],
                    }
                )
    _auto_layout_dag(nodes, edges)
    validate_dag_definition({"nodes": nodes, "edges": edges})
    return {
        "mode": mode,
        "model_name": model_name,
        "fallback_reason": fallback_reason,
        "suggested_name": suggested_name,
        "description": description,
        "dag_definition": {"nodes": nodes, "edges": edges},
        "warnings": list(dict.fromkeys(warnings)),
        "referenced_published_scripts": ref_scripts,
        "referenced_mcp_tools": ref_mcp,
    }


def _classify_failure_bucket(text: str, status_val: str) -> tuple[str, str, list[str]]:
    t = text.lower()
    if status_val == ExecutionStatus.BLOCKED.value or "block" in t or "熔断" in text or "高危" in text:
        return (
            "高危命令安全护栏熔断 (BLOCKED)",
            "最终渲染脚本或回滚脚本命中 BLOCK 级高危指令，执行引擎在下发前物理阻断。",
            ["检查输入参数与脚本模板，移除禁用危险命令（如 rm -rf /、mkfs 等）", "核查全量审计日志中的 COMMAND_BLOCKED 明细"],
        )
    if any(k in t for k in ("permission denied", "authentication", "unauthorized", "sudo", "auth")):
        return (
            "SSH/WinRM 认证或系统权限不足",
            "目标主机凭据鉴权失败，或执行账号缺少目标目录/服务的 sudo 操作权限。",
            ["核对凭证库中绑定的账号密码/私钥是否已轮换", "检查目标主机 sudoers 或文件 ACL 授权"],
        )
    if any(k in t for k in ("no space left", "disk quota", "enospc")):
        return (
            "目标主机磁盘空间耗尽",
            "脚本写入或临时文件生成因文件系统剩余空间不足而中止。",
            ["先使用只读巡检脚本确认 df -hP 满盘挂载点", "通过受控日志清理脚本释放过期归档空间"],
        )
    if any(k in t for k in ("timed out", "timeout", "connection refused", "no route to host", "unreachable", "connect")):
        return (
            "目标主机网络不可达或执行超时",
            "SSH/WinRM 通道握手失败、端口未放行或脚本运行超过 timeout_sec 限制。",
            ["在主机资产页执行单机 SSH 连通性探测", "检查目标机 22/5985 端口防火墙策略或调大超时时间"],
        )
    if any(k in t for k in ("command not found", "no such file or directory", "not recognized")):
        return (
            "目标主机缺少依赖命令或配置路径不存在",
            "脚本引用的二进制工具未安装或传入的配置文件路径与实际主机环境不匹配。",
            ["核对参数绑定中的文件路径与目标主机 OS 发行版", "在非生产靶机验证前置环境依赖"],
        )
    return (
        "业务脚本或节点非零退出异常",
        "脚本执行过程中返回非 0 退出码或断言检查未通过。",
        ["展开对应主机终端日志定位具体失败命令行", "若需修复请先在非生产环境验证修正版本"],
    )


async def analyze_execution_failure(
    db: AsyncSession,
    *,
    execution: JobExecution,
    force_refresh: bool = False,
) -> dict[str, Any]:
    failed_tasks = [
        t
        for t in (execution.host_tasks or [])
        if t.status in (ExecutionStatus.FAILED.value, ExecutionStatus.BLOCKED.value)
        or (t.exit_code is not None and t.exit_code != 0)
    ]
    failed_nodes = [
        ns
        for k, ns in (execution.node_states or {}).items()
        if k != "_meta" and isinstance(ns, dict) and ns.get("status") in (ExecutionStatus.FAILED.value, ExecutionStatus.BLOCKED.value)
    ]

    if (
        execution.status not in (ExecutionStatus.FAILED.value, ExecutionStatus.BLOCKED.value)
        and not failed_tasks
        and not failed_nodes
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"当前作业状态为 [{execution.status}] 且无失败/阻断任务，无需执行报错聚类归因",
        )

    if execution.ai_failure_analysis and not force_refresh:
        return execution.ai_failure_analysis

    # Collect & redact up to 1500 chars per failed host/node BEFORE passing to any model
    sanitized_samples: list[dict[str, Any]] = []
    for t in failed_tasks[:30]:
        combined_err = "\n".join(part for part in (t.error_message, t.stderr_log, t.stdout_log) if part)
        snippet = str(sanitize_for_llm(combined_err[-1500:]))
        sanitized_samples.append(
            {
                "hostname": t.host_hostname,
                "node_id": t.node_id,
                "env_tag": t.host_env_tag,
                "status": t.status,
                "exit_code": t.exit_code,
                "log_tail": snippet,
            }
        )
    if not sanitized_samples and failed_nodes:
        for fn in failed_nodes:
            err_txt = str(sanitize_for_llm(str(fn.get("error") or fn.get("stdout") or "节点执行失败")[-1500:]))
            sanitized_samples.append(
                {
                    "hostname": f"DAG节点:{fn.get('label') or fn.get('id')}",
                    "node_id": fn.get("id"),
                    "env_tag": execution.target_env,
                    "status": fn.get("status"),
                    "exit_code": fn.get("exit_code"),
                    "log_tail": err_txt,
                }
            )

    provider = await _get_active_provider(db)
    mode = "mock"
    model_name = "builtin-failure-cluster-v1"
    fallback_reason: str | None = None
    analysis: dict[str, Any] | None = None

    if provider is not None:
        sys_prompt = (
            "You are a senior SRE incident analyst. Cluster the sanitized host failure logs below by root cause.\n"
            "Return ONLY strict JSON:\n"
            "{\n"
            "  \"overall_summary\": \"Chinese summary of failure distribution\",\n"
            "  \"failure_clusters\": [\n"
            "    {\n"
            "      \"cluster_title\": \"...\",\n"
            "      \"count\": 1,\n"
            "      \"affected_hosts\": [\"host1\"],\n"
            "      \"exit_codes\": [1],\n"
            "      \"root_cause\": \"...\",\n"
            "      \"evidence_snippet\": \"...\",\n"
            "      \"suggested_actions\": [\"...\"]\n"
            "    }\n"
            "  ],\n"
            "  \"recommended_next_step\": \"...\"\n"
            "}"
        )
        user_prompt = (
            f"Execution ID: {execution.id}\n"
            f"Target Env: {execution.target_env} | Status: {execution.status}\n"
            f"Sanitized Failure Samples:\n{json.dumps(sanitized_samples, ensure_ascii=False)}"
        )
        client = None
        try:
            client = AsyncOpenAI(
                base_url=provider.base_url.rstrip("/"),
                api_key=_resolve_provider_api_key(provider),
                timeout=float(settings.LLM_TIMEOUT_SEC),
                max_retries=1,
            )
            resp = await client.chat.completions.create(
                model=provider.model_name,
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.1,
            )
            parsed = _extract_json_object(resp.choices[0].message.content or "")
            clusters = parsed.get("failure_clusters")
            if isinstance(clusters, list) and clusters:
                analysis = {
                    "mode": "llm",
                    "model_name": provider.model_name,
                    "fallback_reason": None,
                    "execution_id": str(execution.id),
                    "overall_summary": str(parsed.get("overall_summary") or "已完成批量报错日志 AI 聚类归因。"),
                    "failure_clusters": sanitize_for_llm(clusters),
                    "recommended_next_step": str(parsed.get("recommended_next_step") or "请按上述根因簇逐一核查并修复。"),
                    "analyzed_at": datetime.now(timezone.utc).isoformat(),
                }
        except Exception as exc:
            logger.warning("LLM failure clustering failed (%s), using deterministic clusterer", type(exc).__name__)
            mode = "mock_fallback"
            fallback_reason = f"模型网关调用失败（{type(exc).__name__}），已自动切换为离线确定性错误模式聚类"
        finally:
            if client is not None and hasattr(client, "close"):
                try:
                    await client.close()
                except Exception:
                    pass

    if analysis is None:
        buckets: dict[str, dict[str, Any]] = {}
        for smp in sanitized_samples:
            title, root_cause, actions = _classify_failure_bucket(smp["log_tail"], smp["status"])
            b = buckets.setdefault(
                title,
                {
                    "cluster_title": title,
                    "count": 0,
                    "affected_hosts": [],
                    "exit_codes": [],
                    "root_cause": root_cause,
                    "evidence_snippet": smp["log_tail"][:260] or "(无详细输出)",
                    "suggested_actions": actions,
                },
            )
            b["count"] += 1
            if smp["hostname"] not in b["affected_hosts"]:
                b["affected_hosts"].append(smp["hostname"])
            if smp["exit_code"] not in b["exit_codes"]:
                b["exit_codes"].append(smp["exit_code"])

        clusters_list = sorted(buckets.values(), key=lambda c: c["count"], reverse=True)
        analysis = {
            "mode": mode,
            "model_name": model_name,
            "fallback_reason": fallback_reason,
            "execution_id": str(execution.id),
            "overall_summary": (
                f"共检测到 {len(sanitized_samples)} 条失败/阻断记录，已自动聚类归因为 {len(clusters_list)} 种根因模式。"
            ),
            "failure_clusters": clusters_list,
            "recommended_next_step": (
                f"建议优先处理命中主机最多的根因簇「{clusters_list[0]['cluster_title']}」，"
                "可在 AI 排障助手中携带本执行上下文进一步追查。"
                if clusters_list
                else "请核查终端日志明细。"
            ),
            "analyzed_at": datetime.now(timezone.utc).isoformat(),
        }

    execution.ai_failure_analysis = analysis
    flag_modified(execution, "ai_failure_analysis")
    return analysis
