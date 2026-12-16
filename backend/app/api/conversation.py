from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from langchain_openai import ChatOpenAI
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import get_settings
from backend.app.domain.models import Memory, Message, Summary
from backend.app.domain.models import Session as ResearchSession
from backend.app.infrastructure.database import get_session
from backend.app.memory.context import WindowMessage, build_context, select_recent_messages

router = APIRouter(prefix="/api/sessions", tags=["conversation"])


class FollowUpRequest(BaseModel):
    content: str = Field(min_length=1, max_length=3000)


async def _semantic_matches(
    db: AsyncSession, session_id: UUID, question: str
) -> tuple[list[str], str]:
    settings = get_settings()
    if not settings.embedding_model or not settings.embedding_dimensions:
        return [], "未配置嵌入模型；当前使用会话历史与摘要"
    if settings.embedding_dimensions != 1536:
        return [], "当前向量列为 1536 维；变更维度需先迁移数据库，已降级为历史与摘要"
    try:
        from langchain_openai import OpenAIEmbeddings

        embeddings = OpenAIEmbeddings(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url or None,
            model=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
        )
        vector = await embeddings.aembed_query(question)
        if len(vector) != settings.embedding_dimensions:
            raise ValueError("嵌入向量维度不匹配")
        distance = Memory.embedding.cosine_distance(vector)
        result = await db.execute(
            select(Memory.content, distance.label("distance"))
            .where(Memory.session_id == session_id, Memory.embedding.is_not(None), distance <= 0.4)
            .order_by(distance)
            .limit(4)
        )
        return [item.content for item in result.all()], "语义检索已启用"
    except Exception:
        return [], "语义检索不可用；当前使用会话历史与摘要"


async def _save_user_memory(db: AsyncSession, session_id: UUID, content: str) -> None:
    """只把用户明确输入保存为记忆，避免把模型推测提升为事实。"""
    settings = get_settings()
    if not settings.embedding_model or settings.embedding_dimensions != 1536:
        return
    try:
        from langchain_openai import OpenAIEmbeddings

        model = OpenAIEmbeddings(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url or None,
            model=settings.embedding_model,
            dimensions=settings.embedding_dimensions,
        )
        embedding = await model.aembed_query(content)
        if len(embedding) != settings.embedding_dimensions:
            return
        db.add(
            Memory(
                session_id=session_id,
                content=content,
                kind="user_input",
                source_refs=[],
                embedding=embedding,
            )
        )
    except Exception:
        return


@router.get("/{session_id}/messages")
async def list_messages(session_id: UUID, db: AsyncSession = Depends(get_session)) -> list[dict]:
    if await db.get(ResearchSession, session_id) is None:
        raise HTTPException(status_code=404, detail="找不到这个研究会话")
    result = await db.execute(
        select(Message).where(Message.session_id == session_id).order_by(Message.created_at)
    )
    return [{"role": item.role, "content": item.content} for item in result.scalars().all()]


@router.get("/{session_id}/memories")
async def list_memories(session_id: UUID, db: AsyncSession = Depends(get_session)) -> list[dict]:
    if await db.get(ResearchSession, session_id) is None:
        raise HTTPException(status_code=404, detail="找不到这个研究会话")
    result = await db.execute(
        select(Memory).where(Memory.session_id == session_id).order_by(Memory.created_at.desc())
    )
    return [
        {
            "id": str(item.id),
            "content": item.content,
            "kind": item.kind,
            "source_refs": item.source_refs,
        }
        for item in result.scalars().all()
    ]


@router.post("/{session_id}/messages")
async def follow_up(
    session_id: UUID, request: FollowUpRequest, db: AsyncSession = Depends(get_session)
) -> dict:
    if await db.get(ResearchSession, session_id) is None:
        raise HTTPException(status_code=404, detail="找不到这个研究会话")
    question = request.content.strip()
    if not question:
        raise HTTPException(status_code=422, detail="追问内容不能为空")
    settings = get_settings()
    if not settings.openai_api_key or not settings.openai_model:
        raise HTTPException(status_code=503, detail="请先配置聊天模型的 API 密钥和模型名称")
    model = ChatOpenAI(
        api_key=settings.openai_api_key,
        base_url=settings.openai_base_url or None,
        model=settings.openai_model,
        temperature=0,
        timeout=90,
    )
    rows = await db.execute(
        select(Message).where(Message.session_id == session_id).order_by(Message.created_at)
    )
    all_messages = [WindowMessage(item.role, item.content) for item in rows.scalars().all()]
    older, recent = select_recent_messages(all_messages, token_budget=6000)
    summary = ""
    if older:
        summarized = await model.ainvoke(
            "压缩以下研究会话，保留用户目标、约束、事实来源编号和待验证问题。"
            "不得把推测改写为事实。\n" + build_context("", older, [])
        )
        summary = str(summarized.content)
        db.add(
            Summary(
                session_id=session_id, content=summary, covered_message_range={"count": len(older)}
            )
        )
    memories, memory_status = await _semantic_matches(db, session_id, question)
    context = build_context(summary, recent, memories)
    answer = await model.ainvoke(
        "你是产品研究助手，依据现有研究回答用户追问。事实应保留来源编号，"
        "信息不足时说明，不要编造。\n"
        f"{context}\n\n用户追问：{question}"
    )
    answer_text = str(answer.content)
    db.add(Message(session_id=session_id, role="user", content=question))
    db.add(Message(session_id=session_id, role="assistant", content=answer_text))
    await _save_user_memory(db, session_id, question)
    await db.commit()
    return {
        "answer": answer_text,
        "memory_status": memory_status,
    }
