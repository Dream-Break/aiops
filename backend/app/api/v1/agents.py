import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import get_current_user, require_roles
from app.models.agent import AIAgent
from app.models.user import User, UserRole
from app.schemas.agent import AIAgentCreateRequest, AIAgentOut, AIAgentUpdateRequest
from app.services.agent_service import ensure_builtin_agents
from app.services.audit_service import record_audit

router = APIRouter(prefix="/ai-agents", tags=["ai-agents"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


@router.get("", response_model=list[AIAgentOut])
async def list_ai_agents(
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[AIAgentOut]:
    agents = await ensure_builtin_agents(db)
    await db.commit()
    return [AIAgentOut.model_validate(a) for a in agents]


@router.post("", response_model=AIAgentOut, status_code=status.HTTP_201_CREATED)
async def create_ai_agent(
    payload: AIAgentCreateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> AIAgentOut:
    dup = (await db.execute(select(AIAgent).where(AIAgent.slug == payload.slug.strip()))).scalar_one_or_none()
    if dup is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"智能体标识 '{payload.slug}' 已存在")

    ag = AIAgent(
        slug=payload.slug.strip(),
        name=payload.name.strip(),
        description=payload.description,
        role_badge=payload.role_badge.strip() or "自定义智能体",
        system_prompt=payload.system_prompt.strip(),
        bound_kb_ids=payload.bound_kb_ids,
        allowed_tool_categories=payload.allowed_tool_categories,
        allow_readonly_script_exec=payload.allow_readonly_script_exec,
        quick_prompts=payload.quick_prompts,
        is_builtin=False,
        enabled=payload.enabled,
        created_by=current_user.id,
    )
    db.add(ag)
    await db.flush()
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="AI_AGENT_CREATE",
        resource_type="ai_agent",
        resource_id=str(ag.id),
        risk_level="LOW",
        detail={"slug": ag.slug, "name": ag.name, "categories": ag.allowed_tool_categories},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(ag)
    return AIAgentOut.model_validate(ag)


@router.patch("/{agent_id}", response_model=AIAgentOut)
async def update_ai_agent(
    agent_id: uuid.UUID,
    payload: AIAgentUpdateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> AIAgentOut:
    ag = (await db.execute(select(AIAgent).where(AIAgent.id == agent_id))).scalar_one_or_none()
    if ag is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI 智能体不存在")

    if payload.name is not None:
        ag.name = payload.name.strip()
    if payload.description is not None:
        ag.description = payload.description
    if payload.role_badge is not None:
        ag.role_badge = payload.role_badge.strip()
    if payload.system_prompt is not None:
        ag.system_prompt = payload.system_prompt.strip()
    if payload.bound_kb_ids is not None:
        ag.bound_kb_ids = payload.bound_kb_ids
    if payload.allowed_tool_categories is not None:
        ag.allowed_tool_categories = payload.allowed_tool_categories
    if payload.allow_readonly_script_exec is not None:
        ag.allow_readonly_script_exec = payload.allow_readonly_script_exec
    if payload.quick_prompts is not None:
        ag.quick_prompts = payload.quick_prompts
    if payload.enabled is not None:
        ag.enabled = payload.enabled

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="AI_AGENT_UPDATE",
        resource_type="ai_agent",
        resource_id=str(ag.id),
        risk_level="LOW",
        detail={"slug": ag.slug, "enabled": ag.enabled},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(ag)
    return AIAgentOut.model_validate(ag)


@router.delete("/{agent_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_ai_agent(
    agent_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> None:
    ag = (await db.execute(select(AIAgent).where(AIAgent.id == agent_id))).scalar_one_or_none()
    if ag is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI 智能体不存在")
    if ag.is_builtin:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="内置商业专项智能体不可删除")
    slug = ag.slug
    await db.delete(ag)
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="AI_AGENT_DELETE",
        resource_type="ai_agent",
        resource_id=str(agent_id),
        risk_level="MEDIUM",
        detail={"slug": slug},
        client_ip=_client_ip(request),
    )
    await db.commit()
