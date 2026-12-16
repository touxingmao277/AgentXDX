from datetime import datetime
from uuid import UUID, uuid4

from arq import create_pool
from arq.connections import RedisSettings
from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.application.events import append_task_event
from backend.app.config import get_settings
from backend.app.domain.models import Message, Task, TaskEvent
from backend.app.domain.models import Session as ResearchSession
from backend.app.infrastructure.database import SessionFactory, get_session
from backend.app.infrastructure.redis import redis_client

router = APIRouter(prefix="/api", tags=["tasks"])


class CreateTaskRequest(BaseModel):
    idea: str = Field(min_length=1, max_length=3000)
    target_market: str = Field(default="", max_length=120)


class TaskResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    session_id: UUID
    status: str
    stage: str
    error: str | None = None


class EventResponse(BaseModel):
    sequence: int
    type: str
    payload: dict
    created_at: datetime


@router.post(
    "/sessions/{session_id}/tasks",
    response_model=TaskResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_task(
    session_id: UUID,
    request: CreateTaskRequest,
    db: AsyncSession = Depends(get_session),
) -> Task:
    session = await db.scalar(
        select(ResearchSession).where(ResearchSession.id == session_id).with_for_update()
    )
    if session is None:
        raise HTTPException(status_code=404, detail="找不到这个研究会话")

    idea = request.idea.strip()
    if not idea:
        raise HTTPException(status_code=422, detail="产品想法不能为空")
    task = Task(
        id=uuid4(),
        session_id=session_id,
        status="pending",
        stage="queued",
        input={"idea": idea, "target_market": request.target_market.strip()},
    )
    db.add(task)
    db.add(Message(session_id=session_id, role="user", content=idea))
    db.add(
        TaskEvent(
            task_id=task.id,
            sequence=1,
            type="task_created",
            payload={"stage": "queued", "message": "研究任务已创建"},
        )
    )
    await db.commit()
    await db.refresh(task)
    try:
        queue = await create_pool(RedisSettings.from_dsn(get_settings().redis_url))
        try:
            await queue.enqueue_job("run_research_task", str(task.id), _job_id=str(task.id))
        finally:
            await queue.aclose()
    except Exception as exc:
        task.status = "failed"
        task.error = f"任务队列不可用：{str(exc)[:300]}"
        await db.commit()
        await append_task_event(
            db, task, "task_failed", "failed", "任务无法进入后台队列", {"error": task.error}
        )
    return task


@router.get("/tasks/{task_id}", response_model=TaskResponse)
async def get_task(task_id: UUID, db: AsyncSession = Depends(get_session)) -> Task:
    task = await db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="找不到这个研究任务")
    return task


@router.get("/tasks/{task_id}/events", response_model=list[EventResponse])
async def get_task_events(
    task_id: UUID,
    after: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_session),
) -> list[TaskEvent]:
    if await db.get(Task, task_id) is None:
        raise HTTPException(status_code=404, detail="找不到这个研究任务")
    result = await db.execute(
        select(TaskEvent)
        .where(TaskEvent.task_id == task_id, TaskEvent.sequence > after)
        .order_by(TaskEvent.sequence)
    )
    return list(result.scalars().all())


@router.websocket("/tasks/{task_id}/events/ws")
async def stream_task_events(websocket: WebSocket, task_id: UUID) -> None:
    await websocket.accept()
    pubsub = redis_client.pubsub()
    channel = f"task:{task_id}:events"
    await pubsub.subscribe(channel)
    last_sequence = 0
    try:
        async with SessionFactory() as db:
            task = await db.get(Task, task_id)
            if task is None:
                await websocket.send_json({"type": "error", "message": "找不到这个研究任务"})
                await websocket.close(code=4404)
                return
            result = await db.execute(
                select(TaskEvent).where(TaskEvent.task_id == task_id).order_by(TaskEvent.sequence)
            )
            for event in result.scalars().all():
                await websocket.send_json(
                    {"sequence": event.sequence, "type": event.type, "payload": event.payload}
                )
                last_sequence = event.sequence

        while True:
            item = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if item is None:
                continue
            import json

            envelope = json.loads(item["data"])
            sequence = int(envelope["sequence"])
            if sequence <= last_sequence:
                continue
            if sequence > last_sequence + 1:
                async with SessionFactory() as db:
                    missing = await db.execute(
                        select(TaskEvent)
                        .where(TaskEvent.task_id == task_id, TaskEvent.sequence > last_sequence)
                        .order_by(TaskEvent.sequence)
                    )
                    for event in missing.scalars().all():
                        await websocket.send_json(
                            {
                                "sequence": event.sequence,
                                "type": event.type,
                                "payload": event.payload,
                            }
                        )
                        last_sequence = event.sequence
            if sequence > last_sequence:
                await websocket.send_json(envelope)
                last_sequence = sequence
    except WebSocketDisconnect:
        pass
    finally:
        await pubsub.unsubscribe(channel)
        await pubsub.aclose()
