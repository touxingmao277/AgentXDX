import json

import httpx
import httpx2
import pytest
from langchain_openai import ChatOpenAI

from backend.app.agents.schemas import (
    Competitor,
    CompetitorAnalysis,
    Critique,
    MessageIntent,
    ProductProposal,
    ResearchFindings,
)
from backend.app.agents.structured import invoke_structured
from backend.app.application.task_errors import StructuredOutputError, TaskCancelled
from backend.app.orchestration.graph import build_research_graph


async def test_dashscope_qwen_plus_json_object_and_validation(monkeypatch):
    requests = []
    responses = iter(
        [
            '{"competitors":[],"evidence_gaps":["缺少资料"]}',
            '{"comparison":[]}',
            '{"target_user":"团队","primary_scenario":"周会","mvp_features":["转写"]}',
            '{"approved":true}',
            '{"intent":"chat"}',
            '{"approved":"invalid"}',
            '{"wrong_field":[]}',
        ]
    )

    async def send(self, request, **kwargs):
        requests.append(json.loads(request.content))
        transport = httpx2 if isinstance(request, httpx2.Request) else httpx
        message = {"role": "assistant", "content": next(responses)}
        return transport.Response(
            200,
            request=request,
            json={
                "id": "offline",
                "object": "chat.completion",
                "model": "qwen-plus",
                "created": 1,
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    model = ChatOpenAI(
        api_key="fake",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        model="qwen-plus",
        timeout=90,
        max_retries=0,
    )
    for schema in (ResearchFindings, CompetitorAnalysis, ProductProposal, Critique, MessageIntent):
        result = await invoke_structured(model, schema, "测试问题")
        assert isinstance(result, schema)
        body = requests[-1]
        assert body["response_format"] == {"type": "json_object"}
        assert body["enable_thinking"] is False
        system, user = body["messages"]
        assert system["role"] == "system" and "JSON" in system["content"]
        assert schema.__name__ in system["content"] and user["content"] == "测试问题"
    for schema in (Critique, ResearchFindings):
        with pytest.raises(StructuredOutputError):
            await invoke_structured(model, schema, "输入错误")


@pytest.mark.parametrize(
    ("name", "url"),
    [("other", "https://dashscope.aliyuncs.com/v1"), ("qwen-plus", "https://example.invalid/v1")],
)
async def test_other_models_keep_default_structured_output(name, url):
    model = FakeModel()
    model.model_name = name
    model.openai_api_base = url
    result = await invoke_structured(model, ResearchFindings, "原始问题")
    assert result.competitors[0].name == "样例任务板"


class FakeRunnable:
    def __init__(self, schema, values):
        self.schema = schema
        self.values = values

    async def ainvoke(self, prompt):
        return self.values[self.schema].pop(0)


class FakeModel:
    def __init__(self):
        competitor = Competitor(
            name="样例任务板",
            overview="提供任务列表和看板。",
            target_users="小团队",
            key_features=["任务看板"],
            differentiators=["简单协作"],
            source_ids=["S1"],
        )
        self.values = {
            ResearchFindings: [ResearchFindings(competitors=[competitor]) for _ in range(2)],
            CompetitorAnalysis: [
                CompetitorAnalysis(market_patterns=["看板是常见呈现方式"]) for _ in range(2)
            ],
            ProductProposal: [
                ProductProposal(
                    target_user="小团队",
                    primary_scenario="周会分配任务",
                    mvp_features=["任务看板"],
                    assumptions=["团队希望在一个页面查看进度"],
                )
                for _ in range(2)
            ],
            Critique: [
                Critique(
                    approved=False,
                    concerns=["再确认团队规模"],
                    revision_request="搜索团队规模数据",
                    revision_target="research",
                ),
                Critique(approved=True, concerns=["规模数据仍不充分"]),
            ],
        }

    def with_structured_output(self, schema, *, method):
        assert method == "json_schema"
        return FakeRunnable(schema, self.values)


async def test_graph_completes_with_sources_and_bounded_critic_retry():
    searches = []
    stages = []

    async def search(query, ask, requests):
        searches.append(query)
        return [{"title": "样例页面", "url": "https://example.com", "snippet": "任务看板"}], []

    async def progress(stage, message):
        stages.append(stage)

    graph = build_research_graph(FakeModel(), search, progress, retry_limit=1)
    result = await graph.ainvoke(
        {
            "task_id": "acceptance",
            "idea": "小团队任务管理工具",
            "target_market": "中国",
            "retry_count": 0,
        },
        config={"configurable": {"thread_id": "acceptance-test"}},
    )

    assert len(searches) == 2
    assert result["report"]["competitors"][0]["source_ids"] == ["S1"]
    assert "样例页面" in result["markdown"]
    assert "MVP 建议" in result["markdown"]
    assert stages.count("research") >= 2


async def test_unresolved_assumption_does_not_trigger_research():
    model = FakeModel()
    model.values[Critique] = [
        Critique(approved=False, concerns=["需访谈验证用户需求"], revision_target="none")
    ]
    searches = []

    async def search(query, ask, requests):
        searches.append(query)
        return [{"title": "样例页面", "url": "https://example.com", "snippet": "任务看板"}], []

    async def progress(stage, message):
        pass

    graph = build_research_graph(model, search, progress)
    result = await graph.ainvoke(
        {"task_id": "assumption", "idea": "小团队任务管理", "retry_count": 0},
        config={"configurable": {"thread_id": "assumption"}},
    )
    assert len(searches) == 1
    assert "需访谈验证用户需求" in result["markdown"]


async def test_product_revision_does_not_repeat_search_or_analysis():
    model = FakeModel()
    model.values[Critique][0] = Critique(
        approved=False, revision_target="product", revision_request="缩小 MVP 范围"
    )
    searches = []
    stages = []

    async def search(query, ask, requests):
        searches.append(query)
        return [{"title": "样例页面", "url": "https://example.com", "snippet": "任务看板"}], []

    async def progress(stage, message):
        stages.append((stage, message))

    graph = build_research_graph(model, search, progress)
    await graph.ainvoke(
        {"task_id": "product", "idea": "小团队任务管理", "retry_count": 0},
        config={"configurable": {"thread_id": "product"}},
    )
    assert len(searches) == 1
    assert sum(message == "正在比较竞品差异" for _, message in stages) == 1
    assert sum(message == "正在形成第一版产品建议" for _, message in stages) == 2


async def test_failed_node_can_resume_from_its_start_without_repeating_completed_nodes():
    model = FakeModel()
    model.values[Critique] = [Critique(approved=True)]
    original = model.with_structured_output
    failed_once = False

    class FailingAnalysis:
        def __init__(self, runnable):
            self.runnable = runnable

        async def ainvoke(self, prompt):
            nonlocal failed_once
            if self.runnable.schema is CompetitorAnalysis and not failed_once:
                failed_once = True
                raise TimeoutError("temporary model timeout")
            return await self.runnable.ainvoke(prompt)

    def with_one_failure(schema, *, method):
        return FailingAnalysis(original(schema, method=method))

    model.with_structured_output = with_one_failure
    searches = []

    async def search(query, ask, requests):
        searches.append(query)
        return [{"title": "样例页面", "url": "https://example.com", "snippet": "任务看板"}], []

    async def progress(stage, message):
        pass

    graph = build_research_graph(model, search, progress)
    config = {"configurable": {"thread_id": "resume-after-analysis-failure"}}
    initial = {"task_id": "resume", "idea": "小团队任务管理", "retry_count": 0}

    try:
        await graph.ainvoke(initial, config=config)
    except TimeoutError:
        pass
    else:
        raise AssertionError("the first analysis attempt should fail")

    result = await graph.ainvoke(None, config=config)

    assert len(searches) == 1
    assert result["report"]["idea"] == "小团队任务管理"


async def test_cancelled_graph_stops_before_the_next_agent():
    checks = 0
    searches = []
    model = FakeModel()

    async def check_cancelled():
        nonlocal checks
        checks += 1
        return checks > 1

    async def search(query, ask, requests):
        searches.append(query)
        return [], []

    async def progress(stage, message):
        pass

    graph = build_research_graph(model, search, progress, check_cancelled=check_cancelled)

    with pytest.raises(TaskCancelled):
        await graph.ainvoke(
            {"task_id": "cancel", "idea": "小团队任务管理", "retry_count": 0},
            config={"configurable": {"thread_id": "cancel-before-analysis"}},
        )

    assert len(searches) == 1
    assert model.values[CompetitorAnalysis]
