import io
import logging
import math
import re
import uuid
from typing import Any

from fastapi import HTTPException, status
from openai import AsyncOpenAI
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models.knowledge import (
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocSourceType,
    KnowledgeDocStatus,
    KnowledgeDocument,
)
from app.services.ai_service import _get_active_provider, _resolve_provider_api_key

logger = logging.getLogger("aiops.rag")

MAX_KB_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
BUILTIN_SOP_KB_NAME = "企业核心运维排障 SOP 知识包"

_ASCII_TOKEN_RE = re.compile(r"[a-z0-9_./:-]{2,}")
_ZH_BLOCK_RE = re.compile(r"[\u4e00-\u9fff]{2,}")
_ZH_STOPWORDS = {"的是", "我们", "进行", "通过", "以及", "或者", "如果", "可以", "需要", "当前", "这个", "怎么", "排查"}


BUILTIN_SOP_DOCS: list[dict[str, str]] = [
    {
        "title": "Nginx 502/504 Upstream 超时故障排查与安全重载 SOP",
        "content": (
            "# Nginx 502/504 Upstream 超时故障排查与安全重载 SOP\n\n"
            "## 1. 常见故障现象\n"
            "- 监控报警 `Nginx Upstream 5xx 错误率超过 3.5%` 或网关返回 `HTTP 502 Bad Gateway` / `504 Gateway Timeout`。\n"
            "- Elasticsearch 错误日志出现 `upstream timed out (110: Connection timed out)` 或 `worker_connections are not enough`。\n\n"
            "## 2. 只读根因排查步骤\n"
            "1. 检查后端应用节点端口与进程存活状态（`ss -tulnp | grep 8443` 或 JVM GC 停顿）。\n"
            "2. 核对 Nginx error.log 与 worker_connections 使用率及 `proxy_read_timeout` 参数。\n"
            "3. 关联 GitLab 近期流水线变更，确认是否有发布引起上游响应变慢或连接池泄漏。\n\n"
            "## 3. 安全处置与回滚规范\n"
            "- 严禁直接修改现网配置后未校验即重启。必须使用已定稿脚本 `nginx-config-safe-reload`：\n"
            "  先自动备份 `nginx.conf.<timestamp>.bak`，再执行 `nginx -t` 校验语法，最后平滑执行 `systemctl reload nginx`。\n"
            "- 生产主机（PRD）执行任何配置变更脚本前，必须持有审批通过且在窗口期内的 ITSM 变更单号。\n"
        ),
    },
    {
        "title": "Linux /var/log 满盘应急定位与安全清理规范",
        "content": (
            "# Linux /var/log 满盘应急定位与安全清理规范\n\n"
            "## 1. 定位满盘来源\n"
            "1. 执行 `df -hP` 与 `df -iP` 确认是空间满还是 inode 耗尽。\n"
            "2. 只读扫描大文件 Top20：`find /var -xdev -type f -printf '%s\\t%p\\n' | sort -rn | head -n 20`。\n"
            "3. 检查是否存在已被删除但仍被进程占用未释放的句柄：`lsof +L1`。\n\n"
            "## 2. 安全清理红线\n"
            "- **严禁**直接使用 `rm -rf` 清理系统目录或正在写入的活跃日志文件（如 `/var/log/nginx/access.log`）。\n"
            "- 必须先以 `DRY_RUN=true` 运行归档清理脚本确认匹配清单，再对超过保留期（如 14 天）的 `.log.*` 滚动日志压缩归档。\n"
            "- 如需清空仍被进程占用的活跃大日志，应通过 `logrotate` 或安全重定向方式配合平滑信号轮转。\n"
        ),
    },
    {
        "title": "MySQL / PostgreSQL 连接数飙升与锁等待诊断指南",
        "content": (
            "# MySQL / PostgreSQL 连接数飙升与锁等待诊断指南\n\n"
            "## 1. PostgreSQL 诊断流程\n"
            "- 查询连接池状态分布：`SELECT state, count(*) FROM pg_stat_activity GROUP BY state;`。\n"
            "- 定位长事务与锁等待：`SELECT pid, now() - query_start AS duration, wait_event_type, left(query, 120) FROM pg_stat_activity WHERE state != 'idle' ORDER BY duration DESC LIMIT 10;`。\n\n"
            "## 2. MySQL 诊断流程\n"
            "- 检查 `Threads_connected`、`Threads_running` 与 `Slow_queries` 指标。\n"
            "- 检查 `SHOW PROCESSLIST` 中处于 `Locked` / `Sending data` 的高频 SQL，以及主从同步 `Seconds_Behind_Master` 延迟。\n\n"
            "## 3. 处置原则\n"
            "- 优先定位业务连接池泄漏或缺少索引的全表扫描，切勿在未评估事务回滚代价前盲目批量终止生产主库事务。\n"
        ),
    },
    {
        "title": "Windows Server 与 AD 域账号频繁锁定排查手册",
        "content": (
            "# Windows Server 与 AD 域账号频繁锁定排查手册\n\n"
            "## 1. 常见诱因\n"
            "- 用户修改域密码后，旧凭据仍缓存在 Windows 凭据管理器、计划任务、Windows 服务（Services.msc）或 IIS 应用程序池中不断重连触发锁定。\n\n"
            "## 2. 只读排查步骤\n"
            "1. 在域控执行 `Search-ADAccount -LockedOut -UsersOnly` 或 `Get-ADUser -Identity <user> -Properties LockedOut,BadPwdCount,LastBadPasswordAttempt`。\n"
            "2. 在 PDC 模拟器安全日志中筛选 Event ID `4740`（账号锁定）与 `4625`（登录失败），提取 `Caller Computer Name` 来源主机。\n"
            "3. 通知终端或清理对应服务器缓存旧密码的计划任务与服务账号后再执行安全解锁。\n"
        ),
    },
    {
        "title": "生产环境变更窗口门禁与灰度回滚合规制度",
        "content": (
            "# 生产环境变更窗口门禁与灰度回滚合规制度\n\n"
            "## 1. 环境隔离与生命周期铁律\n"
            "- 所有自动化脚本与 DAG 编排必须依次经过「AI 静态审计 → 人工评审（职责分离 SoD）→ 非生产（DEV/TEST/UAT）实测通过 → 定稿发布（PUBLISHED）」方可在生产环境使用。\n"
            "- `DEV` 沙箱快跑（`dev_sandbox`）仅用于草稿试调，物理禁止作为正式非生产实测证据用于定稿。\n\n"
            "## 2. PRD 变更窗口与灰度回滚\n"
            "- 任何涉及 `PRD` 主机的写变更（脚本下发、SFTP 文件分发、DAG 写节点）必须提供已审批且处于窗口期内的 ITSM 变更单号（支持自研 ITSM、BMC Helix、Ivanti），并关联目标主机 CI。\n"
            "- 定时巡检任务在 `PRD` 主机上仅允许绑定 `read_only` 只读作业；高危写入操作应开启灰度分批（Canary）与 `AUTO_ROLLBACK` 自动回滚策略。\n"
        ),
    },
]


def extract_text_from_file(filename: str, raw_bytes: bytes) -> str:
    """Extract UTF-8 text from .md, .txt, .pdf, or .docx files safely."""
    low = (filename or "").lower().strip()
    if low.endswith(".md") or low.endswith(".txt"):
        for enc in ("utf-8", "utf-8-sig", "gb18030", "latin-1"):
            try:
                text = raw_bytes.decode(enc)
                if text.strip():
                    return text
            except UnicodeDecodeError:
                continue
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="文本文件编码无法解析")

    if low.endswith(".pdf"):
        try:
            from pypdf import PdfReader

            reader = PdfReader(io.BytesIO(raw_bytes))
            pages = [(p.extract_text() or "").strip() for p in reader.pages]
            text = "\n\n".join(p for p in pages if p)
            if not text.strip():
                raise ValueError("Empty PDF text")
            return text
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"PDF 文档解析失败：{type(exc).__name__}",
            ) from exc

    if low.endswith(".docx"):
        try:
            from docx import Document

            doc = Document(io.BytesIO(raw_bytes))
            parts: list[str] = [p.text.strip() for p in doc.paragraphs if p.text and p.text.strip()]
            for table in doc.tables:
                for row in table.rows:
                    cells = [c.text.strip() for c in row.cells if c.text and c.text.strip()]
                    if cells:
                        parts.append(" | ".join(cells))
            text = "\n\n".join(parts)
            if not text.strip():
                raise ValueError("Empty DOCX text")
            return text
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Word (.docx) 文档解析失败：{type(exc).__name__}",
            ) from exc

    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="不支持的文件格式，仅支持 .md / .txt / .pdf / .docx",
    )


def chunk_markdown_text(text: str, chunk_size: int = 500, overlap: int = 80) -> list[str]:
    """Split text into ~500-char chunks along paragraph/heading boundaries with overlap."""
    cleaned = (text or "").replace("\r\n", "\n").strip()
    if not cleaned:
        return []
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", cleaned) if p.strip()]
    chunks: list[str] = []
    current = ""

    for para in paragraphs:
        if len(para) > chunk_size:
            if current:
                chunks.append(current)
                current = ""
            start = 0
            step = max(100, chunk_size - overlap)
            while start < len(para):
                chunks.append(para[start : start + chunk_size].strip())
                start += step
            continue

        candidate = f"{current}\n\n{para}" if current else para
        if len(candidate) <= chunk_size:
            current = candidate
        else:
            if current:
                chunks.append(current)
                tail = current[-overlap:] if overlap > 0 and len(current) > overlap else ""
                current = f"{tail}\n{para}".strip() if tail else para
            else:
                current = para

    if current:
        chunks.append(current)
    return chunks


def extract_keywords(text: str, limit: int = 60) -> list[str]:
    """Extract normalized ASCII tech tokens and Chinese 2-3 char n-grams for offline retrieval."""
    low = (text or "").lower()
    seen: list[str] = []
    seen_set: set[str] = set()

    def _add(tok: str) -> None:
        if tok and tok not in seen_set and tok not in _ZH_STOPWORDS:
            seen_set.add(tok)
            seen.append(tok)

    for tok in _ASCII_TOKEN_RE.findall(low):
        _add(tok.strip(".,:;()[]\"'"))

    for block in _ZH_BLOCK_RE.findall(low):
        n = len(block)
        for i in range(n - 1):
            _add(block[i : i + 2])
            if i + 2 < n:
                _add(block[i : i + 3])
        if 2 <= n <= 6:
            _add(block)

    return seen[:limit]


async def try_embed_texts(db: AsyncSession, texts: list[str]) -> list[list[float]] | None:
    """Optionally compute OpenAI-compatible embeddings if EMBEDDING_MODEL_NAME is configured."""
    if not texts or not settings.EMBEDDING_MODEL_NAME.strip():
        return None
    provider = await _get_active_provider(db)
    if provider is None:
        return None
    client = None
    try:
        client = AsyncOpenAI(
            base_url=provider.base_url.rstrip("/"),
            api_key=_resolve_provider_api_key(provider),
            timeout=10.0,
            max_retries=0,
        )
        resp = await client.embeddings.create(model=settings.EMBEDDING_MODEL_NAME.strip(), input=texts)
        vectors = [list(item.embedding) for item in resp.data]
        return vectors if len(vectors) == len(texts) else None
    except Exception as exc:
        logger.debug("Optional embedding skipped (%s), falling back to keyword mode", type(exc).__name__)
        return None
    finally:
        if client is not None and hasattr(client, "close"):
            try:
                await client.close()
            except Exception:
                pass


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na <= 0 or nb <= 0:
        return 0.0
    return max(0.0, min(1.0, dot / (na * nb)))


async def rebuild_document_chunks(db: AsyncSession, doc: KnowledgeDocument) -> int:
    """Regenerate chunks and optional vector embeddings for a knowledge document."""
    await db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.document_id == doc.id))
    parts = chunk_markdown_text(doc.content, chunk_size=500, overlap=80)
    vectors = await try_embed_texts(db, parts) if parts else None

    for idx, content in enumerate(parts):
        kws = extract_keywords(f"{doc.title}\n{content}")
        db.add(
            KnowledgeChunk(
                kb_id=doc.kb_id,
                document_id=doc.id,
                chunk_index=idx,
                content=content,
                keywords=kws,
                embedding_json=vectors[idx] if vectors else None,
            )
        )
    doc.chunk_count = len(parts)
    await db.flush()
    return len(parts)


async def retrieve_knowledge_chunks(
    db: AsyncSession,
    *,
    query: str,
    kb_ids: list[str | uuid.UUID] | None = None,
    top_k: int = 3,
) -> tuple[str, list[dict[str, Any]]]:
    """Hybrid retrieval across ONLY PUBLISHED knowledge documents (Redline 3).

    Returns: (retrieval_mode, top_k_hits)
    """
    q_clean = (query or "").strip()
    if not q_clean:
        return "offline_keyword", []

    stmt = (
        select(KnowledgeChunk, KnowledgeDocument, KnowledgeBase)
        .join(KnowledgeDocument, KnowledgeChunk.document_id == KnowledgeDocument.id)
        .join(KnowledgeBase, KnowledgeChunk.kb_id == KnowledgeBase.id)
        .where(KnowledgeDocument.status == KnowledgeDocStatus.PUBLISHED.value)
    )
    if kb_ids:
        parsed_kbs: list[uuid.UUID] = []
        for kid in kb_ids:
            try:
                parsed_kbs.append(kid if isinstance(kid, uuid.UUID) else uuid.UUID(str(kid)))
            except ValueError:
                continue
        if parsed_kbs:
            stmt = stmt.where(KnowledgeChunk.kb_id.in_(parsed_kbs))

    rows = (await db.execute(stmt)).all()
    if not rows:
        return "offline_keyword", []

    q_keywords = extract_keywords(q_clean, limit=40)
    q_ascii = set(_ASCII_TOKEN_RE.findall(q_clean.lower()))
    q_vecs = await try_embed_texts(db, [q_clean])
    q_vec = q_vecs[0] if q_vecs else None
    used_vector = False

    scored: list[tuple[float, dict[str, Any]]] = []
    for chunk, doc, kb in rows:
        chunk_kws = set(chunk.keywords or [])
        title_low = doc.title.lower()
        content_low = chunk.content.lower()

        # Keyword overlap score
        kw_hits = sum(1 for kw in q_keywords if kw in chunk_kws or kw in content_low)
        title_hits = sum(1 for kw in q_keywords if kw in title_low)
        ascii_hits = sum(1 for tok in q_ascii if tok in content_low or tok in title_low)

        kw_denom = max(1, min(len(q_keywords), 10))
        kw_score = min(1.0, (kw_hits + title_hits * 1.6 + ascii_hits * 1.4) / (kw_denom * 1.5))

        final_score = kw_score
        if q_vec is not None and isinstance(chunk.embedding_json, list) and chunk.embedding_json:
            vec_sim = _cosine_similarity(q_vec, chunk.embedding_json)
            final_score = 0.6 * vec_sim + 0.4 * kw_score
            used_vector = True

        if final_score <= 0.02:
            continue

        excerpt = " ".join(chunk.content.splitlines()).strip()[:220]
        scored.append(
            (
                final_score,
                {
                    "chunk_id": str(chunk.id),
                    "doc_id": str(doc.id),
                    "doc_title": doc.title,
                    "kb_id": str(kb.id),
                    "kb_name": kb.name,
                    "score": round(final_score, 3),
                    "excerpt": excerpt,
                    "content": chunk.content,
                },
            )
        )

    scored.sort(key=lambda item: item[0], reverse=True)
    # Deduplicate by doc_id while keeping best chunks up to top_k
    results: list[dict[str, Any]] = []
    seen_docs: set[str] = set()
    for _, item in scored:
        if item["doc_id"] in seen_docs and len(scored) > top_k:
            continue
        seen_docs.add(item["doc_id"])
        results.append(item)
        if len(results) >= top_k:
            break

    return ("hybrid_vector" if used_vector else "offline_keyword"), results


async def ensure_builtin_knowledge_base(
    db: AsyncSession,
    *,
    owner_id: uuid.UUID | None = None,
) -> KnowledgeBase:
    """Idempotently seed the official 5-SOP enterprise Ops knowledge base."""
    kb = (
        await db.execute(select(KnowledgeBase).where(KnowledgeBase.name == BUILTIN_SOP_KB_NAME))
    ).scalar_one_or_none()
    if kb is None:
        kb = KnowledgeBase(
            name=BUILTIN_SOP_KB_NAME,
            description="预置生产级故障排查 SOP、数据库诊断、Windows/AD 手册与变更合规制度（支持 RAG 混合检索）",
            category="ops_sop",
            is_builtin=True,
            created_by=owner_id,
        )
        db.add(kb)
        await db.flush()

    existing_titles = set(
        (
            await db.execute(select(KnowledgeDocument.title).where(KnowledgeDocument.kb_id == kb.id))
        )
        .scalars()
        .all()
    )
    for spec in BUILTIN_SOP_DOCS:
        if spec["title"] in existing_titles:
            continue
        doc = KnowledgeDocument(
            kb_id=kb.id,
            title=spec["title"],
            source_type=KnowledgeDocSourceType.MANUAL.value,
            status=KnowledgeDocStatus.PUBLISHED.value,
            content=spec["content"],
            created_by=owner_id,
            reviewed_by=owner_id,
        )
        db.add(doc)
        await db.flush()
        await rebuild_document_chunks(db, doc)

    await db.flush()
    return kb
