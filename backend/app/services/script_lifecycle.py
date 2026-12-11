import re
from datetime import datetime, timezone
import uuid

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.config import settings
from app.models.asset import EnvTag
from app.models.execution import ExecutionStatus, JobExecution, TriggerSource
from app.models.script import ScriptAsset, ScriptStatus, ScriptVersion
from app.models.user import User, UserRole
from app.services.audit_service import record_audit
from app.services.command_guard import compute_version_sha256, scan_script_content

SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def next_semver(existing_versions: list[str]) -> str:
    """Compute next minor semver string (e.g. v1.0.0 -> v1.1.0)."""
    parsed: list[tuple[int, int, int]] = []
    for v in existing_versions:
        m = SEMVER_RE.match(v.strip())
        if m:
            parsed.append((int(m.group(1)), int(m.group(2)), int(m.group(3))))
    if not parsed:
        return "v1.0.0"
    major, minor, _ = max(parsed)
    return f"v{major}.{minor + 1}.0"


def ensure_draft_editable(version: ScriptVersion) -> None:
    """Hard immutability guard: only DRAFT versions may be edited."""
    if version.status != ScriptStatus.DRAFT.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"版本不可变保护：当前版本 {version.version} 状态为 [{version.status}]，严禁直接修改。"
                "请点击「衍生新版本」生成新的 DRAFT 草稿后再编辑。"
            ),
        )


def verify_version_integrity(version: ScriptVersion) -> None:
    actual_hash = compute_version_sha256(version.content, version.rollback_content)
    if actual_hash != version.content_sha256:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="脚本内容（含回滚脚本）SHA-256 哈希校验不一致，疑似发生未授权篡改，已阻止流转",
        )


async def submit_version_for_review(
    db: AsyncSession,
    *,
    asset: ScriptAsset,
    version: ScriptVersion,
    actor: User,
    client_ip: str | None = None,
) -> ScriptVersion:
    """Guard DRAFT -> REVIEWING: requires clean static scan (no BLOCK) + fresh AI audit report."""
    if version.status != ScriptStatus.DRAFT.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"仅 DRAFT 草稿状态允许提交评审，当前状态为 [{version.status}]",
        )

    verify_version_integrity(version)

    # Always perform a fresh deterministic static scan covering main + rollback scripts
    scan = scan_script_content(version.content, asset.language, version.rollback_content)
    version.static_scan_result = scan
    if scan["has_block"]:
        await record_audit(
            db,
            actor_id=actor.id,
            actor_name=actor.username,
            action="SCRIPT_SUBMIT_BLOCKED",
            resource_type="script_version",
            resource_id=str(version.id),
            risk_level="HIGH",
            detail={
                "asset_name": asset.name,
                "version": version.version,
                "block_count": scan["block_count"],
                "rule_ids": [f["rule_id"] for f in scan["findings"] if f["level"] == "BLOCK"],
            },
            client_ip=client_ip,
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"高危命令硬拦截：脚本命中 {scan['block_count']} 条 BLOCK 级禁用命令，必须整改后方可提交评审",
        )

    audit_report = version.ai_audit_report
    if not audit_report or audit_report.get("content_sha256") != version.content_sha256:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="状态机守卫拦截：提交评审前必须先为当前最新脚本内容生成 AI 静态安全审计报告",
        )

    version.status = ScriptStatus.REVIEWING.value
    version.review_comment = None

    await record_audit(
        db,
        actor_id=actor.id,
        actor_name=actor.username,
        action="SCRIPT_SUBMIT_REVIEW",
        resource_type="script_version",
        resource_id=str(version.id),
        risk_level="MEDIUM" if scan["has_confirm"] else "LOW",
        detail={
            "asset_name": asset.name,
            "version": version.version,
            "from_status": ScriptStatus.DRAFT.value,
            "to_status": ScriptStatus.REVIEWING.value,
            "risk_level": audit_report.get("risk_level"),
        },
        client_ip=client_ip,
    )
    return version


async def review_script_version(
    db: AsyncSession,
    *,
    asset: ScriptAsset,
    version: ScriptVersion,
    actor: User,
    decision: str,  # approve | reject
    comment: str | None,
    client_ip: str | None = None,
) -> ScriptVersion:
    """Guard REVIEWING -> REVIEW_APPROVED / DRAFT with strict Separation of Duties (SoD)."""
    if actor.role not in (UserRole.REVIEWER.value, UserRole.ADMIN.value):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限不足：仅 reviewer 或 admin 角色可执行脚本评审",
        )

    if version.status != ScriptStatus.REVIEWING.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"仅 REVIEWING 待评审状态可执行审批操作，当前状态为 [{version.status}]",
        )

    forbidden_reviewers = {uid for uid in (version.created_by, version.last_edited_by) if uid is not None}
    if settings.ENFORCE_REVIEW_SOD and actor.id in forbidden_reviewers:
        await record_audit(
            db,
            actor_id=actor.id,
            actor_name=actor.username,
            action="SCRIPT_REVIEW_SOD_BLOCKED",
            resource_type="script_version",
            resource_id=str(version.id),
            risk_level="HIGH",
            detail={
                "asset_name": asset.name,
                "version": version.version,
                "reason": "author_or_last_editor_cannot_self_review",
            },
            client_ip=client_ip,
        )
        await db.commit()
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="安全合规拦截（职责分离）：脚本创建人与最近编辑人均不可担任评审人，请由其他评审员或管理员审批",
        )

    verify_version_integrity(version)

    now = datetime.now(timezone.utc)
    if decision == "approve":
        scan = scan_script_content(version.content, asset.language, version.rollback_content)
        version.static_scan_result = scan
        if scan["has_block"]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="审批拦截：脚本存在 BLOCK 级禁用命令，无法通过评审",
            )
        version.status = ScriptStatus.REVIEW_APPROVED.value
        version.reviewer_id = actor.id
        version.review_comment = (comment or "评审通过").strip()
        version.reviewed_at = now
        action_name = "SCRIPT_REVIEW_APPROVED"
    elif decision == "reject":
        if not comment or not comment.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="驳回修改时必须填写评审驳回意见",
            )
        version.status = ScriptStatus.DRAFT.value
        version.reviewer_id = actor.id
        version.review_comment = comment.strip()
        version.reviewed_at = now
        action_name = "SCRIPT_REVIEW_REJECTED"
    else:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="无效的评审决策")

    await record_audit(
        db,
        actor_id=actor.id,
        actor_name=actor.username,
        action=action_name,
        resource_type="script_version",
        resource_id=str(version.id),
        risk_level="MEDIUM",
        detail={
            "asset_name": asset.name,
            "version": version.version,
            "decision": decision,
            "to_status": version.status,
            "comment": version.review_comment,
        },
        client_ip=client_ip,
    )
    return version


async def _assert_valid_non_prod_evidence(
    db: AsyncSession,
    *,
    version: ScriptVersion,
    evidence_run_id: uuid.UUID | None,
) -> JobExecution:
    """Hard guard verifying all 4 non-production execution snapshot requirements."""
    if evidence_run_id is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="状态机硬守卫拦截：缺少非生产环境（DEV/TEST/UAT）实测成功快照，请先在非生产主机完成试跑",
        )

    execution = (
        await db.execute(
            select(JobExecution)
            .options(selectinload(JobExecution.host_tasks))
            .where(JobExecution.id == evidence_run_id)
        )
    ).scalar_one_or_none()
    if execution is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="实测证据校验失败：指定的执行记录不存在",
        )
    if execution.script_version_id != version.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="实测证据校验失败：该执行记录不属于当前脚本版本",
        )
    if execution.trigger_source == TriggerSource.DEV_SANDBOX.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="实测证据校验失败：DEV 沙箱快跑记录（dev_sandbox）不可作为正式非生产实测证据定稿，请走评审后发起正式非生产实测",
        )
    if execution.status != ExecutionStatus.SUCCESS.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"实测证据校验失败：执行状态为 [{execution.status}]，必须为 SUCCESS",
        )
    if not execution.host_tasks:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="实测证据校验失败：执行记录缺少目标主机任务明细",
        )
    for task in execution.host_tasks:
        if task.host_env_tag == EnvTag.PRD.value:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"实测证据校验失败：包含生产环境主机 {task.host_hostname} (PRD)，非生产实测严禁使用 PRD 主机",
            )
        if task.exit_code != 0 or task.status != ExecutionStatus.SUCCESS.value:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"实测证据校验失败：主机 {task.host_hostname} 退出码为 {task.exit_code}，未完全成功",
            )
    return execution


async def verify_non_prod_script_version(
    db: AsyncSession,
    *,
    asset: ScriptAsset,
    version: ScriptVersion,
    evidence_run_id: uuid.UUID,
    actor: User,
    client_ip: str | None = None,
) -> ScriptVersion:
    """Transition REVIEW_APPROVED -> NON_PROD_VERIFIED after binding verified non-prod execution."""
    if version.status not in (ScriptStatus.REVIEW_APPROVED.value, ScriptStatus.NON_PROD_VERIFIED.value):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"仅 REVIEW_APPROVED 状态可绑定非生产实测证据，当前状态为 [{version.status}]",
        )
    verify_version_integrity(version)
    await _assert_valid_non_prod_evidence(db, version=version, evidence_run_id=evidence_run_id)

    version.non_prod_evidence_run_id = evidence_run_id
    version.status = ScriptStatus.NON_PROD_VERIFIED.value

    await record_audit(
        db,
        actor_id=actor.id,
        actor_name=actor.username,
        action="SCRIPT_NON_PROD_VERIFIED",
        resource_type="script_version",
        resource_id=str(version.id),
        risk_level="LOW",
        detail={
            "asset_name": asset.name,
            "version": version.version,
            "non_prod_evidence_run_id": str(evidence_run_id),
        },
        client_ip=client_ip,
    )
    return version


async def publish_script_version(
    db: AsyncSession,
    *,
    asset: ScriptAsset,
    version: ScriptVersion,
    actor: User,
    client_ip: str | None = None,
) -> ScriptVersion:
    """Transition NON_PROD_VERIFIED -> PUBLISHED with mandatory non-prod evidence verification."""
    if actor.role not in (UserRole.ADMIN.value, UserRole.REVIEWER.value):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="权限不足：仅 admin 或 reviewer 角色可执行版本定稿发布",
        )

    try:
        if version.status != ScriptStatus.NON_PROD_VERIFIED.value:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"状态机硬守卫拦截：仅 NON_PROD_VERIFIED 状态允许定稿发布（当前为 [{version.status}]），"
                    "必须先完成非生产主机实测成功并留存快照。"
                ),
            )
        verify_version_integrity(version)
        await _assert_valid_non_prod_evidence(
            db, version=version, evidence_run_id=version.non_prod_evidence_run_id
        )
    except HTTPException:
        await record_audit(
            db,
            actor_id=actor.id,
            actor_name=actor.username,
            action="SCRIPT_PUBLISH_BLOCKED",
            resource_type="script_version",
            resource_id=str(version.id),
            risk_level="HIGH",
            detail={
                "asset_name": asset.name,
                "version": version.version,
                "current_status": version.status,
                "non_prod_evidence_run_id": str(version.non_prod_evidence_run_id)
                if version.non_prod_evidence_run_id
                else None,
            },
            client_ip=client_ip,
        )
        await db.commit()
        raise

    version.status = ScriptStatus.PUBLISHED.value
    version.published_by = actor.id
    version.published_at = datetime.now(timezone.utc)
    asset.latest_published_version_id = version.id

    await record_audit(
        db,
        actor_id=actor.id,
        actor_name=actor.username,
        action="SCRIPT_PUBLISHED",
        resource_type="script_version",
        resource_id=str(version.id),
        risk_level="MEDIUM",
        detail={
            "asset_name": asset.name,
            "version": version.version,
            "non_prod_evidence_run_id": str(version.non_prod_evidence_run_id),
            "content_sha256": version.content_sha256,
        },
        client_ip=client_ip,
    )
    return version


async def guard_publish_requires_non_prod_evidence(
    db: AsyncSession,
    *,
    asset: ScriptAsset,
    version: ScriptVersion,
    actor: User,
    client_ip: str | None = None,
) -> ScriptVersion:
    """Backward-compatible entry point delegating to strict publish_script_version."""
    return await publish_script_version(db, asset=asset, version=version, actor=actor, client_ip=client_ip)


async def deprecate_script_version(
    db: AsyncSession,
    *,
    asset: ScriptAsset,
    version: ScriptVersion,
    actor: User,
    client_ip: str | None = None,
) -> ScriptVersion:
    if actor.role != UserRole.ADMIN.value:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="仅 admin 角色允许废弃版本")
    if version.status != ScriptStatus.PUBLISHED.value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"仅 PUBLISHED 已定稿版本可执行废弃操作，当前状态为 [{version.status}]",
        )
    version.status = ScriptStatus.DEPRECATED.value
    if asset.latest_published_version_id == version.id:
        asset.latest_published_version_id = None

    await record_audit(
        db,
        actor_id=actor.id,
        actor_name=actor.username,
        action="SCRIPT_DEPRECATED",
        resource_type="script_version",
        resource_id=str(version.id),
        risk_level="MEDIUM",
        detail={"asset_name": asset.name, "version": version.version},
        client_ip=client_ip,
    )
    return version
