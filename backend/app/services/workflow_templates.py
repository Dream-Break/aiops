"""4 Out-of-the-box Enterprise DAG Workflow Templates for V2.0-A."""

from typing import Any

WORKFLOW_TEMPLATES: list[dict[str, Any]] = [
    {
        "key": "std-app-change-release-5step",
        "name": "标准应用变更发布五步曲",
        "description": "前置健康预检 → 变更经理人工审批 → 灰度分批变更(含自动回滚) → Zabbix 监控复核 → 发布结果确认",
        "category": "变更发布",
        "dag_definition": {
            "nodes": [
                {
                    "id": "precheck",
                    "type": "SCRIPT_NODE",
                    "position": {"x": 40, "y": 140},
                    "data": {"label": "1. 前置健康预检", "on_failure": "ABORT"},
                },
                {
                    "id": "change_approval",
                    "type": "APPROVAL_NODE",
                    "position": {"x": 290, "y": 140},
                    "data": {"label": "2. 变更窗口人工确认", "message": "核对预检快照后放行灰度变更"},
                },
                {
                    "id": "canary_deploy",
                    "type": "SCRIPT_NODE",
                    "position": {"x": 540, "y": 140},
                    "data": {
                        "label": "3. 灰度分批变更 (AUTO_ROLLBACK)",
                        "batch_strategy": {"enabled": True, "batches": [1, "100%"], "pause_between_batches": True},
                        "on_failure": "AUTO_ROLLBACK",
                    },
                },
                {
                    "id": "mcp_verify",
                    "type": "MCP_ACTION_NODE",
                    "position": {"x": 800, "y": 140},
                    "data": {"label": "4. 监控指标复核 (MCP)", "tool_name": "list_active_problems", "on_failure": "ABORT"},
                },
                {
                    "id": "post_verify",
                    "type": "SCRIPT_NODE",
                    "position": {"x": 1060, "y": 140},
                    "data": {"label": "5. 变更后基线验收", "on_failure": "ABORT"},
                },
            ],
            "edges": [
                {"id": "e1", "source": "precheck", "target": "change_approval"},
                {"id": "e2", "source": "change_approval", "target": "canary_deploy"},
                {"id": "e3", "source": "canary_deploy", "target": "mcp_verify"},
                {"id": "e4", "source": "mcp_verify", "target": "post_verify"},
            ],
        },
    },
    {
        "key": "alert-emergency-readonly-3step",
        "name": "告警应急只读排障三步曲",
        "description": "Zabbix 活跃告警拉取(MCP) → ES 错误日志聚类(MCP) → 主机深度只读诊断脚本（全程只读免变更审批）",
        "category": "应急排障",
        "dag_definition": {
            "nodes": [
                {
                    "id": "zbx_problems",
                    "type": "MCP_ACTION_NODE",
                    "position": {"x": 80, "y": 140},
                    "data": {"label": "1. Zabbix 活跃告警拉取", "tool_name": "list_active_problems", "on_failure": "CONTINUE"},
                },
                {
                    "id": "elk_patterns",
                    "type": "MCP_ACTION_NODE",
                    "position": {"x": 360, "y": 140},
                    "data": {"label": "2. ELK 报错模式聚类", "tool_name": "aggregate_error_patterns", "on_failure": "CONTINUE"},
                },
                {
                    "id": "host_diag",
                    "type": "SCRIPT_NODE",
                    "position": {"x": 640, "y": 140},
                    "data": {"label": "3. 主机只读诊断快照", "on_failure": "ABORT"},
                },
            ],
            "edges": [
                {"id": "e1", "source": "zbx_problems", "target": "elk_patterns"},
                {"id": "e2", "source": "elk_patterns", "target": "host_diag"},
            ],
        },
    },
    {
        "key": "daily-fullstack-health-inspection",
        "name": "每日全栈健康巡检编排",
        "description": "系统资源巡检 → 分支判断异常退出 → Zabbix 主机水位核对（适合绑定每日定时巡检日报）",
        "category": "定时巡检",
        "dag_definition": {
            "nodes": [
                {
                    "id": "sys_inspect",
                    "type": "SCRIPT_NODE",
                    "position": {"x": 80, "y": 140},
                    "data": {"label": "1. 全栈系统资源巡检", "on_failure": "ABORT"},
                },
                {
                    "id": "health_branch",
                    "type": "BRANCH_NODE",
                    "position": {"x": 360, "y": 140},
                    "data": {
                        "label": "2. 退出码健康分支",
                        "source_node_id": "sys_inspect",
                        "field": "exit_code",
                        "operator": "eq",
                        "expected": "0",
                    },
                },
                {
                    "id": "zbx_metrics",
                    "type": "MCP_ACTION_NODE",
                    "position": {"x": 640, "y": 140},
                    "data": {"label": "3. 监控指标核验 (MCP)", "tool_name": "get_host_metrics", "on_failure": "ABORT"},
                },
            ],
            "edges": [
                {"id": "e1", "source": "sys_inspect", "target": "health_branch"},
                {"id": "e2", "source": "health_branch", "target": "zbx_metrics", "label": "TRUE"},
            ],
        },
    },
    {
        "key": "security-baseline-compliance-check",
        "name": "安全基线合规核查编排",
        "description": "Linux SSH/特权账户基线核查 → 内核与句柄安全水位核查（纯只读合规审计编排）",
        "category": "合规审计",
        "dag_definition": {
            "nodes": [
                {
                    "id": "ssh_baseline",
                    "type": "SCRIPT_NODE",
                    "position": {"x": 120, "y": 140},
                    "data": {"label": "1. SSH 与账户基线核查", "on_failure": "ABORT"},
                },
                {
                    "id": "sysctl_check",
                    "type": "SCRIPT_NODE",
                    "position": {"x": 420, "y": 140},
                    "data": {"label": "2. 内核与句柄基线核查", "on_failure": "ABORT"},
                },
            ],
            "edges": [
                {"id": "e1", "source": "ssh_baseline", "target": "sysctl_check"},
            ],
        },
    },
]
