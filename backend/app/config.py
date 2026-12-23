"""通过环境配置隔离本机凭据与应用代码。"""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

StructuredOutputMethod = Literal["auto", "json_schema", "function_calling", "json_mode"]


class Settings(BaseSettings):
    app_env: str = "local"
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    database_url: str = "postgresql+asyncpg://research:research-local@127.0.0.1:5432/research"
    redis_url: str = "redis://127.0.0.1:6379/0"
    openai_api_key: str = ""
    openai_base_url: str = ""
    openai_model: str = ""
    openai_structured_output_method: StructuredOutputMethod = "auto"
    embedding_api_key: str = ""
    embedding_base_url: str = ""
    embedding_model: str = ""
    embedding_dimensions: int | None = None
    rag_chunk_size: int = Field(600, ge=100, le=2000)
    rag_chunk_overlap: int = Field(80, ge=0, le=500)
    rag_vector_min_score: float = Field(0.35, ge=0, le=1)
    rerank_enabled: bool = True
    rerank_model: str = "qwen3-rerank"
    rerank_url: str = ""
    rerank_api_key: str = ""
    rerank_min_score: float = Field(0.3, ge=0, le=1)
    tavily_api_key: str = ""
    web_research_limit: int = Field(12, ge=1, le=12)
    web_revision_limit: int = Field(9, ge=1, le=9)
    web_snippet_chars: int = Field(1000, ge=200, le=2000)
    frontend_origin: str = "http://127.0.0.1:5173"
    mcp_server_url: str = "http://127.0.0.1:8001/mcp"

    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
    ):
        def environment():
            # 不能让终端继承的单独地址把项目密钥和文档带到其他服务。
            values = env_settings()
            project = dotenv_settings()
            for key, url in (
                ("openai_api_key", "openai_base_url"),
                ("embedding_api_key", "embedding_base_url"),
                ("rerank_api_key", "rerank_url"),
            ):
                if project.get(key) and project.get(url) and not values.get(key):
                    values.pop(url, None)
            return values

        return init_settings, environment, dotenv_settings, file_secret_settings

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
