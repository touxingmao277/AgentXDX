"""通过本地 HTTP 替身验证 LangChain 实际绑定的请求与降级边界。"""

import json

import httpx
import httpx2
import openai
import pytest
from langchain_openai import ChatOpenAI
from pydantic import ValidationError

from backend.app.agents import structured
from backend.app.agents.schemas import Critique
from backend.app.agents.structured import invoke_structured
from backend.app.application.task_errors import ModelConfigurationError
from backend.app.config import Settings
from evals.research.execution import Trace
from evals.research.metrics import usage


def test_output_method_settings(monkeypatch):
    key = "OPENAI_STRUCTURED_OUTPUT_METHOD"
    monkeypatch.delenv(key, raising=False)
    assert Settings(_env_file=None).openai_structured_output_method == "auto"
    for mode in ["auto", "json_schema", "function_calling", "json_mode"]:
        monkeypatch.setenv(key, mode)
        assert Settings(_env_file=None).openai_structured_output_method == mode
    monkeypatch.setenv(key, "wrong")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


@pytest.fixture
def service(monkeypatch):
    calls = []
    errors = {}
    monkeypatch.setattr(structured, "_preferred", {})

    async def send(self, request, **kwargs):
        transport = httpx2 if isinstance(request, httpx2.Request) else httpx
        body = json.loads(request.content)
        mode = "function_calling" if "tools" in body else body["response_format"]["type"]
        calls.append(mode)
        assert "enable_thinking" not in body
        if mode in errors:
            status, error = errors[mode]
            return transport.Response(status, request=request, json={"error": error})
        content = '{"approved":true}'
        message = {"role": "assistant", "content": content}
        if mode == "function_calling":
            message["content"] = None
            message["tool_calls"] = [
                {
                    "id": "test",
                    "type": "function",
                    "function": {"name": "Critique", "arguments": content},
                }
            ]
        elif mode == "json_object":
            assert "JSON" in body["messages"][0]["content"]
        return transport.Response(
            200,
            request=request,
            json={
                "id": "offline",
                "object": "chat.completion",
                "model": body["model"],
                "created": 1,
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    return calls, errors


def chat(name="example", url="https://example.invalid/v1", **kwargs):
    return ChatOpenAI(api_key="fake", model=name, base_url=url, max_retries=0, **kwargs)


async def test_fallback_cache_is_scoped_and_manual_does_not_change_it(service):
    calls, errors = service
    errors["json_schema"] = (400, {"message": "This model does not support json_schema"})
    assert (await invoke_structured(chat(), Critique, "审核")).approved
    errors.clear()
    await invoke_structured(chat(), Critique, "审核", method="json_schema")
    await invoke_structured(chat(url="https://example.invalid/v1/"), Critique, "审核")
    await invoke_structured(chat(name="another"), Critique, "审核")
    await invoke_structured(chat(url="https://else.invalid/v1"), Critique, "审核")
    assert calls == [
        "json_schema",
        "function_calling",
        "json_schema",
        "function_calling",
        "json_schema",
        "json_schema",
    ]


async def test_full_fallback_trace_and_cache(service):
    calls, errors = service
    errors["json_schema"] = (400, {"code": "unsupported_value", "param": "response_format.type"})
    errors["function_calling"] = (422, {"message": "当前模型不支持工具调用"})
    trace = Trace({}, None, None)
    trace.stage("critique")
    for _ in range(2):
        result = await invoke_structured(
            chat(callbacks=[trace]), Critique, "审核", observe=trace.observe
        )
        assert result.approved
    assert calls == ["json_schema", "function_calling", "json_object", "json_object"]
    stats = usage(list(trace.calls.values()))
    assert stats["output_methods"] == {"json_schema": 1, "function_calling": 1, "json_mode": 2}
    assert stats["fallbacks"] == 2
    errors.clear()
    errors["json_object"] = (400, {"message": "json_object not supported"})
    await invoke_structured(chat(), Critique, "审核")
    assert calls[-2:] == ["json_object", "json_schema"]


@pytest.mark.parametrize(
    ("mode", "wire"),
    [
        ("json_schema", "json_schema"),
        ("function_calling", "function_calling"),
        ("json_mode", "json_object"),
    ],
)
async def test_fixed_method_never_falls_back(service, mode, wire):
    calls, errors = service
    feature = "tools" if wire == "function_calling" else "response_format"
    errors[wire] = (400, {"message": f"{feature} not supported"})
    with pytest.raises(openai.BadRequestError):
        await invoke_structured(chat(), Critique, "审核", method=mode)
    assert calls == [wire]


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (400, "Invalid JSON schema: unsupported json_schema keyword"),
        (400, "unsupported parameter: temperature"),
        (400, "bad request"),
        (401, "json_schema not supported"),
        (403, "json_schema not supported"),
        (408, "json_schema not supported"),
        (429, "json_schema not supported"),
        (503, "json_schema not supported"),
    ],
)
async def test_unrelated_errors_do_not_fall_back(service, status, message):
    calls, errors = service
    errors["json_schema"] = (status, {"message": message})
    with pytest.raises(openai.APIStatusError):
        await invoke_structured(chat(), Critique, "审核")
    assert calls == ["json_schema"]


async def test_nested_schema_error_does_not_disable_output_mode(service):
    calls, errors = service
    errors["json_schema"] = (
        400,
        {
            "param": "response_format.json_schema.schema",
            "message": "Unsupported json_schema keyword: pattern",
        },
    )
    with pytest.raises(openai.BadRequestError):
        await invoke_structured(chat(), Critique, "审核")
    assert calls == ["json_schema"]


async def test_exhaustion_does_not_cache_failed_attempts(service):
    calls, errors = service
    errors["json_schema"] = (400, {"code": "unsupported_response_format"})
    errors["function_calling"] = (400, {"message": "tools are not supported"})
    errors["json_object"] = (400, {"message": "response_format is not supported"})
    with pytest.raises(openai.BadRequestError):
        await invoke_structured(chat(), Critique, "审核")
    errors.clear()
    await invoke_structured(chat(), Critique, "审核")
    assert calls == ["json_schema", "function_calling", "json_object", "json_schema"]


async def test_fixed_schema_rejects_implicit_sdk_override(service):
    calls, _ = service
    with pytest.warns(UserWarning), pytest.raises(ModelConfigurationError):
        await invoke_structured(chat("gpt-4"), Critique, "审核", method="json_schema")
    assert not calls
