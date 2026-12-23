"""语义记忆：管理模型适配、会话内检索及用户输入的保存。"""

import logging
from dataclasses import dataclass
from uuid import UUID

from langchain_openai import OpenAIEmbeddings
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.config import Settings
from backend.app.domain.models import EMBEDDING_DIMENSIONS, Memory
from backend.app.infrastructure.embeddings import client, configuration_error

logger = logging.getLogger(__name__)
MAX_DISTANCE = 0.5
MAX_MEMORIES = 4


@dataclass(frozen=True)
class MemoryMatches:
    contents: list[str]
    status: str


class SemanticMemory:
    """语义记忆是可选能力；失败时不阻止基于会话历史的回答。"""

    def __init__(self, settings: Settings):
        self.settings = settings

    async def _embed(self, content: str) -> list[float]:
        model = client(self.settings, OpenAIEmbeddings)
        vector = await model.aembed_query(content)
        if len(vector) != EMBEDDING_DIMENSIONS:
            raise ValueError("嵌入模型返回的维度与数据库不一致")
        return vector

    async def find(self, db: AsyncSession, session_id: UUID, question: str) -> MemoryMatches:
        if error := configuration_error(self.settings):
            return MemoryMatches([], f"{error}。当前使用会话历史与摘要")
        try:
            vector = await self._embed(question)
            distance = Memory.embedding.cosine_distance(vector)
            # 查询异常回滚到保存点，不影响外层的聊天消息事务。
            async with db.begin_nested():
                result = await db.execute(
                    select(Memory.content, distance.label("distance"))
                    .where(
                        Memory.session_id == session_id,
                        Memory.embedding.is_not(None),
                        distance <= MAX_DISTANCE,
                    )
                    .order_by(distance)
                    .limit(MAX_MEMORIES)
                )
                contents = [item.content for item in result.all()]
            return MemoryMatches(contents, "语义检索已启用")
        except Exception as exc:
            # 不记录问题、向量、API 密钥或供应商响应正文。
            logger.warning("语义记忆检索失败：%s", type(exc).__name__)
            return MemoryMatches([], "语义检索不可用；当前使用会话历史与摘要")

    async def remember(self, db: AsyncSession, session_id: UUID, content: str) -> None:
        """只保存用户输入；提交由上层和消息写入一起负责。"""
        if configuration_error(self.settings):
            return
        try:
            vector = await self._embed(content)
        except Exception as exc:
            logger.warning("语义记忆生成失败：%s", type(exc).__name__)
            return
        db.add(
            Memory(
                session_id=session_id,
                content=content,
                kind="user_input",
                source_refs=[],
                embedding=vector,
            )
        )
