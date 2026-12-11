import asyncio
import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import asyncssh
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.models.asset import Host, HostStatus, OsFamily
from app.models.metric import HostMetricSample
from app.services.executor import LocalVaultProvider, SSHExecutor, TargetHost, UserContext
from app.services.executor.local_vault import CredentialResolutionError

logger = logging.getLogger("aiops.metric_sampler")

# Single-line strictly read-only Linux metric probe reading /proc + df
LINUX_METRIC_SAMPLE_CMD = (
    "read -r _ u1 n1 s1 i1 w1 q1 sq1 _ < /proc/stat; "
    "sleep 0.2; "
    "read -r _ u2 n2 s2 i2 w2 q2 sq2 _ < /proc/stat; "
    "tot=$(( (u2+n2+s2+i2+w2+q2+sq2) - (u1+n1+s1+i1+w1+q1+sq1) )); "
    "idle=$(( (i2+w2) - (i1+w1) )); "
    "cpu=$(awk -v t=\"$tot\" -v id=\"$idle\" 'BEGIN{if(t>0) printf \"%.1f\", (t-id)*100/t; else print \"0.0\"}'); "
    "mem=$(awk '/^MemTotal:/{t=$2} /^MemAvailable:/{a=$2} /^MemFree:/{f=$2} END{avail=(a>0?a:f); if(t>0) printf \"%.1f\", (t-avail)*100/t; else print \"0.0\"}' /proc/meminfo); "
    "disk=$(df -P / | awk 'NR==2{gsub(/%/,\"\",$5); print $5}'); "
    "load=$(awk '{print $1}' /proc/loadavg); "
    "net=$(awk -F: 'NR>2 && $1 !~ /lo/{split($2,a,\" \"); rx+=a[1]; tx+=a[9]} END{printf \"%.1f %.1f\", rx/1024, tx/1024}' /proc/net/dev); "
    "echo \"CPU=${cpu} MEM=${mem} DISK=${disk} LOAD=${load} NET=${net}\""
)

_METRIC_LINE_RE = re.compile(
    r"CPU=(?P<cpu>[0-9.]+)\s+MEM=(?P<mem>[0-9.]+)\s+DISK=(?P<disk>[0-9.]+)\s+LOAD=(?P<load>[0-9.]+)"
    r"(?:\s+NET=(?P<rx>[0-9.]+)\s+(?P<tx>[0-9.]+))?"
)


def parse_linux_metric_output(stdout: str) -> dict[str, float] | None:
    """Parse CPU/MEM/DISK/LOAD/NET key-value line from LINUX_METRIC_SAMPLE_CMD."""
    if not stdout:
        return None
    for line in reversed(stdout.strip().splitlines()):
        m = _METRIC_LINE_RE.search(line.strip())
        if not m:
            continue
        cpu = max(0.0, min(100.0, float(m.group("cpu"))))
        mem = max(0.0, min(100.0, float(m.group("mem"))))
        disk = max(0.0, min(100.0, float(m.group("disk"))))
        load_1m = max(0.0, float(m.group("load")))
        rx = float(m.group("rx")) if m.group("rx") is not None else None
        tx = float(m.group("tx")) if m.group("tx") is not None else None
        return {
            "cpu_pct": round(cpu, 2),
            "mem_pct": round(mem, 2),
            "disk_pct": round(disk, 2),
            "load_1m": round(load_1m, 2),
            "net_rx_kb": round(rx, 2) if rx is not None else None,
            "net_tx_kb": round(tx, 2) if tx is not None else None,
        }
    return None


async def sample_single_host(
    session_factory: async_sessionmaker[AsyncSession],
    host_id: uuid.UUID,
) -> HostMetricSample | None:
    """Collect one real-time read-only resource sample from a single Linux host via AsyncSSH."""
    async with session_factory() as db:
        host = (await db.execute(select(Host).where(Host.id == host_id))).scalar_one_or_none()
        if host is None or host.os_family != OsFamily.LINUX.value or host.credential_id is None:
            return None
        target = TargetHost(
            host_id=str(host.id),
            ci_id=host.ci_id,
            hostname=host.hostname,
            ip=host.ip,
            port=host.port,
            os_family=host.os_family,
            env_tag=host.env_tag,
        )
        vault = LocalVaultProvider(db)
        try:
            cred = await vault.resolve(
                str(host.credential_id),
                target,
                UserContext(user_id="system", username="metric-sampler", role="system"),
            )
        except CredentialResolutionError:
            return None

    ssh_exec = SSHExecutor(connect_timeout_sec=5)
    try:
        connect_kwargs = ssh_exec._build_connect_kwargs(target, cred)
        async with asyncio.timeout(8):
            async with asyncssh.connect(**connect_kwargs) as conn:
                proc = await conn.run(LINUX_METRIC_SAMPLE_CMD, check=False, timeout=6)
                parsed = parse_linux_metric_output(proc.stdout or "")
                if parsed is None:
                    return None
    except Exception as exc:
        logger.debug("Metric sample skipped for %s (%s)", target.hostname, type(exc).__name__)
        return None

    now = datetime.now(timezone.utc)
    sample = HostMetricSample(
        host_id=host_id,
        cpu_pct=parsed["cpu_pct"],
        mem_pct=parsed["mem_pct"],
        disk_pct=parsed["disk_pct"],
        load_1m=parsed["load_1m"],
        net_rx_kb=parsed.get("net_rx_kb"),
        net_tx_kb=parsed.get("net_tx_kb"),
        sampled_at=now,
    )
    async with session_factory() as db:
        db.add(sample)
        host_row = (await db.execute(select(Host).where(Host.id == host_id))).scalar_one_or_none()
        if host_row is not None and host_row.status == HostStatus.UNKNOWN.value:
            host_row.status = HostStatus.ONLINE.value
            host_row.last_checked_at = now
            host_row.last_check_message = "指标采样器连通成功"
        await db.commit()
        await db.refresh(sample)
    return sample


async def purge_expired_samples(
    session_factory: async_sessionmaker[AsyncSession],
    retention_hours: int = 24,
) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=retention_hours)
    async with session_factory() as db:
        res = await db.execute(delete(HostMetricSample).where(HostMetricSample.sampled_at < cutoff))
        await db.commit()
        return int(res.rowcount or 0)


async def sample_all_eligible_hosts(
    session_factory: async_sessionmaker[AsyncSession],
) -> dict[str, Any]:
    """Sample all online/unknown credentialed Linux hosts (concurrency <= 5) and purge >24h rows."""
    async with session_factory() as db:
        host_ids = list(
            (
                await db.execute(
                    select(Host.id).where(
                        Host.os_family == OsFamily.LINUX.value,
                        Host.credential_id.is_not(None),
                        Host.status != HostStatus.OFFLINE.value,
                    )
                )
            )
            .scalars()
            .all()
        )

    sem = asyncio.Semaphore(5)

    async def _bounded(hid: uuid.UUID) -> bool:
        async with sem:
            return (await sample_single_host(session_factory, hid)) is not None

    results = await asyncio.gather(*[_bounded(hid) for hid in host_ids], return_exceptions=True)
    succeeded = sum(1 for r in results if r is True)
    purged = await purge_expired_samples(session_factory, retention_hours=24)
    return {"eligible": len(host_ids), "sampled": succeeded, "purged": purged}


async def metric_sampler_loop(session_factory: async_sessionmaker[AsyncSession]) -> None:
    """Background async loop collecting host metrics every METRIC_SAMPLE_INTERVAL_SEC seconds."""
    logger.info(
        "Lightweight host metric sampler started (interval=%ss)",
        settings.METRIC_SAMPLE_INTERVAL_SEC,
    )
    await asyncio.sleep(3)
    while True:
        try:
            summary = await sample_all_eligible_hosts(session_factory)
            logger.debug("Metric sampler cycle: %s", summary)
        except asyncio.CancelledError:
            logger.info("Metric sampler loop stopping.")
            raise
        except Exception as exc:
            logger.warning("Metric sampler cycle error: %s", type(exc).__name__)
        await asyncio.sleep(max(10, settings.METRIC_SAMPLE_INTERVAL_SEC))
