import json
from typing import Any

from redis.asyncio import Redis


class RedisTaskStateCache:
    """保存任务运行态的短期副本；数据库仍是最终持久记录。"""

    def __init__(self, client: Redis, ttl_seconds: int = 3600) -> None:
        self._client = client
        self._ttl_seconds = ttl_seconds

    async def save(self, task_id: str, state: dict[str, Any]) -> None:
        payload = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
        await self._client.set(f"task:{task_id}:state", payload, ex=self._ttl_seconds)

    async def load(self, task_id: str) -> dict[str, Any] | None:
        payload = await self._client.get(f"task:{task_id}:state")
        if payload is None:
            return None
        value = json.loads(payload)
        if not isinstance(value, dict):
            raise ValueError("任务缓存内容必须是 JSON 对象")
        return value
