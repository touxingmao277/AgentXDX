from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.application.retry import is_task_stale
from backend.app.domain.models import Session as ResearchSession
from backend.app.domain.models import Task
from backend.app.infrastructure.database import get_session

router = APIRouter(prefix="/api/sessions", tags=["sessions"])


class CreateSessionRequest(BaseModel):
    title: str = Field(default="新的研究", min_length=1, max_length=240)


class SessionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    title: str


class SessionListItem(SessionResponse):
    created_at: datetime


@router.post("", response_model=SessionResponse, status_code=status.HTTP_201_CREATED)
async def create_session(
    request: CreateSessionRequest, db: AsyncSession = Depends(get_session)
) -> ResearchSession:
    session = ResearchSession(title=request.title.strip() or "新的研究")
    db.add(session)
    await db.commit()
    await db.refresh(session)
    return session


@router.get("", response_model=list[SessionListItem])
async def list_sessions(db: AsyncSession = Depends(get_session)) -> list[ResearchSession]:
    result = await db.execute(select(ResearchSession).order_by(ResearchSession.created_at.desc()))
    return list(result.scalars().all())


@router.get("/{session_id}", response_model=SessionResponse)
async def get_session_by_id(
    session_id: UUID, db: AsyncSession = Depends(get_session)
) -> ResearchSession:
    result = await db.execute(select(ResearchSession).where(ResearchSession.id == session_id))
    session = result.scalar_one_or_none()
    if session is None:
        raise HTTPException(status_code=404, detail="找不到这个研究会话")
    return session


@router.get("/{session_id}/tasks")
async def list_session_tasks(
    session_id: UUID, db: AsyncSession = Depends(get_session)
) -> list[dict]:
    if await db.get(ResearchSession, session_id) is None:
        raise HTTPException(status_code=404, detail="找不到这个研究会话")
    result = await db.execute(
        select(Task).where(Task.session_id == session_id).order_by(Task.created_at.desc())
    )
    items = []
    for task in result.scalars().all():
        stale = task.status in {"pending", "running"} and is_task_stale(task.updated_at)
        items.append(
            {
                "id": str(task.id),
                "status": "failed" if stale else task.status,
                "stage": task.stage,
                "error": (
                    "任务超过 20 分钟没有进度，可能已中断；可以从失败步骤继续。"
                    if stale
                    else task.error
                ),
                "error_code": task.error_code,
                "input": task.input,
            }
        )
    return items


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(session_id: UUID, db: AsyncSession = Depends(get_session)) -> Response:
    result = await db.execute(
        select(ResearchSession).where(ResearchSession.id == session_id).with_for_update()
    )
    session = result.scalar_one_or_none()
    if session is None:
        raise HTTPException(status_code=404, detail="找不到这个研究会话")
    tasks = list(
        (await db.execute(select(Task).where(Task.session_id == session_id))).scalars().all()
    )
    if any(task.status in {"pending", "running"} for task in tasks):
        raise HTTPException(status_code=409, detail="会话中有正在进行的研究，请等待任务结束后删除")

    # LangGraph 检查点以任务 ID 为 thread_id，并非业务表的外键，需一同清理。
    thread_ids = [str(task.id) for task in tasks]
    if thread_ids:
        for table_name in ("checkpoint_writes", "checkpoint_blobs", "checkpoints"):
            exists = await db.scalar(text("SELECT to_regclass(:name)"), {"name": table_name})
            if exists:
                await db.execute(
                    text(f"DELETE FROM {table_name} WHERE thread_id = ANY(:thread_ids)"),
                    {"thread_ids": thread_ids},
                )
    await db.delete(session)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
