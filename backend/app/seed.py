import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.core.config import settings
from app.core.database import AsyncSessionLocal
from app.core.security import encrypt_secret, hash_password
from app.models.asset import AuthType, Credential, EnvTag, Host, HostStatus, OsFamily
from app.models.asset_bridge import AssetSyncPipeline, AssetSyncTargetType, ConflictPolicy
from app.models.execution import ExecutionStatus, ExecutionType, JobExecution, TriggerSource
from app.models.itsm import ITSMConnector, ITSMConnectorType, ITSMTicketType, MockITSMTicket
from app.models.mcp import (
    AlertSeverity,
    AlertStatus,
    ConnectionMode,
    MCPConnector,
    MCPConnectorCategory,
    MCPConnectorType,
    MCPHealthStatus,
    UnifiedAlert,
)
from app.models.notification import NotificationChannel, NotificationChannelType
from app.models.schedule import InspectionReport, ScheduledJob, ScheduledJobType
from app.models.script import (
    AccessMode,
    ScriptAsset,
    ScriptCategory,
    ScriptLanguage,
    ScriptSourceType,
    ScriptStatus,
    ScriptVersion,
)
from app.models.user import User, UserRole
from app.models.workflow import WorkflowStatus, WorkflowTemplate
from app.services.agent_service import ensure_builtin_agents
from app.services.chatops_service import mask_webhook_url
from app.services.command_guard import compute_version_sha256, scan_script_content
from app.services.itsm_adapter import ITSM_PRESET_TEMPLATES
from app.services.rag_service import ensure_builtin_knowledge_base
from app.services.scheduler_service import parse_and_next_cron

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("aiops.seed")


async def seed_database() -> None:
    async with AsyncSessionLocal() as db:
        # 1. Always ensure default admin exists
        admin_result = await db.execute(select(User).where(User.username == "admin"))
        admin = admin_result.scalar_one_or_none()
        if admin is None:
            admin = User(
                username="admin",
                password_hash=hash_password(settings.ADMIN_INIT_PASSWORD),
                display_name="系统管理员",
                role=UserRole.ADMIN.value,
                is_active=True,
            )
            db.add(admin)
            await db.flush()
            logger.info("Created default admin user 'admin'")

        # 2. Demo RBAC users, encrypted sandbox credential & 2 sandbox target hosts
        if settings.ENABLE_DEMO_SEED:
            demo_users = [
                ("operator", "张运维（运维工程师）", UserRole.OPERATOR.value, "Operator!2026"),
                ("reviewer", "李评审（变更评审员）", UserRole.REVIEWER.value, "Reviewer!2026"),
                ("auditor", "王审计（合规审计员）", UserRole.AUDITOR.value, "Auditor!2026"),
            ]
            for uname, dname, role, pwd in demo_users:
                exists = (await db.execute(select(User).where(User.username == uname))).scalar_one_or_none()
                if exists is None:
                    db.add(
                        User(
                            username=uname,
                            password_hash=hash_password(pwd),
                            display_name=dname,
                            role=role,
                            is_active=True,
                        )
                    )
                    logger.info("Created demo user '%s' with role '%s'", uname, role)

            cred_name = "demo-sandbox-ssh"
            cred = (await db.execute(select(Credential).where(Credential.name == cred_name))).scalar_one_or_none()
            if cred is None:
                ciphertext, nonce = encrypt_secret(settings.DEMO_SSH_PASSWORD)
                cred = Credential(
                    name=cred_name,
                    description="内置演练 Linux 靶机通用 SSH 凭证（AES-256-GCM 加密存储）",
                    auth_type=AuthType.PASSWORD.value,
                    username=settings.DEMO_SSH_USER,
                    secret_ciphertext=ciphertext,
                    secret_nonce=nonce,
                    provider_type="local_vault",
                    created_by=admin.id,
                )
                db.add(cred)
                await db.flush()
                logger.info("Created demo encrypted credential '%s'", cred_name)

            demo_hosts = [
                {
                    "ci_id": "ci-dev-01",
                    "hostname": "target-dev-01",
                    "ip": "target-dev-01",
                    "port": 22,
                    "os_family": OsFamily.LINUX.value,
                    "os_distro": "Ubuntu 24.04 LTS",
                    "env_tag": EnvTag.DEV.value,
                    "tags": {"app": "order-service", "zone": "demo-sandbox", "owner": "ops-team"},
                },
                {
                    "ci_id": "ci-prd-01",
                    "hostname": "target-prd-01",
                    "ip": "target-prd-01",
                    "port": 22,
                    "os_family": OsFamily.LINUX.value,
                    "os_distro": "Ubuntu 24.04 LTS",
                    "env_tag": EnvTag.PRD.value,
                    "tags": {"app": "payment-gateway", "zone": "demo-sandbox", "tier": "core"},
                },
            ]
            for h_cfg in demo_hosts:
                host = (await db.execute(select(Host).where(Host.ci_id == h_cfg["ci_id"]))).scalar_one_or_none()
                if host is None:
                    db.add(
                        Host(
                            ci_id=h_cfg["ci_id"],
                            hostname=h_cfg["hostname"],
                            ip=h_cfg["ip"],
                            port=h_cfg["port"],
                            os_family=h_cfg["os_family"],
                            os_distro=h_cfg["os_distro"],
                            env_tag=h_cfg["env_tag"],
                            credential_id=cred.id,
                            tags=h_cfg["tags"],
                            status=HostStatus.UNKNOWN.value,
                        )
                    )
                    logger.info("Created demo host '%s' (%s)", h_cfg["hostname"], h_cfg["env_tag"])

            operator_user = (await db.execute(select(User).where(User.username == "operator"))).scalar_one_or_none()
            author_id = operator_user.id if operator_user else admin.id

            demo_scripts = [
                {
                    "name": "linux-system-health-inspection",
                    "description": "Linux 主机 CPU / 内存 / 磁盘水位只读日常巡检脚本",
                    "category": ScriptCategory.INSPECTION.value,
                    "language": ScriptLanguage.BASH.value,
                    "os_family": OsFamily.LINUX.value,
                    "access_mode": AccessMode.READ_ONLY.value,
                    "content": (
                        "#!/usr/bin/env bash\n"
                        "set -euo pipefail\n\n"
                        "DISK_WARN_PCT=\"${DISK_WARN_PCT:-80}\"\n"
                        "echo \"[1/3] Hostname & Kernel:\"\n"
                        "hostname && uname -srm\n"
                        "echo \"[2/3] Memory & Disk Usage (Warn >= ${DISK_WARN_PCT}%):\"\n"
                        "free -h\n"
                        "df -hP\n"
                        "echo \"[3/3] Top 5 CPU Processes:\"\n"
                        "ps -eo pid,comm,%cpu,%mem --sort=-%cpu | head -n 6\n"
                    ),
                    "rollback_content": "#!/usr/bin/env bash\necho '[INFO] Read-only inspection requires no rollback.'\n",
                    "params_schema": {
                        "parameters": [
                            {
                                "name": "DISK_WARN_PCT",
                                "type": "number",
                                "required": False,
                                "default": "80",
                                "secret": False,
                                "description": "磁盘使用率巡检告警阈值（%）",
                            }
                        ]
                    },
                },
                {
                    "name": "nginx-config-safe-reload",
                    "description": "Nginx 生产配置变更前自动备份、语法校验与平滑重载脚本",
                    "category": ScriptCategory.CHANGE.value,
                    "language": ScriptLanguage.BASH.value,
                    "os_family": OsFamily.LINUX.value,
                    "access_mode": AccessMode.WRITE_CHANGE.value,
                    "content": (
                        "#!/usr/bin/env bash\n"
                        "set -euo pipefail\n\n"
                        "NGINX_CONF=\"${NGINX_CONF:-/etc/nginx/nginx.conf}\"\n"
                        "BACKUP_DIR=\"${BACKUP_DIR:-/var/backups/nginx}\"\n"
                        "TS=\"$(date +%Y%m%d%H%M%S)\"\n\n"
                        "echo \"[1/3] Backing up ${NGINX_CONF}...\"\n"
                        "mkdir -p \"${BACKUP_DIR}\"\n"
                        "cp -a \"${NGINX_CONF}\" \"${BACKUP_DIR}/nginx.conf.${TS}.bak\"\n\n"
                        "echo \"[2/3] Validating syntax with nginx -t...\"\n"
                        "nginx -t -c \"${NGINX_CONF}\"\n\n"
                        "echo \"[3/3] Smoothly reloading nginx...\"\n"
                        "systemctl reload nginx\n"
                    ),
                    "rollback_content": (
                        "#!/usr/bin/env bash\n"
                        "set -euo pipefail\n"
                        "BACKUP_FILE=\"${BACKUP_FILE:?Provide backup file path}\"\n"
                        "NGINX_CONF=\"${NGINX_CONF:-/etc/nginx/nginx.conf}\"\n"
                        "cp -a \"${BACKUP_FILE}\" \"${NGINX_CONF}\"\n"
                        "nginx -t -c \"${NGINX_CONF}\" && systemctl reload nginx\n"
                    ),
                    "params_schema": {
                        "parameters": [
                            {
                                "name": "NGINX_CONF",
                                "type": "string",
                                "required": True,
                                "default": "/etc/nginx/nginx.conf",
                                "secret": False,
                                "description": "Nginx 主配置文件路径",
                            },
                            {
                                "name": "BACKUP_DIR",
                                "type": "string",
                                "required": False,
                                "default": "/var/backups/nginx",
                                "secret": False,
                                "description": "备份目录",
                            },
                        ]
                    },
                },
            ]
            for sc in demo_scripts:
                exists_asset = (
                    await db.execute(select(ScriptAsset).where(ScriptAsset.name == sc["name"]))
                ).scalar_one_or_none()
                if exists_asset is None:
                    asset_obj = ScriptAsset(
                        name=sc["name"],
                        description=sc["description"],
                        category=sc["category"],
                        language=sc["language"],
                        os_family=sc["os_family"],
                        access_mode=sc["access_mode"],
                        owner_id=author_id,
                    )
                    db.add(asset_obj)
                    await db.flush()
                    ver_obj = ScriptVersion(
                        asset_id=asset_obj.id,
                        version="v1.0.0",
                        content=sc["content"],
                        rollback_content=sc["rollback_content"],
                        params_schema=sc["params_schema"],
                        source_type=ScriptSourceType.MANUAL.value,
                        status=ScriptStatus.DRAFT.value,
                        content_sha256=compute_version_sha256(sc["content"], sc["rollback_content"]),
                        static_scan_result=scan_script_content(sc["content"], sc["language"], sc["rollback_content"]),
                        created_by=author_id,
                        last_edited_by=author_id,
                    )
                    db.add(ver_obj)
                    logger.info("Created demo script asset '%s' (v1.0.0 DRAFT)", sc["name"])

            # 3. Seed default Mock ITSM Connector & Demo Change Tickets (Sprint 4)
            conn_name = "demo-mock-itsm"
            itsm_conn = (
                await db.execute(select(ITSMConnector).where(ITSMConnector.name == conn_name))
            ).scalar_one_or_none()
            if itsm_conn is None:
                wh_cipher, wh_nonce = encrypt_secret("demo-itsm-webhook-token-2026")
                itsm_conn = ITSMConnector(
                    name=conn_name,
                    connector_type=ITSMConnectorType.MOCK_ITSM.value,
                    base_url="internal://mock-itsm",
                    webhook_secret_ciphertext=wh_cipher,
                    webhook_secret_nonce=wh_nonce,
                    field_mapping=ITSM_PRESET_TEMPLATES[ITSMConnectorType.MOCK_ITSM.value],
                    is_default=True,
                    enabled=True,
                    created_by=admin.id,
                )
                db.add(itsm_conn)
                await db.flush()
                logger.info("Created default Mock ITSM connector '%s'", conn_name)

            now = datetime.now(timezone.utc)
            demo_tickets = [
                {
                    "ticket_no": "CHG20261209001",
                    "ticket_type": ITSMTicketType.CHANGE.value,
                    "title": "生产支付网关 target-prd-01 Nginx 配置安全变更（已审批窗口内）",
                    "status": "SCHEDULED_FOR_IMPLEMENTATION",
                    "window_start": now - timedelta(hours=2),
                    "window_end": now + timedelta(days=7),
                    "related_ci_ids": ["ci-prd-01"],
                },
                {
                    "ticket_no": "CHG20261209002",
                    "ticket_type": ITSMTicketType.CHANGE.value,
                    "title": "未审批生产变更单（用于演练门禁拦截效果）",
                    "status": "PENDING_APPROVAL",
                    "window_start": now - timedelta(hours=1),
                    "window_end": now + timedelta(hours=4),
                    "related_ci_ids": ["ci-prd-01"],
                },
            ]
            for tk in demo_tickets:
                exists_tk = (
                    await db.execute(select(MockITSMTicket).where(MockITSMTicket.ticket_no == tk["ticket_no"]))
                ).scalar_one_or_none()
                if exists_tk is None:
                    db.add(
                        MockITSMTicket(
                            ticket_no=tk["ticket_no"],
                            ticket_type=tk["ticket_type"],
                            title=tk["title"],
                            status=tk["status"],
                            window_start=tk["window_start"],
                            window_end=tk["window_end"],
                            related_ci_ids=tk["related_ci_ids"],
                            worklogs=[],
                            created_by=admin.id,
                        )
                    )
                    logger.info("Created demo Mock ITSM ticket '%s'", tk["ticket_no"])
                elif tk["ticket_no"] == "CHG20261209001":
                    # Auto-refresh demo approved change window if expiring within 24h so demos stay working
                    win_end = exists_tk.window_end
                    if win_end and win_end.tzinfo is None:
                        win_end = win_end.replace(tzinfo=timezone.utc)
                    if win_end is None or win_end < now + timedelta(days=1):
                        exists_tk.status = "SCHEDULED_FOR_IMPLEMENTATION"
                        exists_tk.window_start = now - timedelta(hours=2)
                        exists_tk.window_end = now + timedelta(days=7)

            # 4. Seed 1 Demo DAG Workflow Template
            wf_name = "linux-inspect-approve-change-dag"
            exists_wf = (
                await db.execute(select(WorkflowTemplate).where(WorkflowTemplate.name == wf_name))
            ).scalar_one_or_none()
            if exists_wf is None:
                inspect_asset = (
                    await db.execute(
                        select(ScriptAsset).where(ScriptAsset.name == "linux-system-health-inspection")
                    )
                ).scalar_one_or_none()
                dev_host_obj = (await db.execute(select(Host).where(Host.ci_id == "ci-dev-01"))).scalar_one_or_none()
                inspect_ver = None
                if inspect_asset is not None:
                    inspect_ver = (
                        await db.execute(
                            select(ScriptVersion).where(ScriptVersion.asset_id == inspect_asset.id).limit(1)
                        )
                    ).scalar_one_or_none()

                dev_ids = [str(dev_host_obj.id)] if dev_host_obj else []
                ver_id_str = str(inspect_ver.id) if inspect_ver else ""
                asset_id_str = str(inspect_asset.id) if inspect_asset else ""

                db.add(
                    WorkflowTemplate(
                        name=wf_name,
                        description="标准受控运维编排示例：前置主机巡检 → 人工变更确认卡点 → 后置健康复核",
                        version="v1.0.0",
                        status=WorkflowStatus.DRAFT.value,
                        dag_definition={
                            "nodes": [
                                {
                                    "id": "pre_check",
                                    "type": "SCRIPT_NODE",
                                    "position": {"x": 60, "y": 140},
                                    "data": {
                                        "label": "1. 前置健康巡检",
                                        "script_asset_id": asset_id_str,
                                        "script_version_id": ver_id_str,
                                        "host_ids": dev_ids,
                                        "params_binding": {"DISK_WARN_PCT": "80"},
                                        "on_failure": "ABORT",
                                    },
                                },
                                {
                                    "id": "manual_gate",
                                    "type": "APPROVAL_NODE",
                                    "position": {"x": 360, "y": 140},
                                    "data": {
                                        "label": "2. 变更经理人工确认",
                                        "message": "请确认前置巡检指标正常后放行下游步骤",
                                    },
                                },
                                {
                                    "id": "post_verify",
                                    "type": "SCRIPT_NODE",
                                    "position": {"x": 660, "y": 140},
                                    "data": {
                                        "label": "3. 变更后健康复核",
                                        "script_asset_id": asset_id_str,
                                        "script_version_id": ver_id_str,
                                        "host_ids": dev_ids,
                                        "params_binding": {"DISK_WARN_PCT": "85"},
                                        "on_failure": "ABORT",
                                    },
                                },
                            ],
                            "edges": [
                                {"id": "e1", "source": "pre_check", "target": "manual_gate"},
                                {"id": "e2", "source": "manual_gate", "target": "post_verify"},
                            ],
                        },
                        created_by=author_id,
                    )
                )
                logger.info("Created demo workflow template '%s'", wf_name)

            # 5. Seed M2 Demo MCP Connectors (6 Flagship Adapters in demo_mock mode)
            demo_mcp_specs = [
                {
                    "name": "demo-zabbix-prod",
                    "category": MCPConnectorCategory.MONITORING.value,
                    "connector_type": MCPConnectorType.ZABBIX.value,
                    "base_url": "https://zabbix.demo.local/api_jsonrpc.php",
                    "external_ui_url": "https://zabbix.demo.local",
                    "auth_config": {"token": "demo-zabbix-api-token-2026"},
                    "webhook_secret": "demo-zabbix-webhook-2026",
                    "extra_config": {"default_group": "PRD-Payment-Gateway"},
                },
                {
                    "name": "demo-prometheus-k8s",
                    "category": MCPConnectorCategory.MONITORING.value,
                    "connector_type": MCPConnectorType.PROMETHEUS.value,
                    "base_url": "https://prometheus.demo.local",
                    "external_ui_url": "https://prometheus.demo.local/alerts",
                    "auth_config": {"token": "demo-prom-bearer-2026"},
                    "webhook_secret": "demo-prom-webhook-2026",
                    "extra_config": {"cluster": "prod-k8s-01"},
                },
                {
                    "name": "demo-elk-central",
                    "category": MCPConnectorCategory.LOGGING.value,
                    "connector_type": MCPConnectorType.ELASTICSEARCH.value,
                    "base_url": "https://es.demo.local:9200",
                    "external_ui_url": "https://kibana.demo.local/app/discover",
                    "auth_config": {"api_key": "demo-es-api-key-2026"},
                    "webhook_secret": None,
                    "extra_config": {"default_index": "app-logs-*"},
                },
                {
                    "name": "demo-gitlab-enterprise",
                    "category": MCPConnectorCategory.CICD.value,
                    "connector_type": MCPConnectorType.GITLAB.value,
                    "base_url": "https://gitlab.demo.local",
                    "external_ui_url": "https://gitlab.demo.local/platform-ops",
                    "auth_config": {"token": "demo-gitlab-pat-2026"},
                    "webhook_secret": None,
                    "extra_config": {"group": "platform-ops", "default_project_id": "101"},
                },
                {
                    "name": "demo-jenkins-release",
                    "category": MCPConnectorCategory.CICD.value,
                    "connector_type": MCPConnectorType.JENKINS.value,
                    "base_url": "https://jenkins.demo.local",
                    "external_ui_url": "https://jenkins.demo.local/blue",
                    "auth_config": {"username": "ci-bot", "password": "demo-jenkins-token-2026"},
                    "webhook_secret": None,
                    "extra_config": {"folder": "prod-release"},
                },
                {
                    "name": "demo-bmc-discovery",
                    "category": MCPConnectorCategory.DISCOVERY.value,
                    "connector_type": MCPConnectorType.BMC_DISCOVERY.value,
                    "base_url": "https://discovery.demo.local",
                    "external_ui_url": "https://discovery.demo.local/ui/Discovery",
                    "auth_config": {"token": "demo-bmc-discovery-token-2026"},
                    "webhook_secret": "demo-discovery-ingest-2026",
                    "extra_config": {"query": "SEARCH Host SHOW key, name, os, os_version, ip_addr, ram, num_processors"},
                },
            ]
            seeded_conns: dict[str, MCPConnector] = {}
            for spec in demo_mcp_specs:
                conn_obj = (
                    await db.execute(select(MCPConnector).where(MCPConnector.name == spec["name"]))
                ).scalar_one_or_none()
                if conn_obj is None:
                    a_cipher, a_nonce = encrypt_secret(json.dumps(spec["auth_config"]))
                    w_cipher, w_nonce = (
                        encrypt_secret(spec["webhook_secret"]) if spec["webhook_secret"] else (None, None)
                    )
                    conn_obj = MCPConnector(
                        name=spec["name"],
                        category=spec["category"],
                        connector_type=spec["connector_type"],
                        connection_mode=ConnectionMode.DEMO_MOCK.value,
                        base_url=spec["base_url"],
                        external_ui_url=spec["external_ui_url"],
                        auth_config_ciphertext=a_cipher,
                        auth_config_nonce=a_nonce,
                        webhook_secret_ciphertext=w_cipher,
                        webhook_secret_nonce=w_nonce,
                        extra_config=spec["extra_config"],
                        enabled=True,
                        last_health_status=MCPHealthStatus.OK.value,
                        last_health_message="Demo Mock 演练连接正常",
                        last_checked_at=now,
                        created_by=admin.id,
                    )
                    db.add(conn_obj)
                    await db.flush()
                    logger.info("Created demo MCP connector '%s'", spec["name"])
                seeded_conns[spec["name"]] = conn_obj

            # 6. Seed 4 realistic Unified Alerts
            zbx_conn = seeded_conns.get("demo-zabbix-prod")
            prom_conn = seeded_conns.get("demo-prometheus-k8s")
            demo_alerts = [
                {
                    "fingerprint": "demo-fp-prd-nginx-5xx",
                    "connector_id": zbx_conn.id if zbx_conn else None,
                    "source_type": "zabbix",
                    "external_alert_id": "zbx-evt-9001",
                    "title": "支付网关 Nginx Upstream 5xx 错误率突增 (3.7%)",
                    "severity": AlertSeverity.CRITICAL.value,
                    "status": AlertStatus.FIRING.value,
                    "host_ci_id": "ci-prd-01",
                    "hostname": "target-prd-01",
                    "env_tag": EnvTag.PRD.value,
                    "metric_summary": {"error_rate_pct": 3.7, "qps": 1420, "upstream": "10.12.4.18:8443"},
                    "fired_at": now - timedelta(minutes=6),
                },
                {
                    "fingerprint": "demo-fp-prd-disk-high",
                    "connector_id": zbx_conn.id if zbx_conn else None,
                    "source_type": "zabbix",
                    "external_alert_id": "zbx-evt-9002",
                    "title": "/var/log 分区磁盘使用率达 88.4%（告警阈值 85%）",
                    "severity": AlertSeverity.HIGH.value,
                    "status": AlertStatus.FIRING.value,
                    "host_ci_id": "ci-prd-01",
                    "hostname": "target-prd-01",
                    "env_tag": EnvTag.PRD.value,
                    "metric_summary": {"disk_used_pct": 88.4, "mount": "/var/log"},
                    "fired_at": now - timedelta(minutes=19),
                },
                {
                    "fingerprint": "demo-fp-dev-jvm-mem",
                    "connector_id": prom_conn.id if prom_conn else None,
                    "source_type": "prometheus",
                    "external_alert_id": "prom-evt-301",
                    "title": "订单测试节点内存水位波动 (76.2%)",
                    "severity": AlertSeverity.WARNING.value,
                    "status": AlertStatus.FIRING.value,
                    "host_ci_id": "ci-dev-01",
                    "hostname": "target-dev-01",
                    "env_tag": EnvTag.DEV.value,
                    "metric_summary": {"mem_used_pct": 76.2},
                    "fired_at": now - timedelta(minutes=28),
                },
                {
                    "fingerprint": "demo-fp-dev-probe-recovered",
                    "connector_id": prom_conn.id if prom_conn else None,
                    "source_type": "prometheus",
                    "external_alert_id": "prom-evt-299",
                    "title": "订单测试服务健康探针延迟恢复正常",
                    "severity": AlertSeverity.INFO.value,
                    "status": AlertStatus.RESOLVED.value,
                    "host_ci_id": "ci-dev-01",
                    "hostname": "target-dev-01",
                    "env_tag": EnvTag.DEV.value,
                    "metric_summary": {"latency_ms": 12},
                    "fired_at": now - timedelta(hours=2),
                    "resolved_at": now - timedelta(hours=1, minutes=45),
                },
            ]
            for al in demo_alerts:
                exists_al = (
                    await db.execute(
                        select(UnifiedAlert).where(UnifiedAlert.fingerprint == al["fingerprint"]).limit(1)
                    )
                ).scalar_one_or_none()
                if exists_al is None:
                    db.add(
                        UnifiedAlert(
                            connector_id=al["connector_id"],
                            source_type=al["source_type"],
                            external_alert_id=al["external_alert_id"],
                            fingerprint=al["fingerprint"],
                            title=al["title"],
                            severity=al["severity"],
                            status=al["status"],
                            host_ci_id=al["host_ci_id"],
                            hostname=al["hostname"],
                            env_tag=al["env_tag"],
                            metric_summary=al["metric_summary"],
                            raw_payload={
                                "title": al["title"],
                                "severity": al["severity"],
                                "hostname": al["hostname"],
                                "host_ci_id": al["host_ci_id"],
                                "metric_summary": al["metric_summary"],
                                "fired_at": al["fired_at"].isoformat(),
                            },
                            fired_at=al["fired_at"],
                            resolved_at=al.get("resolved_at"),
                        )
                    )
                    logger.info("Created demo alert '%s'", al["fingerprint"])

            # 7. Seed 2 Asset Sync Pipelines (BMC Discovery & Zabbix -> CMDB Hosts)
            bmc_conn = seeded_conns.get("demo-bmc-discovery")
            if bmc_conn is not None:
                bmc_pipe_name = "bmc-discovery-to-cmdb-sync"
                exists_bp = (
                    await db.execute(select(AssetSyncPipeline).where(AssetSyncPipeline.name == bmc_pipe_name))
                ).scalar_one_or_none()
                if exists_bp is None:
                    db.add(
                        AssetSyncPipeline(
                            name=bmc_pipe_name,
                            description="BMC Discovery 自动发现主机清洗映射并同步至平台主机库（含 PRD 防自动降级保护）",
                            source_connector_id=bmc_conn.id,
                            target_type=AssetSyncTargetType.LOCAL_HOSTS.value,
                            field_mapping={
                                "ci_id": "key",
                                "hostname": "name",
                                "ip": "ip_addr",
                                "os_family": "os",
                                "os_distro": "os_version",
                            },
                            env_tag_rules=[
                                {"match_field": "hostname", "regex": "(?i)prd|prod", "env_tag": "PRD"},
                                {"match_field": "hostname", "regex": "(?i)uat", "env_tag": "UAT"},
                                {"match_field": "hostname", "regex": "(?i)test|qa", "env_tag": "TEST"},
                            ],
                            conflict_policy=ConflictPolicy.PROTECT_PRD_DOWNGRADE.value,
                            enabled=True,
                            created_by=admin.id,
                        )
                    )
                    logger.info("Created demo asset sync pipeline '%s'", bmc_pipe_name)

            if zbx_conn is not None:
                zbx_pipe_name = "zabbix-hosts-to-cmdb-sync"
                exists_zp = (
                    await db.execute(select(AssetSyncPipeline).where(AssetSyncPipeline.name == zbx_pipe_name))
                ).scalar_one_or_none()
                if exists_zp is None:
                    db.add(
                        AssetSyncPipeline(
                            name=zbx_pipe_name,
                            description="Zabbix 纳管主机接口与标签归一化同步至平台主机库",
                            source_connector_id=zbx_conn.id,
                            target_type=AssetSyncTargetType.LOCAL_HOSTS.value,
                            field_mapping={
                                "ci_id": "host",
                                "hostname": "name",
                                "ip": "interfaces[0].ip",
                                "os_distro": "os",
                            },
                            env_tag_rules=[
                                {"match_field": "hostname", "regex": "(?i)prd|prod", "env_tag": "PRD"},
                                {"match_field": "hostname", "regex": "(?i)uat", "env_tag": "UAT"},
                                {"match_field": "hostname", "regex": "(?i)test|qa", "env_tag": "TEST"},
                            ],
                            conflict_policy=ConflictPolicy.PROTECT_PRD_DOWNGRADE.value,
                            enabled=True,
                            created_by=admin.id,
                        )
                    )
                    logger.info("Created demo asset sync pipeline '%s'", zbx_pipe_name)

            # 8. Seed 1 M2 Demo Workflow Template (MCP_ACTION_NODE + Canary Batch + AUTO_ROLLBACK)
            m2_wf_name = "m2-canary-mcp-rollback-demo"
            exists_m2_wf = (
                await db.execute(select(WorkflowTemplate).where(WorkflowTemplate.name == m2_wf_name))
            ).scalar_one_or_none()
            if exists_m2_wf is None and zbx_conn is not None:
                inspect_asset = (
                    await db.execute(
                        select(ScriptAsset).where(ScriptAsset.name == "linux-system-health-inspection")
                    )
                ).scalar_one_or_none()
                dev_host_obj = (await db.execute(select(Host).where(Host.ci_id == "ci-dev-01"))).scalar_one_or_none()
                inspect_ver = None
                if inspect_asset is not None:
                    inspect_ver = (
                        await db.execute(
                            select(ScriptVersion).where(ScriptVersion.asset_id == inspect_asset.id).limit(1)
                        )
                    ).scalar_one_or_none()
                dev_ids = [str(dev_host_obj.id)] if dev_host_obj else []
                ver_id_str = str(inspect_ver.id) if inspect_ver else ""
                asset_id_str = str(inspect_asset.id) if inspect_asset else ""
                prom_id_str = str(prom_conn.id) if prom_conn else str(zbx_conn.id)

                db.add(
                    WorkflowTemplate(
                        name=m2_wf_name,
                        description="M2 企业级编排示例：Zabbix 告警只读预检 (MCP) → 灰度分批+自动回滚脚本 → Prometheus 指标复核 (MCP)",
                        version="v1.0.0",
                        status=WorkflowStatus.DRAFT.value,
                        dag_definition={
                            "nodes": [
                                {
                                    "id": "mcp_precheck",
                                    "type": "MCP_ACTION_NODE",
                                    "position": {"x": 60, "y": 140},
                                    "data": {
                                        "label": "1. Zabbix 活跃告警预检",
                                        "connector_id": str(zbx_conn.id),
                                        "tool_name": "list_active_problems",
                                        "args_binding": {"min_severity": "HIGH"},
                                        "on_failure": "ABORT",
                                    },
                                },
                                {
                                    "id": "canary_exec",
                                    "type": "SCRIPT_NODE",
                                    "position": {"x": 360, "y": 140},
                                    "data": {
                                        "label": "2. 灰度分批健康作业",
                                        "script_asset_id": asset_id_str,
                                        "script_version_id": ver_id_str,
                                        "host_ids": dev_ids,
                                        "params_binding": {"DISK_WARN_PCT": "80"},
                                        "batch_strategy": {
                                            "enabled": True,
                                            "batches": [1, "100%"],
                                            "pause_between_batches": True,
                                        },
                                        "on_failure": "AUTO_ROLLBACK",
                                    },
                                },
                                {
                                    "id": "mcp_postcheck",
                                    "type": "MCP_ACTION_NODE",
                                    "position": {"x": 660, "y": 140},
                                    "data": {
                                        "label": "3. Prometheus 指标复核",
                                        "connector_id": prom_id_str,
                                        "tool_name": "list_firing_alerts" if prom_conn else "get_host_metrics",
                                        "args_binding": {},
                                        "on_failure": "ABORT",
                                    },
                                },
                            ],
                            "edges": [
                                {"id": "m2_e1", "source": "mcp_precheck", "target": "canary_exec"},
                                {"id": "m2_e2", "source": "canary_exec", "target": "mcp_postcheck"},
                            ],
                        },
                        created_by=author_id,
                    )
                )
                logger.info("Created M2 demo workflow template '%s'", m2_wf_name)

            # 9. V2.0-A Polish: Seed PUBLISHED read-only inspection script + ScheduledJob + InspectionReport
            pub_inspect_name = "daily-host-health-inspection"
            pub_inspect_asset = (
                await db.execute(select(ScriptAsset).where(ScriptAsset.name == pub_inspect_name))
            ).scalar_one_or_none()
            pub_inspect_ver: ScriptVersion | None = None
            if pub_inspect_asset is None:
                ro_content = (
                    "#!/usr/bin/env bash\nset -euo pipefail\n"
                    "echo '=== Daily Health Inspection ==='\n"
                    "hostname && uptime && free -m && df -hP /\n"
                )
                ro_rb = "#!/usr/bin/env bash\necho '[INFO] Read-only inspection requires no rollback.'\n"
                pub_inspect_asset = ScriptAsset(
                    name=pub_inspect_name,
                    description="每日全网主机健康只读巡检已定稿标准脚本（适用于定时巡检日报）",
                    category=ScriptCategory.INSPECTION.value,
                    language=ScriptLanguage.BASH.value,
                    os_family=OsFamily.LINUX.value,
                    access_mode=AccessMode.READ_ONLY.value,
                    owner_id=admin.id,
                )
                db.add(pub_inspect_asset)
                await db.flush()
                pub_inspect_ver = ScriptVersion(
                    asset_id=pub_inspect_asset.id,
                    version="v1.0.0",
                    content=ro_content,
                    rollback_content=ro_rb,
                    params_schema={"parameters": []},
                    source_type=ScriptSourceType.MANUAL.value,
                    status=ScriptStatus.PUBLISHED.value,
                    content_sha256=compute_version_sha256(ro_content, ro_rb),
                    static_scan_result=scan_script_content(ro_content, ScriptLanguage.BASH.value, ro_rb),
                    created_by=author_id,
                    last_edited_by=author_id,
                    published_by=admin.id,
                    published_at=now,
                )
                db.add(pub_inspect_ver)
                await db.flush()
                pub_inspect_asset.latest_published_version_id = pub_inspect_ver.id
                logger.info("Created demo PUBLISHED read-only script '%s'", pub_inspect_name)
            else:
                pub_inspect_ver = (
                    await db.execute(
                        select(ScriptVersion)
                        .where(
                            ScriptVersion.asset_id == pub_inspect_asset.id,
                            ScriptVersion.status == ScriptStatus.PUBLISHED.value,
                        )
                        .limit(1)
                    )
                ).scalar_one_or_none()

            sched_name = "每日全网主机健康巡检"
            sched_job = (
                await db.execute(select(ScheduledJob).where(ScheduledJob.name == sched_name))
            ).scalar_one_or_none()
            all_demo_hosts = list(
                (
                    await db.execute(
                        select(Host).where(Host.ci_id.in_(["ci-prd-01", "ci-dev-01"]))
                    )
                )
                .scalars()
                .all()
            )
            if sched_job is None and pub_inspect_ver is not None and all_demo_hosts:
                sched_job = ScheduledJob(
                    name=sched_name,
                    description="每日早 8 点自动对生产/非生产主机执行只读健康巡检并生成日报",
                    job_type=ScheduledJobType.SCRIPT.value,
                    script_version_id=pub_inspect_ver.id,
                    host_ids=[str(h.id) for h in all_demo_hosts],
                    input_params={},
                    cron_expr="0 8 * * *",
                    is_inspection=True,
                    enabled=True,
                    last_run_at=now - timedelta(hours=1),
                    next_run_at=parse_and_next_cron("0 8 * * *", now),
                    created_by=admin.id,
                )
                db.add(sched_job)
                await db.flush()
                logger.info("Created demo scheduled inspection job '%s'", sched_name)

            if sched_job is not None:
                existing_rep = (
                    await db.execute(
                        select(InspectionReport).where(InspectionReport.scheduled_job_id == sched_job.id).limit(1)
                    )
                ).scalar_one_or_none()
                if existing_rep is None:
                    host_items = [
                        {
                            "host_id": str(h.id),
                            "hostname": h.hostname,
                            "env_tag": h.env_tag,
                            "status": ExecutionStatus.SUCCESS.value,
                            "exit_code": 0,
                            "excerpt": f"=== Daily Health Inspection === | {h.hostname} | load average: 0.42 | Disk /: 42%",
                        }
                        for h in all_demo_hosts
                    ]
                    md_lines = [
                        f"# 系统健康巡检报告：{sched_name}",
                        "",
                        f"- **执行时间**：{(now - timedelta(hours=1)).strftime('%Y-%m-%d %H:%M:%S')} UTC",
                        "- **目标最高环境**：`PRD`",
                        f"- **健康评分**：**100 / 100**（通过 {len(host_items)} / 总计 {len(host_items)} 台，异常 0 台）",
                        "",
                        "## 逐机巡检明细",
                        "| 主机名 | 环境 | 状态 | 退出码 | 关键输出摘要 |",
                        "| :--- | :--- | :--- | :--- | :--- |",
                    ]
                    for item in host_items:
                        md_lines.append(
                            f"| `{item['hostname']}` | `{item['env_tag']}` | **SUCCESS** | `0` | {item['excerpt']} |"
                        )
                    db.add(
                        InspectionReport(
                            scheduled_job_id=sched_job.id,
                            title=f"巡检报告 · {sched_name}",
                            target_env=EnvTag.PRD.value,
                            total_hosts=len(host_items),
                            healthy_hosts=len(host_items),
                            unhealthy_hosts=0,
                            health_score=100,
                            summary_markdown="\n".join(md_lines),
                            host_items=host_items,
                            created_by=admin.id,
                        )
                    )
                    logger.info("Created demo inspection report for '%s'", sched_name)

            # 9b. Demo UX: Ensure 1 PUBLISHED write_change script + 1 PUBLISHED workflow exist for out-of-box PRD Change Gate & Copilot Track-A demos
            pub_wr_name = "demo-nginx-safe-reload"
            pub_wr_asset = (
                await db.execute(select(ScriptAsset).where(ScriptAsset.name == pub_wr_name))
            ).scalar_one_or_none()
            pub_wr_ver: ScriptVersion | None = None
            if pub_wr_asset is None:
                wr_content = (
                    "#!/usr/bin/env bash\nset -euo pipefail\n"
                    'SVC="${SERVICE_NAME:-nginx}"\n'
                    "echo \"[Demo Change] Checking configuration for service: ${SVC}\"\n"
                    "if command -v nginx >/dev/null 2>&1; then nginx -t; fi\n"
                    "echo \"::set-output name=service::${SVC}\"\n"
                    "echo \"[Demo Change] Safe reload dry-check passed.\"\n"
                )
                wr_rb = (
                    "#!/usr/bin/env bash\nset -euo pipefail\n"
                    "echo \"[Demo Rollback] Restoring last known good config for ${SERVICE_NAME:-nginx}\"\n"
                )
                wr_schema = {
                    "parameters": [
                        {"name": "SERVICE_NAME", "type": "string", "required": False, "default": "nginx", "secret": False}
                    ]
                }
                pub_wr_asset = ScriptAsset(
                    name=pub_wr_name,
                    description="已定稿生产变更演示脚本（用于开箱体验 PRD ITSM 变更门禁与 Copilot 轨道 A 行动卡片）",
                    category=ScriptCategory.CHANGE.value,
                    language=ScriptLanguage.BASH.value,
                    os_family=OsFamily.LINUX.value,
                    access_mode=AccessMode.WRITE_CHANGE.value,
                    owner_id=admin.id,
                )
                db.add(pub_wr_asset)
                await db.flush()
                pub_wr_ver = ScriptVersion(
                    asset_id=pub_wr_asset.id,
                    version="v1.0.0",
                    content=wr_content,
                    rollback_content=wr_rb,
                    params_schema=wr_schema,
                    source_type=ScriptSourceType.MANUAL.value,
                    status=ScriptStatus.PUBLISHED.value,
                    content_sha256=compute_version_sha256(wr_content, wr_rb),
                    static_scan_result=scan_script_content(wr_content, ScriptLanguage.BASH.value, wr_rb),
                    created_by=author_id,
                    last_edited_by=author_id,
                    published_by=admin.id,
                    published_at=now,
                )
                db.add(pub_wr_ver)
                await db.flush()
                pub_wr_asset.latest_published_version_id = pub_wr_ver.id
                logger.info("Created demo PUBLISHED write_change script '%s'", pub_wr_name)
            else:
                pub_wr_ver = (
                    await db.execute(
                        select(ScriptVersion)
                        .where(
                            ScriptVersion.asset_id == pub_wr_asset.id,
                            ScriptVersion.status == ScriptStatus.PUBLISHED.value,
                        )
                        .limit(1)
                    )
                ).scalar_one_or_none()

            pub_wf_name = "demo-prd-change-release-dag"
            exists_pub_wf = (
                await db.execute(select(WorkflowTemplate).where(WorkflowTemplate.name == pub_wf_name))
            ).scalar_one_or_none()
            if exists_pub_wf is None and pub_inspect_ver is not None and pub_wr_ver is not None:
                prd_host_obj = (await db.execute(select(Host).where(Host.ci_id == "ci-prd-01").limit(1))).scalar_one_or_none()
                default_host_ids = [str(prd_host_obj.id)] if prd_host_obj is not None else []
                db.add(
                    WorkflowTemplate(
                        name=pub_wf_name,
                        description="已定稿标准发布编排：只读健康预检 -> 受控配置变更（支持 PRD 变更门禁与自动回滚）",
                        version="v1.0.0",
                        status=WorkflowStatus.PUBLISHED.value,
                        dag_definition={
                            "nodes": [
                                {
                                    "id": "precheck_health",
                                    "type": "SCRIPT_NODE",
                                    "position": {"x": 80, "y": 130},
                                    "data": {
                                        "label": "1. 主机健康预检",
                                        "script_asset_id": str(pub_inspect_asset.id),
                                        "script_version_id": str(pub_inspect_ver.id),
                                        "host_ids": default_host_ids,
                                        "on_failure": "ABORT",
                                    },
                                },
                                {
                                    "id": "safe_reload",
                                    "type": "SCRIPT_NODE",
                                    "position": {"x": 380, "y": 130},
                                    "data": {
                                        "label": "2. 受控服务配置重载",
                                        "script_asset_id": str(pub_wr_asset.id),
                                        "script_version_id": str(pub_wr_ver.id),
                                        "host_ids": default_host_ids,
                                        "params_binding": {"SERVICE_NAME": "{{inputs.SERVICE_NAME}}"},
                                        "on_failure": "AUTO_ROLLBACK",
                                    },
                                },
                            ],
                            "edges": [
                                {"id": "pub_e1", "source": "precheck_health", "target": "safe_reload"},
                            ],
                        },
                        created_by=author_id,
                        published_by=admin.id,
                        published_at=now,
                    )
                )
                logger.info("Created demo PUBLISHED workflow template '%s'", pub_wf_name)

            # 10. V2.0-B: Built-in 5-SOP Knowledge Base, 4 Agents & Demo ChatOps Channel
            await ensure_builtin_knowledge_base(db, owner_id=admin.id)
            await ensure_builtin_agents(db, owner_id=admin.id)

            demo_chatops_name = "demo-feishu-ops-bot"
            exists_ch = (
                await db.execute(select(NotificationChannel).where(NotificationChannel.name == demo_chatops_name))
            ).scalar_one_or_none()
            if exists_ch is None:
                demo_hook = "https://open.feishu.cn/open-apis/bot/v2/hook/demo-aiops-token-2026"
                u_cipher, u_nonce = encrypt_secret(demo_hook)
                db.add(
                    NotificationChannel(
                        name=demo_chatops_name,
                        channel_type=NotificationChannelType.FEISHU.value,
                        connection_mode="demo_mock",
                        webhook_url_ciphertext=u_cipher,
                        webhook_url_nonce=u_nonce,
                        webhook_url_masked=mask_webhook_url(demo_hook),
                        subscribed_events=[
                            "ALERT_CRITICAL",
                            "DAG_WAITING_APPROVAL",
                            "COMMAND_BLOCKED",
                            "INSPECTION_REPORT",
                        ],
                        enabled=True,
                        created_by=admin.id,
                    )
                )
                logger.info("Created demo ChatOps channel '%s'", demo_chatops_name)

        await db.commit()
        logger.info("Database seed completed successfully.")


if __name__ == "__main__":
    asyncio.run(seed_database())
