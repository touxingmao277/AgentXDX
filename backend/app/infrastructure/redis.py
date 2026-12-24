from contextlib import aclosing
from uuid import UUID

from arq import create_pool
from arq.connections import RedisSettings
from redis.asyncio import Redis

from backend.app.config import get_settings

redis_client = Redis.from_url(get_settings().redis_url, decode_responses=True)


async def enqueue_job(function: str, item_id: UUID, **options) -> None:
    settings = RedisSettings.from_dsn(get_settings().redis_url)
    async with aclosing(await create_pool(settings)) as queue:
        await queue.enqueue_job(function, str(item_id), **options)
