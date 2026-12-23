"""业务和检索评测共用的检索流程。"""

import asyncio
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy import func, select

from backend.app.application.task_errors import KnowledgeError
from backend.app.config import get_settings
from backend.app.domain.models import Document
from backend.app.domain.models import DocumentChunk as Chunk
from backend.app.infrastructure import embeddings
from backend.app.knowledge.ingestion import terms
from backend.app.knowledge.reranker import rerank


@dataclass
class Results:
    hits: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    embedding_tokens: int | None = 0
    rerank_tokens: int | None = 0
    candidates: list[dict] = field(default_factory=list)


def fuse(*routes):
    ranks = {}
    items = {}
    for route in routes:
        for position, item in enumerate(route, 1):
            key = item["chunk_id"]
            ranks[key] = ranks.get(key, 0) + 1 / (60 + position)
            items[key] = item
    return [items[k] for k in sorted(ranks, key=ranks.get, reverse=True)[:15]]


def distinct(items):
    seen = []
    for item in items:
        text = "".join(item["snippet"].split())
        grams = {text[i : i + 5] for i in range(max(1, len(text) - 4))}
        if any(
            doc == item["document_id"] and len(grams & other) >= 0.9 * len(grams | other)
            for doc, other in seen
        ):
            continue
        yield item
        seen.append((item["document_id"], grams))
        if len(seen) == 5:
            break


def _source(row):
    return dict(
        kind="document",
        title=row.title,
        url="",
        snippet=row.content,
        document_id=str(row.document_id),
        version=row.content_hash,
        chunk_id=str(row.id),
        page=str(row.page_number or ""),
        section=row.section_title,
        position=str(row.chunk_index + 1),
    )


async def retrieve(db, session_id, document_ids, question, strategy="rerank"):
    settings = get_settings()
    ids = {UUID(str(key)) for key in document_ids}
    scope = (Document.session_id == session_id, Document.id.in_(ids), Document.status == "ready")
    if not ids or set(await db.scalars(select(Document.id).where(*scope))) != ids:
        raise KnowledgeError("资料已删除或尚未就绪，请重新选择资料")
    stmt = (
        select(
            Document.title,
            Document.content_hash,
            Chunk.document_id,
            Chunk.id,
            Chunk.content,
            Chunk.page_number,
            Chunk.section_title,
            Chunk.chunk_index,
        )
        .join_from(Chunk, Document)
        .where(*scope)
        .limit(20)
    )
    result = Results()
    routes = []
    keywords = set()
    query = question.strip()[:3500]
    if strategy != "vector":
        try:
            words = list(dict.fromkeys((await asyncio.to_thread(terms, query)).split()))[:128]
            rows = []
            if words:
                tsquery = func.to_tsquery("simple", " | ".join(words))
                rank = func.ts_rank_cd(Chunk.search_vector, tsquery)
                async with db.begin_nested():
                    rows = await db.execute(
                        stmt.where(Chunk.search_vector.op("@@")(tsquery)).order_by(
                            rank.desc(), Document.title, Chunk.chunk_index
                        )
                    )
            routes.append([_source(r) for r in rows])
            keywords = {c["chunk_id"] for c in routes[0]}
        except Exception:
            result.warnings.append("关键词检索不可用")
    vector_scores = {}
    if strategy != "keyword":
        try:
            async with db.begin_nested():
                models = set(
                    await db.scalars(
                        select(Chunk.embedding_model).join(Document).where(*scope).distinct()
                    )
                )
                if models != {settings.embedding_model}:
                    raise ValueError("文档与当前向量模型不同")
                vectors, result.embedding_tokens = await embeddings.embed(settings, [query])
                distance = Chunk.embedding.cosine_distance(vectors[0])
                rows = await db.execute(
                    stmt.add_columns(distance.label("distance"))
                    .where(Chunk.embedding_model == settings.embedding_model)
                    .order_by(distance, Document.title, Chunk.chunk_index)
                )
                vector = []
                for r in rows:
                    vector_scores[str(r.id)] = 1 - r.distance
                    vector.append(_source(r))
                routes.append(vector)
        except Exception:
            result.embedding_tokens = None
            result.warnings.append("向量检索不可用，请检查模型与资料索引")
    if not routes:
        raise KnowledgeError("知识库检索不可用，" + "，".join(result.warnings))
    candidates = result.candidates = fuse(*routes)
    if candidates and strategy == "rerank" and settings.rerank_enabled:
        try:
            scores, result.rerank_tokens = await rerank(
                settings,
                query,
                [f"{c['title']}\n{c['section']}\n{c['snippet']}" for c in candidates],
            )
            ordered = [
                candidates[i]
                for i in sorted(scores, key=scores.get, reverse=True)
                if scores[i] >= settings.rerank_min_score
            ]
            result.hits = list(distinct(ordered))
            return result
        except Exception:
            result.rerank_tokens = None
            result.warnings.append("重排不可用，已使用召回排名")
    # 无重排时，纯向量命中的片段须达到相似度门槛。
    result.hits = list(
        distinct(
            c
            for c in candidates
            if c["chunk_id"] in keywords
            or vector_scores.get(c["chunk_id"], -1) >= settings.rag_vector_min_score
        )
    )
    return result
