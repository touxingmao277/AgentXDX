from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from langchain_openai.chat_models.base import OpenAIConnectionError, OpenAITimeoutError

from backend.app.api import tasks as task_api
from backend.app.application.retry import RETRY_DELAYS, is_retryable_error, is_task_stale
from backend.app.application.task_errors import (
    StructuredOutputError,
    TavilySearchError,
    classify_task_error,
)


def test_langchain_request_errors_and_search_preserve_failure_source():
    request = httpx.Request("POST", "https://example.invalid")
    timeout = OpenAITimeoutError(request)
    connection = OpenAIConnectionError(request=request)
    for error, code in [(timeout, "task_timeout"), (connection, "model_connection")]:
        assert is_retryable_error(error)
        failure = classify_task_error(error, "research")
        assert (failure.code, failure.operation) == (code, "model_request")
    search = TavilySearchError()
    search.__cause__ = httpx.ReadTimeout("timeout")
    assert is_retryable_error(search)
    failure = classify_task_error(search, "research")
    assert (failure.code, failure.operation) == ("tavily_search", "search")
    assert not is_retryable_error(StructuredOutputError())


def test_temporary_network_and_service_errors_can_be_retried():
    assert is_retryable_error(TimeoutError("timeout"))
    assert is_retryable_error(ConnectionError("network unavailable"))
    assert is_retryable_error(SimpleNamespace(status_code=429))
    assert is_retryable_error(SimpleNamespace(response=SimpleNamespace(status_code=503)))


def test_configuration_errors_are_not_retried():
    assert not is_retryable_error(ValueError("invalid model name"))
    assert not is_retryable_error(SimpleNamespace(status_code=401))


def test_automatic_retries_are_limited_and_wait_longer_each_time():
    assert RETRY_DELAYS == (5, 20)


def test_task_is_interrupted_only_after_twenty_minutes_without_progress():
    now = datetime.now(UTC)
    assert not is_task_stale(now - timedelta(minutes=19), now)
    assert is_task_stale(now - timedelta(minutes=21), now)


async def test_manual_retry_requeues_failed_task_once_without_changing_its_id(monkeypatch):
    task_id = uuid4()
    task = SimpleNamespace(
        id=task_id,
        status="failed",
        stage="analysis",
        error="temporary timeout",
        input={"idea": "small team task app", "target_market": ""},
        updated_at=datetime.now(UTC),
    )

    class FakeDB:
        async def scalar(self, statement):
            return task

        async def commit(self):
            return None

    queue = AsyncMock()
    monkeypatch.setattr(
        "backend.app.infrastructure.redis.create_pool", AsyncMock(return_value=queue)
    )

    async def append_event(*args, **kwargs):
        return None

    monkeypatch.setattr(task_api, "append_task_event", append_event)

    response = await task_api.retry_task(task_id, FakeDB())

    assert response.id == task_id
    assert task.status == "pending"
    assert task.stage == "queued"
    assert task.error is None
    assert task.input["idea"] == "small team task app"
    queue.enqueue_job.assert_awaited_once_with(
        "run_research_task", str(task_id), _job_id=f"{task_id}:manual:1"
    )
    queue.aclose.assert_awaited_once()

    with pytest.raises(HTTPException) as error:
        await task_api.retry_task(task_id, FakeDB())
    assert error.value.status_code == 409


async def test_queue_closed_on_enqueue_error(monkeypatch):
    queue = AsyncMock()
    queue.enqueue_job.side_effect = ConnectionError("offline")
    monkeypatch.setattr(
        "backend.app.infrastructure.redis.create_pool", AsyncMock(return_value=queue)
    )

    with pytest.raises(ConnectionError):
        await task_api._enqueue(uuid4(), "job")
    queue.aclose.assert_awaited_once()
