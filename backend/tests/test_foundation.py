from uuid import UUID, uuid4

from fastapi.testclient import TestClient
from sqlalchemy.orm import configure_mappers

from backend.app.domain.models import Base
from backend.app.infrastructure.database import get_session
from backend.app.infrastructure.task_cache import RedisTaskStateCache
from backend.app.main import app


def test_health_endpoint_returns_service_status() -> None:
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "competitor-research-assistant"}


def test_initial_schema_contains_design_entities() -> None:
    expected = {
        "sessions",
        "messages",
        "tasks",
        "sources",
        "reports",
        "summaries",
        "memories",
        "task_events",
    }
    assert expected <= set(Base.metadata.tables)
    assert "embedding" in Base.metadata.tables["memories"].columns
    configure_mappers()


class FakeRedis:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}
        self.ttl: dict[str, int] = {}

    async def set(self, key: str, value: str, ex: int) -> None:
        self.values[key] = value
        self.ttl[key] = ex

    async def get(self, key: str) -> str | None:
        return self.values.get(key)


async def test_task_cache_round_trips_state_and_applies_expiration() -> None:
    redis = FakeRedis()
    cache = RedisTaskStateCache(redis, ttl_seconds=90)  # type: ignore[arg-type]
    await cache.save("task-123", {"status": "running", "stage": "research"})
    assert await cache.load("task-123") == {"status": "running", "stage": "research"}
    assert redis.ttl["task:task-123:state"] == 90


class FakeResult:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value

    def scalars(self):
        return self

    def all(self):
        return []


class FakeSessionStore:
    def __init__(self):
        self.rows = {}

    def add(self, item):
        item.id = uuid4()
        self.rows[item.id] = item

    async def refresh(self, item):
        return None

    async def execute(self, statement):
        session_id = next(iter(statement.compile().params.values()))
        return FakeResult(self.rows.get(UUID(str(session_id))))

    async def delete(self, item):
        del self.rows[item.id]

    async def commit(self):
        return None


def test_session_api_create_read_delete_example() -> None:
    fake_db = FakeSessionStore()

    async def override_db():
        yield fake_db

    app.dependency_overrides[get_session] = override_db
    try:
        with TestClient(app) as client:
            created = client.post("/api/sessions", json={"title": "小团队任务管理"})
            assert created.status_code == 201
            payload = created.json()
            session_id = payload["id"]
            assert payload["title"] == "小团队任务管理"

            read_back = client.get(f"/api/sessions/{session_id}")
            assert read_back.status_code == 200
            assert read_back.json() == payload

            removed = client.delete(f"/api/sessions/{session_id}")
            assert removed.status_code == 204
            assert client.get(f"/api/sessions/{session_id}").status_code == 404
    finally:
        app.dependency_overrides.clear()


def test_session_list_returns_titles_and_creation_times() -> None:
    from datetime import UTC, datetime

    class FakeRows:
        def scalars(self):
            return self

        def all(self):
            from backend.app.domain.models import Session

            return [
                Session(id=uuid4(), title="历史研究", created_at=datetime(2026, 1, 1, tzinfo=UTC))
            ]

    class FakeDatabase:
        async def execute(self, _statement):
            return FakeRows()

    async def override_db():
        yield FakeDatabase()

    app.dependency_overrides[get_session] = override_db
    try:
        with TestClient(app) as client:
            response = client.get("/api/sessions")
            assert response.status_code == 200
            assert response.json()[0]["title"] == "历史研究"
            assert response.json()[0]["created_at"].startswith("2026-01-01")
    finally:
        app.dependency_overrides.clear()


def test_task_event_replay_over_websocket(monkeypatch):
    import asyncio

    import asyncpg

    from backend.app.api import tasks
    from backend.app.config import get_settings

    class FakeQueue:
        async def enqueue_job(self, *args, **kwargs):
            return None

        async def aclose(self):
            pass

    async def fake_create_pool(*args, **kwargs):
        return FakeQueue()

    async def finish_task(task_id):
        # 本测试只验证事件回放，不应让真实 worker 消费任务或调用模型。
        url = get_settings().database_url.replace("postgresql+asyncpg://", "postgresql://", 1)
        connection = await asyncpg.connect(url)
        try:
            await connection.execute(
                "UPDATE tasks SET status = 'failed' WHERE id = $1", UUID(task_id)
            )
            await connection.execute(
                """
                INSERT INTO task_events (id, task_id, sequence, type, payload)
                VALUES ($1, $2, 2, 'task_retrying', $3::jsonb)
                ON CONFLICT (task_id, sequence) DO NOTHING
                """,
                uuid4(),
                UUID(task_id),
                '{"stage":"retry_wait","message":"自动重试"}',
            )
        finally:
            await connection.close()

    monkeypatch.setattr(tasks, "create_pool", fake_create_pool)
    with TestClient(app) as client:
        session = client.post("/api/sessions", json={"title": "WebSocket 事件验收"}).json()
        task_id = None
        try:
            task_response = client.post(
                f"/api/sessions/{session['id']}/tasks",
                json={"idea": "小团队任务看板"},
            )
            assert task_response.status_code == 202
            task_id = task_response.json()["id"]
            with client.websocket_connect(f"/api/tasks/{task_id}/events/ws") as websocket:
                event = websocket.receive_json()
            assert event["sequence"] == 1
            assert event["type"] == "task_created"
            asyncio.run(finish_task(task_id))
            with client.websocket_connect(f"/api/tasks/{task_id}/events/ws?after=1") as websocket:
                retry_event = websocket.receive_json()
            assert retry_event["sequence"] == 2
            assert retry_event["type"] == "task_retrying"
        finally:
            if task_id:
                asyncio.run(finish_task(task_id))
            assert client.delete(f"/api/sessions/{session['id']}").status_code == 204
