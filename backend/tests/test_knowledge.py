"""真实文档、模拟模型。集成部分使用测试用 PostgreSQL。"""

import os
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import httpx2
import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from backend.app.agents.schemas import Critique, evidence_ids
from backend.app.api import conversation
from backend.app.application.task_errors import KnowledgeError
from backend.app.config import Settings, get_settings
from backend.app.domain.models import Document, DocumentChunk
from backend.app.infrastructure import database, embeddings
from backend.app.knowledge import ingestion, parser, reranker, retrieval
from backend.app.knowledge.evidence import number_sources
from backend.app.main import app
from backend.app.memory.semantic import SemanticMemory
from backend.app.workers import research
from backend.tests.test_full_workflow import FakeModel
from evals.common import storage
from evals.rag import runner as benchmark
from evals.rag.metrics import score, summary
from evals.research import storage as research_storage

integration = pytest.mark.skipif(
    os.getenv("AGENTD_EVAL_INTEGRATION") != "1", reason="需要测试数据库"
)


def test_eval_artifacts_are_separate():
    assert research_storage.RESULTS == storage.ARTIFACTS / "research" / "results"
    assert research_storage.BASELINES == storage.ARTIFACTS / "research" / "baselines"
    assert benchmark.directory() == storage.ARTIFACTS / "rag" / "results"
    assert benchmark.baseline("hybrid").parent == storage.ARTIFACTS / "rag" / "baselines"


def test_list_marks_only_current_strategy_baselines(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(benchmark, "DIRECTORY", tmp_path)
    for run_id in ("first", "second"):
        storage.save(
            benchmark.directory() / run_id / "result.json",
            dict(id=run_id, cases=["R01"], summary={"hybrid": {}, "vector": {}}),
        )
    storage.save(benchmark.baseline("hybrid"), dict(id="second", dataset=benchmark.HASH))
    storage.save(benchmark.baseline("vector"), dict(id="first", dataset="outdated"))
    monkeypatch.setattr("sys.argv", ["evals.retrieval", "--list"])
    benchmark.main()
    assert capsys.readouterr().out.splitlines() == [
        "first 1 hybrid,vector",
        "second 1 hybrid,vector · 当前基线 hybrid",
    ]


@pytest.mark.parametrize(
    "address,key",
    [
        ("OPENAI_BASE_URL", "OPENAI_API_KEY"),
        ("EMBEDDING_BASE_URL", "EMBEDDING_API_KEY"),
        ("RERANK_URL", "RERANK_API_KEY"),
    ],
)
def test_project_endpoint_stays_with_its_key(tmp_path, monkeypatch, address, key):
    env = tmp_path / ".env"
    env.write_text(f"{address}=https://project.example/v1\n{key}=project\n", encoding="utf8")
    monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(address, "https://shell.example/v1")
    assert getattr(Settings(_env_file=env), address.lower()) == "https://project.example/v1"
    monkeypatch.setenv(key, "shell")
    active = Settings(_env_file=env)
    assert getattr(active, address.lower()) == "https://shell.example/v1"
    assert getattr(active, key.lower()) == "shell"


async def test_separate_provider_requests(monkeypatch):
    s = Settings(
        _env_file=None,
        openai_api_key="chat-key",
        openai_base_url="https://chat.example/v1",
        openai_model="chat",
        embedding_api_key="vec-key",
        embedding_base_url="https://vec.example/v1",
        embedding_model="vec",
        embedding_dimensions=1024,
        rerank_api_key="rank-key",
        rerank_url="https://rank.example/v1/rerank",
        rerank_model="rank",
    )
    monkeypatch.setattr(conversation, "get_settings", lambda: s)
    calls = []

    async def send(self, request, **kwargs):
        calls.append((str(request.url), request.headers["authorization"]))
        response = {
            "chat.example": {
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "ok"},
                        "finish_reason": "stop",
                    }
                ],
                "model": "chat",
            },
            "vec.example": {
                "data": [{"index": 0, "embedding": [0.1] * 1024}],
                "usage": {"total_tokens": 1},
            },
            "rank.example": {"results": [{"index": 0, "relevance_score": 0.8}]},
        }
        transport = httpx2 if isinstance(request, httpx2.Request) else httpx
        return transport.Response(200, request=request, json=response[request.url.host])

    # OpenAI SDK 与重排客户端使用不同的 HTTP 库。
    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    await conversation._chat_model(5).ainvoke("test")
    await embeddings.embed(s, ["test"])
    await reranker.rerank(s, "test", ["doc"])
    assert calls == [
        ("https://chat.example/v1/chat/completions", "Bearer chat-key"),
        ("https://vec.example/v1/embeddings", "Bearer vec-key"),
        ("https://rank.example/v1/rerank", "Bearer rank-key"),
    ]


@pytest.mark.parametrize(
    "field", ["embedding_api_key", "embedding_base_url", "rerank_api_key", "rerank_url"]
)
async def test_missing_credentials_never_use_chat_config(monkeypatch, field):
    s = Settings(
        _env_file=None,
        openai_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        openai_api_key="chat-only",
        embedding_api_key="vec",
        embedding_base_url="https://vec.example/v1",
        embedding_model="vec",
        embedding_dimensions=1024,
        rerank_api_key="rank",
        rerank_enabled=True,
        rerank_url="https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank",
    )
    setattr(s, field, "")
    send = AsyncMock(side_effect=AssertionError("不应发出请求"))
    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(benchmark, "get_settings", lambda: s)
    with pytest.raises(ValueError, match=field.upper()):
        if field.startswith("embedding"):
            await embeddings.embed(s, ["test"])
        else:
            await reranker.rerank(s, "test", ["doc"])
    with pytest.raises(ValueError, match=field.upper()):
        await benchmark.run(["rerank"], ["R01"])
    send.assert_not_awaited()


def test_dataset_evidence_survives_parsing():
    docs, questions, gold = benchmark.dataset()
    assert len(docs) == 20 and len(questions) == len(gold) == 50
    hits = []
    for doc in docs:
        path = benchmark.DATA / doc["file"]
        sections = parser.parse(path.name, path.read_bytes())
        hits.extend(
            dict(doc=doc["id"], page=p.page, section=p.section, snippet=p.text)
            for p in parser.split(sections, 600, 80)
        )
    rows = [score(hits, g) for g in gold.values() if g["answerable"]]
    assert len(rows) == 40 and sum(r["covered"] for r in rows) == 63
    assert all(r["required"] == r["covered"] for r in rows)


@pytest.mark.parametrize(
    "name,data",
    [
        ("foo.txt", b"md"),
        ("test.docx", b"0"),
        ("test.pdf", b"md"),
        ("test.md", b"\0"),
        ("test.md", b""),
        ("test.md", b"x" * (parser.MAX_BYTES + 1)),
    ],
    ids=["txt", "docx", "pdf", "binary", "empty", "large"],
)
def test_type_and_size(name, data):
    with pytest.raises(parser.InvalidDocument):
        parser.validate(name, data)


def test_split_overlap_and_evidence():
    parts = parser.parse(
        "A.md", ("# 规则\n" + "内" * 80 + "。" + "容" * 110 + "\n## 分组\n更多").encode()
    )
    chunks = parser.split(parts, 100, 15)
    assert len(chunks[0].text) == 81
    assert chunks[0].text[-15:] == chunks[1].text[:15] and chunks[-1].section == "分组"
    with pytest.raises(parser.InvalidDocument):
        parser.split(parts, 100, 100)
    assert ingestion.terms("PO-17A 和 PO-17B") == "po17a po17b"
    one, two, three = [dict(chunk_id=str(uuid4())) for _ in range(3)]
    assert retrieval.fuse([one, two], [three, two])[0] == two
    hit = dict(
        kind="document",
        document_id=str(uuid4()),
        version="a" * 64,
        title="A.pdf",
        snippet="正文",
        page="1",
        section="",
        position="1",
        url="",
        **one,
    )
    refs = number_sources([], [], [hit])
    assert evidence_ids(refs) == {"D1"}
    assert not evidence_ids([{**refs[0], "page": ""}])
    assert number_sources(refs, [], [hit]) == refs


def test_retrieval_scoring_separates_document_and_quote():
    gold = benchmark.dataset()[2]["R07"]
    span = gold["required_evidence"][0]
    wrong = dict(
        doc=span["document_id"], page=span["page"], section=span["section"], snippet="无关"
    )
    positive = score([wrong, {**wrong, "snippet": span["quote"]}], gold)
    assert positive["recall"] == 0.5 and positive["mrr"] == 0.5 and positive["hit"] == 1
    no = score([wrong], {"answerable": False})
    result = summary([dict(**r, ms=1, warnings=[]) for r in [no, positive]] + [dict(error="中断")])
    assert result["coverage"] == 0.5 and result["false_return"] == 1 and result["errors"] == 1


async def test_rerank_native_and_batch_usage(monkeypatch):
    s = get_settings().model_copy(
        update=dict(
            rerank_url="https://rank.example/text-rerank",
            rerank_api_key="test",
            embedding_dimensions=1024,
            embedding_model="mock",
        )
    )

    async def post(self, url, json, headers):
        assert json["input"]["documents"] == ["word"] and headers["Authorization"] == "Bearer test"
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "output": {"results": [{"index": 0, "relevance_score": 0.7}]},
                "usage": {"total_tokens": 12},
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    assert await reranker.rerank(s, "q", ["word"]) == ({0: 0.7}, 12)

    async def create(input, **kwargs):
        assert len(input) <= 10 and kwargs["dimensions"] == 1024
        return SimpleNamespace(
            usage=SimpleNamespace(total_tokens=12),
            data=[SimpleNamespace(index=i, embedding=[0.1] * 1024) for i in range(len(input))],
        )

    monkeypatch.setattr(
        embeddings, "client", lambda s: SimpleNamespace(async_client=SimpleNamespace(create=create))
    )
    assert (await embeddings.embed(s, ["q"] * 11))[1] == 24


@pytest.fixture
def models(monkeypatch):
    async def embed(s, texts):
        return [[0.1] * 1024 for text in texts], 10

    async def rank(s, query, texts):
        return {i: 0.9 if "PO-17A" in text else 0.01 for i, text in enumerate(texts)}, 20

    monkeypatch.setattr(embeddings, "embed", embed)
    monkeypatch.setattr(retrieval, "rerank", rank)
    monkeypatch.setattr(get_settings(), "rerank_enabled", True)
    monkeypatch.setattr(get_settings(), "embedding_model", "mock")
    monkeypatch.setattr(get_settings(), "embedding_base_url", "https://vec.example/v1")
    monkeypatch.setattr(get_settings(), "embedding_api_key", "vec")
    monkeypatch.setattr(get_settings(), "embedding_dimensions", 1024)
    monkeypatch.setattr(get_settings(), "rerank_url", "https://rank.example/v1/rerank")
    monkeypatch.setattr(get_settings(), "rerank_api_key", "rank")
    monkeypatch.setattr(get_settings(), "rerank_min_score", 0.3)


@integration
async def test_four_strategies_with_mocks(models, tmp_path, monkeypatch):
    monkeypatch.setattr(benchmark, "DIRECTORY", tmp_path)
    data = await benchmark.run(benchmark.STRATEGIES, ["R01", "R02"])
    for metrics in data["summary"].values():
        assert not metrics["errors"] and not metrics["degraded"]
    assert data["rows"]["rerank"][0]["hit"] == 1
    assert data["rows"]["keyword"][0]["hit"] == 1
    assert data["rows"]["vector"][0]["embedding_tokens"] == 10
    with pytest.raises(ValueError):
        benchmark.promote(data["id"])
    assert (benchmark.directory() / data["id"] / "report.md").is_file()


@integration
async def test_session_documents_and_research(models, monkeypatch):
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(database, "SessionFactory", sessions)
    monkeypatch.setattr(research, "SessionFactory", sessions)
    monkeypatch.setattr(SemanticMemory, "remember", AsyncMock())
    queue = AsyncMock()
    monkeypatch.setattr(
        "backend.app.infrastructure.redis.create_pool", AsyncMock(return_value=queue)
    )
    web = AsyncMock(return_value=[dict(title="联网", url="https://example.com", snippet="内容")])
    monkeypatch.setattr(research, "_search_with_mcp", web)

    @asynccontextmanager
    async def memory(_evaluation):
        yield InMemorySaver()

    monkeypatch.setattr(research, "_checkpoint_store", memory)

    class Model(FakeModel):
        reviews = 0

        def with_structured_output(self, schema, *, method):
            if schema == Critique and self.reviews == 0:
                self.reviews += 1
                return SimpleNamespace(
                    ainvoke=AsyncMock(
                        return_value=Critique(
                            approved=False,
                            revision_request="核对 PO-17A",
                            revision_target="research",
                        )
                    )
                )
            return super().with_structured_output(schema, method=method)

        async def ainvoke(self, messages):
            return SimpleNamespace(content="采购组长 [D1]")

    monkeypatch.setattr(research, "ChatOpenAI", lambda **kwargs: Model())
    monkeypatch.setattr(conversation, "_chat_model", lambda **kwargs: Model())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as c:

        async def create():
            return "/api/sessions/" + (await c.post("/api/sessions", json={})).json()["id"]

        base, other = await create(), await create()
        try:
            url = base + "/documents"
            file = {"file": ("手册.md", "# 规则\nPO-17A 由采购组长审核".encode())}
            res = await c.post(url, files=file)
            assert res.status_code == 202 and res.json()["status"] == "queued"
            uid = res.json()["id"]
            assert (await c.post(url, files=file)).status_code == 409
            scope = {"source_mode": "documents", "document_ids": [uid]}
            msg = dict(content="PO-17A", **scope)
            assert (await c.post(base + "/messages", json=msg)).status_code == 409
            with monkeypatch.context() as failure:
                failure.setattr(embeddings, "embed", AsyncMock(side_effect=TimeoutError))
                await ingestion.index_document({"sessions": sessions}, uid)
                assert (await c.get(url)).json()[0]["retryable"]
            assert (await c.post(url + "/" + uid + "/retry")).status_code == 202
            await ingestion.index_document({"sessions": sessions}, uid)
            assert (await c.get(url)).json()[0]["status"] == "ready"
            assert (await c.post(other + "/messages", json=msg)).status_code == 409
            assert (await c.delete(other + "/documents/" + uid)).status_code == 404
            answer = (await c.post(base + "/messages", json=msg)).json()
            assert "[D1]" in answer["answer"] and "手册.md" in answer["answer"]
            with monkeypatch.context() as low_score:
                low_score.setattr(retrieval, "rerank", AsyncMock(return_value=({0: 0.01}, 1)))
                empty = (await c.post(base + "/messages", json=msg)).json()
                assert "资料不足" in empty["answer"] and not empty["sources"]
            for mode in ["documents", "combined"]:
                task = await c.post(base + "/tasks", json={"idea": "PO-17A", "source_mode": mode})
                tid = task.json()["id"]
                assert (await c.delete(url + "/" + uid)).status_code == 409
                await research.run_research_task({}, tid)
                report = (await c.get(f"/api/tasks/{tid}/report")).json()
                assert "[D1]" in report["markdown"] and "手册.md" in report["markdown"]
                if mode == "documents":
                    web.assert_not_awaited()
                else:
                    assert web.await_count == 2 and "[S1]" in report["markdown"]
            async with sessions() as db:
                sid = UUID(base.rsplit("/", 1)[1])
                monkeypatch.setattr(embeddings, "embed", AsyncMock(side_effect=TimeoutError))
                monkeypatch.setattr(retrieval, "rerank", AsyncMock(side_effect=TimeoutError))
                result = await retrieval.retrieve(db, sid, [uid], "PO-17A")
                assert len(result.warnings) == 2 and result.hits
                monkeypatch.setattr(retrieval, "terms", lambda q: 1 / 0)
                with pytest.raises(KnowledgeError):
                    await retrieval.retrieve(db, sid, [uid], "PO-17A")
            assert (await c.delete(url + "/" + uid)).status_code == 204
            assert (await c.post(base + "/messages", json=msg)).status_code == 409
            assert (await c.get(f"/api/tasks/{tid}/report")).json() == report
            async with sessions() as db:
                assert not await db.get(Document, UUID(uid))
                assert not await db.scalar(
                    select(DocumentChunk.id).where(DocumentChunk.document_id == UUID(uid))
                )
        finally:
            await c.delete(base)
            await c.delete(other)
            await engine.dispose()


@integration
async def test_baseline_deltas_with_fake_search(tmp_path, monkeypatch, models):
    monkeypatch.setattr(benchmark, "DIRECTORY", tmp_path)
    # 只测试全量基线与报告逻辑，不调检索或模型。
    monkeypatch.setattr(benchmark, "build", AsyncMock(return_value=({}, 0)))

    async def empty(*args):
        return dict(hits=[], warnings=[], ms=10, cny=0, embedding_tokens=0, rerank_tokens=0)

    monkeypatch.setattr(benchmark, "evaluate", empty)
    cases = list(benchmark.dataset()[1])
    ref = await benchmark.run(["hybrid"], cases)
    benchmark.promote(ref["id"])
    current = await benchmark.run(["hybrid"], cases)
    assert current["baseline"]["hybrid"] == ref["id"]
    assert current["delta"]["hybrid"]["recall"] == 0
