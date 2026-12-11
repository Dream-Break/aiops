import asyncio
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.core.database import get_db, get_session_factory
from app.core.security import get_current_user, require_roles
from app.models.asset import EnvTag, Host
from app.models.execution import (
    ExecutionHostTask,
    ExecutionStatus,
    ExecutionType,
    JobExecution,
    TriggerSource,
)
from app.models.schedule import ScheduledJob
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
from app.schemas.execution import ExecutionOut, VerifyNonProdRequest
from app.schemas.script import (
    DevSandboxRunRequest,
    ScriptAssetDetail,
    ScriptAssetSummary,
    ScriptAssetUpdateRequest,
    ScriptCreateRequest,
    ScriptReviewRequest,
    ScriptTemplateCloneRequest,
    ScriptVersionBrief,
    ScriptVersionCreateRequest,
    ScriptVersionOut,
    ScriptVersionUpdateRequest,
    StaticScanRequest,
)
from app.services.audit_service import record_audit
from app.services.chatops_service import notify_event_async
from app.services.command_guard import compute_version_sha256, scan_script_content
from app.services.execution_guard import highest_env_tag, render_script_with_params, scan_rendered_script
from app.services.execution_runner import register_running_task, run_single_script_execution
from app.services.executor import RenderedScript, UserContext
from app.services.script_lifecycle import (
    deprecate_script_version,
    ensure_draft_editable,
    next_semver,
    publish_script_version,
    review_script_version,
    submit_version_for_review,
    verify_non_prod_script_version,
    verify_version_integrity,
)
from app.services.script_templates import SCRIPT_TEMPLATES

router = APIRouter(prefix="/scripts", tags=["scripts"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


async def _load_user_names(db: AsyncSession, user_ids: set[uuid.UUID]) -> dict[uuid.UUID, str]:
    if not user_ids:
        return {}
    rows = (await db.execute(select(User.id, User.display_name, User.username).where(User.id.in_(user_ids)))).all()
    return {uid: f"{dname} ({uname})" for uid, dname, uname in rows}


def _serialize_version(ver: ScriptVersion, user_map: dict[uuid.UUID, str]) -> ScriptVersionOut:
    return ScriptVersionOut(
        id=ver.id,
        asset_id=ver.asset_id,
        version=ver.version,
        content=ver.content,
        rollback_content=ver.rollback_content,
        params_schema=ver.params_schema or {"parameters": []},
        source_type=ver.source_type,
        status=ver.status,
        content_sha256=ver.content_sha256,
        static_scan_result=ver.static_scan_result,
        ai_audit_report=ver.ai_audit_report,
        reviewer_id=ver.reviewer_id,
        reviewer_name=user_map.get(ver.reviewer_id) if ver.reviewer_id else None,
        review_comment=ver.review_comment,
        reviewed_at=ver.reviewed_at,
        non_prod_evidence_run_id=ver.non_prod_evidence_run_id,
        published_by=ver.published_by,
        published_at=ver.published_at,
        created_by=ver.created_by,
        created_by_name=user_map.get(ver.created_by) if ver.created_by else None,
        last_edited_by=ver.last_edited_by,
        last_edited_by_name=user_map.get(ver.last_edited_by) if ver.last_edited_by else None,
        created_at=ver.created_at,
        updated_at=ver.updated_at,
    )


async def _get_asset_with_versions(db: AsyncSession, asset_id: uuid.UUID) -> ScriptAsset:
    asset = (
        await db.execute(
            select(ScriptAsset).options(selectinload(ScriptAsset.versions)).where(ScriptAsset.id == asset_id)
        )
    ).scalar_one_or_none()
    if asset is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="脚本资产不存在")
    return asset


async def _get_version(db: AsyncSession, asset_id: uuid.UUID, version_id: uuid.UUID) -> tuple[ScriptAsset, ScriptVersion]:
    asset = await _get_asset_with_versions(db, asset_id)
    version = next((v for v in asset.versions if v.id == version_id), None)
    if version is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="脚本版本不存在")
    return asset, version


@router.post("/static-scan")
async def preview_static_scan(
    payload: StaticScanRequest,
    _: User = Depends(get_current_user),
) -> dict:
    """Stateless high-risk static scan (main + rollback) for live Monaco editor inspection."""
    return scan_script_content(payload.content, payload.language.value, payload.rollback_content)


@router.get("/templates")
async def list_script_templates(
    group: str | None = Query(default=None),
    os_family: str | None = Query(default=None),
    q: str | None = Query(default=None),
    _: User = Depends(get_current_user),
) -> list[dict]:
    """Return 25+ built-in production-grade Ops script templates."""
    items = SCRIPT_TEMPLATES
    if group and group != "ALL":
        items = [t for t in items if t["group"] == group]
    if os_family and os_family != "ALL":
        items = [t for t in items if t["os_family"] == os_family]
    if q and q.strip():
        kw = q.strip().lower()
        items = [
            t
            for t in items
            if kw in t["title"].lower()
            or kw in t["name"].lower()
            or kw in t["description"].lower()
            or any(kw in str(tag).lower() for tag in t.get("tags") or [])
        ]
    return items


@router.post("/templates/{template_key}/clone", response_model=ScriptAssetDetail, status_code=status.HTTP_201_CREATED)
async def clone_script_template(
    template_key: str,
    request: Request,
    payload: ScriptTemplateCloneRequest | None = None,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> ScriptAssetDetail:
    tpl = next((t for t in SCRIPT_TEMPLATES if t["key"] == template_key), None)
    if tpl is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="官方脚本模板不存在")

    base_name = (payload.name.strip() if payload and payload.name else tpl["name"])
    target_name = base_name
    suffix = 1
    while (await db.execute(select(ScriptAsset.id).where(ScriptAsset.name == target_name))).scalar_one_or_none() is not None:
        suffix += 1
        target_name = f"{base_name}-{suffix}"[:128]

    asset = ScriptAsset(
        name=target_name,
        description=tpl["description"],
        category=tpl["category"],
        language=tpl["language"],
        os_family=tpl["os_family"],
        access_mode=tpl["access_mode"],
        owner_id=current_user.id,
    )
    db.add(asset)
    await db.flush()

    scan = scan_script_content(tpl["content"], tpl["language"], tpl.get("rollback_content"))
    ver = ScriptVersion(
        asset_id=asset.id,
        version="v1.0.0",
        content=tpl["content"],
        rollback_content=tpl.get("rollback_content"),
        params_schema=tpl.get("params_schema") or {"parameters": []},
        source_type=ScriptSourceType.MANUAL.value,
        status=ScriptStatus.DRAFT.value,
        content_sha256=compute_version_sha256(tpl["content"], tpl.get("rollback_content")),
        static_scan_result=scan,
        created_by=current_user.id,
        last_edited_by=current_user.id,
    )
    db.add(ver)
    await db.flush()

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="SCRIPT_TEMPLATE_CLONED",
        resource_type="script_asset",
        resource_id=str(asset.id),
        risk_level="LOW",
        detail={"template_key": template_key, "cloned_name": target_name},
        client_ip=_client_ip(request),
    )
    await db.commit()
    return await get_script_detail(asset.id, current_user, db)


@router.get("", response_model=list[ScriptAssetSummary])
async def list_scripts(
    category: ScriptCategory | None = Query(default=None),
    language: ScriptLanguage | None = Query(default=None),
    access_mode: AccessMode | None = Query(default=None),
    status_filter: ScriptStatus | None = Query(default=None, alias="status"),
    q: str | None = Query(default=None, max_length=128),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ScriptAssetSummary]:
    stmt = select(ScriptAsset).options(selectinload(ScriptAsset.versions))
    if category is not None:
        stmt = stmt.where(ScriptAsset.category == category.value)
    if language is not None:
        stmt = stmt.where(ScriptAsset.language == language.value)
    if access_mode is not None:
        stmt = stmt.where(ScriptAsset.access_mode == access_mode.value)
    if q and q.strip():
        pat = f"%{q.strip()}%"
        stmt = stmt.where(or_(ScriptAsset.name.ilike(pat), ScriptAsset.description.ilike(pat)))

    assets = list((await db.execute(stmt.order_by(ScriptAsset.updated_at.desc()))).scalars().all())
    results: list[ScriptAssetSummary] = []
    for asset in assets:
        latest = asset.versions[0] if asset.versions else None
        if status_filter is not None and (latest is None or latest.status != status_filter.value):
            continue
        latest_brief = None
        if latest is not None:
            latest_brief = ScriptVersionBrief(
                id=latest.id,
                version=latest.version,
                status=latest.status,
                source_type=latest.source_type,
                content_sha256=latest.content_sha256,
                risk_level=(latest.ai_audit_report or {}).get("risk_level"),
                has_block=bool((latest.static_scan_result or {}).get("has_block", False)),
                created_at=latest.created_at,
                updated_at=latest.updated_at,
            )
        results.append(
            ScriptAssetSummary(
                id=asset.id,
                name=asset.name,
                description=asset.description,
                category=asset.category,
                language=asset.language,
                os_family=asset.os_family,
                access_mode=asset.access_mode,
                owner_id=asset.owner_id,
                latest_published_version_id=asset.latest_published_version_id,
                latest_version=latest_brief,
                version_count=len(asset.versions),
                created_at=asset.created_at,
                updated_at=asset.updated_at,
            )
        )
    return results


@router.post("", response_model=ScriptAssetDetail, status_code=status.HTTP_201_CREATED)
async def create_script(
    payload: ScriptCreateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> ScriptAssetDetail:
    existing = (await db.execute(select(ScriptAsset).where(ScriptAsset.name == payload.name.strip()))).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"脚本名称 '{payload.name}' 已存在")

    asset = ScriptAsset(
        name=payload.name.strip(),
        description=payload.description,
        category=payload.category.value,
        language=payload.language.value,
        os_family=payload.os_family.value,
        access_mode=payload.access_mode.value,
        owner_id=current_user.id,
    )
    db.add(asset)
    await db.flush()

    scan = scan_script_content(payload.content, asset.language, payload.rollback_content)
    version = ScriptVersion(
        asset_id=asset.id,
        version="v1.0.0",
        content=payload.content,
        rollback_content=payload.rollback_content,
        params_schema=payload.params_schema.model_dump(),
        source_type=payload.source_type.value,
        status=ScriptStatus.DRAFT.value,
        content_sha256=compute_version_sha256(payload.content, payload.rollback_content),
        static_scan_result=scan,
        created_by=current_user.id,
        last_edited_by=current_user.id,
    )
    db.add(version)
    await db.flush()

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="SCRIPT_CREATE",
        resource_type="script_asset",
        resource_id=str(asset.id),
        risk_level="HIGH" if scan["has_block"] else "LOW",
        detail={
            "name": asset.name,
            "version": version.version,
            "source_type": version.source_type,
            "access_mode": asset.access_mode,
            "has_block": scan["has_block"],
        },
        client_ip=_client_ip(request),
    )
    await db.commit()

    refreshed = await _get_asset_with_versions(db, asset.id)
    user_map = await _load_user_names(db, {current_user.id})
    return ScriptAssetDetail(
        id=refreshed.id,
        name=refreshed.name,
        description=refreshed.description,
        category=refreshed.category,
        language=refreshed.language,
        os_family=refreshed.os_family,
        access_mode=refreshed.access_mode,
        owner_id=refreshed.owner_id,
        latest_published_version_id=refreshed.latest_published_version_id,
        versions=[_serialize_version(v, user_map) for v in refreshed.versions],
        created_at=refreshed.created_at,
        updated_at=refreshed.updated_at,
    )


@router.get("/{asset_id}", response_model=ScriptAssetDetail)
async def get_script_detail(
    asset_id: uuid.UUID,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ScriptAssetDetail:
    asset = await _get_asset_with_versions(db, asset_id)
    uids: set[uuid.UUID] = set()
    for v in asset.versions:
        if v.created_by:
            uids.add(v.created_by)
        if v.last_edited_by:
            uids.add(v.last_edited_by)
        if v.reviewer_id:
            uids.add(v.reviewer_id)
    user_map = await _load_user_names(db, uids)
    return ScriptAssetDetail(
        id=asset.id,
        name=asset.name,
        description=asset.description,
        category=asset.category,
        language=asset.language,
        os_family=asset.os_family,
        access_mode=asset.access_mode,
        owner_id=asset.owner_id,
        latest_published_version_id=asset.latest_published_version_id,
        versions=[_serialize_version(v, user_map) for v in asset.versions],
        created_at=asset.created_at,
        updated_at=asset.updated_at,
    )


@router.patch("/{asset_id}", response_model=ScriptAssetDetail)
async def update_script_asset(
    asset_id: uuid.UUID,
    payload: ScriptAssetUpdateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> ScriptAssetDetail:
    asset = await _get_asset_with_versions(db, asset_id)
    if payload.access_mode is not None and payload.access_mode.value != asset.access_mode:
        has_non_draft = any(v.status != ScriptStatus.DRAFT.value for v in asset.versions)
        if has_non_draft:
            await record_audit(
                db,
                actor_id=current_user.id,
                actor_name=current_user.username,
                action="SCRIPT_ACCESS_MODE_BLOCKED",
                resource_type="script_asset",
                resource_id=str(asset.id),
                risk_level="HIGH",
                detail={
                    "name": asset.name,
                    "old_access_mode": asset.access_mode,
                    "attempted_access_mode": payload.access_mode.value,
                    "reason": "non_draft_version_exists",
                },
                client_ip=_client_ip(request),
            )
            await db.commit()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="安全门禁拦截：该脚本已存在非 DRAFT 状态版本，禁止修改 access_mode（防止越权降级为只读脚本）",
            )
        asset.access_mode = payload.access_mode.value

    if payload.description is not None:
        asset.description = payload.description
    if payload.category is not None:
        asset.category = payload.category.value

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="SCRIPT_ASSET_UPDATE",
        resource_type="script_asset",
        resource_id=str(asset.id),
        risk_level="LOW",
        detail={"name": asset.name, "category": asset.category, "access_mode": asset.access_mode},
        client_ip=_client_ip(request),
    )
    await db.commit()
    return await get_script_detail(asset_id, current_user, db)


@router.delete("/{asset_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_script_asset(
    asset_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> None:
    asset = await _get_asset_with_versions(db, asset_id)
    if any(v.status == ScriptStatus.PUBLISHED.value for v in asset.versions):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="该脚本存在已定稿（PUBLISHED）版本，不可物理删除，请先执行废弃操作",
        )
    version_ids = [v.id for v in asset.versions]
    if version_ids:
        has_exec = (
            await db.execute(select(JobExecution.id).where(JobExecution.script_version_id.in_(version_ids)).limit(1))
        ).scalar_one_or_none()
        has_sched = (
            await db.execute(select(ScheduledJob.id).where(ScheduledJob.script_version_id.in_(version_ids)).limit(1))
        ).scalar_one_or_none()
        if has_exec is not None or has_sched is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="该脚本版本已被历史执行记录或定时任务引用，不可直接删除",
            )
    asset_name = asset.name
    await db.delete(asset)
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="SCRIPT_DELETE",
        resource_type="script_asset",
        resource_id=str(asset_id),
        risk_level="MEDIUM",
        detail={"name": asset_name},
        client_ip=_client_ip(request),
    )
    await db.commit()


@router.post("/{asset_id}/versions", response_model=ScriptVersionOut, status_code=status.HTTP_201_CREATED)
async def derive_script_version(
    asset_id: uuid.UUID,
    payload: ScriptVersionCreateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> ScriptVersionOut:
    asset = await _get_asset_with_versions(db, asset_id)
    base_ver: ScriptVersion | None = None
    if payload.base_version_id is not None:
        base_ver = next((v for v in asset.versions if v.id == payload.base_version_id), None)
        if base_ver is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="指定的基线版本不存在")
    elif asset.versions:
        base_ver = asset.versions[0]

    content = payload.content if payload.content is not None else (base_ver.content if base_ver else "")
    if not content:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="脚本内容不能为空")

    rollback = (
        payload.rollback_content
        if payload.rollback_content is not None
        else (base_ver.rollback_content if base_ver else None)
    )
    params = (
        payload.params_schema.model_dump()
        if payload.params_schema is not None
        else (base_ver.params_schema if base_ver else {"parameters": []})
    )
    new_ver_str = next_semver([v.version for v in asset.versions])
    scan = scan_script_content(content, asset.language, rollback)

    new_ver = ScriptVersion(
        asset_id=asset.id,
        version=new_ver_str,
        content=content,
        rollback_content=rollback,
        params_schema=params,
        source_type=payload.source_type.value,
        status=ScriptStatus.DRAFT.value,
        content_sha256=compute_version_sha256(content, rollback),
        static_scan_result=scan,
        created_by=current_user.id,
        last_edited_by=current_user.id,
    )
    db.add(new_ver)
    await db.flush()

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="SCRIPT_VERSION_DERIVE",
        resource_type="script_version",
        resource_id=str(new_ver.id),
        risk_level="LOW",
        detail={
            "asset_name": asset.name,
            "new_version": new_ver_str,
            "base_version": base_ver.version if base_ver else None,
        },
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(new_ver)
    user_map = await _load_user_names(db, {current_user.id})
    return _serialize_version(new_ver, user_map)


@router.put("/{asset_id}/versions/{version_id}", response_model=ScriptVersionOut)
async def update_script_version(
    asset_id: uuid.UUID,
    version_id: uuid.UUID,
    payload: ScriptVersionUpdateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> ScriptVersionOut:
    asset, version = await _get_version(db, asset_id, version_id)
    ensure_draft_editable(version)

    new_sha = compute_version_sha256(payload.content, payload.rollback_content)
    content_changed = new_sha != version.content_sha256

    version.content = payload.content
    version.rollback_content = payload.rollback_content
    if payload.params_schema is not None:
        version.params_schema = payload.params_schema.model_dump()
    version.content_sha256 = new_sha
    version.last_edited_by = current_user.id
    version.static_scan_result = scan_script_content(payload.content, asset.language, payload.rollback_content)
    # Invalidate stale AI audit report whenever main script OR rollback script changes
    if content_changed:
        version.ai_audit_report = None

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="SCRIPT_VERSION_UPDATE",
        resource_type="script_version",
        resource_id=str(version.id),
        risk_level="HIGH" if version.static_scan_result["has_block"] else "LOW",
        detail={
            "asset_name": asset.name,
            "version": version.version,
            "content_changed": content_changed,
            "has_block": version.static_scan_result["has_block"],
        },
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(version)
    uids = {u for u in (version.created_by, version.last_edited_by, version.reviewer_id) if u}
    return _serialize_version(version, await _load_user_names(db, uids))


@router.post("/{asset_id}/versions/{version_id}/submit-review", response_model=ScriptVersionOut)
async def submit_review(
    asset_id: uuid.UUID,
    version_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> ScriptVersionOut:
    asset, version = await _get_version(db, asset_id, version_id)
    await submit_version_for_review(db, asset=asset, version=version, actor=current_user, client_ip=_client_ip(request))
    await db.commit()
    await db.refresh(version)
    uids = {u for u in (version.created_by, version.last_edited_by, version.reviewer_id) if u}
    return _serialize_version(version, await _load_user_names(db, uids))


@router.post("/{asset_id}/versions/{version_id}/review", response_model=ScriptVersionOut)
async def review_version(
    asset_id: uuid.UUID,
    version_id: uuid.UUID,
    payload: ScriptReviewRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.REVIEWER)),
    db: AsyncSession = Depends(get_db),
) -> ScriptVersionOut:
    asset, version = await _get_version(db, asset_id, version_id)
    await review_script_version(
        db,
        asset=asset,
        version=version,
        actor=current_user,
        decision=payload.decision,
        comment=payload.comment,
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(version)
    uids = {u for u in (version.created_by, version.last_edited_by, version.reviewer_id) if u}
    return _serialize_version(version, await _load_user_names(db, uids))


@router.post("/{asset_id}/versions/{version_id}/verify-non-prod", response_model=ScriptVersionOut)
async def verify_non_prod(
    asset_id: uuid.UUID,
    version_id: uuid.UUID,
    payload: VerifyNonProdRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR, UserRole.REVIEWER)),
    db: AsyncSession = Depends(get_db),
) -> ScriptVersionOut:
    asset, version = await _get_version(db, asset_id, version_id)
    await verify_non_prod_script_version(
        db,
        asset=asset,
        version=version,
        evidence_run_id=payload.execution_id,
        actor=current_user,
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(version)
    uids = {u for u in (version.created_by, version.last_edited_by, version.reviewer_id) if u}
    return _serialize_version(version, await _load_user_names(db, uids))


@router.post("/{asset_id}/versions/{version_id}/publish", response_model=ScriptVersionOut)
async def publish_version(
    asset_id: uuid.UUID,
    version_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.REVIEWER)),
    db: AsyncSession = Depends(get_db),
) -> ScriptVersionOut:
    """Publish NON_PROD_VERIFIED script version after verifying non-prod execution evidence."""
    asset, version = await _get_version(db, asset_id, version_id)
    await publish_script_version(
        db, asset=asset, version=version, actor=current_user, client_ip=_client_ip(request)
    )
    await db.commit()
    await db.refresh(version)
    uids = {u for u in (version.created_by, version.last_edited_by, version.reviewer_id) if u}
    return _serialize_version(version, await _load_user_names(db, uids))


@router.post("/{asset_id}/versions/{version_id}/deprecate", response_model=ScriptVersionOut)
async def deprecate_version(
    asset_id: uuid.UUID,
    version_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> ScriptVersionOut:
    asset, version = await _get_version(db, asset_id, version_id)
    await deprecate_script_version(db, asset=asset, version=version, actor=current_user, client_ip=_client_ip(request))
    await db.commit()
    await db.refresh(version)
    uids = {u for u in (version.created_by, version.last_edited_by, version.reviewer_id) if u}
    return _serialize_version(version, await _load_user_names(db, uids))


@router.post("/{asset_id}/versions/{version_id}/dev-sandbox-run", response_model=ExecutionOut, status_code=status.HTTP_201_CREATED)
async def dev_sandbox_fast_run(
    asset_id: uuid.UUID,
    version_id: uuid.UUID,
    payload: DevSandboxRunRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
    session_factory: async_sessionmaker[AsyncSession] = Depends(get_session_factory),
) -> ExecutionOut:
    """DEV/TEST sandbox fast-run channel for DRAFT debugging.

    Redline 4:
    1. Strictly rejects PRD or UAT hosts with 403 + SCRIPT_SANDBOX_ENV_BLOCKED audit.
    2. Enforces integrity + parameter rendering + command_guard post-render scan.
    3. Persists trigger_source='dev_sandbox', physically ineligible for publish evidence.
    """
    asset, ver = await _get_version(db, asset_id, version_id)
    if ver.status == ScriptStatus.DEPRECATED.value:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="已废弃脚本版本不可在沙箱运行")
    verify_version_integrity(ver)

    unique_host_ids = list(dict.fromkeys(payload.host_ids))
    hosts = list((await db.execute(select(Host).where(Host.id.in_(unique_host_ids)))).scalars().all())
    if len(hosts) != len(unique_host_ids):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="部分目标主机不存在")

    ip = _client_ip(request)
    disallowed_hosts = [h for h in hosts if h.env_tag not in (EnvTag.DEV.value, EnvTag.TEST.value)]
    if disallowed_hosts:
        bad_env = highest_env_tag([h.env_tag for h in disallowed_hosts])
        await record_audit(
            db,
            actor_id=current_user.id,
            actor_name=current_user.username,
            action="SCRIPT_SANDBOX_ENV_BLOCKED",
            resource_type="script_version",
            resource_id=str(ver.id),
            env_tag=bad_env,
            risk_level="HIGH",
            detail={
                "asset_name": asset.name,
                "version": ver.version,
                "blocked_hosts": [{"hostname": h.hostname, "env_tag": h.env_tag} for h in disallowed_hosts],
            },
            client_ip=ip,
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=(
                "沙箱环境硬隔离拦截：DEV 沙箱快跑仅允许在 DEV / TEST 主机调试，"
                f"检测到非法目标主机（{', '.join(f'{h.hostname}({h.env_tag})' for h in disallowed_hosts)}）"
            ),
        )

    target_env = highest_env_tag([h.env_tag for h in hosts])
    rendered_text, rendered_sha, sanitized_params, secret_values = render_script_with_params(
        content=ver.content,
        language=asset.language,
        params_schema=ver.params_schema,
        raw_params=payload.input_params,
    )
    post_scan = scan_rendered_script(rendered_text, asset.language)
    if post_scan["has_block"]:
        blocked_exec = JobExecution(
            exec_type=ExecutionType.SCRIPT_SINGLE.value,
            script_version_id=ver.id,
            trigger_source=TriggerSource.DEV_SANDBOX.value,
            target_env=target_env,
            input_params=sanitized_params,
            confirm_high_risk=payload.confirm_high_risk,
            timeout_sec=payload.timeout_sec,
            status=ExecutionStatus.BLOCKED.value,
            started_by=current_user.id,
            started_at=datetime.now(timezone.utc),
            finished_at=datetime.now(timezone.utc),
        )
        db.add(blocked_exec)
        await db.flush()
        for h in hosts:
            db.add(
                ExecutionHostTask(
                    execution_id=blocked_exec.id,
                    node_id="main",
                    host_id=h.id,
                    host_ci_id=h.ci_id,
                    host_hostname=h.hostname,
                    host_env_tag=h.env_tag,
                    rendered_script_sha256=rendered_sha,
                    status=ExecutionStatus.BLOCKED.value,
                    error_message="DEV 沙箱快跑渲染后命中 BLOCK 级高危指令，已熔断阻断",
                    finished_at=datetime.now(timezone.utc),
                )
            )
        await record_audit(
            db,
            actor_id=current_user.id,
            actor_name=current_user.username,
            action="COMMAND_BLOCKED",
            resource_type="job_execution",
            resource_id=str(blocked_exec.id),
            env_tag=target_env,
            risk_level="CRITICAL",
            detail={
                "asset_name": asset.name,
                "version": ver.version,
                "trigger_source": TriggerSource.DEV_SANDBOX.value,
                "rule_ids": [f["rule_id"] for f in post_scan["findings"] if f["level"] == "BLOCK"],
            },
            client_ip=ip,
        )
        await db.commit()
        notify_event_async(
            session_factory,
            event_type="COMMAND_BLOCKED",
            title=f"DEV 沙箱脚本 [{asset.name}] 命中高危命令被拦截",
            lines=[
                f"操作人：{current_user.username}",
                f"目标环境：{target_env}",
                f"命中 BLOCK 规则：{', '.join(f['rule_id'] for f in post_scan['findings'] if f['level'] == 'BLOCK')}",
            ],
            link_path=f"/executions?executionId={blocked_exec.id}",
            severity="CRITICAL",
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"高危命令硬拦截：沙箱脚本命中 {post_scan['block_count']} 条 BLOCK 级禁用指令，已阻断执行",
        )

    if post_scan["has_confirm"] and not payload.confirm_high_risk:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"沙箱脚本命中 {post_scan['confirm_count']} 条 CONFIRM 级敏感指令，请勾选高风险确认后重试",
        )

    execution = JobExecution(
        exec_type=ExecutionType.SCRIPT_SINGLE.value,
        script_version_id=ver.id,
        trigger_source=TriggerSource.DEV_SANDBOX.value,
        target_env=target_env,
        input_params=sanitized_params,
        confirm_high_risk=payload.confirm_high_risk,
        timeout_sec=payload.timeout_sec,
        status=ExecutionStatus.PENDING.value,
        started_by=current_user.id,
    )
    db.add(execution)
    await db.flush()
    for h in hosts:
        db.add(
            ExecutionHostTask(
                execution_id=execution.id,
                node_id="main",
                host_id=h.id,
                host_ci_id=h.ci_id,
                host_hostname=h.hostname,
                host_env_tag=h.env_tag,
                rendered_script_sha256=rendered_sha,
                status=ExecutionStatus.PENDING.value,
            )
        )
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="SCRIPT_DEV_SANDBOX_RUN",
        resource_type="job_execution",
        resource_id=str(execution.id),
        env_tag=target_env,
        risk_level="LOW",
        detail={"asset_name": asset.name, "version": ver.version, "host_count": len(hosts)},
        client_ip=ip,
    )
    await db.commit()

    from app.api.v1.executions import _serialize_executions

    refreshed = (
        await db.execute(
            select(JobExecution).options(selectinload(JobExecution.host_tasks)).where(JobExecution.id == execution.id)
        )
    ).scalar_one()
    rendered_obj = RenderedScript(language=asset.language, content=rendered_text, sha256=rendered_sha)
    bg_task = asyncio.create_task(
        run_single_script_execution(
            execution_id=execution.id,
            rendered_script=rendered_obj,
            secret_values=secret_values,
            operator_ctx=UserContext(
                user_id=str(current_user.id), username=current_user.username, role=current_user.role
            ),
            session_factory=session_factory,
        )
    )
    register_running_task(str(execution.id), bg_task)
    return (await _serialize_executions(db, [refreshed]))[0]
