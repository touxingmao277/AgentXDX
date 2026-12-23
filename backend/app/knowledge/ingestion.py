"""后台处理仅在最后一步原子写入片段，删除或重试后旧作业无法回填。"""

import asyncio
import logging
import re
from uuid import UUID

import jieba
from sqlalchemy import func, select, update
from sqlalchemy.orm import undefer

from backend.app.config import get_settings
from backend.app.domain.models import Document, DocumentChunk
from backend.app.infrastructure import embeddings
from backend.app.infrastructure.database import SessionFactory
from backend.app.knowledge.parser import InvalidDocument, parse, split

logger = logging.getLogger(__name__)


def terms(text):
    result = []
    for word in re.findall(r"[a-z0-9]+(?:[-_][a-z0-9]+)*|[\u3400-\u9fff]+", text.lower()):
        if word.isascii():
            # 连字符是全文查询运算符，型号规范化为单个精确词。
            result.append(word.replace("-", "").replace("_", "")[:100])
        else:
            result.extend(
                t
                for t in jieba.cut_for_search(word)
                if len(t) > 1
                and t
                not in {
                    "是否",
                    "什么",
                    "怎么",
                    "如何",
                    "可以",
                    "哪些",
                    "需要",
                    "哪个",
                    "一下",
                    "这个",
                }
            )
    return " ".join(result)


def prepare(title, parts, settings):
    data = []
    for p in split(parts, settings.rag_chunk_size, settings.rag_chunk_overlap):
        text = f"{title}\n{p.section}\n{p.text}"
        data.append((p, text, terms(text)))
    return data


async def index_document(ctx, document_id: str, *, keyword_only=False):
    sessions = ctx.get("sessions", SessionFactory)
    settings = get_settings()
    uid = UUID(document_id)
    async with sessions() as db:
        doc = await db.scalar(
            select(Document)
            .options(undefer(Document.raw))
            .where(Document.id == uid, Document.status == "queued")
            .with_for_update()
        )
        if not doc:
            return
        title, raw = doc.title, doc.raw
        doc.status = "parsing"
        await db.flush()
        await db.refresh(doc, ["updated_at"])
        version = doc.updated_at
        await db.commit()

    async def stage(status, **values):
        nonlocal version
        async with sessions() as db:
            stamp = await db.scalar(
                update(Document)
                .where(Document.id == uid, Document.updated_at == version)
                .values(status=status, **values)
                .returning(Document.updated_at)
            )
            await db.commit()
            version = stamp
            return stamp

    message = "解析失败，请检查文件是否完整且可读取"
    try:
        parts = await asyncio.to_thread(parse, title, raw)
        if not await stage("splitting"):
            return
        message = "切分失败，请检查文档及切分参数"
        data = await asyncio.to_thread(prepare, title, parts, settings)
        if not await stage("embedding"):
            return
        message = embeddings.configuration_error(settings) or (
            "向量化失败，请检查嵌入模型、地址、密钥和 1024 维配置后重试"
        )
        if keyword_only:
            vectors, tokens = [None] * len(data), 0
        else:
            vectors, tokens = await embeddings.embed(settings, [row[1] for row in data])
        message = "保存索引失败，请检查数据库后重试"
        async with sessions() as db:
            doc = await db.scalar(
                select(Document)
                .where(Document.id == uid, Document.updated_at == version)
                .with_for_update()
            )
            if doc is None:
                return
            for i, ((part, _, words), vector) in enumerate(zip(data, vectors, strict=True)):
                db.add(
                    DocumentChunk(
                        document_id=uid,
                        chunk_index=i,
                        content=part.text,
                        page_number=part.page,
                        section_title=part.section,
                        embedding=vector,
                        embedding_model=None if keyword_only else settings.embedding_model,
                        search_vector=func.to_tsvector("simple", words),
                    )
                )
            doc.status = "ready"
            doc.chunk_count = len(data)
            await db.commit()
        return tokens
    except (Exception, asyncio.CancelledError) as exc:
        logger.warning("文档处理失败 %s %s", uid, type(exc).__name__)
        await stage("failed", error=str(exc) if isinstance(exc, InvalidDocument) else message)
        if isinstance(exc, asyncio.CancelledError) or ctx.get("evaluation"):
            raise
