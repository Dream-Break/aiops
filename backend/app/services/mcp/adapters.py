import base64
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, unquote

from app.models.mcp import ConnectionMode, MCPConnector, MCPConnectorType
from app.services.url_guard import (
    create_safe_async_client,
    ensure_safe_http_response,
    validate_connector_url,
)

BUILTIN_TOOL_CATALOG: dict[str, list[dict[str, Any]]] = {
    MCPConnectorType.ZABBIX.value: [
        {
            "name": "list_hosts",
            "description": "拉取 Zabbix 纳管主机清单（含 hostid、IP 接口、群组与标签，供监控视图与资产同步桥梁消费）",
            "permission_level": "READ",
            "input_schema": {
                "type": "object",
                "properties": {
                    "group": {"type": "string", "description": "可选主机群组过滤"},
                    "limit": {"type": "integer", "default": 50},
                },
            },
        },
        {
            "name": "list_active_problems",
            "description": "查询 Zabbix 当前活跃告警列表，支持按主机名和严重等级过滤",
            "permission_level": "READ",
            "input_schema": {
                "type": "object",
                "properties": {
                    "hostname": {"type": "string"},
                    "min_severity": {"type": "string", "enum": ["INFO", "WARNING", "HIGH", "CRITICAL"]},
                },
            },
        },
        {
            "name": "get_host_metrics",
            "description": "获取 Zabbix 指定主机近期 CPU、内存、磁盘 I/O 与网络指标摘要",
            "permission_level": "READ",
            "input_schema": {
                "type": "object",
                "properties": {
                    "hostname": {"type": "string"},
                    "window_minutes": {"type": "integer", "default": 30},
                },
            },
        },
        {
            "name": "ack_problem",
            "description": "对指定 Zabbix 告警事件执行确认（Acknowledge）并附加处理备注",
            "permission_level": "WRITE",
            "input_schema": {
                "type": "object",
                "properties": {
                    "event_id": {"type": "string"},
                    "message": {"type": "string"},
                },
                "required": ["event_id"],
            },
        },
    ],
    MCPConnectorType.PROMETHEUS.value: [
        {
            "name": "query_instant",
            "description": "执行 Prometheus PromQL 即时查询 (/api/v1/query)",
            "permission_level": "READ",
            "input_schema": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
        {
            "name": "query_range",
            "description": "执行 Prometheus PromQL 区间时序查询 (/api/v1/query_range)",
            "permission_level": "READ",
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "minutes": {"type": "integer", "default": 60},
                    "step": {"type": "string", "default": "60s"},
                },
                "required": ["query"],
            },
        },
        {
            "name": "list_firing_alerts",
            "description": "查询 Prometheus 当前处于 firing/pending 状态的告警规则列表",
            "permission_level": "READ",
            "input_schema": {"type": "object", "properties": {"severity": {"type": "string"}}},
        },
    ],
    MCPConnectorType.ELASTICSEARCH.value: [
        {
            "name": "search_logs",
            "description": "按关键字、日志级别、主机与时间窗检索 Elasticsearch 日志条目",
            "permission_level": "READ",
            "input_schema": {
                "type": "object",
                "properties": {
                    "index": {"type": "string"},
                    "keyword": {"type": "string"},
                    "level": {"type": "string", "enum": ["ERROR", "WARN", "INFO", "ALL"]},
                    "hostname": {"type": "string"},
                    "minutes": {"type": "integer", "default": 60},
                    "size": {"type": "integer", "default": 50},
                },
            },
        },
        {
            "name": "aggregate_error_patterns",
            "description": "统计指定时间窗内 Top 高频报错日志模式与服务分布",
            "permission_level": "READ",
            "input_schema": {
                "type": "object",
                "properties": {
                    "index": {"type": "string"},
                    "minutes": {"type": "integer", "default": 60},
                },
            },
        },
    ],
    MCPConnectorType.GITLAB.value: [
        {
            "name": "list_projects",
            "description": "列出 GitLab 关注的研发与运维代码仓库",
            "permission_level": "READ",
            "input_schema": {
                "type": "object",
                "properties": {"search": {"type": "string"}},
            },
        },
        {
            "name": "list_recent_pipelines",
            "description": "查询 GitLab 近期 CI/CD 流水线运行状态与提交记录",
            "permission_level": "READ",
            "input_schema": {
                "type": "object",
                "properties": {"project_id": {"type": "string"}, "limit": {"type": "integer", "default": 15}},
            },
        },
        {
            "name": "get_pipeline_jobs",
            "description": "获取指定 GitLab 流水线的各阶段 Job 状态详情",
            "permission_level": "READ",
            "input_schema": {
                "type": "object",
                "properties": {"project_id": {"type": "string"}, "pipeline_id": {"type": "integer"}},
                "required": ["project_id", "pipeline_id"],
            },
        },
        {
            "name": "trigger_pipeline",
            "description": "触发指定 GitLab 仓库分支的 CI/CD 交付流水线",
            "permission_level": "WRITE",
            "input_schema": {
                "type": "object",
                "properties": {
                    "project_id": {"type": "string"},
                    "ref": {"type": "string", "default": "main"},
                    "variables": {"type": "object"},
                },
                "required": ["project_id", "ref"],
            },
        },
    ],
    MCPConnectorType.JENKINS.value: [
        {
            "name": "list_jobs",
            "description": "列出 Jenkins 纳管的构建与发布 Job 状态",
            "permission_level": "READ",
            "input_schema": {"type": "object", "properties": {}},
        },
        {
            "name": "get_build_status",
            "description": "获取指定 Jenkins Job 最近一次构建结果与耗时",
            "permission_level": "READ",
            "input_schema": {
                "type": "object",
                "properties": {"job_name": {"type": "string"}, "build_number": {"type": "integer"}},
                "required": ["job_name"],
            },
        },
        {
            "name": "get_build_console_tail",
            "description": "获取 Jenkins 构建控制台末尾日志输出",
            "permission_level": "READ",
            "input_schema": {
                "type": "object",
                "properties": {"job_name": {"type": "string"}, "build_number": {"type": "integer"}},
                "required": ["job_name"],
            },
        },
        {
            "name": "trigger_build",
            "description": "触发 Jenkins 指定发布 Job（支持参数化构建）",
            "permission_level": "WRITE",
            "input_schema": {
                "type": "object",
                "properties": {"job_name": {"type": "string"}, "parameters": {"type": "object"}},
                "required": ["job_name"],
            },
        },
    ],
    MCPConnectorType.BMC_DISCOVERY.value: [
        {
            "name": "fetch_hosts_batch",
            "description": "从 BMC Discovery 拉取发现的主机 CI 批次（含 OS/CPU/RAM/IP）",
            "permission_level": "READ",
            "input_schema": {
                "type": "object",
                "properties": {"query": {"type": "string"}, "limit": {"type": "integer", "default": 50}},
            },
        },
        {
            "name": "fetch_software_instances",
            "description": "查询 BMC Discovery 发现的中间件与软件实例拓扑",
            "permission_level": "READ",
            "input_schema": {
                "type": "object",
                "properties": {"host_key": {"type": "string"}},
            },
        },
        {
            "name": "fetch_host_relationships",
            "description": "查询 BMC Discovery 主机与应用服务依赖关系",
            "permission_level": "READ",
            "input_schema": {
                "type": "object",
                "properties": {"host_key": {"type": "string"}},
            },
        },
    ],
    MCPConnectorType.EXTERNAL_CMDB.value: [
        {
            "name": "search_ci",
            "description": "检索外部 CMDB 中的配置项（CI）信息",
            "permission_level": "READ",
            "input_schema": {
                "type": "object",
                "properties": {"ci_id": {"type": "string"}, "keyword": {"type": "string"}},
            },
        },
        {
            "name": "upsert_ci_from_bridge",
            "description": "将多源资产同步桥梁清洗后的标准 CI 推送至外部 CMDB",
            "permission_level": "WRITE",
            "input_schema": {
                "type": "object",
                "properties": {"items": {"type": "array"}},
                "required": ["items"],
            },
        },
    ],
}


def _demo_now() -> datetime:
    return datetime.now(timezone.utc)


def _demo_execute(connector: MCPConnector, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    now = _demo_now()
    ctype = connector.connector_type

    if ctype == MCPConnectorType.ZABBIX.value:
        if tool_name == "list_hosts":
            return {
                "mode": "demo_mock",
                "hosts": [
                    {
                        "hostid": "10501",
                        "host": "target-prd-01",
                        "name": "target-prd-01",
                        "interfaces": [{"ip": "target-prd-01", "port": "10050"}],
                        "os": "Ubuntu 24.04 LTS",
                        "groups": [{"name": "PRD-Payment-Gateway"}],
                        "tags": {"env": "PRD", "source": "zabbix"},
                    },
                    {
                        "hostid": "10502",
                        "host": "target-dev-01",
                        "name": "target-dev-01",
                        "interfaces": [{"ip": "target-dev-01", "port": "10050"}],
                        "os": "Ubuntu 24.04 LTS",
                        "groups": [{"name": "DEV-Order-Sandbox"}],
                        "tags": {"env": "DEV", "source": "zabbix"},
                    },
                    {
                        "hostid": "10503",
                        "host": "zbx-uat-mq-01",
                        "name": "zbx-uat-mq-01",
                        "interfaces": [{"ip": "10.24.8.31", "port": "10050"}],
                        "os": "Kylin Linux V10 SP3",
                        "groups": [{"name": "UAT-Middleware"}],
                        "tags": {"env": "UAT", "middleware": "rabbitmq"},
                    },
                ],
            }
        if tool_name == "list_active_problems":
            hostname = (args.get("hostname") or "").strip().lower()
            min_sev = (args.get("min_severity") or "").upper()
            rank = {"INFO": 1, "WARNING": 2, "HIGH": 3, "CRITICAL": 4}
            problems = [
                {
                    "eventid": "zbx-evt-9001",
                    "hostname": "target-prd-01",
                    "ci_id": "ci-prd-01",
                    "severity": "CRITICAL",
                    "title": "Nginx Upstream 5xx 错误率超过 3.5%",
                    "clock": (now - timedelta(minutes=6)).isoformat(),
                    "acknowledged": False,
                },
                {
                    "eventid": "zbx-evt-9002",
                    "hostname": "target-prd-01",
                    "ci_id": "ci-prd-01",
                    "severity": "HIGH",
                    "title": "/var/log 分区磁盘使用率达 88.4%",
                    "clock": (now - timedelta(minutes=19)).isoformat(),
                    "acknowledged": False,
                },
                {
                    "eventid": "zbx-evt-9003",
                    "hostname": "target-dev-01",
                    "ci_id": "ci-dev-01",
                    "severity": "WARNING",
                    "title": "订单测试节点 JVM OldGen 内存波动 (76%)",
                    "clock": (now - timedelta(minutes=34)).isoformat(),
                    "acknowledged": False,
                },
            ]
            filtered = [
                p
                for p in problems
                if (not hostname or hostname in p["hostname"].lower())
                and (not min_sev or rank.get(p["severity"], 0) >= rank.get(min_sev, 0))
            ]
            return {"mode": "demo_mock", "problems": filtered, "total": len(filtered)}
        if tool_name == "get_host_metrics":
            hostname = args.get("hostname") or "target-prd-01"
            return {
                "mode": "demo_mock",
                "hostname": hostname,
                "metrics": {
                    "cpu_usage_pct": 64.2 if "prd" in hostname else 28.4,
                    "memory_usage_pct": 74.8 if "prd" in hostname else 46.1,
                    "disk_usage_pct": 88.4 if "prd" in hostname else 51.0,
                    "load_1m": 2.35 if "prd" in hostname else 0.42,
                    "net_in_mbps": 148.6,
                    "net_out_mbps": 212.4,
                },
                "sampled_at": now.isoformat(),
            }
        if tool_name == "ack_problem":
            return {
                "mode": "demo_mock",
                "event_id": args.get("event_id"),
                "acknowledged": True,
                "message": args.get("message") or "Acknowledged via AI Ops Hub",
                "acked_at": now.isoformat(),
            }

    if ctype == MCPConnectorType.PROMETHEUS.value:
        if tool_name == "query_instant":
            q = str(args.get("query") or "up")
            return {
                "mode": "demo_mock",
                "resultType": "vector",
                "query": q,
                "result": [
                    {"metric": {"instance": "target-prd-01:9100", "env": "PRD"}, "value": [now.timestamp(), "1"]},
                    {"metric": {"instance": "target-dev-01:9100", "env": "DEV"}, "value": [now.timestamp(), "1"]},
                ],
            }
        if tool_name == "query_range":
            points = [
                [(now - timedelta(minutes=i * 5)).timestamp(), str(round(58 + (i % 5) * 4.2, 2))]
                for i in range(6, -1, -1)
            ]
            return {
                "mode": "demo_mock",
                "resultType": "matrix",
                "query": args.get("query"),
                "result": [{"metric": {"instance": "target-prd-01:9100"}, "values": points}],
            }
        if tool_name == "list_firing_alerts":
            return {
                "mode": "demo_mock",
                "alerts": [
                    {
                        "fingerprint": "prom-fp-prd-http5xx",
                        "alertname": "PaymentGatewayHigh5xxRate",
                        "severity": "CRITICAL",
                        "instance": "target-prd-01",
                        "state": "firing",
                        "activeAt": (now - timedelta(minutes=8)).isoformat(),
                        "summary": "支付网关 HTTP 502/504 占比 3.7%（阈值 > 1%）",
                    },
                    {
                        "fingerprint": "prom-fp-dev-mem",
                        "alertname": "NodeMemoryHighUtilization",
                        "severity": "WARNING",
                        "instance": "target-dev-01",
                        "state": "firing",
                        "activeAt": (now - timedelta(minutes=25)).isoformat(),
                        "summary": "DEV 靶机内存使用率 76.2%",
                    },
                ],
            }

    if ctype == MCPConnectorType.ELASTICSEARCH.value:
        base_logs = [
            {
                "id": "es-log-01",
                "timestamp": (now - timedelta(minutes=2)).isoformat(),
                "level": "ERROR",
                "hostname": "target-prd-01",
                "service": "payment-gateway",
                "index": "app-logs-2026.12.09",
                "message": "upstream timed out (110: Connection timed out) while reading response header from upstream 10.12.4.18:8443",
                "trace_id": "tr-98f12c8a",
            },
            {
                "id": "es-log-02",
                "timestamp": (now - timedelta(minutes=5)).isoformat(),
                "level": "ERROR",
                "hostname": "target-prd-01",
                "service": "nginx-ingress",
                "index": "app-logs-2026.12.09",
                "message": "worker_connections are not enough while connecting to upstream, client: 172.18.0.44",
                "trace_id": "tr-98f12c02",
            },
            {
                "id": "es-log-03",
                "timestamp": (now - timedelta(minutes=11)).isoformat(),
                "level": "WARN",
                "hostname": "target-prd-01",
                "service": "disk-watcher",
                "index": "sys-logs-2026.12.09",
                "message": "/var/log/nginx/access.log size reached 14.2GB (88.4% of /var/log partition)",
                "trace_id": "tr-88a00112",
            },
            {
                "id": "es-log-04",
                "timestamp": (now - timedelta(minutes=18)).isoformat(),
                "level": "ERROR",
                "hostname": "target-dev-01",
                "service": "order-service",
                "index": "app-logs-2026.12.09",
                "message": "RedisConnectionException: Unable to connect to 10.20.1.9:6379 after 3 retries",
                "trace_id": "tr-77c33104",
            },
            {
                "id": "es-log-05",
                "timestamp": (now - timedelta(minutes=24)).isoformat(),
                "level": "INFO",
                "hostname": "target-dev-01",
                "service": "order-service",
                "index": "app-logs-2026.12.09",
                "message": "Healthcheck probe /actuator/health returned UP in 12ms",
                "trace_id": "tr-77c33010",
            },
            {
                "id": "es-log-06",
                "timestamp": (now - timedelta(minutes=37)).isoformat(),
                "level": "WARN",
                "hostname": "target-prd-01",
                "service": "payment-gateway",
                "index": "app-logs-2026.12.09",
                "message": "TLS session cache hit ratio dropped to 61.2%, consider increasing ssl_session_cache",
                "trace_id": "tr-66b10991",
            },
        ]
        if tool_name == "search_logs":
            kw = (args.get("keyword") or "").strip().lower()
            lvl = (args.get("level") or "ALL").upper()
            hn = (args.get("hostname") or "").strip().lower()
            size = int(args.get("size") or 50)
            hits = [
                item
                for item in base_logs
                if (not kw or kw in item["message"].lower() or kw in item["service"].lower())
                and (lvl == "ALL" or item["level"] == lvl)
                and (not hn or hn in item["hostname"].lower())
            ][:size]
            buckets = [
                {"label": "-60m", "total": 14, "errors": 2, "error": 2, "warn": 5, "info": 7},
                {"label": "-45m", "total": 19, "errors": 3, "error": 3, "warn": 6, "info": 10},
                {"label": "-30m", "total": 24, "errors": 5, "error": 5, "warn": 8, "info": 11},
                {"label": "-15m", "total": 31, "errors": 9, "error": 9, "warn": 9, "info": 13},
                {"label": "最近", "total": 28, "errors": 7, "error": 7, "warn": 8, "info": 13},
            ]
            return {"mode": "demo_mock", "total": len(hits), "hits": hits, "buckets": buckets}
        if tool_name == "aggregate_error_patterns":
            return {
                "mode": "demo_mock",
                "patterns": [
                    {"pattern": "upstream timed out (110: Connection timed out)", "service": "payment-gateway", "count": 42},
                    {"pattern": "worker_connections are not enough", "service": "nginx-ingress", "count": 19},
                    {"pattern": "RedisConnectionException: Unable to connect", "service": "order-service", "count": 11},
                ],
            }

    if ctype == MCPConnectorType.GITLAB.value:
        if tool_name == "list_projects":
            return {
                "mode": "demo_mock",
                "projects": [
                    {"id": "101", "path_with_namespace": "platform-ops/payment-gateway", "default_branch": "main"},
                    {"id": "102", "path_with_namespace": "platform-ops/order-service", "default_branch": "main"},
                    {"id": "103", "path_with_namespace": "platform-ops/nginx-ingress-config", "default_branch": "main"},
                ],
            }
        if tool_name == "list_recent_pipelines":
            return {
                "mode": "demo_mock",
                "pipelines": [
                    {
                        "id": 4821,
                        "project_id": "101",
                        "project": "platform-ops/payment-gateway",
                        "ref": "main",
                        "sha": "a94d2f1c",
                        "status": "success",
                        "source": "push",
                        "created_at": (now - timedelta(minutes=22)).isoformat(),
                        "duration_sec": 184,
                        "web_url": "https://gitlab.demo.local/platform-ops/payment-gateway/-/pipelines/4821",
                    },
                    {
                        "id": 4822,
                        "project_id": "103",
                        "project": "platform-ops/nginx-ingress-config",
                        "ref": "release/v2.4",
                        "sha": "e31b704a",
                        "status": "failed",
                        "source": "merge_request_event",
                        "created_at": (now - timedelta(minutes=9)).isoformat(),
                        "duration_sec": 72,
                        "web_url": "https://gitlab.demo.local/platform-ops/nginx-ingress-config/-/pipelines/4822",
                    },
                    {
                        "id": 4823,
                        "project_id": "102",
                        "project": "platform-ops/order-service",
                        "ref": "develop",
                        "sha": "7c1902ee",
                        "status": "running",
                        "source": "web",
                        "created_at": (now - timedelta(minutes=3)).isoformat(),
                        "duration_sec": 95,
                        "web_url": "https://gitlab.demo.local/platform-ops/order-service/-/pipelines/4823",
                    },
                ],
            }
        if tool_name == "get_pipeline_jobs":
            return {
                "mode": "demo_mock",
                "pipeline_id": args.get("pipeline_id", 4821),
                "jobs": [
                    {"id": 901, "name": "lint-and-sast", "stage": "test", "status": "success"},
                    {"id": 902, "name": "build-container", "stage": "build", "status": "success"},
                    {"id": 903, "name": "deploy-uat", "stage": "deploy", "status": "success"},
                ],
            }
        if tool_name == "trigger_pipeline":
            return {
                "mode": "demo_mock",
                "triggered": True,
                "pipeline_id": 4899,
                "project_id": args.get("project_id") or "101",
                "ref": args.get("ref") or "main",
                "status": "pending",
                "web_url": "https://gitlab.demo.local/platform-ops/payment-gateway/-/pipelines/4899",
                "triggered_at": now.isoformat(),
            }

    if ctype == MCPConnectorType.JENKINS.value:
        if tool_name == "list_jobs":
            return {
                "mode": "demo_mock",
                "jobs": [
                    {
                        "name": "prod-payment-config-sync",
                        "last_build": 312,
                        "status": "SUCCESS",
                        "duration_sec": 64,
                        "timestamp": (now - timedelta(minutes=40)).isoformat(),
                        "url": "https://jenkins.demo.local/job/prod-payment-config-sync/312/",
                    },
                    {
                        "name": "uat-middleware-package",
                        "last_build": 118,
                        "status": "UNSTABLE",
                        "duration_sec": 142,
                        "timestamp": (now - timedelta(minutes=15)).isoformat(),
                        "url": "https://jenkins.demo.local/job/uat-middleware-package/118/",
                    },
                ],
            }
        if tool_name == "get_build_status":
            return {
                "mode": "demo_mock",
                "job_name": args.get("job_name", "prod-payment-config-sync"),
                "build_number": args.get("build_number", 312),
                "result": "SUCCESS",
                "duration_ms": 64200,
            }
        if tool_name == "get_build_console_tail":
            return {
                "mode": "demo_mock",
                "job_name": args.get("job_name", "prod-payment-config-sync"),
                "console_tail": "[Pipeline] stage('Verify')\n+ nginx -t\nnginx: configuration file /etc/nginx/nginx.conf test is successful\nFinished: SUCCESS",
            }
        if tool_name == "trigger_build":
            return {
                "mode": "demo_mock",
                "triggered": True,
                "job_name": args.get("job_name", "prod-payment-config-sync"),
                "queue_id": 7741,
                "status": "QUEUED",
                "triggered_at": now.isoformat(),
            }

    if ctype == MCPConnectorType.BMC_DISCOVERY.value:
        if tool_name == "fetch_hosts_batch":
            # Intentionally includes:
            # 1) new UAT/DEV hosts -> CREATE
            # 2) dirty record for ci-prd-01 labeled dev-override -> triggers PRD downgrade protection!
            return {
                "mode": "demo_mock",
                "hosts": [
                    {
                        "key": "ci-uat-app-01",
                        "name": "uat-app-01",
                        "ip_addr": "10.30.12.101",
                        "os": "linux",
                        "os_version": "Kylin Linux V10 SP3",
                        "ram": "32GB",
                        "num_processors": 8,
                        "tags": {"app": "billing-core", "dc": "bj-dc1"},
                    },
                    {
                        "key": "ci-dev-redis-01",
                        "name": "dev-redis-01",
                        "ip_addr": "10.10.22.45",
                        "os": "linux",
                        "os_version": "Ubuntu 24.04 LTS",
                        "ram": "16GB",
                        "num_processors": 4,
                        "tags": {"app": "session-cache", "dc": "bj-dc1"},
                    },
                    {
                        "key": "ci-prd-01",
                        "name": "dev-shadow-pay-01",
                        "ip_addr": "target-prd-01",
                        "os": "linux",
                        "os_version": "Ubuntu 24.04 LTS",
                        "ram": "64GB",
                        "num_processors": 16,
                        "tags": {"app": "payment-gateway", "discovery_note": "dirty_non_prd_hostname"},
                    },
                ],
            }
        if tool_name == "fetch_software_instances":
            return {
                "mode": "demo_mock",
                "software_instances": [
                    {"host_key": "ci-prd-01", "name": "Nginx 1.24", "type": "Web Server", "port": 443},
                    {"host_key": "ci-uat-app-01", "name": "OpenJDK 21", "type": "Runtime", "port": 8080},
                ],
            }
        if tool_name == "fetch_host_relationships":
            return {
                "mode": "demo_mock",
                "relationships": [
                    {"source": "ci-prd-01", "target": "ci-uat-app-01", "relation": "DEPENDS_ON_PAYMENT_BUS"}
                ],
            }

    if ctype == MCPConnectorType.EXTERNAL_CMDB.value:
        if tool_name == "search_ci":
            return {
                "mode": "demo_mock",
                "items": [
                    {"ci_id": "ci-prd-01", "hostname": "target-prd-01", "env_tag": "PRD"},
                    {"ci_id": "ci-dev-01", "hostname": "target-dev-01", "env_tag": "DEV"},
                ],
            }
        if tool_name == "upsert_ci_from_bridge":
            items = args.get("items") or []
            return {
                "mode": "demo_mock",
                "accepted": len(items),
                "synced_at": now.isoformat(),
            }

    raise ValueError(f"连接器类型 [{ctype}] 不支持工具 [{tool_name}]")


def _build_auth_headers(connector_type: str, auth_cfg: dict[str, Any]) -> dict[str, str]:
    headers: dict[str, str] = {"Accept": "application/json", "Content-Type": "application/json"}
    token = str(auth_cfg.get("token") or auth_cfg.get("api_token") or "").strip()
    username = str(auth_cfg.get("username") or "").strip()
    password = str(auth_cfg.get("password") or "").strip()
    api_key = str(auth_cfg.get("api_key") or "").strip()

    if connector_type == MCPConnectorType.GITLAB.value and token:
        headers["PRIVATE-TOKEN"] = token
    elif connector_type == MCPConnectorType.ELASTICSEARCH.value and api_key:
        headers["Authorization"] = f"ApiKey {api_key}"
    elif token:
        headers["Authorization"] = f"Bearer {token}"
    elif username and password:
        encoded = base64.b64encode(f"{username}:{password}".encode("utf-8")).decode("ascii")
        headers["Authorization"] = f"Basic {encoded}"

    extra_headers = auth_cfg.get("headers")
    if isinstance(extra_headers, dict):
        for k, v in extra_headers.items():
            headers[str(k)] = str(v)
    return headers


def _assert_no_traversal(raw_value: Any, field_name: str) -> str:
    raw = str(raw_value if raw_value is not None else "").strip()
    if not raw:
        raise ValueError(f"参数 {field_name} 不能为空")
    decoded = unquote(raw)
    for cand in (raw, decoded):
        if ".." in cand or "\\" in cand or "?" in cand or "#" in cand or "\x00" in cand or "\r" in cand or "\n" in cand:
            raise ValueError(f"参数 {field_name} 包含非法路径穿越或控制字符")
    return raw


def _safe_es_index(raw_value: Any) -> str:
    val = _assert_no_traversal(raw_value, "index").lstrip("/")
    decoded = unquote(val)
    if "/" in val or "/" in decoded or any(ch.isspace() for ch in decoded):
        raise ValueError("Elasticsearch 索引名禁止包含路径分隔符或空白字符")
    return quote(val, safe="*-_,.")


def _safe_gitlab_project_id(raw_value: Any) -> str:
    val = _assert_no_traversal(raw_value, "project_id")
    if val.startswith("/") or val.endswith("/") or "//" in val:
        raise ValueError("GitLab project_id 格式非法")
    return quote(val, safe="")


def _safe_numeric_id(raw_value: Any, field_name: str) -> str:
    val = _assert_no_traversal(raw_value, field_name)
    if not re.fullmatch(r"\d+", val):
        raise ValueError(f"参数 {field_name} 必须为纯数字 ID")
    return val


def _safe_jenkins_job(raw_value: Any) -> str:
    val = _assert_no_traversal(raw_value, "job_name")
    decoded = unquote(val)
    if "/" in val or "/" in decoded:
        raise ValueError("Jenkins job_name 禁止包含路径分隔符")
    return quote(val, safe="-_.")


def _safe_jenkins_build_number(raw_value: Any) -> str:
    if raw_value is None or raw_value == "":
        return "lastBuild"
    val = _assert_no_traversal(raw_value, "build_number")
    if val in ("lastBuild", "lastSuccessfulBuild", "lastFailedBuild", "lastCompletedBuild") or re.fullmatch(r"\d+", val):
        return val
    raise ValueError("Jenkins build_number 仅允许数字或标准构建别名")


async def _live_execute(
    connector: MCPConnector,
    auth_cfg: dict[str, Any],
    tool_name: str,
    args: dict[str, Any],
) -> dict[str, Any]:
    ok_url, reason = validate_connector_url(connector.base_url, require_dns_check=True)
    if not ok_url:
        raise ValueError(reason or "连接器地址未通过 SSRF 校验")

    base = connector.base_url.rstrip("/")
    ctype = connector.connector_type
    headers = _build_auth_headers(ctype, auth_cfg)

    async with create_safe_async_client(timeout=12.0) as client:
        if ctype == MCPConnectorType.ZABBIX.value:
            rpc_url = base if base.endswith("api_jsonrpc.php") else f"{base}/api_jsonrpc.php"
            method_map = {
                "list_hosts": ("host.get", {"output": ["hostid", "host", "name"], "selectInterfaces": ["ip", "port"], "selectGroups": ["name"], "limit": int(args.get("limit") or 50)}),
                "list_active_problems": ("problem.get", {"output": "extend", "recent": True, "limit": 50}),
                "get_host_metrics": ("item.get", {"output": ["itemid", "name", "lastvalue", "units"], "search": {"host": args.get("hostname", "")}, "limit": 30}),
                "ack_problem": ("event.acknowledge", {"eventids": str(args.get("event_id", "")), "action": 6, "message": str(args.get("message") or "Acknowledged by AI Ops Hub")}),
            }
            if tool_name not in method_map:
                raise ValueError(f"Zabbix 不支持工具 {tool_name}")
            z_method, z_params = method_map[tool_name]
            resp = await client.post(
                rpc_url,
                headers=headers,
                json={"jsonrpc": "2.0", "method": z_method, "params": z_params, "id": 1},
            )
            ensure_safe_http_response(resp)
            data = resp.json()
            if data.get("error"):
                raise RuntimeError("Zabbix JSON-RPC 调用返回业务错误")
            return {"mode": "live", "raw": data.get("result")}

        if ctype == MCPConnectorType.PROMETHEUS.value:
            if tool_name == "query_instant":
                resp = await client.get(f"{base}/api/v1/query", headers=headers, params={"query": args.get("query", "up")})
            elif tool_name == "query_range":
                now = datetime.now(timezone.utc)
                mins = int(args.get("minutes") or 60)
                resp = await client.get(
                    f"{base}/api/v1/query_range",
                    headers=headers,
                    params={
                        "query": args.get("query", "up"),
                        "start": (now - timedelta(minutes=mins)).isoformat(),
                        "end": now.isoformat(),
                        "step": args.get("step", "60s"),
                    },
                )
            elif tool_name == "list_firing_alerts":
                resp = await client.get(f"{base}/api/v1/alerts", headers=headers)
            else:
                raise ValueError(f"Prometheus 不支持工具 {tool_name}")
            ensure_safe_http_response(resp)
            return {"mode": "live", "data": resp.json().get("data")}

        if ctype == MCPConnectorType.ELASTICSEARCH.value:
            idx = _safe_es_index(args.get("index") or (connector.extra_config or {}).get("default_index") or "app-logs-*")
            if tool_name == "search_logs":
                must: list[dict[str, Any]] = []
                if args.get("keyword"):
                    must.append({"query_string": {"query": str(args["keyword"])}})
                if args.get("level") and str(args["level"]).upper() != "ALL":
                    must.append({"match": {"level": str(args["level"]).upper()}})
                if args.get("hostname"):
                    must.append({"match": {"hostname": str(args["hostname"])}})
                body = {
                    "size": int(args.get("size") or 50),
                    "sort": [{"@timestamp": {"order": "desc"}}],
                    "query": {"bool": {"must": must}} if must else {"match_all": {}},
                }
            elif tool_name == "aggregate_error_patterns":
                body = {
                    "size": 0,
                    "query": {"match": {"level": "ERROR"}},
                    "aggs": {"top_services": {"terms": {"field": "service.keyword", "size": 10}}},
                }
            else:
                raise ValueError(f"Elasticsearch 不支持工具 {tool_name}")
            resp = await client.post(f"{base}/{idx}/_search", headers=headers, json=body)
            ensure_safe_http_response(resp)
            raw = resp.json()
            hits = [
                {
                    "id": h.get("_id"),
                    "index": h.get("_index"),
                    **(h.get("_source") if isinstance(h.get("_source"), dict) else {}),
                }
                for h in ((raw.get("hits") or {}).get("hits") or [])
            ]
            err_cnt = sum(1 for h in hits if str(h.get("level", "")).upper() == "ERROR")
            warn_cnt = sum(1 for h in hits if str(h.get("level", "")).upper() == "WARN")
            info_cnt = max(0, len(hits) - err_cnt - warn_cnt)
            live_buckets = [
                {
                    "label": "实时检索",
                    "total": len(hits),
                    "errors": err_cnt,
                    "error": err_cnt,
                    "warn": warn_cnt,
                    "info": info_cnt,
                }
            ]
            return {
                "mode": "live",
                "total": len(hits),
                "hits": hits,
                "buckets": live_buckets,
                "aggregations": raw.get("aggregations"),
            }

        if ctype == MCPConnectorType.GITLAB.value:
            if tool_name == "list_projects":
                resp = await client.get(f"{base}/api/v4/projects", headers=headers, params={"membership": "true", "search": args.get("search", "")})
            elif tool_name == "list_recent_pipelines":
                pid = _safe_gitlab_project_id(args.get("project_id") or (connector.extra_config or {}).get("default_project_id") or "1")
                resp = await client.get(f"{base}/api/v4/projects/{pid}/pipelines", headers=headers, params={"per_page": int(args.get("limit") or 15)})
            elif tool_name == "get_pipeline_jobs":
                pid = _safe_gitlab_project_id(args.get("project_id"))
                pl_id = _safe_numeric_id(args.get("pipeline_id"), "pipeline_id")
                resp = await client.get(f"{base}/api/v4/projects/{pid}/pipelines/{pl_id}/jobs", headers=headers)
            elif tool_name == "trigger_pipeline":
                pid = _safe_gitlab_project_id(args.get("project_id"))
                resp = await client.post(
                    f"{base}/api/v4/projects/{pid}/pipeline",
                    headers=headers,
                    json={"ref": args.get("ref", "main"), "variables": args.get("variables") or []},
                )
            else:
                raise ValueError(f"GitLab 不支持工具 {tool_name}")
            ensure_safe_http_response(resp)
            return {"mode": "live", "data": resp.json()}

        if ctype == MCPConnectorType.JENKINS.value:
            if tool_name == "list_jobs":
                resp = await client.get(f"{base}/api/json", headers=headers, params={"tree": "jobs[name,color,url,lastBuild[number,result,timestamp,duration]]"})
                ensure_safe_http_response(resp)
                return {"mode": "live", **resp.json()}
            job = _safe_jenkins_job(args.get("job_name"))
            if tool_name == "get_build_status":
                bnum = _safe_jenkins_build_number(args.get("build_number", "lastBuild"))
                resp = await client.get(f"{base}/job/{job}/{bnum}/api/json", headers=headers)
                ensure_safe_http_response(resp)
                return {"mode": "live", **resp.json()}
            if tool_name == "get_build_console_tail":
                bnum = _safe_jenkins_build_number(args.get("build_number", "lastBuild"))
                resp = await client.get(f"{base}/job/{job}/{bnum}/consoleText", headers=headers)
                ensure_safe_http_response(resp)
                return {"mode": "live", "job_name": job, "console_tail": resp.text[-4000:]}
            if tool_name == "trigger_build":
                params = args.get("parameters")
                endpoint = f"{base}/job/{job}/buildWithParameters" if params else f"{base}/job/{job}/build"
                resp = await client.post(endpoint, headers=headers, params=params or None)
                ensure_safe_http_response(resp)
                return {"mode": "live", "triggered": True, "job_name": job, "status_code": resp.status_code}
            raise ValueError(f"Jenkins 不支持工具 {tool_name}")

        if ctype == MCPConnectorType.BMC_DISCOVERY.value:
            if tool_name == "fetch_hosts_batch":
                q = args.get("query") or (connector.extra_config or {}).get("query") or "SEARCH Host SHOW key, name, os, os_version, ip_addr, ram, num_processors"
                resp = await client.post(f"{base}/api/v1.1/data/search", headers=headers, json={"query": q, "limit": int(args.get("limit") or 50)})
            elif tool_name == "fetch_software_instances":
                q = "SEARCH SoftwareInstance SHOW name, type, host_key"
                resp = await client.post(f"{base}/api/v1.1/data/search", headers=headers, json={"query": q})
            elif tool_name == "fetch_host_relationships":
                q = "SEARCH Host TRAVERSE Host:HostedSoftware:RunningSoftware:SoftwareInstance SHOW name"
                resp = await client.post(f"{base}/api/v1.1/data/search", headers=headers, json={"query": q})
            else:
                raise ValueError(f"BMC Discovery 不支持工具 {tool_name}")
            ensure_safe_http_response(resp)
            return {"mode": "live", "raw": resp.json()}

        if ctype == MCPConnectorType.EXTERNAL_CMDB.value:
            if tool_name == "search_ci":
                resp = await client.get(f"{base}/api/v1/cis", headers=headers, params={"ci_id": args.get("ci_id", ""), "q": args.get("keyword", "")})
            elif tool_name == "upsert_ci_from_bridge":
                resp = await client.post(f"{base}/api/v1/cis/batch-upsert", headers=headers, json={"items": args.get("items") or []})
            else:
                raise ValueError(f"External CMDB 不支持工具 {tool_name}")
            ensure_safe_http_response(resp)
            return {"mode": "live", "data": resp.json()}

    raise ValueError(f"未实现的适配器类型：{ctype}")


async def execute_builtin_tool(
    connector: MCPConnector,
    auth_cfg: dict[str, Any],
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    if connector.connection_mode == ConnectionMode.DEMO_MOCK.value:
        return _demo_execute(connector, tool_name, arguments)
    return await _live_execute(connector, auth_cfg, tool_name, arguments)


async def test_builtin_connector(
    connector: MCPConnector,
    auth_cfg: dict[str, Any],
) -> tuple[bool, str]:
    if connector.connection_mode == ConnectionMode.DEMO_MOCK.value:
        return True, f"Demo Mock 演练连接正常（{connector.connector_type} 内置仿真模式已就绪）"

    ok_url, reason = validate_connector_url(connector.base_url, require_dns_check=True)
    if not ok_url:
        return False, reason or "URL SSRF 校验失败"

    ctype = connector.connector_type
    base = connector.base_url.rstrip("/")
    headers = _build_auth_headers(ctype, auth_cfg)

    probe_map = {
        MCPConnectorType.ZABBIX.value: ("POST", base if base.endswith("api_jsonrpc.php") else f"{base}/api_jsonrpc.php", {"jsonrpc": "2.0", "method": "apiinfo.version", "params": [], "id": 1}),
        MCPConnectorType.PROMETHEUS.value: ("GET", f"{base}/api/v1/status/buildinfo", None),
        MCPConnectorType.ELASTICSEARCH.value: ("GET", f"{base}/_cluster/health", None),
        MCPConnectorType.GITLAB.value: ("GET", f"{base}/api/v4/version", None),
        MCPConnectorType.JENKINS.value: ("GET", f"{base}/api/json", None),
        MCPConnectorType.BMC_DISCOVERY.value: ("GET", f"{base}/api/v1.1/about", None),
        MCPConnectorType.EXTERNAL_CMDB.value: ("GET", f"{base}/api/v1/health", None),
    }
    method, url, json_body = probe_map.get(ctype, ("GET", base, None))

    try:
        async with create_safe_async_client(timeout=6.0) as client:
            if method == "POST":
                resp = await client.post(url, headers=headers, json=json_body)
            else:
                resp = await client.get(url, headers=headers)
            if 300 <= resp.status_code < 400:
                return False, f"安全拦截：目标返回重定向 HTTP {resp.status_code}（已禁用自动重定向以防凭据泄露）"
            if resp.status_code >= 400:
                return False, f"远端接口返回 HTTP {resp.status_code}"
            return True, f"Live 实时连通成功（HTTP {resp.status_code}）"
    except Exception as exc:
        # Never include auth headers or secrets in error summary
        return False, f"连接测试失败（{type(exc).__name__}）"
