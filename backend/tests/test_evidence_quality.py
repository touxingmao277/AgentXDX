from unittest.mock import AsyncMock

import pytest

from backend.app.agents.schemas import (
    Candidate,
    Competitor,
    Critique,
    Fact,
    ResearchFindings,
)
from backend.app.orchestration.citations import check_fact, context, strength, unique_gaps, verify
from backend.app.orchestration.graph import build_research_graph
from backend.app.orchestration.review import before_revision, enforce
from backend.app.orchestration.search_quality import match_score, missing_topic, missing_topics
from backend.app.orchestration.web_search import clean, rank, select_unique
from evals import metrics


def source(i, name, snippet):
    return dict(
        id=f"S{i}",
        url=f"https://example.org/{i}",
        competitor=name,
        title=name,
        snippet=snippet,
        grade="A",
    )


def test_fact_schema_requests_references_without_breaking_legacy_data():
    assert Fact.model_json_schema()["required"] == ["text", "source_ids"]
    assert Fact.model_validate("旧格式").source_ids == []


def test_wrong_vendor_invalid_id_and_verified_recovery():
    rows = [
        source(1, "汇联易", "深度嵌入飞书，员工在飞书内即可完成审批。"),
        source(2, "合思", "支持手机拍照录入电子发票，自动填充报销单。"),
    ]
    c = Competitor(
        name="合思",
        overview="支持手机拍照录入电子发票",
        target_users=Fact(text="面向百人团队", source_ids=["S404"]),
        differentiators=[Fact(text="深度嵌入飞书", source_ids=["S1"])],
        source_ids=["S1"],
    )
    checks = verify(ResearchFindings(competitors=[c]), rows)
    assert checks[0]["recovered"] == ["S2"] and checks[0]["supported"]
    assert checks[1]["invalid"] == ["S404"] and checks[2]["wrong"] == ["S1"]
    assert c.overview.source_ids == ["S2"] and not c.target_users.source_ids
    assert not c.differentiators[0].source_ids and c.source_ids == ["S2"]
    assert "待核实" in c.differentiators[0].markdown()
    review = Critique(approved=True)
    enforce(review, {"research_checks": checks})
    assert not review.approved and review.revision_target == "research"


def test_wrong_owner_even_when_partially_supported_and_compound_claims():
    rows = {
        "S5": source(5, "ToWow", "规则表列明每一步算式，可以手算复核"),
        "S8": source(8, "实在智能", "可审计的规则生成最优价单"),
    }
    fact = Fact(text="按可审计的规则生成最优价单；每一步算式可以手算复核", source_ids=["S5", "S8"])
    result = check_fact(fact, "differentiators", ["实在智能"], rows)
    assert result["wrong"] == ["S5"] and not result["supported"] and not fact.source_ids
    assert not strength("支持导出数据", "暂不支持导出数据")
    assert not strength("普通话准确率达98%", "普通话准确率达95%")
    assert not strength(
        "普通话准确率达98%", "普通话准确率未披露。" + "填充" * 180 + "其他模块达98%"
    )


def test_contradictory_approval_redirects_and_unchanged_claims_do_not_pass():
    raw = ResearchFindings(
        competitors=[
            Competitor(name="甲产品", overview="普通话转写准确率高达98%", target_users="小团队")
        ]
    ).model_dump()
    state = {"findings": raw}
    result = Critique(
        approved=True,
        revision_request="删除 overview 中的 98%",
        revision_target="analysis",
        unsupported_claims=["普通话转写准确率高达98%"],
    )
    enforce(result, state)
    assert not result.approved and result.revision_target == "research"
    state["critique"] = result.model_dump()
    state["before_revision"] = before_revision(state)
    state["findings"] = {**raw, "evidence_gaps": ["额外说明"]}
    again = Critique(approved=True)
    enforce(again, state)
    assert not again.approved and any("仍未变化" in c for c in again.concerns)
    assert unique_gaps(
        [
            "是否支持报价转订单？",
            "固定资料未匹配到甲的证据：是否支持报价转订单？",
            "是否支持报价转订单？",
        ]
    ) == ["固定资料未匹配到甲的证据：是否支持报价转订单？"]


async def test_edit_fact_locally_and_verify_corrected_result():
    from backend.tests.test_research_graph import FakeModel

    model = FakeModel()
    model.values[ResearchFindings][1] = model.values[ResearchFindings][1].model_copy(deep=True)
    model.values[ResearchFindings][0].competitors[0].overview = Fact(text="准确率高达98%")
    model.values[ResearchFindings][1].competitors[0].overview = Fact(text="提供任务列表和看板")
    model.values[Critique] = [
        Critique(
            approved=True,
            unsupported_claims=["准确率高达98%"],
            revision_target="analysis",
            revision_request="删除overview中没有依据的数字",
        ),
        Critique(approved=True),
    ]
    search = AsyncMock(return_value=([source(1, "样例任务板", "提供任务列表和看板")], []))
    result = await build_research_graph(model, search, AsyncMock()).ainvoke(
        {"idea": "看板", "task_id": "edit"},
        config={"configurable": {"thread_id": "test-local-correction"}},
    )
    assert search.await_count == 1 and result["retry_count"] == 1
    c = result["report"]["competitors"][0]
    assert c["overview"]["source_ids"] == ["S1"] and "98%" not in result["markdown"]
    assert result["critique"]["approved"]


@pytest.mark.parametrize(
    "question,body",
    [
        ("上传历史录音生成会议纪要", "读取录制和纪要。请不要上传到代码仓库。"),
        ("发票查重和验真是否独立", "办公工具是两个独立APP。发票自动查重和验真。"),
        ("选定报价生成采购单", "供应商报价归档。由内部申请生成采购单。"),
        ("提取待办", "提取关键词。手动查看待办。"),
        ("语音识别生成待办", "语音识别 [...] 自动生成待办"),
    ],
)
def test_unrelated_clauses_do_not_combine(question, body):
    assert not match_score(question, question, body)


def test_real_guide_can_span_child_steps():
    body = (
        "## 音频转写\n#### 导入\n导入本地音频文件（支持MP3、WAV）。"
        "\n### 纪要\n添加待办，指派负责人。"
    )
    assert match_score("能否导入本地 MP3 和 WAV 文件并指派负责人", "", body)


def test_gap_driven_search_and_off_topic_rejection():
    c = Candidate(name="鲸采云SRM", official_domain="example.org", evidence_focus="含税价")
    focus = "含税价、交期、最小起订量比较，报价转订单"
    assert missing_topic(focus, c, []).startswith("报价转订单")
    assert missing_topic(focus, c, []) == "报价转订单 含税价"
    rows = clean(
        [
            source(1, c.name, "SRM系统订阅费的报价构成与收费方式"),
            source(2, c.name, "采购系统中选定报价后可生成采购订单"),
            {**source(3, c.name, "本协议使用条件"), "url": "https://example.org/privacy/a"},
        ],
        "q",
        c,
    )
    result = rank([rows], 9, focus, questions=["报价转订单"], reserve=True)
    assert [r["url"] for r in result] == ["https://example.org/2"]


def test_missing_topics_are_distinct_and_include_candidate_focus():
    candidates = [Candidate(name=f"产品{i}", evidence_focus=f"专属能力{i}") for i in range(3)]
    result = missing_topics("中文转写、发言人区分、待办提取", candidates, [])
    bases = [question.split()[0] for question in result]
    assert len(set(bases)) == 3
    assert all(f"专属能力{i}" in question for i, question in enumerate(result))


def test_url_aliases_and_same_title_different_content():
    rows = [
        dict(title="入口", url="https://test.cn" + path, snippet=str(j) * 30)
        for j, path in enumerate(
            [
                "?TW_SCLUE=93905",
                "",
                "/en/article?id=rec1",
                "/article?id=rec1&labelTableId=A&type=articleTag",
                "/article?id=rec2",
            ]
        )
    ]
    assert select_unique(rows, 12) == [rows[0], rows[2], rows[4]]


def test_context_uses_only_cited_evidence_in_review_and_keeps_snapshots():
    rows = [source(1, "甲产品", "导航" * 400 + "采购单可追溯。"), source(2, "乙产品", "无关内容")]
    view = context(
        rows, "助手", {}, {"comparison": [{"source_ids": ["S1"], "text": "采购单可追溯"}]}
    )
    assert len(view) == 1 and "采购单可追溯" in view[0]["snippet"]
    assert len(rows[0]["snippet"]) > len(view[0]["snippet"]) and "url" not in view[0]


def test_metrics_keep_initial_mismatches_separate_from_support():
    row = dict(
        ok=True,
        covered=2,
        facts=3,
        calls=[],
        reviews=[{"approved": False}],
        revisions=[],
        stages=[],
        seconds=1,
        retries=0,
        revision_stopped=True,
        citations=dict(total=3, supported=1, checked=4, wrong=1),
    )
    summary = metrics.summarize([row])
    assert summary["ownership"] == 0.75 and summary["support"] == 1 / 3
    assert summary["coverage"] == 2 / 3 and summary["revision_stopped"] == 1
