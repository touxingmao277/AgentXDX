"""通过环境配置隔离本机凭据与应用代码。"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_env: str = "local"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    database_url: str = "postgresql+asyncpg://research:research-local@127.0.0.1:5432/research"
    redis_url: str = "redis://127.0.0.1:6379/0"
    openai_api_key: str = ""
    openai_base_url: str = ""
    openai_model: str = ""
    embedding_model: str = ""
    embedding_dimensions: int | None = None
    tavily_api_key: str = ""
    frontend_origin: str = "http://127.0.0.1:5173"
    mcp_server_url: str = "http://127.0.0.1:8001/mcp"

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
