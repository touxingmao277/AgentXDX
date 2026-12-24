from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from fastapi import HTTPException, WebSocketDisconnect

from backend.app.api import system as system_api
from backend.app.api import tasks as task_api
from backend.app.application.task_errors import classify_task_error


@pytest.mark.parametrize(
    ("error", "stage", "code"),
    [
        (ValueError("invalid model"), "config", "model_configuration"),
        (SimpleNamespace(status_code=401), "analysis", "model_configuration"),
        (TimeoutError("timeout"), "research", "task_timeout"),
        (RuntimeError("search failed"), "search", "tavily_search"),
        (RuntimeError("database unavailable"), "database", "database_unavailable"),
        (RuntimeError("redis unavailable"), "queue", "redis_unavailable"),
        (RuntimeError("unexpected"), "product", "unknown_error"),
    ],
)
def test_task_errors_are_mapped_to_clear_categories(error, stage, code):
    assert classify_task_error(error, stage).code == code


async def test_cancel_marks_running_task_and_publishes_cancelled_event(monkeypatch):
    task = SimpleNamespace(
        id=uuid4(), status="running", stage="analysis", updated_at=datetime.now(UTC)
    )
    emitted = []

    class FakeDB:
        async def scalar(self, statement):
            return task

        async def commit(self):
            return None

    async def append_event(*args, **kwargs):
        emitted.append(args)

    monkeypatch.setattr(task_api, "append_task_event", append_event)

    response = await task_api.cancel_task(task.id, FakeDB())

    assert response.status == "cancelled"
    assert task.status == "cancelled"
    assert emitted[0][2] == "task_cancelled"


async def test_cancel_rejects_finished_task():
    task = SimpleNamespace(id=uuid4(), status="succeeded", stage="completed")

    class FakeDB:
        async def scalar(self, statement):
            return task

    with pytest.raises(HTTPException) as error:
        await task_api.cancel_task(task.id, FakeDB())
    assert error.value.status_code == 409


def test_system_status_only_reports_configuration_and_dependency_health(monkeypatch):
    async def healthy():
        return True

    monkeypatch.setattr(system_api, "database_healthy", healthy)
    monkeypatch.setattr(system_api, "redis_healthy", healthy)
    monkeypatch.setattr(
        system_api,
        "get_settings",
        lambda: SimpleNamespace(
            openai_api_key="secret",
            openai_model="model-name",
            tavily_api_key="secret",
            embedding_model="embedding-model",
            embedding_base_url="https://embedding.example/v1",
            embedding_api_key="embedding-secret",
            embedding_dimensions=1024,
            rerank_enabled=True,
            rerank_model="rerank",
            rerank_url="https://rerank.example/v1/rerank",
            rerank_api_key="rerank-secret",
        ),
    )

    from fastapi.testclient import TestClient

    from backend.app.main import app

    with TestClient(app) as client:
        result = client.get("/api/system/status")

    assert result.status_code == 200
    assert result.json() == {
        "chat_model": {"configured": True},
        "tavily": {"configured": True},
        "embedding_model": {"configured": True},
        "rerank_model": {"configured": True, "enabled": True},
        "postgres": {"healthy": True},
        "redis": {"healthy": True},
    }
    assert "secret" not in result.text


async def test_stream_replays_gap_once_and_ignores_old_notifications(monkeypatch):
    # 订阅前已有第 1 条，收到第 3 条通知时数据库已有第 2、3 条。
    socket = AsyncMock()
    db = AsyncMock()
    db.get.return_value = object()

    def events(*numbers):
        result = MagicMock()
        result.scalars.return_value.all.return_value = [
            SimpleNamespace(sequence=n, type="progress", payload={}) for n in numbers
        ]
        return result

    db.execute.side_effect = [events(1), events(2, 3)]
    factory = MagicMock()
    factory.return_value.__aenter__.return_value = db
    monkeypatch.setattr(task_api, "SessionFactory", factory)
    channel = AsyncMock()
    channel.get_message.side_effect = [
        {"data": '{"sequence": 3}'},
        {"data": '{"sequence": 2}'},
        {"data": '{"sequence": 4}'},
        WebSocketDisconnect(),
    ]
    monkeypatch.setattr(task_api.redis_client, "pubsub", lambda: channel)
    await task_api.stream_task_events(socket, uuid4(), after=0)
    assert [call.args[0]["sequence"] for call in socket.send_json.await_args_list] == [1, 2, 3, 4]
    channel.aclose.assert_awaited_once()
