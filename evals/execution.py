"""只在命令行进程中启动评测 Worker，复用线上任务逻辑和隔离的表、队列。"""

import asyncio
import signal
import time
from contextlib import asynccontextmanager
from uuid import uuid4

from arq import create_pool
from arq.worker import Worker
from langchain_core.callbacks import BaseCallbackHandler
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema

from backend.app.agents.schemas import Candidate
from backend.app.api.sessions import CreateSessionRequest, create_session
from backend.app.api.tasks import CreateTaskRequest, submit_task
from backend.app.domain.models import Base, Report, Task
from backend.app.orchestration.web_search import LiveSearch, discovery_query, match_revision
from backend.app.workers import research
from evals.metrics import AGENTS, grade
from evals.report import format_diagnostic


class NoFixture(Exception):
    pass


class Trace(BaseCallbackHandler):
    """一次任务独享，自动重试沿用同一份轨迹与检查点。"""

    run_inline = True

    def __init__(self, fixtures, mcp_url, price, case_id=None):
        self.case_id = case_id
        self.replay = fixtures is not None
        self.fixtures = fixtures
        self.mcp_url = mcp_url
        self.price = price
        self.checkpointer = InMemorySaver()
        self.calls = {}
        self.output_mode = {}
        self.errors = []
        self.diagnostics = []
        self.reviews = []
        self.revisions = []
        self.searches = {}
        self.live = None if self.replay else LiveSearch(self.fetch)
        self.stages = []
        self.current = None
        self.started = time.monotonic()

    def log(self, message):
        if self.case_id:
            print(f"[{self.case_id}] {message}", flush=True)

    def record_error(self, detail):
        self.stage("error")
        name = detail["exceptions"][0]
        self.errors.append(name)
        if name == "NoFixture":
            detail = {**detail, "operation": "search", "error_code": "missing_revision_fixture"}
        self.diagnostics.append(detail)
        self.log(format_diagnostic(detail))

    def stage(self, name):
        if self.current == name:
            return
        now = time.monotonic()
        if self.current in AGENTS:
            self.stages[-1]["seconds"] = round(now - self.started, 4)
        self.current = name
        self.started = now
        if name in AGENTS:
            self.stages.append({"agent": name})

    def observe(self, event, data):
        if event == "revise":
            self.revisions.append(data)
        elif event == "critique":
            self.reviews.append(data)
        elif event == "structured":
            self.output_mode = data
            if data["fallback_from"]:
                self.log(
                    f"{self.current} · 输出模式降级 · {data['fallback_from']} → {data['method']}"
                )

    async def fetch(self, query, *, max_results, **filters):
        return await research._search_with_mcp(
            query, self.mcp_url, max_results=max_results, **filters
        )

    async def search(self, state, ask, requests):
        key = "revision" if requests else "first"
        query = (
            discovery_query(state)
            if not requests
            else " ".join(f"{r.competitor} {r.question}" for r in requests)
        )
        cached = self.searches.get(key)
        if cached is not None and cached["query"] == query:
            self.log(f"重试复用本轮搜索资料 · {len(cached['results'])} 条")
            return cached["results"], cached["gaps"]
        started = time.monotonic()
        source = "读取固定资料" if self.replay else "联网搜索"
        self.log(f"{source}开始")
        gaps = []
        if self.live:
            results, gaps = await self.live.sources(state, ask, requests)
        elif self.fixtures.get("format") == 2:
            if requests:
                candidates = [
                    Candidate.model_validate(c) for c in self.fixtures.get("candidates", [])
                ]
                results, gaps = match_revision(
                    self.fixtures["revision"], requests, candidates=candidates
                )
            else:
                results = self.fixtures["research"]
        else:
            if key not in self.fixtures:
                raise NoFixture(key)
            results = self.fixtures[key]["results"]
        self.searches[key] = {"query": query, "results": results, "gaps": gaps}
        if gaps:
            self.log(f"证据缺口 {len(gaps)} 项，保留缺口继续研究")
        self.log(f"{source}完成 · {len(results)} 条 · {time.monotonic() - started:.1f}s")
        return results, gaps

    def on_chat_model_start(self, serialized, messages, *, run_id, **kwargs):
        self.log(f"{self.current} · 开始请求模型 · {self.output_mode.get('method', '—')}")
        self.calls[run_id] = {
            "agent": self.current,
            **self.output_mode,
            "input": None,
            "output": None,
            "cost": None,
        }

    def on_llm_end(self, response, *, run_id, **kwargs):
        message = response.generations[0][0].message
        usage = message.usage_metadata or (response.llm_output or {}).get("token_usage") or {}
        inp = usage.get("input_tokens", usage.get("prompt_tokens"))
        out = usage.get("output_tokens", usage.get("completion_tokens"))
        call = self.calls[run_id]
        call.update(input=inp, output=out)
        if self.price and inp is not None and out is not None:
            # 按单次请求的总输入选档，同一档单价用于本次全部输入和输出。
            rates = self.price
            for tier in self.price.get("tiers", []):
                if inp > tier["above_input_tokens"]:
                    rates = tier
            details = usage.get("input_token_details") or usage.get("prompt_tokens_details") or {}
            cached = details.get("cache_read", details.get("cached_tokens")) or 0
            if type(cached) is not int or not 0 <= cached <= inp:
                return
            call["cached_input"] = cached
            standard = rates["input_per_million"]
            call["cost"] = (
                (inp - cached) * standard
                + cached * rates.get("cached_input_per_million", standard)
                + out * rates["output_per_million"]
            ) / 1_000_000


@asynccontextmanager
async def environment():
    # 仅创建研究链路用到的表，不访问 public 中的业务记录和语义记忆。
    schema = "agentd_eval"
    engine = create_async_engine(
        research.settings.database_url,
        execution_options={"schema_translate_map": {None: schema}},
    )
    try:
        async with engine.begin() as conn:
            await conn.execute(CreateSchema(schema, if_not_exists=True))
            tables = [
                Base.metadata.tables[name]
                for name in ("sessions", "tasks", "messages", "sources", "task_events", "reports")
            ]
            await conn.run_sync(Base.metadata.create_all, tables=tables)
        pool = await create_pool(research.WorkerSettings.redis_settings)
        try:
            yield (
                async_sessionmaker(engine, expire_on_commit=False, info={"publish_events": False}),
                pool,
            )
        finally:
            await pool.aclose()
    finally:
        await engine.dispose()


async def execute(env, case, fixtures, mcp_url, price):
    sessions, pool = env
    trace = Trace(fixtures, mcp_url, price, case["id"])
    started = time.monotonic()
    queue = f"agentd:eval:{uuid4().hex}"
    result = {"id": case["id"], "idea": case["idea"], "report": None, "error": None}

    async def enqueue(task_id, job_id):
        job = await pool.enqueue_job(
            "run_research_task",
            str(task_id),
            _queue_name=queue,
            _job_id=job_id,
        )
        if job is None:
            raise RuntimeError("评测任务入队失败")

    worker = Worker(
        [research.run_research_task],
        queue_name=queue,
        redis_pool=pool,
        ctx={"evaluation": trace, "sessions": sessions},
        handle_signals=False,
        burst=True,
        max_jobs=1,
        poll_delay=0.1,
        keep_result=0,
        job_timeout=research.WorkerSettings.job_timeout,
        max_tries=research.WorkerSettings.max_tries,
    )
    try:
        async with sessions() as db:
            session = await create_session(CreateSessionRequest(title=case["id"]), db)
            task = await submit_task(session.id, CreateTaskRequest(**case), db, enqueue)
            result["task_id"] = str(task.id)
        if task.status == "pending":
            await worker.async_run()
        async with sessions() as db:
            final = await db.get(Task, task.id)
            report = await db.scalar(select(Report).where(Report.task_id == task.id))
            if final.status == "succeeded" and report:
                result["report"] = report.structured_content
            else:
                result["error"] = final.error_code or "worker_failed"
                if "NoFixture" in trace.errors:
                    result["error"] = "missing_revision_fixture"
                    result["fixture_error"] = True
    except asyncio.CancelledError:
        worker.handle_sig(signal.SIGINT)
        await asyncio.gather(*worker.tasks.values(), return_exceptions=True)
        raise
    except Exception as exc:
        result["error"] = type(exc).__name__
    finally:
        trace.stage("done")
        await pool.delete(worker.health_check_key, queue)
    result.update(
        seconds=round(time.monotonic() - started, 4),
        calls=list(trace.calls.values()),
        stages=trace.stages,
        reviews=trace.reviews,
        revisions=trace.revisions,
        searches=trace.searches,
        search_queries=trace.live.queries if trace.live else [],
        search_filters=trace.live.filters if trace.live else [],
        search_count=len(trace.live.queries) if trace.live else 0,
        errors=trace.errors,
        diagnostics=trace.diagnostics,
        retries=worker.jobs_retried,
    )
    return grade(result)
