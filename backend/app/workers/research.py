from uuid import UUID

from arq.connections import RedisSettings
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

from backend.app.application.events import append_task_event
from backend.app.config import get_settings
from backend.app.domain.models import Message, Report, Source, Task
from backend.app.infrastructure.database import SessionFactory
from backend.app.orchestration.graph import build_research_graph

settings = get_settings()


async def _search_with_mcp(query: str) -> list[dict]:
    import json

    client = MultiServerMCPClient(
        {
            "research": {
                "transport": "streamable_http",
                "url": settings.mcp_server_url,
            }
        }
    )
    tools = await client.get_tools()
    search_tool = next(tool for tool in tools if tool.name == "search_web")
    result = await search_tool.ainvoke({"query": query, "max_results": 8})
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


async def run_research_task(ctx: dict, task_id: str) -> None:
    task_uuid = UUID(task_id)
    async with SessionFactory() as db:
        task = await db.get(Task, task_uuid)
        if task is None:
            return
        task.status = "running"
        await db.commit()
        await append_task_event(db, task, "task_started", "research", "研究任务开始")

    async def progress(stage: str, message: str) -> None:
        async with SessionFactory() as event_db:
            event_task = await event_db.get(Task, task_uuid)
            if event_task is not None:
                await append_task_event(event_db, event_task, "stage_started", stage, message)

    try:
        if not settings.openai_api_key or not settings.openai_model:
            raise RuntimeError("请在 .env 中配置 OPENAI_API_KEY 和 OPENAI_MODEL")
        model = ChatOpenAI(
            api_key=settings.openai_api_key,
            base_url=settings.openai_base_url or None,
            model=settings.openai_model,
            temperature=0,
            timeout=90,
        )
        checkpoint_url = settings.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
        async with AsyncPostgresSaver.from_conn_string(checkpoint_url) as checkpointer:
            await checkpointer.setup()
            graph = build_research_graph(
                model, _search_with_mcp, progress, checkpointer=checkpointer
            )
            async with SessionFactory() as db:
                task = await db.get(Task, task_uuid)
                if task is None:
                    return
                task_input = dict(task.input)
            result = await graph.ainvoke(
                {
                    "task_id": task_id,
                    "idea": task_input["idea"],
                    "target_market": task_input.get("target_market", ""),
                    "retry_count": 0,
                    "retry_limit": 1,
                },
                config={"configurable": {"thread_id": task_id}},
            )
        async with SessionFactory() as db:
            task = await db.get(Task, task_uuid)
            if task is None:
                return
            for source in result.get("sources", []):
                db.add(
                    Source(
                        task_id=task_uuid,
                        title=source["title"],
                        url=source["url"],
                        snippet=source.get("snippet", ""),
                    )
                )
            db.add(
                Report(
                    task_id=task_uuid,
                    structured_content=result["report"],
                    markdown=result["markdown"],
                )
            )
            db.add(
                Message(session_id=task.session_id, role="assistant", content=result["markdown"])
            )
            task.status = "succeeded"
            await db.commit()
            await append_task_event(db, task, "task_completed", "completed", "研究报告已生成")
    except Exception as exc:
        safe_error = str(exc)[:500]
        async with SessionFactory() as db:
            task = await db.get(Task, task_uuid)
            if task is not None:
                task.status = "failed"
                task.error = safe_error
                await db.commit()
                await append_task_event(
                    db, task, "task_failed", "failed", "研究任务失败", {"error": safe_error}
                )


class WorkerSettings:
    functions = [run_research_task]
    redis_settings = RedisSettings.from_dsn(settings.redis_url)
    max_jobs = 4
    job_timeout = 900
