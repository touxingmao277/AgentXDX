from backend.app.memory.context import WindowMessage, build_context, select_recent_messages


def test_window_keeps_latest_messages_and_preserves_older_for_summary():
    messages = [
        WindowMessage("user", "旧目标：团队任务管理，来源 S1"),
        WindowMessage("assistant", "已有研究摘要"),
        WindowMessage("user", "最新问题"),
    ]
    older, recent = select_recent_messages(messages, token_budget=15)
    assert recent == [messages[-1]]
    assert older == messages[:-1]
    assert "来源 S1" in build_context("目标与来源 S1", recent, [])
