from types import SimpleNamespace
from uuid import uuid4

from backend.app.memory.context import WindowMessage
from backend.app.memory.summary import ConversationSummaryService


class FakeResult:
    def __init__(self, value):
        self.value = value

    def scalar_one_or_none(self):
        return self.value


class FakeDB:
    def __init__(self, summary=None):
        self.summary = summary
        self.added = []

    async def execute(self, statement):
        return FakeResult(self.summary)

    def add(self, value):
        self.added.append(value)
        self.summary = value


class FakeModel:
    def __init__(self):
        self.prompts = []

    async def ainvoke(self, prompt):
        self.prompts.append(prompt)
        return SimpleNamespace(content="更新后的摘要")


async def test_summary_reuses_current_version_when_no_new_messages_expire():
    session_id = uuid4()
    current = SimpleNamespace(
        session_id=session_id,
        content="已有摘要",
        covered_message_range={"count": 2},
    )
    db = FakeDB(current)
    model = FakeModel()
    messages = [
        WindowMessage("user", "第一条旧消息"),
        WindowMessage("assistant", "第二条旧消息"),
    ]

    state = await ConversationSummaryService().update_if_needed(
        db,
        session_id,
        messages,
        model,
    )

    assert state.content == "已有摘要"
    assert state.covered_count == 2
    assert model.prompts == []


async def test_summary_updates_only_with_newly_expired_messages():
    session_id = uuid4()
    current = SimpleNamespace(
        session_id=session_id,
        content="上一版摘要",
        covered_message_range={"count": 2},
    )
    db = FakeDB(current)
    model = FakeModel()
    messages = [
        WindowMessage("user", "旧消息一"),
        WindowMessage("assistant", "旧消息二"),
        WindowMessage("user", "这条刚刚退出窗口"),
    ]

    state = await ConversationSummaryService().update_if_needed(
        db,
        session_id,
        messages,
        model,
    )

    assert state.content == "更新后的摘要"
    assert state.covered_count == 3
    assert current.covered_message_range == {"count": 3}
    assert "上一版摘要" in model.prompts[0]
    assert "这条刚刚退出窗口" in model.prompts[0]
    assert "旧消息一" not in model.prompts[0]


async def test_summary_creates_first_version_from_expired_messages():
    session_id = uuid4()
    db = FakeDB()
    model = FakeModel()
    messages = [
        WindowMessage("user", "用户希望做一个任务管理产品"),
        WindowMessage("assistant", "已经确认目标用户是小团队"),
    ]

    state = await ConversationSummaryService().update_if_needed(
        db,
        session_id,
        messages,
        model,
    )

    assert state.content == "更新后的摘要"
    assert state.covered_count == 2
    assert len(db.added) == 1
    assert db.added[0].covered_message_range == {"count": 2}
    assert "用户希望做一个任务管理产品" in model.prompts[0]
