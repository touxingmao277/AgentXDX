from types import SimpleNamespace
from uuid import uuid4

import pytest

from backend.app.agents.schemas import MessageIntent
from backend.app.api import conversation


@pytest.mark.parametrize(
    ("question", "classification"),
    [("你好", "chat"), ("为什么推荐这个功能？", "follow_up"), ("帮我调研任务管理竞品", "research")],
)
async def test_intent_classifier_uses_session_context(monkeypatch, question, classification):
    prompts = []

    class FakeStructured:
        async def ainvoke(self, prompt):
            prompts.append(prompt)
            return MessageIntent(intent=classification)

    class FakeModel:
        def __init__(self, **kwargs):
            pass

        def with_structured_output(self, schema, *, method):
            assert schema is MessageIntent
            assert method == "function_calling"
            return FakeStructured()

    class FakeRows:
        def scalars(self):
            return self

        def all(self):
            return [SimpleNamespace(role="user", content="研究小团队任务管理工具")]

    class FakeDB:
        async def get(self, model, session_id, *, with_for_update=None):
            return object()

        async def execute(self, statement):
            return FakeRows()

    monkeypatch.setattr(conversation, "ChatOpenAI", FakeModel)
    monkeypatch.setattr(
        conversation,
        "get_settings",
        lambda: SimpleNamespace(
            openai_api_key="test",
            openai_model="test",
            openai_base_url="",
            openai_structured_output_method="function_calling",
        ),
    )
    result = await conversation.classify_message(
        uuid4(), conversation.FollowUpRequest(content=question), FakeDB()
    )
    assert result.intent == classification
    assert question in prompts[0]
    assert "研究小团队任务管理工具" in prompts[0]
