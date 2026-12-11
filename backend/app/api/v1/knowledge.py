import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile, status
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.security import get_current_user, require_roles
from app.models.agent import AIAgent
from app.models.knowledge import (
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocSourceType,
    KnowledgeDocStatus,
    KnowledgeDocument,
)
from app.models.user import User, UserRole
from app.schemas.knowledge import (
    KnowledgeBaseCreateRequest,
    KnowledgeBaseOut,
    KnowledgeDocCreateRequest,
    KnowledgeDocOut,
    KnowledgeDocReviewRequest,
    KnowledgeSearchHit,
    KnowledgeSearchRequest,
    KnowledgeSearchResponse,
    PostmortemFeedbackRequest,
)
from app.services.audit_service import record_audit
from app.services.rag_service import (
    MAX_KB_UPLOAD_BYTES,
    ensure_builtin_knowledge_base,
    extract_text_from_file,
    rebuild_document_chunks,
    retrieve_knowledge_chunks,
)

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


async def _serialize_kbs(db: AsyncSession, kbs: list[KnowledgeBase]) -> list[KnowledgeBaseOut]:
    if not kbs:
        return []
    kb_ids = [k.id for k in kbs]
    doc_rows = (
        await db.execute(
            select(
                KnowledgeDocument.kb_id,
                KnowledgeDocument.status,
                func.count(KnowledgeDocument.id),
                func.coalesce(func.sum(KnowledgeDocument.chunk_count), 0),
            )
            .where(KnowledgeDocument.kb_id.in_(kb_ids))
            .group_by(KnowledgeDocument.kb_id, KnowledgeDocument.status)
        )
    ).all()
    agents = list((await db.execute(select(AIAgent))).scalars().all())

    stats: dict[uuid.UUID, dict[str, int]] = {
        kid: {"doc": 0, "pub": 0, "pend": 0, "chunk": 0, "agents": 0} for kid in kb_ids
    }
    for kid, st, cnt, ch_sum in doc_rows:
        stats[kid]["doc"] += int(cnt)
        stats[kid]["chunk"] += int(ch_sum or 0)
        if st == KnowledgeDocStatus.PUBLISHED.value:
            stats[kid]["pub"] += int(cnt)
        elif st == KnowledgeDocStatus.PENDING_REVIEW.value:
            stats[kid]["pend"] += int(cnt)

    for ag in agents:
        bound = [str(x) for x in (ag.bound_kb_ids or [])]
        for kid in kb_ids:
            if not bound or str(kid) in bound:
                stats[kid]["agents"] += 1

    return [
        KnowledgeBaseOut(
            id=k.id,
            name=k.name,
            description=k.description,
            category=k.category,
            is_builtin=k.is_builtin,
            doc_count=stats[k.id]["doc"],
            published_doc_count=stats[k.id]["pub"],
            pending_doc_count=stats[k.id]["pend"],
            chunk_count=stats[k.id]["chunk"],
            bound_agent_count=stats[k.id]["agents"],
            created_by=k.created_by,
            created_at=k.created_at,
            updated_at=k.updated_at,
        )
        for k in kbs
    ]


def _serialize_doc(doc: KnowledgeDocument, kb_name: str | None = None) -> KnowledgeDocOut:
    return KnowledgeDocOut(
        id=doc.id,
        kb_id=doc.kb_id,
        kb_name=kb_name,
        title=doc.title,
        source_type=doc.source_type,
        source_ref_id=doc.source_ref_id,
        status=doc.status,
        content=doc.content,
        chunk_count=doc.chunk_count,
        created_by=doc.created_by,
        reviewed_by=doc.reviewed_by,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )


# ==================== Fixed Routes First ====================
@router.get("/bases", response_model=list[KnowledgeBaseOut])
async def list_knowledge_bases(
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[KnowledgeBaseOut]:
    rows = list((await db.execute(select(KnowledgeBase).order_by(KnowledgeBase.is_builtin.desc(), KnowledgeBase.created_at.asc()))).scalars().all())
    return await _serialize_kbs(db, rows)


@router.post("/bases", response_model=KnowledgeBaseOut, status_code=status.HTTP_201_CREATED)
async def create_knowledge_base(
    payload: KnowledgeBaseCreateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> KnowledgeBaseOut:
    dup = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.name == payload.name.strip()))).scalar_one_or_none()
    if dup is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=f"知识库名称 '{payload.name}' 已存在")

    kb = KnowledgeBase(
        name=payload.name.strip(),
        description=payload.description,
        category=payload.category.strip() or "general",
        is_builtin=False,
        created_by=current_user.id,
    )
    db.add(kb)
    await db.flush()
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="KB_CREATE",
        resource_type="knowledge_base",
        resource_id=str(kb.id),
        risk_level="LOW",
        detail={"name": kb.name},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(kb)
    return (await _serialize_kbs(db, [kb]))[0]


@router.delete("/bases/{kb_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_knowledge_base(
    kb_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN)),
    db: AsyncSession = Depends(get_db),
) -> None:
    kb = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.id == kb_id))).scalar_one_or_none()
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")
    if kb.is_builtin:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="内置官方运维知识包不可删除")
    name = kb.name
    await db.delete(kb)
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="KB_DELETE",
        resource_type="knowledge_base",
        resource_id=str(kb_id),
        risk_level="MEDIUM",
        detail={"name": name},
        client_ip=_client_ip(request),
    )
    await db.commit()


@router.get("/documents", response_model=list[KnowledgeDocOut])
async def list_all_documents(
    kb_id: uuid.UUID | None = Query(default=None),
    status_filter: str | None = Query(default=None, alias="status"),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[KnowledgeDocOut]:
    stmt = select(KnowledgeDocument, KnowledgeBase.name).join(KnowledgeBase, KnowledgeDocument.kb_id == KnowledgeBase.id)
    if kb_id is not None:
        stmt = stmt.where(KnowledgeDocument.kb_id == kb_id)
    if status_filter:
        stmt = stmt.where(KnowledgeDocument.status == status_filter.upper())
    rows = (await db.execute(stmt.order_by(KnowledgeDocument.updated_at.desc()).limit(200))).all()
    return [_serialize_doc(doc, kb_name) for doc, kb_name in rows]


@router.post("/search", response_model=KnowledgeSearchResponse)
async def search_knowledge(
    payload: KnowledgeSearchRequest,
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> KnowledgeSearchResponse:
    mode, hits = await retrieve_knowledge_chunks(
        db,
        query=payload.query,
        kb_ids=payload.kb_ids,
        top_k=payload.top_k,
    )
    return KnowledgeSearchResponse(
        mode=mode,
        total_hits=len(hits),
        items=[KnowledgeSearchHit(**h) for h in hits],
    )


@router.post("/feedback/postmortem", response_model=KnowledgeDocOut, status_code=status.HTTP_201_CREATED)
async def submit_postmortem_feedback(
    payload: PostmortemFeedbackRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR, UserRole.REVIEWER)),
    db: AsyncSession = Depends(get_db),
) -> KnowledgeDocOut:
    """Create a PENDING_REVIEW postmortem knowledge draft (NEVER auto-published until reviewed)."""
    kb: KnowledgeBase | None = None
    if payload.kb_id is not None:
        kb = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.id == payload.kb_id))).scalar_one_or_none()
        if kb is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="目标知识库不存在")
    else:
        kb = (
            await db.execute(
                select(KnowledgeBase).order_by(KnowledgeBase.is_builtin.desc(), KnowledgeBase.created_at.asc()).limit(1)
            )
        ).scalar_one_or_none()
        if kb is None:
            kb = await ensure_builtin_knowledge_base(db, owner_id=current_user.id)

    doc = KnowledgeDocument(
        kb_id=kb.id,
        title=payload.title.strip(),
        source_type=KnowledgeDocSourceType.POSTMORTEM_FEEDBACK.value,
        source_ref_id=payload.source_ref_id,
        status=KnowledgeDocStatus.PENDING_REVIEW.value,
        content=payload.content.strip(),
        chunk_count=0,
        created_by=current_user.id,
    )
    db.add(doc)
    await db.flush()
    await rebuild_document_chunks(db, doc)

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="KB_POSTMORTEM_SUBMITTED",
        resource_type="knowledge_document",
        resource_id=str(doc.id),
        risk_level="LOW",
        detail={"title": doc.title, "kb_name": kb.name, "status": doc.status},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(doc)
    return _serialize_doc(doc, kb.name)


@router.get("/bases/{kb_id}/documents", response_model=list[KnowledgeDocOut])
async def list_kb_documents(
    kb_id: uuid.UUID,
    status_filter: str | None = Query(default=None, alias="status"),
    _: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[KnowledgeDocOut]:
    kb = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.id == kb_id))).scalar_one_or_none()
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")
    stmt = select(KnowledgeDocument).where(KnowledgeDocument.kb_id == kb_id)
    if status_filter:
        stmt = stmt.where(KnowledgeDocument.status == status_filter.upper())
    docs = (await db.execute(stmt.order_by(KnowledgeDocument.updated_at.desc()))).scalars().all()
    return [_serialize_doc(d, kb.name) for d in docs]


@router.post("/bases/{kb_id}/documents", response_model=KnowledgeDocOut, status_code=status.HTTP_201_CREATED)
async def create_kb_document(
    kb_id: uuid.UUID,
    payload: KnowledgeDocCreateRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> KnowledgeDocOut:
    kb = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.id == kb_id))).scalar_one_or_none()
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")

    doc_status = payload.status
    doc = KnowledgeDocument(
        kb_id=kb.id,
        title=payload.title.strip(),
        source_type=KnowledgeDocSourceType.MANUAL.value,
        status=doc_status,
        content=payload.content,
        created_by=current_user.id,
        reviewed_by=current_user.id if doc_status == KnowledgeDocStatus.PUBLISHED.value else None,
    )
    db.add(doc)
    await db.flush()
    await rebuild_document_chunks(db, doc)

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="KB_DOC_CREATED",
        resource_type="knowledge_document",
        resource_id=str(doc.id),
        risk_level="LOW",
        detail={"title": doc.title, "kb_name": kb.name, "chunks": doc.chunk_count, "status": doc.status},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(doc)
    return _serialize_doc(doc, kb.name)


@router.post("/bases/{kb_id}/documents/upload", response_model=KnowledgeDocOut, status_code=status.HTTP_201_CREATED)
async def upload_kb_document(
    kb_id: uuid.UUID,
    request: Request,
    file: UploadFile = File(...),
    title: str | None = Query(default=None),
    doc_status: str = Query(default="PUBLISHED", pattern="^(PENDING_REVIEW|PUBLISHED)$"),
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> KnowledgeDocOut:
    kb = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.id == kb_id))).scalar_one_or_none()
    if kb is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识库不存在")

    raw_bytes = await file.read(MAX_KB_UPLOAD_BYTES + 1)
    if len(raw_bytes) > MAX_KB_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail="知识文档体积超过 10MB 上限",
        )
    filename = file.filename or "document.md"
    extracted = extract_text_from_file(filename, raw_bytes)
    final_title = (title or filename).strip()[:256]

    doc = KnowledgeDocument(
        kb_id=kb.id,
        title=final_title,
        source_type=KnowledgeDocSourceType.UPLOAD.value,
        status=doc_status,
        content=extracted,
        created_by=current_user.id,
        reviewed_by=current_user.id if doc_status == KnowledgeDocStatus.PUBLISHED.value else None,
    )
    db.add(doc)
    await db.flush()
    await rebuild_document_chunks(db, doc)

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="KB_DOC_UPLOADED",
        resource_type="knowledge_document",
        resource_id=str(doc.id),
        risk_level="LOW",
        detail={"filename": filename, "title": doc.title, "chunks": doc.chunk_count, "status": doc.status},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(doc)
    return _serialize_doc(doc, kb.name)


@router.post("/documents/{doc_id}/review", response_model=KnowledgeDocOut)
async def review_kb_document(
    doc_id: uuid.UUID,
    payload: KnowledgeDocReviewRequest,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.REVIEWER)),
    db: AsyncSession = Depends(get_db),
) -> KnowledgeDocOut:
    doc = (await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id))).scalar_one_or_none()
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识文档不存在")
    kb = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.id == doc.kb_id))).scalar_one_or_none()

    if payload.decision == "publish":
        doc.status = KnowledgeDocStatus.PUBLISHED.value
        doc.reviewed_by = current_user.id
        if doc.chunk_count == 0:
            await rebuild_document_chunks(db, doc)
        action = "KB_DOC_PUBLISHED"
    else:
        doc.status = KnowledgeDocStatus.ARCHIVED.value
        doc.reviewed_by = current_user.id
        action = "KB_DOC_ARCHIVED"

    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action=action,
        resource_type="knowledge_document",
        resource_id=str(doc.id),
        risk_level="LOW",
        detail={"title": doc.title, "decision": payload.decision, "status": doc.status},
        client_ip=_client_ip(request),
    )
    await db.commit()
    await db.refresh(doc)
    return _serialize_doc(doc, kb.name if kb else None)


@router.delete("/documents/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_kb_document(
    doc_id: uuid.UUID,
    request: Request,
    current_user: User = Depends(require_roles(UserRole.ADMIN, UserRole.OPERATOR)),
    db: AsyncSession = Depends(get_db),
) -> None:
    doc = (await db.execute(select(KnowledgeDocument).where(KnowledgeDocument.id == doc_id))).scalar_one_or_none()
    if doc is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="知识文档不存在")
    kb = (await db.execute(select(KnowledgeBase).where(KnowledgeBase.id == doc.kb_id))).scalar_one_or_none()
    if kb is not None and kb.is_builtin and current_user.role != UserRole.ADMIN.value:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="内置标准知识库文档仅限系统管理员删除")
    if (
        doc.status == KnowledgeDocStatus.PUBLISHED.value
        and current_user.role == UserRole.OPERATOR.value
        and doc.created_by != current_user.id
    ):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="无权删除其他成员已发布的知识文档")
    title = doc.title
    await db.delete(doc)
    await record_audit(
        db,
        actor_id=current_user.id,
        actor_name=current_user.username,
        action="KB_DOC_DELETED",
        resource_type="knowledge_document",
        resource_id=str(doc_id),
        risk_level="MEDIUM",
        detail={"title": title},
        client_ip=_client_ip(request),
    )
    await db.commit()
