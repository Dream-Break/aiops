import re
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.models.asset import EnvTag, Host, HostStatus, OsFamily
from app.models.asset_bridge import (
    AssetSyncPipeline,
    AssetSyncRun,
    AssetSyncRunMode,
    AssetSyncRunStatus,
    AssetSyncTargetType,
    ConflictPolicy,
)
from app.models.mcp import MCPConnector, MCPConnectorType
from app.models.user import User, UserRole
from app.services.audit_service import record_audit
from app.services.mcp.registry import mcp_registry

VALID_ENV_TAGS = {e.value for e in EnvTag}
PATH_TOKEN_RE = re.compile(r"([^[.\]]+)|\[(\d+)\]")


def _extract_nested(obj: Any, path: str | None) -> Any:
    if not path or obj is None:
        return None
    curr = obj
    for m in PATH_TOKEN_RE.finditer(path):
        key, idx = m.group(1), m.group(2)
        if key is not None:
            if isinstance(curr, dict) and key in curr:
                curr = curr[key]
            else:
                return None
        elif idx is not None:
            i = int(idx)
            if isinstance(curr, list) and 0 <= i < len(curr):
                curr = curr[i]
            else:
                return None
    return curr


def _normalize_os_family(raw_os: Any) -> str:
    txt = str(raw_os or "").lower()
    if "win" in txt:
        return OsFamily.WINDOWS.value
    return OsFamily.LINUX.value


def normalize_asset_record(
    raw: dict[str, Any],
    field_mapping: dict[str, Any] | None,
    env_tag_rules: list[dict[str, Any]] | None,
) -> dict[str, Any] | None:
    fm = field_mapping or {}
    ci_id = (
        _extract_nested(raw, fm.get("ci_id"))
        or raw.get("ci_id")
        or raw.get("key")
        or raw.get("hostid")
    )
    hostname = (
        _extract_nested(raw, fm.get("hostname"))
        or raw.get("hostname")
        or raw.get("name")
        or raw.get("host")
    )
    ip = (
        _extract_nested(raw, fm.get("ip"))
        or raw.get("ip")
        or raw.get("ip_addr")
        or _extract_nested(raw, "interfaces[0].ip")
    )
    if not ci_id or not hostname or not ip:
        return None

    raw_os_family = _extract_nested(raw, fm.get("os_family")) or raw.get("os_family") or raw.get("os")
    raw_os_distro = _extract_nested(raw, fm.get("os_distro")) or raw.get("os_distro") or raw.get("os_version") or raw.get("os")
    os_family = _normalize_os_family(raw_os_family or raw_os_distro)

    raw_port = _extract_nested(raw, fm.get("port")) or raw.get("port")
    try:
        port = int(raw_port) if raw_port is not None else (5985 if os_family == OsFamily.WINDOWS.value else 22)
    except (TypeError, ValueError):
        port = 5985 if os_family == OsFamily.WINDOWS.value else 22

    tags: dict[str, str] = {}
    if isinstance(raw.get("tags"), dict):
        for k, v in raw["tags"].items():
            tags[str(k)] = str(v)
    if raw.get("ram"):
        tags.setdefault("ram", str(raw["ram"]))
    if raw.get("num_processors"):
        tags.setdefault("cpu_cores", str(raw["num_processors"]))
    if isinstance(raw.get("groups"), list) and raw["groups"]:
        g_names = [str(g.get("name")) for g in raw["groups"] if isinstance(g, dict) and g.get("name")]
        if g_names:
            tags.setdefault("groups", ",".join(g_names))

    normalized = {
        "ci_id": str(ci_id).strip()[:128],
        "hostname": str(hostname).strip()[:128],
        "ip": str(ip).strip()[:128],
        "port": port,
        "os_family": os_family,
        "os_distro": str(raw_os_distro).strip()[:128] if raw_os_distro else None,
        "tags": tags,
        "env_tag": EnvTag.DEV.value,
    }

    # Evaluate auto env_tag_rules in order; first match wins, default DEV
    for rule in env_tag_rules or []:
        if not isinstance(rule, dict):
            continue
        match_field = str(rule.get("match_field") or "hostname")
        pattern = str(rule.get("regex") or "")
        target_env = str(rule.get("env_tag") or "").upper()
        if not pattern or target_env not in VALID_ENV_TAGS:
            continue
        candidate = normalized.get(match_field)
        if candidate is None:
            candidate = _extract_nested(raw, match_field)
        if candidate is not None:
            try:
                if re.search(pattern, str(candidate)):
                    normalized["env_tag"] = target_env
                    break
            except re.error:
                continue

    return normalized


async def _fetch_source_records(
    db: AsyncSession,
    source_connector: MCPConnector,
    *,
    actor_id: uuid.UUID | None,
    actor_name: str,
    actor_role: str,
    client_ip: str | None,
) -> list[dict[str, Any]]:
    if source_connector.connector_type == MCPConnectorType.BMC_DISCOVERY.value:
        res = await mcp_registry.invoke_tool(
            db,
            connector_id=source_connector.id,
            tool_name="fetch_hosts_batch",
            arguments={"limit": 200},
            actor_id=actor_id,
            actor_name=actor_name,
            actor_role=actor_role,
            client_ip=client_ip,
            source="asset_bridge",
        )
        data = res.get("result") or {}
        if isinstance(data.get("hosts"), list):
            return list(data["hosts"])
        raw = data.get("raw")
        if isinstance(raw, list):
            return raw
        return []

    if source_connector.connector_type == MCPConnectorType.ZABBIX.value:
        res = await mcp_registry.invoke_tool(
            db,
            connector_id=source_connector.id,
            tool_name="list_hosts",
            arguments={"limit": 200},
            actor_id=actor_id,
            actor_name=actor_name,
            actor_role=actor_role,
            client_ip=client_ip,
            source="asset_bridge",
        )
        data = res.get("result") or {}
        if isinstance(data.get("hosts"), list):
            return list(data["hosts"])
        if isinstance(data.get("raw"), list):
            return list(data["raw"])
        return []

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=f"不支持作为资产拉取源的连接器类型：{source_connector.connector_type}",
    )


async def compute_etl_diff(
    db: AsyncSession,
    *,
    pipeline: AssetSyncPipeline,
    raw_records: list[dict[str, Any]],
    actor_id: uuid.UUID | None,
    actor_name: str,
    client_ip: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    # 1. Normalize & deduplicate by ci_id (last-write-wins within batch)
    dedup_map: dict[str, dict[str, Any]] = {}
    for raw in raw_records:
        if not isinstance(raw, dict):
            continue
        norm = normalize_asset_record(raw, pipeline.field_mapping, pipeline.env_tag_rules)
        if norm is not None:
            dedup_map[norm["ci_id"]] = norm

    ci_ids = list(dedup_map.keys())
    existing_map: dict[str, Host] = {}
    if ci_ids:
        existing_rows = (await db.execute(select(Host).where(Host.ci_id.in_(ci_ids)))).scalars().all()
        existing_map = {h.ci_id: h for h in existing_rows}

    diff_items: list[dict[str, Any]] = []
    counts = {"total_fetched": len(raw_records), "created": 0, "updated": 0, "skipped": 0, "conflict": 0}

    for ci_id, after in dedup_map.items():
        existing = existing_map.get(ci_id)
        if existing is None:
            counts["created"] += 1
            diff_items.append(
                {
                    "ci_id": ci_id,
                    "action": "CREATE",
                    "before": None,
                    "after": after,
                    "reason": "平台主机库不存在该 CI，将新增纳管",
                }
            )
            continue

        before = {
            "ci_id": existing.ci_id,
            "hostname": existing.hostname,
            "ip": existing.ip,
            "port": existing.port,
            "os_family": existing.os_family,
            "os_distro": existing.os_distro,
            "env_tag": existing.env_tag,
            "tags": existing.tags or {},
        }

        # HARD RED LINE #3: Existing PRD host can NEVER be automatically downgraded to non-PRD
        if existing.env_tag == EnvTag.PRD.value and after["env_tag"] != EnvTag.PRD.value:
            counts["conflict"] += 1
            diff_items.append(
                {
                    "ci_id": ci_id,
                    "action": "CONFLICT_PRD_DOWNGRADE",
                    "before": before,
                    "after": after,
                    "reason": (
                        f"PRD 防自动降级保护拦截：平台内 {existing.hostname} ({ci_id}) 当前为 PRD，"
                        f"外部源规则推导为 {after['env_tag']}，已强制跳过覆盖"
                    ),
                }
            )
            await record_audit(
                db,
                actor_id=actor_id,
                actor_name=actor_name,
                action="ASSET_SYNC_PRD_PROTECTED",
                resource_type="asset_sync_pipeline",
                resource_id=str(pipeline.id),
                env_tag="PRD",
                risk_level="HIGH",
                detail={
                    "pipeline": pipeline.name,
                    "ci_id": ci_id,
                    "existing_env": existing.env_tag,
                    "incoming_env": after["env_tag"],
                    "incoming_hostname": after["hostname"],
                },
                client_ip=client_ip,
            )
            continue

        if pipeline.conflict_policy == ConflictPolicy.SKIP_EXISTING.value:
            counts["skipped"] += 1
            diff_items.append(
                {
                    "ci_id": ci_id,
                    "action": "SKIPPED",
                    "before": before,
                    "after": after,
                    "reason": "冲突策略为 skip_existing，跳过已有主机",
                }
            )
            continue

        merged_tags = {**(existing.tags or {}), **(after.get("tags") or {})}
        after_merged = {**after, "tags": merged_tags}

        changed = (
            existing.hostname != after["hostname"]
            or existing.ip != after["ip"]
            or existing.os_family != after["os_family"]
            or (existing.os_distro or "") != (after["os_distro"] or "")
            or existing.env_tag != after["env_tag"]
            or (existing.tags or {}) != merged_tags
        )
        if not changed:
            counts["skipped"] += 1
            diff_items.append(
                {
                    "ci_id": ci_id,
                    "action": "UNCHANGED",
                    "before": before,
                    "after": after_merged,
                    "reason": "字段完全一致，无需变更",
                }
            )
        else:
            counts["updated"] += 1
            diff_items.append(
                {
                    "ci_id": ci_id,
                    "action": "UPDATE",
                    "before": before,
                    "after": after_merged,
                    "reason": "主机属性或标签存在差异，将更新",
                }
            )

    return diff_items, counts


def _diff_touches_prd(diff_items: list[dict[str, Any]]) -> bool:
    for item in diff_items:
        action = item.get("action")
        if action not in ("CREATE", "UPDATE"):
            continue
        after_env = (item.get("after") or {}).get("env_tag")
        before_env = (item.get("before") or {}).get("env_tag")
        if after_env == EnvTag.PRD.value or before_env == EnvTag.PRD.value:
            return True
    return False


async def _apply_diff_items(
    db: AsyncSession,
    *,
    pipeline: AssetSyncPipeline,
    diff_items: list[dict[str, Any]],
    allow_prd_mutation: bool,
    actor_id: uuid.UUID | None,
    actor_name: str,
    actor_role: str,
    client_ip: str | None = None,
) -> tuple[int, int, int, int]:
    created = 0
    updated = 0
    skipped = 0
    conflict = 0
    synced_payload: list[dict[str, Any]] = []

    for item in diff_items:
        action = item.get("action")
        if action == "CONFLICT_PRD_DOWNGRADE":
            conflict += 1
            continue
        if action in ("UNCHANGED", "SKIPPED"):
            skipped += 1
            continue
        if action not in ("CREATE", "UPDATE"):
            continue

        after = item.get("after") or {}
        ci_id = str(after.get("ci_id") or "")
        if not ci_id:
            continue

        existing = (await db.execute(select(Host).where(Host.ci_id == ci_id))).scalar_one_or_none()
        # Re-check PRD downgrade inside commit transaction
        if existing is not None and existing.env_tag == EnvTag.PRD.value and after.get("env_tag") != EnvTag.PRD.value:
            conflict += 1
            continue

        touches_prd = after.get("env_tag") == EnvTag.PRD.value or (
            existing is not None and existing.env_tag == EnvTag.PRD.value
        )
        if touches_prd and not allow_prd_mutation:
            skipped += 1
            continue

        if existing is None:
            host = Host(
                ci_id=ci_id,
                hostname=after["hostname"],
                ip=after["ip"],
                port=int(after.get("port") or 22),
                os_family=after.get("os_family") or OsFamily.LINUX.value,
                os_distro=after.get("os_distro"),
                env_tag=after.get("env_tag") or EnvTag.DEV.value,
                tags=after.get("tags") or {},
                status=HostStatus.UNKNOWN.value,
            )
            db.add(host)
            created += 1
            synced_payload.append(after)
        else:
            existing.hostname = after["hostname"]
            existing.ip = after["ip"]
            existing.os_family = after.get("os_family") or existing.os_family
            existing.os_distro = after.get("os_distro")
            existing.env_tag = after.get("env_tag") or existing.env_tag
            existing.tags = {**(existing.tags or {}), **(after.get("tags") or {})}
            flag_modified(existing, "tags")
            updated += 1
            synced_payload.append({**after, "tags": existing.tags})

    if (
        synced_payload
        and pipeline.target_type == AssetSyncTargetType.EXTERNAL_CMDB.value
        and pipeline.target_connector_id is not None
    ):
        await mcp_registry.invoke_tool(
            db,
            connector_id=pipeline.target_connector_id,
            tool_name="upsert_ci_from_bridge",
            arguments={"items": synced_payload},
            actor_id=actor_id,
            actor_name=actor_name,
            actor_role=actor_role,
            client_ip=client_ip,
            source="asset_bridge_commit",
            commit_audit=False,
        )

    return created, updated, skipped, conflict


async def execute_pipeline_dry_run(
    db: AsyncSession,
    *,
    pipeline: AssetSyncPipeline,
    actor: User,
    client_ip: str | None = None,
) -> AssetSyncRun:
    source_conn = (
        await db.execute(select(MCPConnector).where(MCPConnector.id == pipeline.source_connector_id))
    ).scalar_one_or_none()
    if source_conn is None or not source_conn.enabled:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="源连接器不存在或已停用")

    run = AssetSyncRun(
        pipeline_id=pipeline.id,
        mode=AssetSyncRunMode.DRY_RUN.value,
        status=AssetSyncRunStatus.RUNNING.value,
        triggered_by=actor.username,
        started_at=datetime.now(timezone.utc),
    )
    db.add(run)
    await db.flush()

    try:
        raw_records = await _fetch_source_records(
            db,
            source_conn,
            actor_id=actor.id,
            actor_name=actor.username,
            actor_role=actor.role,
            client_ip=client_ip,
        )
        diff_items, counts = await compute_etl_diff(
            db,
            pipeline=pipeline,
            raw_records=raw_records,
            actor_id=actor.id,
            actor_name=actor.username,
            client_ip=client_ip,
        )
        run.status = AssetSyncRunStatus.PREVIEW_READY.value
        run.total_fetched = counts["total_fetched"]
        run.created_count = counts["created"]
        run.updated_count = counts["updated"]
        run.skipped_count = counts["skipped"]
        run.conflict_count = counts["conflict"]
        run.diff_snapshot = diff_items
        run.finished_at = datetime.now(timezone.utc)
        pipeline.last_run_at = run.finished_at
    except Exception as exc:
        run.status = AssetSyncRunStatus.FAILED.value
        run.error_message = f"Dry-Run 拉取或清洗失败（{type(exc).__name__}）"
        run.finished_at = datetime.now(timezone.utc)

    await record_audit(
        db,
        actor_id=actor.id,
        actor_name=actor.username,
        action="ASSET_SYNC_DRY_RUN",
        resource_type="asset_sync_run",
        resource_id=str(run.id),
        risk_level="LOW",
        detail={
            "pipeline": pipeline.name,
            "status": run.status,
            "created": run.created_count,
            "updated": run.updated_count,
            "conflict": run.conflict_count,
        },
        client_ip=client_ip,
    )
    await db.commit()
    await db.refresh(run)
    return run


async def commit_sync_run(
    db: AsyncSession,
    *,
    run: AssetSyncRun,
    pipeline: AssetSyncPipeline,
    actor: User,
    client_ip: str | None = None,
) -> AssetSyncRun:
    if run.status != AssetSyncRunStatus.PREVIEW_READY.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"同步任务当前状态为 [{run.status}]，仅 PREVIEW_READY 预览状态允许提交落库",
        )

    diff_items = list(run.diff_snapshot or [])
    if _diff_touches_prd(diff_items) and actor.role != UserRole.ADMIN.value:
        await record_audit(
            db,
            actor_id=actor.id,
            actor_name=actor.username,
            action="ASSET_SYNC_PRD_FORBIDDEN",
            resource_type="asset_sync_run",
            resource_id=str(run.id),
            env_tag="PRD",
            risk_level="HIGH",
            detail={"pipeline": pipeline.name, "role": actor.role},
            client_ip=client_ip,
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限拦截：涉及新建或变更 PRD 生产主机资产的同步提交仅限 admin 角色执行",
        )

    created, updated, skipped, conflict = await _apply_diff_items(
        db,
        pipeline=pipeline,
        diff_items=diff_items,
        allow_prd_mutation=(actor.role == UserRole.ADMIN.value),
        actor_id=actor.id,
        actor_name=actor.username,
        actor_role=actor.role,
        client_ip=client_ip,
    )
    run.mode = AssetSyncRunMode.COMMIT.value
    run.created_count = created
    run.updated_count = updated
    run.skipped_count = skipped
    run.conflict_count = conflict
    run.status = AssetSyncRunStatus.PARTIAL_CONFLICT.value if conflict > 0 else AssetSyncRunStatus.SUCCESS.value
    run.finished_at = datetime.now(timezone.utc)
    pipeline.last_run_at = run.finished_at

    await record_audit(
        db,
        actor_id=actor.id,
        actor_name=actor.username,
        action="ASSET_SYNC_COMMIT",
        resource_type="asset_sync_run",
        resource_id=str(run.id),
        env_tag="PRD" if _diff_touches_prd(diff_items) else None,
        risk_level="MEDIUM" if _diff_touches_prd(diff_items) else "LOW",
        detail={
            "pipeline": pipeline.name,
            "status": run.status,
            "created": created,
            "updated": updated,
            "skipped": skipped,
            "conflict": conflict,
        },
        client_ip=client_ip,
    )
    await db.commit()
    await db.refresh(run)
    return run


async def ingest_pushed_assets(
    db: AsyncSession,
    *,
    connector: MCPConnector,
    pipeline: AssetSyncPipeline,
    raw_assets: list[dict[str, Any]],
    auto_commit: bool,
    client_ip: str | None = None,
) -> AssetSyncRun:
    run = AssetSyncRun(
        pipeline_id=pipeline.id,
        mode=AssetSyncRunMode.PUSH_INGEST.value,
        status=AssetSyncRunStatus.RUNNING.value,
        triggered_by=f"push:{connector.name}",
        started_at=datetime.now(timezone.utc),
    )
    db.add(run)
    await db.flush()

    diff_items, counts = await compute_etl_diff(
        db,
        pipeline=pipeline,
        raw_records=raw_assets,
        actor_id=None,
        actor_name=f"push:{connector.name}",
        client_ip=client_ip,
    )
    run.total_fetched = counts["total_fetched"]
    run.diff_snapshot = diff_items

    if auto_commit:
        # Unattended external push NEVER creates/mutates PRD hosts automatically
        created, updated, skipped, conflict = await _apply_diff_items(
            db,
            pipeline=pipeline,
            diff_items=diff_items,
            allow_prd_mutation=False,
            actor_id=None,
            actor_name=f"push:{connector.name}",
            actor_role=UserRole.OPERATOR.value,
            client_ip=client_ip,
        )
        run.created_count = created
        run.updated_count = updated
        run.skipped_count = skipped
        run.conflict_count = conflict
        run.status = AssetSyncRunStatus.PARTIAL_CONFLICT.value if conflict > 0 else AssetSyncRunStatus.SUCCESS.value
    else:
        run.created_count = counts["created"]
        run.updated_count = counts["updated"]
        run.skipped_count = counts["skipped"]
        run.conflict_count = counts["conflict"]
        run.status = AssetSyncRunStatus.PREVIEW_READY.value

    run.finished_at = datetime.now(timezone.utc)
    pipeline.last_run_at = run.finished_at

    await record_audit(
        db,
        actor_id=None,
        actor_name=f"push:{connector.name}",
        action="ASSET_BRIDGE_PUSH_INGEST",
        resource_type="asset_sync_run",
        resource_id=str(run.id),
        risk_level="LOW",
        detail={
            "connector": connector.name,
            "pipeline": pipeline.name,
            "auto_commit": auto_commit,
            "total_fetched": run.total_fetched,
            "conflict_count": run.conflict_count,
        },
        client_ip=client_ip,
    )
    await db.commit()
    await db.refresh(run)
    return run
