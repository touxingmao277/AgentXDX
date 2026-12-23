"""会话资料管理。"""

import hashlib
from datetime import datetime
from typing import Literal
from uuid import UUID

from arq import create_pool
from arq.connections import RedisSettings
from fastapi import APIRouter, Depends, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, computed_field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.application.retry import is_task_stale
from backend.app.config import get_settings
from backend.app.domain.models import Document, Session, Task
from backend.app.infrastructure.database import get_session
from backend.app.knowledge.parser import MAX_BYTES, InvalidDocument, validate

router = APIRouter(prefix="/api/sessions/{session_id}/documents", tags=["documents"])


class Scope(BaseModel):
    source_mode: Literal["web", "documents", "combined"] = "web"
    document_ids: list[UUID] | None = None

    async def resolve(self, db, session_id):
        if self.source_mode == "web":
            return {}
        stmt = select(Document.id).where(
            Document.session_id == session_id, Document.status == "ready"
        )
        if self.document_ids is not None:
            stmt = stmt.where(Document.id.in_(self.document_ids))
        ids = list(await db.scalars(stmt.order_by(Document.id)))
        if not ids or (self.document_ids is not None and set(ids) != set(self.document_ids)):
            raise HTTPException(409, "请重新选择本会话已就绪的资料，原资料可能已被删除")
        return {"source_mode": self.source_mode, "document_ids": list(map(str, ids))}


class DocumentInfo(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    title: str
    status: str
    error: str | None
    chunk_count: int
    updated_at: datetime

    @computed_field
    @property
    def retryable(self) -> bool:
        return self.status == "failed" or (
            self.status != "ready" and is_task_stale(self.updated_at)
        )


async def _enqueue(db, doc):
    await db.commit()
    try:
        queue = await create_pool(RedisSettings.from_dsn(get_settings().redis_url))
        try:
            await queue.enqueue_job("index_document", str(doc.id))
        finally:
            await queue.aclose()
    except Exception:
        doc.status = "failed"
        doc.error = "资料未能加入处理队列，请检查 Redis 后重试"
        await db.commit()
    await db.refresh(doc)
    return doc


@router.post("", response_model=DocumentInfo, status_code=202)
async def upload(session_id: UUID, file: UploadFile, db: AsyncSession = Depends(get_session)):
    title = (file.filename or "").replace("\\", "/").split("/")[-1].strip()
    raw = await file.read(MAX_BYTES + 1)
    try:
        validate(title, raw)
    except InvalidDocument as exc:
        raise HTTPException(422, str(exc)) from exc
    if not await db.get(Session, session_id, with_for_update=True):
        raise HTTPException(404, "会话不存在")
    digest = hashlib.sha256(raw).hexdigest()
    if await db.scalar(
        select(Document.id).where(
            Document.session_id == session_id, Document.content_hash == digest
        )
    ):
        raise HTTPException(409, "本会话已有相同内容的资料")
    doc = Document(session_id=session_id, title=title, raw=raw, content_hash=digest)
    db.add(doc)
    return await _enqueue(db, doc)


@router.get("", response_model=list[DocumentInfo])
async def documents(session_id: UUID, db: AsyncSession = Depends(get_session)):
    if not await db.get(Session, session_id):
        raise HTTPException(404, "会话不存在")
    return list(
        await db.scalars(
            select(Document).where(Document.session_id == session_id).order_by(Document.created_at)
        )
    )


async def _locked(db, session_id, document_id):
    doc = await db.scalar(
        select(Document)
        .where(Document.id == document_id, Document.session_id == session_id)
        .with_for_update()
    )
    if not doc:
        raise HTTPException(404, "本会话没有这份资料")
    return doc


@router.post("/{document_id}/retry", response_model=DocumentInfo, status_code=202)
async def retry(session_id: UUID, document_id: UUID, db: AsyncSession = Depends(get_session)):
    doc = await _locked(db, session_id, document_id)
    if not DocumentInfo.model_validate(doc).retryable:
        raise HTTPException(409, "只能重新处理失败或中断的资料")
    doc.status = "queued"
    doc.error = None
    return await _enqueue(db, doc)


@router.delete("/{document_id}", status_code=204)
async def remove(session_id: UUID, document_id: UUID, db: AsyncSession = Depends(get_session)):
    await db.get(Session, session_id, with_for_update=True)
    doc = await _locked(db, session_id, document_id)
    active = await db.scalars(
        select(Task.input).where(
            Task.session_id == session_id, Task.status.in_(["pending", "running"])
        )
    )
    if any(str(document_id) in item.get("document_ids", []) for item in active):
        raise HTTPException(409, "研究正在使用这份资料，请先取消或等待研究完成")
    await db.delete(doc)
    await db.commit()
