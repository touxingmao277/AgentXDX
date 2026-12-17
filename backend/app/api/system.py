import asyncio

from fastapi import APIRouter
from sqlalchemy import text

from backend.app.config import get_settings
from backend.app.infrastructure.database import SessionFactory
from backend.app.infrastructure.redis import redis_client

router = APIRouter(prefix="/api/system", tags=["system"])


async def database_healthy() -> bool:
    try:
        async with SessionFactory() as db:
            await db.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


async def redis_healthy() -> bool:
    try:
        return bool(await redis_client.ping())
    except Exception:
        return False


@router.get("/status")
async def system_status() -> dict:
    settings = get_settings()
    postgres, redis = await asyncio.gather(database_healthy(), redis_healthy())
    return {
        "chat_model": {"configured": bool(settings.openai_api_key and settings.openai_model)},
        "tavily": {"configured": bool(settings.tavily_api_key)},
        "embedding_model": {
            "configured": bool(settings.embedding_model and settings.embedding_dimensions)
        },
        "postgres": {"healthy": postgres},
        "redis": {"healthy": redis},
    }
