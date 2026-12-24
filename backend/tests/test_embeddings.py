from types import SimpleNamespace
from uuid import uuid4

from backend.app.domain.models import EMBEDDING_DIMENSIONS, Memory
from backend.app.infrastructure import embeddings
from backend.app.memory import semantic


def settings(dimensions=1024, model="qwen3.7-text-embedding-flash"):
    return SimpleNamespace(
        embedding_model=model,
        embedding_dimensions=dimensions,
        embedding_api_key="embedding-key",
        embedding_base_url="https://embedding.example/v1",
        openai_api_key="test",
        openai_base_url="https://example.com/v1",
    )


async def test_user_memory_uses_1024_dimensions_and_text_input(monkeypatch):
    options = {}
    saved = []

    class FakeEmbedding:
        def __init__(self, **kwargs):
            options.update(kwargs)

        async def aembed_query(self, text):
            return [0.1] * 1024

    class FakeDatabase:
        def add(self, item):
            saved.append(item)

    monkeypatch.setattr(embeddings, "OpenAIEmbeddings", FakeEmbedding)
    session_id = uuid4()
    await semantic.SemanticMemory(settings()).remember(FakeDatabase(), session_id, "独立书店")
    assert EMBEDDING_DIMENSIONS == Memory.__table__.c.embedding.type.dim == 1024
    assert options["dimensions"] == 1024
    assert options["api_key"] == "embedding-key"
    assert options["base_url"] == "https://embedding.example/v1"
    assert options["check_embedding_ctx_length"] is False
    assert saved[0].session_id == session_id
    assert saved[0].content == "独立书店"
    assert len(saved[0].embedding) == 1024


async def test_incorrect_configuration_degrades_without_model_call(monkeypatch):
    def fail_if_called(**kwargs):
        raise AssertionError("维度不匹配时不应调用模型")

    monkeypatch.setattr(embeddings, "OpenAIEmbeddings", fail_if_called)
    memory = semantic.SemanticMemory(settings(dimensions=1536))
    result = await memory.find(None, uuid4(), "问题")
    assert result.contents == []
    assert "配置不匹配" in result.status


async def test_embedding_failure_keeps_chat_available(monkeypatch):
    class FailingEmbedding:
        def __init__(self, **kwargs):
            pass

        async def aembed_query(self, text):
            raise RuntimeError("供应商不可用")

    monkeypatch.setattr(embeddings, "OpenAIEmbeddings", FailingEmbedding)
    memory = semantic.SemanticMemory(settings())
    result = await memory.find(None, uuid4(), "问题")
    assert result.contents == []
    assert "不可用" in result.status
