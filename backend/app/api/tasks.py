import json
from datetime import datetime
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.api.documents import Scope
from backend.app.api.sessions import require_session
from backend.app.application.events import append_task_event
from backend.app.application.retry import is_task_stale
from backend.app.application.task_errors import classify_task_error
from backend.app.domain.models import Message, Task, TaskEvent
from backend.app.infrastructure.database import SessionFactory, get_session
from backend.app.infrastructure.redis import enqueue_job, redis_client

router = APIRouter(prefix="/api", tags=["tasks"])


async def _enqueue(task_id: UUID, job_id: str) -> None:
    await enqueue_job("run_research_task", task_id, _job_id=job_id)


async def _record_queue_failure(db: AsyncSession, task: Task, error: Exception) -> None:
    failure = classify_task_error(error, "queue")
    task.status = "failed"
    task.error = failure.message
    task.error_code = failure.code
    await db.commit()
    await append_task_event(
        db,
        task,
        "task_failed",
        "failed",
        task.error,
        {"error": task.error, "error_code": task.error_code},
    )


class CreateTaskRequest(Scope):
    idea: str = Field(min_length=1, max_length=3000)
    target_market: str = Field(default="", max_length=120)
    research_focus: str = Field(default="", max_length=1000)


class TaskResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    session_id: UUID
    status: str
    stage: str
    error: str | None = None
    error_code: str | None = None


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
    return await submit_task(session_id, request, db, _enqueue)


async def submit_task(
    session_id: UUID, request: CreateTaskRequest, db: AsyncSession, enqueue
) -> Task:
    """接口与评测共用相同的任务创建逻辑，队列由调用方指定。"""
    await require_session(db, session_id, lock=True)

    idea = request.idea.strip()
    if not idea:
        raise HTTPException(status_code=422, detail="产品想法不能为空")
    task = Task(
        id=uuid4(),
        session_id=session_id,
        status="pending",
        stage="queued",
        input={
            "idea": idea,
            **await request.resolve(db, session_id),
            "target_market": request.target_market.strip(),
            "research_focus": request.research_focus.strip(),
        },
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
        await enqueue(task.id, str(task.id))
    except Exception as exc:
        await _record_queue_failure(db, task, exc)
    return task


@router.get("/tasks/{task_id}", response_model=TaskResponse)
async def get_task(task_id: UUID, db: AsyncSession = Depends(get_session)) -> Task:
    task = await db.get(Task, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="找不到这个研究任务")
    return task


async def _lock_task(db: AsyncSession, task_id: UUID) -> Task:
    task = await db.scalar(select(Task).where(Task.id == task_id).with_for_update())
    if task is None:
        raise HTTPException(status_code=404, detail="找不到这个研究任务")
    return task


@router.post("/tasks/{task_id}/cancel", response_model=TaskResponse)
async def cancel_task(task_id: UUID, db: AsyncSession = Depends(get_session)) -> Task:
    task = await _lock_task(db, task_id)
    if task.status not in {"pending", "running"}:
        raise HTTPException(status_code=409, detail="只有等待中或执行中的任务可以取消")
    task.status = "cancelled"
    task.error = None
    task.error_code = None
    await db.commit()
    await append_task_event(db, task, "task_cancelled", "cancelled", "研究任务已取消")
    return task


@router.post("/tasks/{task_id}/retry", response_model=TaskResponse, status_code=202)
async def retry_task(task_id: UUID, db: AsyncSession = Depends(get_session)) -> Task:
    task = await _lock_task(db, task_id)
    stale = task.status in {"pending", "running"} and is_task_stale(task.updated_at)
    if task.status != "failed" and not stale:
        raise HTTPException(status_code=409, detail="只有失败的任务可以重新尝试")

    task_input = dict(task.input)
    if task_input.get("document_ids"):
        await require_session(db, task.session_id, lock=True)
        await Scope.model_validate(task_input).resolve(db, task.session_id)
    attempt = int(task_input.get("manual_retry_count", 0)) + 1
    task_input["manual_retry_count"] = attempt
    task.input = task_input
    task.status = "pending"
    task.stage = "queued"
    task.error = None
    task.error_code = None
    await db.commit()
    await append_task_event(db, task, "task_retry_scheduled", "queued", "已安排从失败步骤继续重试")

    try:
        await _enqueue(task.id, f"{task.id}:manual:{attempt}")
    except Exception as exc:
        await _record_queue_failure(db, task, exc)
        raise HTTPException(status_code=503, detail=task.error) from exc
    return task


@router.get("/tasks/{task_id}/events", response_model=list[EventResponse])
async def get_task_events(
    task_id: UUID,
    after: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_session),
) -> list[TaskEvent]:
    await get_task(task_id, db)
    return await _events_after(db, task_id, after)


async def _events_after(db: AsyncSession, task_id: UUID, after: int) -> list[TaskEvent]:
    result = await db.execute(
        select(TaskEvent)
        .where(TaskEvent.task_id == task_id, TaskEvent.sequence > after)
        .order_by(TaskEvent.sequence)
    )
    return list(result.scalars().all())


async def _replay_events(websocket: WebSocket, db: AsyncSession, task_id: UUID, after: int) -> int:
    for event in await _events_after(db, task_id, after):
        await websocket.send_json(
            {"sequence": event.sequence, "type": event.type, "payload": event.payload}
        )
        after = event.sequence
    return after


@router.websocket("/tasks/{task_id}/events/ws")
async def stream_task_events(
    websocket: WebSocket, task_id: UUID, after: int = Query(default=0, ge=0)
) -> None:
    await websocket.accept()
    pubsub = redis_client.pubsub()
    channel = f"task:{task_id}:events"
    await pubsub.subscribe(channel)
    try:
        async with SessionFactory() as db:
            task = await db.get(Task, task_id)
            if task is None:
                await websocket.send_json({"type": "error", "message": "找不到这个研究任务"})
                await websocket.close(code=4404)
                return
            last_sequence = await _replay_events(websocket, db, task_id, after)

        while True:
            item = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if item is None:
                continue
            envelope = json.loads(item["data"])
            sequence = int(envelope["sequence"])
            if sequence <= last_sequence:
                continue
            if sequence > last_sequence + 1:
                async with SessionFactory() as db:
                    last_sequence = await _replay_events(websocket, db, task_id, last_sequence)
            if sequence > last_sequence:
                await websocket.send_json(envelope)
                last_sequence = sequence
    except WebSocketDisconnect:
        pass
    finally:
        await pubsub.unsubscribe(channel)
        await pubsub.aclose()
