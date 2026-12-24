"""只在评测专用 schema 中创建所需的表。"""

from contextlib import asynccontextmanager

from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema

from backend.app.domain.models import Base


@asynccontextmanager
async def isolated_sessions(url, schema, models):
    engine = create_async_engine(url, execution_options={"schema_translate_map": {None: schema}})
    try:
        async with engine.begin() as conn:
            await conn.execute(CreateSchema(schema, if_not_exists=True))
            await conn.run_sync(Base.metadata.create_all, tables=[m.__table__ for m in models])
        yield async_sessionmaker(engine, expire_on_commit=False, info={"publish_events": False})
    finally:
        await engine.dispose()
