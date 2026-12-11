import hmac
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import decrypt_secret, get_current_user, require_roles
from app.models.asset_bridge import AssetSyncPipeline, AssetSyncRun
from app.models.mcp import MCPConnector
from app.models.user import User, UserRole
from app.schemas.asset_bridge import (
    AssetSyncPipelineCreateRequest,
    AssetSyncPipelineOut,
    AssetSyncPipelineUpdateRequest,
    AssetSyncRunOut,
    DiscoveryPushIngestRequest,
)
from app.services.asset_bridge_service import (
    commit_sync_run,
    execute_pipeline_dry_run,
    ingest_pushed_assets,
)
from app.services.audit_service import record_audit

router = APIRouter(prefix="/asset-bridge", tags=["asset-bridge"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


async def _serialize_pipelines(
    db: AsyncSession, pipelines: list[AssetSyncPipeline]
) -> list[AssetSyncPipelineOut]:
    if not pipelines:
        return []
    conn_ids = {p.source_connector_id for p in pipelines} | {
        p.target_connector_id for p in pipelines if p.target_connector_id
    }
    conn_map: dict[uuid.UUID, MCPConnector] = {}
    if conn_ids:
        rows = (await db.execute(select(MCPConnector).where(MCPConnector.id.in_(conn_ids)))).scalars().all()
        conn_map = {c.id: c for c in rows}

    out: list[AssetSyncPipelineOut] = []
    for p in pipelines:
        src = conn_map.get(p.source_connector_id)
        out.append(
            AssetSyncPipelineOut(
                id=p.id,
                name=p.name,
                description=p.description,
                source_connector_id=p.source_connector_id,
                source_connector_name=src.name if src else None,
                source_connector_type=src.connector_type if src else None,
                source_connection_mode=src.connection_mode if src else None,
                target_type=p.target_type,
                target_connector_id=p.target_connector_id,
                field_mapping=p.field_mapping or {},
                env_tag_rules=p.env_tag_rules or [],
                conflict_policy=p.conflict_policy,
                enabled=p.enabled,
                last_run_at=p.last_run_at,
                created_by=p.created_by,
                created_at=p.created_at,
                updated_at=p.updated_at,
            )
        )
    return out


async def _serialize_runs(db: AsyncSession, runs: list[AssetSyncRun]) -> list[AssetSyncRunOut]:
    if not runs:
        return []
    pids = {r.pipeline_id for r in runs}
    p_map: dict[uuid.UUID, str] = {}
    if pids:
        p_rows = (
            await db.execute(select(AssetSyncPipeline.id, AssetSyncPipeline.name).where(AssetSyncPipeline.id.in_(pids)))
        ).all()
        p_map = {pid: pname for pid, pname in p_rows}

    return [
        AssetSyncRunOut(
            id=r.id,
            pipeline_id=r.pipeline_id,
            pipeline_name=p_map.get(r.pipeline_id),
            mode=r.mode,
            status=r.status,
            total_fetched=r.total_fetched,
            created_count=r.created_count,
            updated_count=r.updated_count,
            skipped_count=r.skipped_count,
            conflict_count=r.conflict_count,
            diff_snapshot=r.diff_snapshot or [],
            error_message=r.error_message,
            triggered_by=r.triggered_by,
            started_at=r.started_at,
            finished_at=r.finished_at,
        )
        for r in runs
    ]


@router.get("/pipelines", response_model=list[AssetSyncPipelineOut])
async def list_pipelines(
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[AssetSyncPipelineOut]:
    rows = list((await db.execute(select(AssetSyncPipeline).order_by(AssetSyncPipeline.created_at.asc()))).scalars().all())
    return await _serialize_pipelines(db, rows)


@router.post("/pipelines", response_model=AssetSyncPipelineOut, status_code=status.HTTP_201_CREATED)
async def create_pipeline(
    payload: AssetSyncPipelineCreateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> AssetSyncPipelineOut:
    dup = (
        await db.execute(select(AssetSyncPipeline).where(AssetSyncPipeline.name == payload.name.strip()))
    ).scalar_one_or_none()
    if dup is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="同步管道名称已存在")

    src = (
        await db.execute(select(MCPConnector).where(MCPConnector.id == payload.source_connector_id))
    ).scalar_one_or_none()
    if src is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="源资产连接器不存在")

    pipe = AssetSyncPipeline(
        name=payload.name.strip(),
        description=payload.description,
        source_connector_id=payload.source_connector_id,
        target_type=payload.target_type.value,
        target_connector_id=payload.target_connector_id,
        field_mapping=payload.field_mapping,
        env_tag_rules=payload.env_tag_rules,
        conflict_policy=payload.conflict_policy.value,
        enabled=payload.enabled,
        created_by=current_user.id,
    )
    db.add(pipe)
    await db.flush()

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="ASSET_SYNC_PIPELINE_CREATE",
        resource_type="asset_sync_pipeline",
        resource_id=str(pipe.id),
        risk_level="MEDIUM",
        detail={"name": pipe.name, "source_connector": src.name},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(pipe)
    return (await _serialize_pipelines(db, [pipe]))[0]


@router.patch("/pipelines/{pipeline_id}", response_model=AssetSyncPipelineOut)
async def update_pipeline(
    pipeline_id: uuid.UUID,
    payload: AssetSyncPipelineUpdateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> AssetSyncPipelineOut:
    pipe = (
        await db.execute(select(AssetSyncPipeline).where(AssetSyncPipeline.id == pipeline_id))
    ).scalar_one_or_none()
    if pipe is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="同步管道不存在")

    if payload.name is not None:
        new_name = payload.name.strip()
        if new_name != pipe.name:
            dup = (
                await db.execute(
                    select(AssetSyncPipeline).where(
                        AssetSyncPipeline.name == new_name,
                        AssetSyncPipeline.id != pipe.id,
                    )
                )
            ).scalar_one_or_none()
            if dup is not None:
                raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="同步管道名称已被占用")
        pipe.name = new_name
    if payload.description is not None:
        pipe.description = payload.description
    if payload.source_connector_id is not None:
        pipe.source_connector_id = payload.source_connector_id
    if payload.target_type is not None:
        pipe.target_type = payload.target_type.value
    if payload.target_connector_id is not None:
        pipe.target_connector_id = payload.target_connector_id
    if payload.field_mapping is not None:
        pipe.field_mapping = payload.field_mapping
    if payload.env_tag_rules is not None:
        pipe.env_tag_rules = payload.env_tag_rules
    if payload.conflict_policy is not None:
        pipe.conflict_policy = payload.conflict_policy.value
    if payload.enabled is not None:
        pipe.enabled = payload.enabled

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="ASSET_SYNC_PIPELINE_UPDATE",
        resource_type="asset_sync_pipeline",
        resource_id=str(pipe.id),
        risk_level="MEDIUM",
        detail={"name": pipe.name},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(pipe)
    return (await _serialize_pipelines(db, [pipe]))[0]


@router.delete("/pipelines/{pipeline_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_pipeline(
    pipeline_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> None:
    pipe = (
        await db.execute(select(AssetSyncPipeline).where(AssetSyncPipeline.id == pipeline_id))
    ).scalar_one_or_none()
    if pipe is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="同步管道不存在")
    name = pipe.name
    await db.delete(pipe)
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="ASSET_SYNC_PIPELINE_DELETE",
        resource_type="asset_sync_pipeline",
        resource_id=str(pipeline_id),
        risk_level="MEDIUM",
        detail={"name": name},
        client_ip=_client_ip(request),
    )
    await db.commit()


@router.post("/pipelines/{pipeline_id}/dry-run", response_model=AssetSyncRunOut)
async def dry_run_pipeline(
    pipeline_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> AssetSyncRunOut:
    pipe = (
        await db.execute(select(AssetSyncPipeline).where(AssetSyncPipeline.id == pipeline_id))
    ).scalar_one_or_none()
    if pipe is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="同步管道不存在")
    if not pipe.enabled:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="同步管道已停用")

    run = await execute_pipeline_dry_run(db, pipeline=pipe, actor=current_user, client_ip=_client_ip(request))
    return (await _serialize_runs(db, [run]))[0]


@router.post("/runs/{run_id}/commit", response_model=AssetSyncRunOut)
async def commit_pipeline_run(
    run_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> AssetSyncRunOut:
    run = (await db.execute(select(AssetSyncRun).where(AssetSyncRun.id == run_id))).scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="同步快照不存在")

    pipe = (
        await db.execute(select(AssetSyncPipeline).where(AssetSyncPipeline.id == run.pipeline_id))
    ).scalar_one_or_none()
    if pipe is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="所属同步管道不存在")

    committed = await commit_sync_run(
        db,
        run=run,
        pipeline=pipe,
        actor=current_user,
        client_ip=_client_ip(request),
    )
    return (await _serialize_runs(db, [committed]))[0]


@router.get("/runs", response_model=list[AssetSyncRunOut])
async def list_sync_runs(
    pipeline_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[AssetSyncRunOut]:
    stmt = select(AssetSyncRun).order_by(AssetSyncRun.started_at.desc()).limit(limit)
    if pipeline_id is not None:
        stmt = stmt.where(AssetSyncRun.pipeline_id == pipeline_id)
    rows = list((await db.execute(stmt)).scalars().all())
    return await _serialize_runs(db, rows)


@router.get("/runs/{run_id}", response_model=AssetSyncRunOut)
async def get_sync_run(
    run_id: uuid.UUID,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> AssetSyncRunOut:
    run = (await db.execute(select(AssetSyncRun).where(AssetSyncRun.id == run_id))).scalar_one_or_none()
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="同步快照不存在")
    return (await _serialize_runs(db, [run]))[0]


@router.post("/ingest/{connector_id}", response_model=AssetSyncRunOut, status_code=status.HTTP_202_ACCEPTED)
async def discovery_push_ingest(
    connector_id: uuid.UUID,
    payload: DiscoveryPushIngestRequest,
    request: Request,
    x_discovery_token: str | None = Header(default=None, alias="X-Discovery-Token"),
    db: AsyncSession = Depends(get_db),
) -> AssetSyncRunOut:
    """Standard external push ingestion endpoint reserved for self-developed Discovery probes."""
    conn = (
        await db.execute(
            select(MCPConnector).where(MCPConnector.id == connector_id, MCPConnector.enabled.is_(True))
        )
    ).scalar_one_or_none()
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="发现源连接器不存在或未启用")

    if not conn.webhook_secret_ciphertext or not conn.webhook_secret_nonce or not x_discovery_token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Discovery Push Token 无效或缺失")

    expected = decrypt_secret(conn.webhook_secret_ciphertext, conn.webhook_secret_nonce)
    if not hmac.compare_digest(expected, x_discovery_token.strip()):
        await record_audit(
            db,
            actor_id=None,
            actor_name="discovery-push",
            action="ASSET_BRIDGE_PUSH_AUTH_FAILED",
            resource_type="mcp_connector",
            resource_id=str(connector_id),
            risk_level="HIGH",
            detail={"connector": conn.name},
            client_ip=_client_ip(request),
        )
        await db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Discovery Push Token 验证失败")

    pipe_stmt = select(AssetSyncPipeline).where(
        AssetSyncPipeline.source_connector_id == connector_id,
        AssetSyncPipeline.enabled.is_(True),
    )
    if payload.pipeline_id is not None:
        pipe_stmt = pipe_stmt.where(AssetSyncPipeline.id == payload.pipeline_id)
    pipe = (await db.execute(pipe_stmt.limit(1))).scalar_one_or_none()
    if pipe is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="未找到绑定该发现源的启用同步管道")

    run = await ingest_pushed_assets(
        db,
        connector=conn,
        pipeline=pipe,
        raw_assets=payload.assets,
        auto_commit=payload.auto_commit,
        client_ip=_client_ip(request),
    )
    return (await _serialize_runs(db, [run]))[0]
