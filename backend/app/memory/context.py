"""控制模型窗口；摘要不会替代数据库中的原始消息。"""

from dataclasses import dataclass


@dataclass(frozen=True)
class WindowMessage:
    role: str
    content: str


def approximate_tokens(text: str) -> int:
    # 简单、保守的字符预算；模型专用 tokenizer 可在后续替换。
    return max(1, (len(text) + 1) // 2)


def select_recent_messages(
    messages: list[WindowMessage], token_budget: int
) -> tuple[list[WindowMessage], list[WindowMessage]]:
    selected: list[WindowMessage] = []
    used = 0
    for message in reversed(messages):
        cost = approximate_tokens(message.content) + 8
        if used + cost > token_budget:
            break
        selected.append(message)
        used += cost
    selected.reverse()
    return messages[: len(messages) - len(selected)], selected


def build_context(summary: str, recent: list[WindowMessage], memories: list[str]) -> str:
    parts = []
    if summary:
        parts.append(f"历史摘要（可能有损，重要事实须回查）：\n{summary}")
    if memories:
        parts.append("相关记忆：\n" + "\n".join(f"- {item}" for item in memories))
    if recent:
        parts.append("近期对话：\n" + "\n".join(f"{item.role}: {item.content}" for item in recent))
    return "\n\n".join(parts)
