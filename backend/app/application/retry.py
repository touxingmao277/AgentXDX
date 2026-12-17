"""后台任务的有限重试规则。"""

from datetime import UTC, datetime, timedelta

RETRY_DELAYS = (5, 20)
STALE_TASK_AFTER = timedelta(minutes=20)


def is_retryable_error(error: Exception) -> bool:
    """只重试网络暂时故障、超时、限流和服务端错误。"""
    if error.__class__.__name__ == "TavilySearchError" and error.__cause__:
        return is_retryable_error(error.__cause__)
    if isinstance(error, (TimeoutError, ConnectionError)) or type(error).__name__ in {
        "APITimeoutError",
        "APIConnectionError",
        "ConnectError",
        "ConnectTimeout",
        "ReadTimeout",
        "WriteTimeout",
        "RemoteProtocolError",
    }:
        return True
    response = getattr(error, "response", None)
    status = getattr(error, "status_code", None) or getattr(response, "status_code", None)
    return status in {408, 425, 429} or (isinstance(status, int) and status >= 500)


def is_task_stale(updated_at: datetime, now: datetime | None = None) -> bool:
    """任务长时间没有任何进度时，视为可能已被中断。"""
    current = now or datetime.now(UTC)
    timestamp = updated_at if updated_at.tzinfo else updated_at.replace(tzinfo=UTC)
    return timestamp < current - STALE_TASK_AFTER
