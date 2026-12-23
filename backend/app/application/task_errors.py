"""把后台任务异常转成用户能理解的类别和提示。"""

from dataclasses import dataclass

from sqlalchemy.exc import SQLAlchemyError


class TaskCancelled(Exception):
    """用于让研究流程在当前外部请求结束后停止。"""


class KnowledgeError(Exception):
    """会话资料不可用或证据不足。"""


class TavilySearchError(Exception):
    """MCP/Tavily 搜索步骤失败。"""


class ModelConfigurationError(Exception):
    """聊天模型缺少配置或凭据无效。"""


@dataclass(frozen=True)
class TaskError:
    code: str
    message: str


def classify_task_error(error: Exception, stage: str) -> TaskError:
    """按错误来源给出稳定代码和简短处理提示。"""
    if isinstance(error, KnowledgeError):
        return TaskError("knowledge_unavailable", str(error))
    if isinstance(error, ModelConfigurationError) or stage == "config":
        return TaskError(
            "model_configuration", "聊天模型配置有误，请检查密钥、模型名称和服务地址。"
        )
    if isinstance(error, TavilySearchError):
        return TaskError("tavily_search", "联网搜索失败，请检查 Tavily 配置或稍后重试。")
    if isinstance(error, SQLAlchemyError) or stage == "database":
        return TaskError("database_unavailable", "无法保存研究进度，请检查 PostgreSQL 服务。")
    if stage == "queue" or type(error).__name__.startswith("Redis"):
        return TaskError("redis_unavailable", "后台任务队列不可用，请检查 Redis 服务。")
    if isinstance(error, (TimeoutError,)) or type(error).__name__ in {
        "APITimeoutError",
        "ConnectTimeout",
        "ReadTimeout",
        "WriteTimeout",
    }:
        return TaskError("task_timeout", "外部服务响应超时，任务已停止；可以重新尝试。")

    response = getattr(error, "response", None)
    status = getattr(error, "status_code", None) or getattr(response, "status_code", None)
    if status in {401, 403, 404}:
        return TaskError("model_configuration", "模型服务拒绝了请求，请检查模型密钥和模型名称。")
    if stage == "search":
        return TaskError("tavily_search", "联网搜索失败，请检查 Tavily 配置或稍后重试。")
    return TaskError("unknown_error", "任务遇到未分类问题，请查看运行日志后再试。")
