from backend.app.agents.schemas import (
    Competitor,
    CompetitorAnalysis,
    Critique,
    ProductProposal,
    ResearchFindings,
)
from backend.app.orchestration.graph import build_research_graph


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
                ),
                Critique(approved=True, concerns=["规模数据仍不充分"]),
            ],
        }

    def with_structured_output(self, schema):
        return FakeRunnable(schema, self.values)


async def test_graph_completes_with_sources_and_bounded_critic_retry():
    searches = []
    stages = []

    async def search(query):
        searches.append(query)
        return [{"title": "样例页面", "url": "https://example.com", "snippet": "任务看板"}]

    async def progress(stage, message):
        stages.append(stage)

    graph = build_research_graph(FakeModel(), search, progress, retry_limit=1)
    result = await graph.ainvoke(
        {
            "task_id": "acceptance",
            "idea": "小团队任务管理工具",
            "target_market": "中国",
            "retry_count": 0,
            "retry_limit": 1,
        },
        config={"configurable": {"thread_id": "acceptance-test"}},
    )

    assert len(searches) == 2
    assert result["report"]["competitors"][0]["source_ids"] == ["S1"]
    assert "样例页面" in result["markdown"]
    assert "MVP 建议" in result["markdown"]
    assert stages.count("research") == 2
