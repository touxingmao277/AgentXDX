import json
import logging
import time
from contextlib import asynccontextmanager
from uuid import UUID

from arq import Retry
from arq.connections import RedisSettings
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy import select

from backend.app.application.events import append_task_event
from backend.app.application.retry import RETRY_DELAYS, is_retryable_error
from backend.app.application.task_errors import (
    ModelConfigurationError,
    TaskCancelled,
    classify_task_error,
    http_status,
)
from backend.app.config import get_settings
from backend.app.domain.models import Message, Report, Source, Task
from backend.app.infrastructure.database import SessionFactory
from backend.app.knowledge.ingestion import index_document
from backend.app.knowledge.retrieval import retrieve
from backend.app.orchestration.graph import build_research_graph
from backend.app.orchestration.web_search import LiveSearch

settings = get_settings()
logger = logging.getLogger(__name__)


async def _search_with_mcp(
    query: str, url: str | None = None, *, max_results: int = 8, domain="", domain_mode="prefer"
) -> list[dict]:
    client = MultiServerMCPClient(
        {
            "research": {
                "transport": "streamable_http",
                "url": url or settings.mcp_server_url,
            }
        }
    )
    tools = await client.get_tools()
    search_tool = next(tool for tool in tools if tool.name == "search_web")
    params = {"query": query, "max_results": max_results}
    if domain:
        if "domain" in search_tool.args:
            params.update(domain=domain, domain_mode=domain_mode)
        elif domain_mode == "restrict":
            # 兼容尚未更新的本地 MCP 容器。
            params["query"] = f"site:{domain} {query}"
    result = await search_tool.ainvoke(params)
    if isinstance(result, dict):
        return result.get("results", [])
    if isinstance(result, list):
        for item in result:
            if isinstance(item, dict) and item.get("type") == "text":
                text = item.get("text", "")
                try:
                    return json.loads(text).get("results", [])
                except json.JSONDecodeError:
                    raise RuntimeError(f"MCP 搜索失败：{text[:300]}") from None
    raise RuntimeError("MCP 搜索返回了无法识别的结果")


@asynccontextmanager
async def _checkpoint_store(evaluation):
    # 评测在自己的进程中执行，检查点仅供同一题自动重试，绝不写入用户检查点。
    if evaluation is not None:
        yield evaluation.checkpointer
        return
    url = settings.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
    async with AsyncPostgresSaver.from_conn_string(url) as saver:
        await saver.setup()
        yield saver


def research_model(evaluation=None):
    if not settings.openai_api_key or not settings.openai_model:
        raise ModelConfigurationError("请配置聊天模型密钥和模型名称")
    return ChatOpenAI(
        api_key=settings.openai_api_key,
        base_url=settings.openai_base_url or None,
        model=settings.openai_model,
        temperature=0,
        timeout=90,
        max_retries=0,
        **({"callbacks": [evaluation]} if evaluation else {}),
    )


async def run_research_task(ctx: dict, task_id: str) -> None:
    evaluation = ctx.get("evaluation")
    sessions = ctx.get("sessions", SessionFactory)
    task_uuid = UUID(task_id)
    job_try = ctx.get("job_try", 1)
    started_at = time.monotonic()
    stage_started_at = started_at
    current_stage = "config"
    async with sessions() as db:
        task = await db.scalar(select(Task).where(Task.id == task_uuid).with_for_update())
        if task is None or task.status in {"succeeded", "cancelled"}:
            return
        session_id = task.session_id
        task_input = dict(task.input)
        current_stage = task.stage
        task.status = "running"
        await db.commit()
        await append_task_event(db, task, "task_started", "research", "研究任务开始")

    async def progress(stage: str, message: str) -> None:
        nonlocal current_stage, stage_started_at
        if stage != current_stage:
            logger.info(
                "研究步骤完成 task_id=%s session_id=%s stage=%s elapsed_ms=%d",
                task_uuid,
                session_id,
                current_stage,
                int((time.monotonic() - stage_started_at) * 1000),
            )
            stage_started_at = time.monotonic()
        current_stage = stage
        if evaluation is not None:
            evaluation.stage(stage)
        logger.info(
            "研究步骤推进 task_id=%s session_id=%s stage=%s message=%s",
            task_uuid,
            session_id,
            stage,
            message[:160],
        )
        if await check_cancelled():
            raise TaskCancelled("研究任务已取消")
        async with sessions() as event_db:
            event_task = await event_db.get(Task, task_uuid)
            if event_task is not None:
                await append_task_event(event_db, event_task, "stage_started", stage, message)

    async def check_cancelled() -> bool:
        async with sessions() as check_db:
            current = await check_db.get(Task, task_uuid)
            return current is None or current.status == "cancelled"

    try:
        model = research_model(evaluation)

        async def search_documents(query):
            async with sessions() as db:
                return await retrieve(db, session_id, task_input["document_ids"], query)

        async with _checkpoint_store(evaluation) as checkpointer:
            graph = build_research_graph(
                model,
                evaluation.search if evaluation else LiveSearch(_search_with_mcp).sources,
                progress,
                checkpointer=checkpointer,
                check_cancelled=check_cancelled,
                observe=evaluation.observe if evaluation else None,
                output_method=settings.openai_structured_output_method,
                source_mode=task_input.get("source_mode", "web"),
                search_documents=search_documents,
                replay=bool(evaluation and evaluation.replay),
            )
            graph_config = {"configurable": {"thread_id": task_id}}
            checkpoint = await checkpointer.aget_tuple(graph_config)
            result = await graph.ainvoke(
                None
                if checkpoint
                else {
                    "task_id": task_id,
                    "idea": task_input["idea"],
                    "target_market": task_input.get("target_market", ""),
                    "research_focus": task_input.get("research_focus", ""),
                    "retry_count": 0,
                },
                config=graph_config,
            )
        async with sessions() as db:
            task = await db.scalar(select(Task).where(Task.id == task_uuid).with_for_update())
            if task is None or task.status == "cancelled":
                return
            for source in result.get("sources", []):
                db.add(
                    Source(
                        task_id=task_uuid,
                        title=source["title"],
                        url=source["url"],
                        snippet=source.get("snippet", ""),
                        metadata_json={
                            k: v for k, v in source.items() if k not in {"title", "url", "snippet"}
                        },
                    )
                )
            existing_report = await db.scalar(select(Report).where(Report.task_id == task_uuid))
            if existing_report is None:
                db.add(
                    Report(
                        task_id=task_uuid,
                        structured_content=result["report"],
                        markdown=result["markdown"],
                    )
                )
                db.add(
                    Message(
                        session_id=task.session_id, role="assistant", content=result["markdown"]
                    )
                )
            task.status = "succeeded"
            task.error = None
            task.error_code = None
            await db.commit()
            await append_task_event(db, task, "task_completed", "completed", "研究报告已生成")
            logger.info(
                "研究任务完成 task_id=%s session_id=%s elapsed_ms=%d",
                task_uuid,
                session_id,
                int((time.monotonic() - started_at) * 1000),
            )
    except Exception as exc:
        if isinstance(exc, TaskCancelled):
            async with sessions() as db:
                task = await db.get(Task, task_uuid)
                if task is not None and task.status != "cancelled":
                    task.status = "cancelled"
                    await db.commit()
                    await append_task_event(
                        db, task, "task_cancelled", "cancelled", "研究任务已取消"
                    )
            logger.info(
                "研究任务取消 task_id=%s session_id=%s stage=%s elapsed_ms=%d",
                task_uuid,
                session_id,
                current_stage,
                int((time.monotonic() - started_at) * 1000),
            )
            return

        failure = classify_task_error(exc, current_stage)
        retry = is_retryable_error(exc) and job_try <= len(RETRY_DELAYS)
        delay = RETRY_DELAYS[job_try - 1] if retry else None
        # 只记录异常类型，避免把模型响应、提示词或带凭据的 URL 写入日志。
        cause = exc
        chain = []
        status = None
        while cause is not None and len(chain) < 6:
            chain.append(type(cause).__name__)
            status = status or http_status(cause)
            cause = cause.__cause__
        detail = {
            "failed_stage": current_stage,
            "operation": failure.operation,
            "error_code": failure.code,
            "exceptions": chain,
            "http_status": status,
            "attempt": job_try,
            "delay_seconds": delay,
        }
        if evaluation:
            evaluation.record_error(detail)
        else:
            logger.log(
                logging.WARNING if retry else logging.ERROR,
                "研究任务异常 task_id=%s session_id=%s detail=%s",
                task_uuid,
                session_id,
                detail,
                exc_info=failure.code == "unknown_error",
            )
        async with sessions() as db:
            task = await db.get(Task, task_uuid)
            if task is not None and task.status != "cancelled":
                task.status = "pending" if retry else "failed"
                task.error = failure.message
                task.error_code = failure.code
                await db.commit()
                await append_task_event(
                    db,
                    task,
                    "task_retrying" if retry else "task_failed",
                    "retry_wait" if retry else "failed",
                    (
                        f"遇到暂时故障，{delay} 秒后自动重试"
                        f"（第 {job_try} 次，共 {len(RETRY_DELAYS)} 次）"
                    )
                    if retry
                    else "研究任务失败",
                    {"error": failure.message, **detail},
                )
        if retry and not await check_cancelled():
            raise Retry(defer=delay)


class WorkerSettings:
    functions = [run_research_task, index_document]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    max_jobs = 4
    max_tries = len(RETRY_DELAYS) + 1
    job_timeout = 900
