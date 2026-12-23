"""按模型服务选择结构化输出方式，统一保留本地 Pydantic 校验。"""

import json
import re
from collections.abc import Callable
from typing import TypeVar
from urllib.parse import urlsplit

from langchain_core.exceptions import OutputParserException
from openai import LengthFinishReasonError
from pydantic import BaseModel, ValidationError

from backend.app.application.task_errors import (
    ModelConfigurationError,
    StructuredOutputError,
    http_status,
)
from backend.app.config import StructuredOutputMethod

Result = TypeVar("Result", bound=BaseModel)
_METHODS = ("json_schema", "function_calling", "json_mode")
# 仅进程内复用。不同服务可能提供同名模型，不共享结果。
_preferred: dict[tuple[str, str], str] = {}

_FEATURES = {
    "json_schema": ("json_schema", "json schema", "response_format", "structured outputs"),
    "function_calling": (
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "function calling",
        "function_calling",
        "tool calling",
        "tool calls",
        "工具调用",
        "函数调用",
    ),
    "json_mode": ("json_object", "json mode", "response_format"),
}


def _dashscope_plus(url: str, name: str) -> bool:
    return name == "qwen-plus" and urlsplit(url).hostname in {
        "dashscope.aliyuncs.com",
        "dashscope-intl.aliyuncs.com",
        "dashscope-us.aliyuncs.com",
    }


def _unsupported(error: Exception, method: str) -> bool:
    """只接受明确指向当前能力的参数错误，不把普通 400 或 Schema 写错当成不兼容。"""
    if http_status(error) not in {400, 422}:
        return False
    body = getattr(error, "body", None)
    if isinstance(body, dict):
        body = body.get("error", body)
    fields = body if isinstance(body, dict) else {}
    code = str(fields.get("code") or getattr(error, "code", None) or "").lower()
    param = str(fields.get("param") or getattr(error, "param", None) or "").lower()
    message = str(fields.get("message") or getattr(error, "message", error)).lower()
    message = re.sub(r"['\"\x60]", "", message)
    if (
        "invalid schema" in message
        or "invalid_json_schema" in code
        or "invalid json schema" in message
    ):
        return False
    features = _FEATURES[method]
    if param == "response_format.type":
        param = "response_format"
    # 具体字段、嵌套 Schema 和其他参数的错误都不能证明整个输出模式不可用。
    if param and param not in features:
        return False
    if param in features and code in {
        "unsupported_parameter",
        "unsupported_value",
        "unknown_parameter",
        "unsupported_feature",
    }:
        return True
    if code.startswith("unsupported_") and code.removeprefix("unsupported_") in features:
        return True
    feature = r"(?<![a-z0-9_])(?:" + "|".join(features) + r")(?![a-z0-9_])"
    return bool(
        re.search(
            feature + r"\s*(?:(?:is|are) )?(?:not supported|unsupported|不支持)",
            message,
        )
        or re.search(
            r"(?:does not support|doesnt support|not support|unsupported|unknown parameter|"
            r"unrecognized request argument supplied|不支持)"
            r"\s*[:：]?\s*(?:the )?(?:parameter[:：]? )?" + feature,
            message,
        )
    )


def _request(model, schema, prompt, method, dashscope):
    if method == "json_mode":
        # 百炼 qwen-plus 的 JSON Object 模式要求非思考模式，且消息中须包含 JSON。
        # 此模式不向服务端发送 json_schema，字段定义随系统消息传入。
        definition = json.dumps(
            schema.model_json_schema(), ensure_ascii=False, separators=(",", ":")
        )
        instruction = (
            "只返回一个符合以下结构的 JSON 对象，不要输出 Markdown 或解释。"
            "返回实际字段和值，不要复述结构定义。没有证据的列表用空数组。\n" + definition
        )
        options = {"extra_body": {"enable_thinking": False}} if dashscope else {}
        return model.with_structured_output(schema, method=method, **options), [
            ("system", instruction),
            ("human", prompt),
        ]
    return model.with_structured_output(schema, method=method), prompt


async def _parse(structured, messages, method):
    try:
        result = await structured.ainvoke(messages)
    except (
        OutputParserException,
        ValidationError,
        json.JSONDecodeError,
        LengthFinishReasonError,
    ) as exc:
        raise StructuredOutputError() from exc
    except ValueError as exc:
        # LangChain 缺少 parsed 字段时只抛出普通 ValueError，不覆盖其他参数错误。
        if not str(exc).startswith("Structured Output response does not have"):
            raise
        raise StructuredOutputError() from exc
    # 研究与分析模型的全部字段都有默认值，空对象或全错键名也能通过类型校验。
    if result is None or (method == "json_mode" and not result.model_fields_set):
        raise StructuredOutputError()
    return result


async def invoke_structured(
    model,
    schema: type[Result],
    prompt: str,
    *,
    method: StructuredOutputMethod = "auto",
    observe: Callable[[str, dict], None] | None = None,
) -> Result:
    key = (
        str(getattr(model, "openai_api_base", "") or "").rstrip("/"),
        getattr(model, "model_name", "") or "",
    )
    dashscope = _dashscope_plus(*key)
    auto = method == "auto"
    methods = ("json_mode", "function_calling") if dashscope else _METHODS
    if not auto:
        methods = (method,)
    elif (cached := _preferred.get(key)) in methods:
        # 已缓存的模式也可能在服务升级后被移除，明确拒绝时再尝试剩余方式。
        start = methods.index(cached)
        methods = methods[start:] + methods[:start]

    previous = None
    for index, current in enumerate(methods):
        structured, messages = _request(model, schema, prompt, current, dashscope)
        # LangChain 对部分旧模型会在绑定时把 json_schema 改成 tools。
        bound = getattr(getattr(structured, "first", None), "kwargs", {})
        if current == "json_schema" and "tools" in bound:
            if not auto:
                raise ModelConfigurationError("当前模型无法绑定 json_schema")
            continue
        if observe:
            observe("structured", {"method": current, "fallback_from": previous})
        try:
            result = await _parse(structured, messages, current)
        except Exception as exc:
            if not auto or not _unsupported(exc, current):
                raise
            if _preferred.get(key) == current:
                _preferred.pop(key)
            if index == len(methods) - 1:
                raise
            previous = current
            continue
        if auto and key[1]:
            _preferred[key] = current
        return result
    raise ModelConfigurationError("没有可用的结构化输出方式")
