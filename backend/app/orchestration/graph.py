from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from backend.app.agents.schemas import (
    CompetitorAnalysis,
    Critique,
    ProductProposal,
    ResearchFindings,
    ResearchReport,
)
from backend.app.application.task_errors import TaskCancelled, TavilySearchError

SearchFunction = Callable[[str], Awaitable[list[dict[str, Any]]]]
ProgressFunction = Callable[[str, str], Awaitable[None]]


class ResearchState(TypedDict, total=False):
    task_id: str
    idea: str
    target_market: str
    sources: list[dict[str, str]]
    findings: dict[str, Any]
    analysis: dict[str, Any]
    proposal: dict[str, Any]
    critique: dict[str, Any]
    report: dict[str, Any]
    retry_count: int
    revision_request: str
    markdown: str
    research_focus: str


async def _ensure_not_cancelled(check_cancelled: Callable[[], Awaitable[bool]] | None) -> None:
    if check_cancelled and await check_cancelled():
        raise TaskCancelled("研究任务已取消")


def _json(model: Any) -> dict[str, Any]:
    return model.model_dump(mode="json")


def _render_markdown(report: ResearchReport) -> str:
    lines = [
        f"# 竞品调研与产品建议：{report.idea}",
        "",
        f"- 目标市场：{report.target_market or '未指定'}",
        f"- 研究重点：{report.research_focus or '未指定'}",
        f"- 调研时间：{report.researched_at}",
        "",
        "## 竞品概览",
    ]
    for competitor in report.competitors:
        refs = " ".join(f"[{source_id}]" for source_id in competitor.source_ids)
        lines.extend(
            [
                f"### {competitor.name} {refs}",
                competitor.overview,
                f"目标用户：{competitor.target_users}",
                "主要功能：" + ("、".join(competitor.key_features) or "资料不足"),
                "差异点：" + ("、".join(competitor.differentiators) or "待核实"),
                "",
            ]
        )
    lines.append("## 竞品比较")
    for row in report.analysis.comparison:
        lines.append("- " + "；".join(f"{key}：{value}" for key, value in row.items()))
    lines.extend(["", "## MVP 建议", f"**目标用户：** {report.product_proposal.target_user}"])
    lines.append(f"**核心场景：** {report.product_proposal.primary_scenario}")
    lines.extend(f"- {feature}" for feature in report.product_proposal.mvp_features)
    lines.extend(["", "## 待验证假设"])
    lines.extend(f"- {item}" for item in report.product_proposal.assumptions)
    lines.extend(["", "## 质疑与证据缺口"])
    concerns = report.critique.concerns + report.critique.unsupported_claims
    lines.extend(f"- {item}" for item in concerns)
    lines.extend(f"- {item}" for item in report.limitations)
    lines.extend(["", "## 来源"])
    lines.extend(f"- [{item['id']}] [{item['title']}]({item['url']})" for item in report.sources)
    return "\n".join(lines).strip() + "\n"


def build_research_graph(
    model: Any,
    search: SearchFunction,
    progress: ProgressFunction,
    retry_limit: int = 1,
    checkpointer: Any | None = None,
    check_cancelled: Callable[[], Awaitable[bool]] | None = None,
):
    async def research(state: ResearchState) -> dict[str, Any]:
        await _ensure_not_cancelled(check_cancelled)
        await progress("research", "正在搜索公开资料")
        query = f"{state['idea']} 竞品 产品 功能"
        if state.get("target_market"):
            query += f" {state['target_market']}"
        if state.get("research_focus"):
            query += f" {state['research_focus']}"
        if state.get("revision_request"):
            await progress("research", "根据审核意见补充搜索资料")
            query += f" {state['revision_request']}"
        await progress("research", "正在通过 Tavily 搜索竞品和公开资料")
        try:
            results = await search(query)
        except Exception as exc:
            raise TavilySearchError(str(exc)) from exc
        await progress("research", f"搜索完成，找到 {len(results)} 条资料，正在识别竞品")
        sources = [
            {
                "id": f"S{index}",
                "title": str(item.get("title", "未命名来源")),
                "url": str(item.get("url", "")),
                "snippet": str(item.get("snippet", "")),
            }
            for index, item in enumerate(results, start=1)
        ]
        structured = model.with_structured_output(ResearchFindings)
        prompt = (
            "你是竞品研究员。只根据给定搜索资料识别最多三款竞品。不得补造事实；"
            "每个竞品的事实必须填入 source_ids。资料不足请列入 evidence_gaps。\n"
            f"产品想法：{state['idea']}\n目标市场：{state.get('target_market', '')}\n"
            f"搜索资料：{sources}"
        )
        findings = await structured.ainvoke(prompt)
        await progress("research", f"已整理 {len(findings.competitors)} 款候选竞品及来源")
        valid_ids = {source["id"] for source in sources}
        for competitor in findings.competitors:
            competitor.source_ids = [
                source_id for source_id in competitor.source_ids if source_id in valid_ids
            ]
            if not competitor.source_ids:
                findings.evidence_gaps.append(f"{competitor.name} 缺少可核对的来源，相关描述待验证")
        return {"sources": sources, "findings": _json(findings)}

    async def analyze(state: ResearchState) -> dict[str, Any]:
        await _ensure_not_cancelled(check_cancelled)
        await progress("analysis", "正在比较竞品差异")
        structured = model.with_structured_output(CompetitorAnalysis)
        result = await structured.ainvoke(
            "你是产品分析师。区分来源事实与分析判断；只使用竞品与来源编号，证据不足列入缺口。\n"
            f"想法：{state['idea']}\n"
            f"竞品：{state.get('findings', {})}\n"
            f"研究重点：{state.get('research_focus', '')}\n"
            f"来源：{state.get('sources', [])}"
            f"\n审核意见：{state.get('revision_request', '')}"
        )
        await progress("analysis", "竞品对比已整理，正在交给产品 Agent")
        return {"analysis": _json(result)}

    async def propose(state: ResearchState) -> dict[str, Any]:
        await _ensure_not_cancelled(check_cancelled)
        await progress("product", "正在形成第一版产品建议")
        structured = model.with_structured_output(ProductProposal)
        result = await structured.ainvoke(
            "你是产品经理。基于用户想法和竞品分析提出可验证的 MVP 建议。建议与事实分开，"
            "不确定的业务前提放入 assumptions。\n"
            f"想法：{state['idea']}\n目标市场：{state.get('target_market', '')}\n"
            f"研究重点：{state.get('research_focus', '')}\n"
            f"竞品分析：{state.get('analysis', {})}"
            f"\n审核意见：{state.get('revision_request', '')}"
        )
        await progress("product", "产品建议已生成，正在交给质疑 Agent")
        return {"proposal": _json(result)}

    async def critique(state: ResearchState) -> dict[str, Any]:
        await _ensure_not_cancelled(check_cancelled)
        await progress("critique", "正在检查来源与未验证假设")
        structured = model.with_structured_output(Critique)
        result = await structured.ainvoke(
            "你是严格的证据审查者。核对所有竞品事实是否有来源编号，列出未经支持的断言、"
            "冲突和资料缺口。只有发现会影响核心结论、且能具体修复的问题才建议返工；"
            "尚需访谈验证的假设或无法解决的资料缺口直接列出，不应触发返工。"
            "revision_target 只能是 none、research、analysis、product；"
            "research 表示必须针对关键事实补充搜索；analysis 或 product 表示基于已有资料定向修改。"
            "需要返工时提供具体 revision_request，否则设为 none。\n"
            f"来源：{state.get('sources', [])}\n竞品：{state.get('findings', {})}\n"
            f"分析：{state.get('analysis', {})}\n方案：{state.get('proposal', {})}"
        )
        await progress("critique", "来源检查完成，正在判断是否需要补充资料")
        return {"critique": _json(result)}

    def route_after_critique(state: ResearchState) -> str:
        critique_data = state.get("critique", {})
        retry_count = state.get("retry_count", 0)
        target = critique_data.get("revision_target", "none")
        if (
            not critique_data.get("approved", False)
            and target in {"research", "analysis", "product"}
            and critique_data.get("revision_request", "").strip()
            and retry_count < retry_limit
        ):
            return target
        return "report"

    async def revise(state: ResearchState) -> dict[str, Any]:
        target = state.get("critique", {}).get("revision_target", "none")
        request = state.get("critique", {}).get("revision_request", "")
        await progress(target, f"审核发现需要修正：{request[:160]}")
        return {
            "retry_count": state.get("retry_count", 0) + 1,
            "revision_request": state.get("critique", {}).get("revision_request", "补充缺失来源"),
        }

    def route_revision(state: ResearchState) -> str:
        return state.get("critique", {}).get("revision_target", "report")

    async def report(state: ResearchState) -> dict[str, Any]:
        await _ensure_not_cancelled(check_cancelled)
        await progress("report", "正在整理带来源的研究报告")
        findings = ResearchFindings.model_validate(state.get("findings", {}))
        analysis = CompetitorAnalysis.model_validate(state.get("analysis", {}))
        proposal = ProductProposal.model_validate(state.get("proposal", {}))
        critique_result = Critique.model_validate(state.get("critique", {}))
        report_model = ResearchReport(
            idea=state["idea"],
            target_market=state.get("target_market", ""),
            research_focus=state.get("research_focus", ""),
            researched_at=datetime.now(UTC).isoformat(),
            competitors=findings.competitors,
            analysis=analysis,
            product_proposal=proposal,
            critique=critique_result,
            sources=state.get("sources", []),
            limitations=findings.evidence_gaps + analysis.evidence_gaps,
        )
        return {"report": _json(report_model), "markdown": _render_markdown(report_model)}

    graph = StateGraph(ResearchState)
    graph.add_node("research", research)
    graph.add_node("analysis", analyze)
    graph.add_node("product", propose)
    graph.add_node("critique", critique)
    graph.add_node("revise", revise)
    graph.add_node("report", report)
    graph.add_edge(START, "research")
    graph.add_edge("research", "analysis")
    graph.add_edge("analysis", "product")
    graph.add_edge("product", "critique")
    graph.add_conditional_edges(
        "critique",
        route_after_critique,
        {"research": "revise", "analysis": "revise", "product": "revise", "report": "report"},
    )
    graph.add_conditional_edges(
        "revise",
        route_revision,
        {"research": "research", "analysis": "analysis", "product": "product"},
    )
    graph.add_edge("report", END)
    return graph.compile(checkpointer=checkpointer or InMemorySaver())
