import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import get_current_user
from app.models.agent import AIAgent
from app.models.copilot import AIChatMessage, AIChatSession
from app.models.user import User
from app.schemas.copilot import (
    ChatMessageCreateRequest,
    ChatMessageOut,
    ChatSessionCreateRequest,
    ChatSessionOut,
    ChatTurnResponse,
    ReadOnlyToolCatalogOut,
)
from app.services.agent_service import ensure_builtin_agents
from app.services.copilot_service import build_context_snapshot, run_copilot_turn, stream_copilot_turn
from app.services.copilot_tools import MAX_AGENT_STEPS, readonly_dispatcher

router = APIRouter(prefix="/ai-copilot", tags=["ai-copilot"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


async def _get_owned_session(
    db: AsyncSession,
    *,
    session_id: uuid.UUID,
    user_id: uuid.UUID,
) -> AIChatSession:
    # Strict IDOR defense: ALWAYS filter by both id AND user_id
    sess = (
        await db.execute(
            select(AIChatSession).where(
                AIChatSession.id == session_id,
                AIChatSession.user_id == user_id,
            )
        )
    ).scalar_one_or_none()
    if sess is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="AI 排障会话不存在")
    return sess


async def _serialize_sessions(db: AsyncSession, rows: list[AIChatSession]) -> list[ChatSessionOut]:
    agent_ids = {r.agent_id for r in rows if r.agent_id is not None}
    ag_map: dict[uuid.UUID, AIAgent] = {}
    if agent_ids:
        for ag in (await db.execute(select(AIAgent).where(AIAgent.id.in_(agent_ids)))).scalars():
            ag_map[ag.id] = ag
    out: list[ChatSessionOut] = []
    for r in rows:
        ag = ag_map.get(r.agent_id) if r.agent_id else None
        out.append(
            ChatSessionOut(
                id=r.id,
                user_id=r.user_id,
                title=r.title,
                context_type=r.context_type,
                agent_id=r.agent_id,
                agent_name=ag.name if ag else None,
                agent_slug=ag.slug if ag else None,
                context_id=r.context_id,
                context_snapshot=r.context_snapshot or {},
                created_at=r.created_at,
                updated_at=r.updated_at,
            )
        )
    return out


@router.get("/readonly-tools", response_model=ReadOnlyToolCatalogOut)
async def list_copilot_readonly_tools(
    agent_id: uuid.UUID | None = Query(default=None),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ReadOnlyToolCatalogOut:
    agent: AIAgent | None = None
    if agent_id is not None:
        agent = (await db.execute(select(AIAgent).where(AIAgent.id == agent_id))).scalar_one_or_none()
    tools, excluded_write = await readonly_dispatcher.list_readonly_tools(
        db, actor_role=current_user.role, agent=agent
    )
    return ReadOnlyToolCatalogOut(
        tools=tools,
        excluded_write_tools_count=excluded_write,
        max_agent_steps=MAX_AGENT_STEPS,
    )


@router.get("/sessions", response_model=list[ChatSessionOut])
async def list_sessions(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ChatSessionOut]:
    rows = list(
        (
            await db.execute(
                select(AIChatSession)
                .where(AIChatSession.user_id == current_user.id)
                .order_by(AIChatSession.updated_at.desc())
                .limit(50)
            )
        )
        .scalars()
        .all()
    )
    return await _serialize_sessions(db, rows)


@router.post("/sessions", response_model=ChatSessionOut, status_code=status.HTTP_201_CREATED)
async def create_session(
    payload: ChatSessionCreateRequest,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ChatSessionOut:
    agents = await ensure_builtin_agents(db)
    chosen_agent: AIAgent | None = None
    if payload.agent_id is not None:
        chosen_agent = next((a for a in agents if a.id == payload.agent_id and a.enabled), None)
        if chosen_agent is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="指定的 AI 智能体不存在或已停用")
    else:
        chosen_agent = next((a for a in agents if a.slug == "incident-rca-expert"), agents[0] if agents else None)

    snapshot = await build_context_snapshot(
        db,
        context_type=payload.context_type.value,
        context_id=payload.context_id,
    )
    default_title = "新排障会话"
    if snapshot.get("title"):
        default_title = f"诊断：{str(snapshot['title'])[:120]}"
    elif snapshot.get("hostname"):
        default_title = f"主机排障：{snapshot['hostname']}"

    sess = AIChatSession(
        user_id=current_user.id,
        title=(payload.title or default_title).strip()[:200],
        context_type=payload.context_type.value,
        agent_id=chosen_agent.id if chosen_agent else None,
        context_id=payload.context_id,
        context_snapshot=snapshot,
    )
    db.add(sess)
    await db.commit()
    await db.refresh(sess)
    return (await _serialize_sessions(db, [sess]))[0]


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(
    session_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> None:
    sess = await _get_owned_session(db, session_id=session_id, user_id=current_user.id)
    await db.delete(sess)
    await db.commit()


@router.get("/sessions/{session_id}/messages", response_model=list[ChatMessageOut])
async def list_session_messages(
    session_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ChatMessageOut]:
    await _get_owned_session(db, session_id=session_id, user_id=current_user.id)
    rows = (
        await db.execute(
            select(AIChatMessage)
            .where(AIChatMessage.session_id == session_id)
            .order_by(AIChatMessage.created_at.asc())
        )
    ).scalars().all()
    return [ChatMessageOut.model_validate(r) for r in rows]


@router.post("/sessions/{session_id}/messages", response_model=ChatTurnResponse)
async def send_session_message(
    session_id: uuid.UUID,
    payload: ChatMessageCreateRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ChatTurnResponse:
    sess = await _get_owned_session(db, session_id=session_id, user_id=current_user.id)
    user_msg, asst_msg = await run_copilot_turn(
        db,
        session=sess,
        user_message=payload.content,
        actor=current_user,
        client_ip=_client_ip(request),
    )
    return ChatTurnResponse(
        session=(await _serialize_sessions(db, [sess]))[0],
        user_message=ChatMessageOut.model_validate(user_msg),
        assistant_message=ChatMessageOut.model_validate(asst_msg),
    )


@router.post("/sessions/{session_id}/messages/stream")
async def stream_session_message(
    session_id: uuid.UUID,
    payload: ChatMessageCreateRequest,
    request: Request,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    sess = await _get_owned_session(db, session_id=session_id, user_id=current_user.id)
    ip = _client_ip(request)
    return StreamingResponse(
        stream_copilot_turn(
            db,
            session=sess,
            user_message=payload.content,
            actor=current_user,
            client_ip=ip,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
