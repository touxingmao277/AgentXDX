"""把后台任务异常转成用户能理解的类别和提示。"""

from dataclasses import dataclass

import httpx
import openai
from sqlalchemy.exc import SQLAlchemyError


class TaskCancelled(Exception):
    """用于让研究流程在当前外部请求结束后停止。"""


class KnowledgeError(Exception):
    """会话资料不可用或证据不足。"""


class TavilySearchError(Exception):
    """MCP/Tavily 搜索步骤失败。"""


class ModelConfigurationError(Exception):
    """聊天模型缺少配置或凭据无效。"""


class StructuredOutputError(Exception):
    """模型返回的内容无法转换为本步需要的结构。"""


def http_status(error: Exception) -> int | None:
    response = getattr(error, "response", None)
    return getattr(error, "status_code", None) or getattr(response, "status_code", None)


def is_timeout_error(error: Exception) -> bool:
    # LangChain 的 OpenAITimeoutError 继承自 SDK 的 APITimeoutError。
    return isinstance(error, (TimeoutError, openai.APITimeoutError, httpx.TimeoutException)) or (
        type(error).__name__ in {"ConnectTimeout", "ReadTimeout", "WriteTimeout", "PoolTimeout"}
    )


def is_connection_error(error: Exception) -> bool:
    return isinstance(
        error,
        (ConnectionError, openai.APIConnectionError, httpx.NetworkError, httpx.RemoteProtocolError),
    ) or type(error).__name__ in {"ConnectError", "RemoteProtocolError"}


@dataclass(frozen=True)
class TaskError:
    code: str
    message: str

    @property
    def operation(self) -> str:
        if self.code == "tavily_search":
            return "search"
        if self.code in {
            "model_configuration",
            "model_connection",
            "model_request",
            "task_timeout",
        }:
            return "model_request"
        return self.code


def classify_task_error(error: Exception, stage: str) -> TaskError:
    """按错误来源给出稳定代码和简短处理提示。"""
    if isinstance(error, KnowledgeError):
        return TaskError("knowledge_unavailable", str(error))
    if isinstance(error, ModelConfigurationError) or stage == "config":
        return TaskError(
            "model_configuration", "聊天模型配置有误，请检查密钥、模型名称和服务地址。"
        )
    if isinstance(error, TavilySearchError) or stage == "search":
        return TaskError("tavily_search", "联网搜索失败，请检查 Tavily 配置或稍后重试。")
    if isinstance(error, SQLAlchemyError) or stage == "database":
        return TaskError("database_unavailable", "无法保存研究进度，请检查 PostgreSQL 服务。")
    if stage == "queue" or type(error).__name__.startswith("Redis"):
        return TaskError("redis_unavailable", "后台任务队列不可用，请检查 Redis 服务。")
    if isinstance(error, StructuredOutputError):
        return TaskError(
            "structured_output", "模型输出格式不符合要求，请检查模型的结构化输出能力。"
        )
    status = http_status(error)
    if is_timeout_error(error) or status == 408:
        return TaskError("task_timeout", "模型请求超时，请检查网络、代理和模型服务响应时间。")
    if is_connection_error(error):
        return TaskError("model_connection", "模型连接失败，请检查服务地址、网络和代理。")
    if status in {401, 403, 404}:
        return TaskError("model_configuration", "模型服务拒绝了请求，请检查模型密钥和模型名称。")
    if isinstance(error, openai.APIError) or status is not None:
        return TaskError("model_request", "模型请求失败，请检查请求参数、服务配额或服务状态。")
    return TaskError("unknown_error", "任务遇到未分类问题，请查看运行日志后再试。")
