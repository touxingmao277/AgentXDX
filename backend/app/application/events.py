import json
import logging
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.domain.models import Task, TaskEvent
from backend.app.infrastructure.redis import redis_client

logger = logging.getLogger(__name__)


async def append_task_event(
    db: AsyncSession,
    task: Task,
    event_type: str,
    stage: str,
    message: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # 锁任务行后分配序号，确保同一任务并发发出的事件仍然严格递增。
    await db.execute(select(Task.id).where(Task.id == task.id).with_for_update())
    last_sequence = await db.scalar(
        select(func.coalesce(func.max(TaskEvent.sequence), 0)).where(TaskEvent.task_id == task.id)
    )
    sequence = int(last_sequence or 0) + 1
    payload = {"stage": stage, "message": message, **(extra or {})}
    event = TaskEvent(task_id=task.id, sequence=sequence, type=event_type, payload=payload)
    task.stage = stage
    db.add(event)
    await db.commit()
    envelope = {
        "task_id": str(task.id),
        "sequence": sequence,
        "type": event_type,
        "stage": stage,
        "message": message,
        "payload": payload,
    }
    # 先持久化再发布；发布失败时 WebSocket 重连可从 PostgreSQL 补取。
    try:
        await redis_client.publish(
            f"task:{task.id}:events", json.dumps(envelope, ensure_ascii=False)
        )
    except Exception:
        logger.exception("任务事件发布失败，可通过持久事件补取：task_id=%s", task.id)
    return envelope


async def update_task_status(task_id: UUID, status: str, error: str | None = None) -> None:
    from backend.app.infrastructure.database import SessionFactory

    async with SessionFactory() as db:
        task = await db.get(Task, task_id)
        if task is None:
            return
        task.status = status
        task.error = error
        await db.commit()
