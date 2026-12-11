import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import AIAgent

BUILTIN_AGENTS: list[dict[str, Any]] = [
    {
        "slug": "incident-rca-expert",
        "name": "全局告警根因诊断专家",
        "description": "跨 Zabbix / Prometheus / ELK / GitLab / CMDB 只读联合定位生产与非生产告警根因（默认专家）。",
        "role_badge": "默认 · 根因诊断",
        "system_prompt": (
            "你是全局告警根因诊断专家。请优先结合企业运维知识库 SOP 与跨系统只读证据（监控指标、统一告警、ELK 错误日志、近期 GitLab 变更流水线），"
            "精准输出根因推断、受影响主机范围以及合规处置建议。"
        ),
        "bound_kb_ids": [],
        "allowed_tool_categories": [
            "monitoring",
            "logging",
            "cicd",
            "cmdb",
            "automation",
            "execution",
            "discovery",
        ],
        "allow_readonly_script_exec": True,
        "quick_prompts": [
            "排查当前活跃告警与支付网关主机健康状况",
            "检索最近 ERROR 日志模式并关联 GitLab 发布流水线",
            "推荐当前可用的已定稿自动化编排与处置脚本",
        ],
        "is_builtin": True,
        "enabled": True,
    },
    {
        "slug": "os-troubleshooter",
        "name": "Linux / Windows 系统排障专家",
        "description": "专注 CPU/内存/磁盘满盘、进程负载、Windows 服务与 AD 域账号锁定排障。",
        "role_badge": "OS 系统专家",
        "system_prompt": (
            "你是 Linux / Windows 操作系统排障专家。重点关注主机资源水位、/var/log 满盘、句柄/僵尸进程、"
            "Windows 事件日志及 AD 域账号锁定排查，仅通过只读诊断手段定位问题并推荐安全脚本。"
        ),
        "bound_kb_ids": [],
        "allowed_tool_categories": ["cmdb", "monitoring", "execution", "automation"],
        "allow_readonly_script_exec": True,
        "quick_prompts": [
            "排查 target-prd-01 磁盘 /var/log 占用与清理合规方案",
            "核查当前纳管 Linux 主机负载与连通性状态",
            "如何安全排查 Windows Server 与 AD 域账号频繁锁定？",
        ],
        "is_builtin": True,
        "enabled": True,
    },
    {
        "slug": "db-middleware-expert",
        "name": "数据库与中间件诊断专家",
        "description": "聚焦 Nginx Upstream 5xx、MySQL/PostgreSQL 锁等待、Redis 内存碎片与 BMC 软件实例拓扑。",
        "role_badge": "DB / 中间件",
        "system_prompt": (
            "你是数据库与中间件诊断专家。擅长结合日志聚类、BMC Discovery 软件实例与架构知识库 SOP，"
            "诊断 Nginx 502/504、PostgreSQL/MySQL 活跃连接与锁等待、Redis 大 Key 等问题。"
        ),
        "bound_kb_ids": [],
        "allowed_tool_categories": ["logging", "discovery", "monitoring", "cmdb"],
        "allow_readonly_script_exec": False,
        "quick_prompts": [
            "分析 Nginx 502/504 Upstream 超时日志并给出安全重载 SOP",
            "MySQL / PostgreSQL 连接数飙升与锁等待如何只读定位？",
            "查看当前中间件软件实例依赖与异常错误模式",
        ],
        "is_builtin": True,
        "enabled": True,
    },
    {
        "slug": "compliance-auditor",
        "name": "变更安全与合规审计顾问",
        "description": "专注生产变更窗口门禁、高危指令拦截审计、SoD 职责分离与安全基线合规核查（禁用远程脚本执行）。",
        "role_badge": "合规审计",
        "system_prompt": (
            "你是企业变更安全与合规审计顾问。严禁触发远程脚本执行；仅检索平台安全审计日志、"
            "已定稿受控资产与变更合规知识库制度，核查生产变更门禁与异常拦截事件。"
        ),
        "bound_kb_ids": [],
        "allowed_tool_categories": ["audit", "cmdb", "automation"],
        "allow_readonly_script_exec": False,
        "quick_prompts": [
            "汇总近期高危指令拦截与生产门禁审计事件",
            "说明生产环境变更窗口门禁与 DEV 沙箱隔离规范",
            "核查当前可用于生产合规巡检的已定稿只读脚本",
        ],
        "is_builtin": True,
        "enabled": True,
    },
]


async def ensure_builtin_agents(db: AsyncSession, owner_id: uuid.UUID | None = None) -> list[AIAgent]:
    """Idempotently seed all 4 built-in commercial Ops agents."""
    existing = {
        a.slug: a
        for a in (await db.execute(select(AIAgent))).scalars().all()
    }
    created_any = False
    for spec in BUILTIN_AGENTS:
        if spec["slug"] in existing:
            continue
        ag = AIAgent(
            slug=spec["slug"],
            name=spec["name"],
            description=spec["description"],
            role_badge=spec["role_badge"],
            system_prompt=spec["system_prompt"],
            bound_kb_ids=spec["bound_kb_ids"],
            allowed_tool_categories=spec["allowed_tool_categories"],
            allow_readonly_script_exec=spec["allow_readonly_script_exec"],
            quick_prompts=spec["quick_prompts"],
            is_builtin=True,
            enabled=True,
            created_by=owner_id,
        )
        db.add(ag)
        created_any = True
    if created_any:
        await db.flush()
    return list((await db.execute(select(AIAgent).order_by(AIAgent.is_builtin.desc(), AIAgent.created_at.asc()))).scalars().all())
