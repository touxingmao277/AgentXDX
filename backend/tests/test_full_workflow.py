from contextlib import asynccontextmanager

import httpx
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from backend.app import infrastructure as database_module
from backend.app.agents.schemas import (
    Competitor,
    CompetitorAnalysis,
    Critique,
    Discovery,
    ProductProposal,
    ResearchFindings,
)
from backend.app.api import tasks as task_api
from backend.app.config import get_settings
from backend.app.main import app
from backend.app.workers import research as worker


class FakeModel:
    def with_structured_output(self, schema, *, method):
        competitor = Competitor(
            name="Sample Board",
            overview="Task board for small teams",
            target_users="Small teams",
            key_features=["Task board"],
            source_ids=["S1"],
        )
        values = {
            Discovery: Discovery(candidates=[]),
            ResearchFindings: ResearchFindings(competitors=[competitor]),
            CompetitorAnalysis: CompetitorAnalysis(market_patterns=["Boards organize work"]),
            ProductProposal: ProductProposal(
                target_user="Small teams",
                primary_scenario="Weekly planning",
                mvp_features=["Task board"],
            ),
            Critique: Critique(approved=True),
        }

        class Runnable:
            async def ainvoke(self, prompt):
                return values[schema]

        return Runnable()


async def test_full_research_flow_uses_fake_model_search_and_cleans_up(monkeypatch):
    # 本测试会由 pytest 为每个异步用例创建事件循环。禁用连接池，避免 PostgreSQL
    # 连接被下一个已关闭的事件循环复用（Windows asyncpg 特别容易暴露此问题）。
    test_engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    test_sessions = async_sessionmaker(test_engine, expire_on_commit=False)
    monkeypatch.setattr(database_module.database, "SessionFactory", test_sessions)
    monkeypatch.setattr(worker, "SessionFactory", test_sessions)

    class FakeQueue:
        async def enqueue_job(self, *args, **kwargs):
            return None

        async def aclose(self):
            return None

    async def create_pool(_settings):
        return FakeQueue()

    async def fake_search(_query, *, max_results):
        return [
            {
                "title": "Sample source",
                "url": "https://example.com/tasks",
                "snippet": "A sample task board.",
            }
        ]

    monkeypatch.setattr(task_api, "create_pool", create_pool)
    monkeypatch.setattr(worker, "ChatOpenAI", lambda **_kwargs: FakeModel())
    monkeypatch.setattr(worker, "_search_with_mcp", fake_search)

    class FakeSaver(InMemorySaver):
        @classmethod
        @asynccontextmanager
        async def from_conn_string(cls, _conn_string):
            yield cls()

        async def setup(self):
            return None

    monkeypatch.setattr(worker, "AsyncPostgresSaver", FakeSaver)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        session = await client.post("/api/sessions", json={"title": "Full workflow check"})
        assert session.status_code == 201
        session_id = session.json()["id"]
        task_id = None
        try:
            created = await client.post(
                f"/api/sessions/{session_id}/tasks",
                json={
                    "idea": "Task management for small teams",
                    "target_market": "Singapore",
                    "research_focus": "Focus on collaboration",
                },
            )
            assert created.status_code == 202
            task_id = created.json()["id"]
            await worker.run_research_task({"job_try": 1}, task_id)

            task = (await client.get(f"/api/tasks/{task_id}")).json()
            report = await client.get(f"/api/tasks/{task_id}/report")
            assert task["status"] == "succeeded"
            assert report.status_code == 200
            assert report.json()["content"]["research_focus"] == "Focus on collaboration"
            assert "Sample Board" in report.json()["markdown"]
            for output_format, header in (("md", b"# "), ("pdf", b"%PDF-"), ("docx", b"PK")):
                exported = await client.get(
                    f"/api/tasks/{task_id}/export",
                    params={"format": output_format},
                )
                assert exported.status_code == 200
                assert exported.content.startswith(header)

            second = await client.post(
                f"/api/sessions/{session_id}/tasks",
                json={
                    "idea": "Task management for small teams",
                    "target_market": "Japan",
                    "research_focus": "Focus on pricing",
                },
            )
            assert second.status_code == 202
            await worker.run_research_task({"job_try": 1}, second.json()["id"])
            versions = await client.get(f"/api/sessions/{session_id}/tasks")
            assert len(versions.json()) == 2
            second_report = await client.get(f"/api/tasks/{second.json()['id']}/report")
            assert second_report.json()["content"]["target_market"] == "Japan"
            assert second_report.json()["content"]["research_focus"] == "Focus on pricing"
        finally:
            assert (await client.delete(f"/api/sessions/{session_id}")).status_code == 204
            await test_engine.dispose()
