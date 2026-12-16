from io import BytesIO
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.application.export import to_docx, to_pdf
from backend.app.domain.models import Report, Task
from backend.app.infrastructure.database import get_session

router = APIRouter(prefix="/api/tasks", tags=["reports"])


@router.get("/{task_id}/report")
async def get_report(task_id: UUID, db: AsyncSession = Depends(get_session)) -> dict:
    report = await db.scalar(select(Report).where(Report.task_id == task_id))
    if report is None:
        task = await db.get(Task, task_id)
        if task is None:
            raise HTTPException(status_code=404, detail="找不到这个研究任务")
        raise HTTPException(status_code=409, detail="研究报告尚未生成")
    return {
        "task_id": str(task_id),
        "content": report.structured_content,
        "markdown": report.markdown,
    }


@router.get("/{task_id}/export")
async def export_report(
    task_id: UUID,
    format: str = Query(pattern="^(md|pdf|docx)$"),
    db: AsyncSession = Depends(get_session),
) -> Response:
    report = await db.scalar(select(Report).where(Report.task_id == task_id))
    if report is None:
        raise HTTPException(status_code=404, detail="研究报告尚未生成")
    if format == "md":
        return Response(
            content=report.markdown,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="research-{task_id}.md"'},
        )
    if format == "docx":
        content = to_docx(report.markdown)
        media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        suffix = "docx"
    else:
        content = to_pdf(report.markdown)
        media_type = "application/pdf"
        suffix = "pdf"
    return StreamingResponse(
        BytesIO(content),
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="research-{task_id}.{suffix}"'},
    )
