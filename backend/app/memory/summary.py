"""维护每个会话唯一的一份滚动摘要。"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.domain.models import Summary
from backend.app.memory.context import WindowMessage, build_context


@dataclass(frozen=True)
class SummaryState:
    """当前摘要，以及它已经覆盖到的历史消息数量。"""

    content: str
    covered_count: int


class ConversationSummaryService:
    """在上一版摘要基础上增量更新，避免重复总结整段历史。"""

    async def get_current(self, db: AsyncSession, session_id: UUID) -> Summary | None:
        result = await db.execute(select(Summary).where(Summary.session_id == session_id))
        return result.scalar_one_or_none()

    @staticmethod
    def _covered_count(summary: Summary | None) -> int:
        if summary is None:
            return 0
        value = summary.covered_message_range.get("count", 0)
        return value if isinstance(value, int) and value >= 0 else 0

    async def update_if_needed(
        self,
        db: AsyncSession,
        session_id: UUID,
        older_messages: list[WindowMessage],
        model,
    ) -> SummaryState:
        """只处理本轮新退出上下文窗口的消息。"""
        current = await self.get_current(db, session_id)
        covered_count = self._covered_count(current)
        target_count = len(older_messages)

        # 没有新的消息退出窗口时，直接复用当前摘要，不再额外调用模型。
        if target_count <= covered_count:
            return SummaryState(current.content if current else "", covered_count)

        newly_expired = older_messages[covered_count:target_count]
        previous_summary = current.content if current else ""
        prompt_parts = [
            "维护这段会话的长期摘要。保留用户目标、约束、已经确认的决定、事实来源编号和待验证问题。",
            "不要把推测改写为事实；不要丢掉仍然有效的重要信息。",
        ]
        if previous_summary:
            prompt_parts.append(f"上一版摘要：\n{previous_summary}")
        prompt_parts.append("本次新退出上下文窗口的消息：\n" + build_context("", newly_expired, []))

        summarized = await model.ainvoke("\n\n".join(prompt_parts))
        new_content = str(summarized.content)

        if current is None:
            current = Summary(
                session_id=session_id,
                content=new_content,
                covered_message_range={"count": target_count},
            )
            db.add(current)
        else:
            current.content = new_content
            current.covered_message_range = {"count": target_count}

        return SummaryState(new_content, target_count)
