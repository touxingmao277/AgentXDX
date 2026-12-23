"""后台任务的有限重试规则。"""

from datetime import UTC, datetime, timedelta

from backend.app.application.task_errors import (
    TavilySearchError,
    http_status,
    is_connection_error,
    is_timeout_error,
)

RETRY_DELAYS = (5, 20)
STALE_TASK_AFTER = timedelta(minutes=20)


def is_retryable_error(error: Exception) -> bool:
    """只重试网络暂时故障、超时、限流和服务端错误。"""
    if isinstance(error, TavilySearchError) and error.__cause__:
        return is_retryable_error(error.__cause__)
    if is_timeout_error(error) or is_connection_error(error):
        return True
    status = http_status(error)
    return status in {408, 425, 429} or (isinstance(status, int) and status >= 500)


def is_task_stale(updated_at: datetime, now: datetime | None = None) -> bool:
    """任务长时间没有任何进度时，视为可能已被中断。"""
    current = now or datetime.now(UTC)
    timestamp = updated_at if updated_at.tzinfo else updated_at.replace(tzinfo=UTC)
    return timestamp < current - STALE_TASK_AFTER
