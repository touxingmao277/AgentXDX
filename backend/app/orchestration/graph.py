import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from functools import partial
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
from backend.app.agents.structured import invoke_structured
from backend.app.application.task_errors import KnowledgeError, TaskCancelled, TavilySearchError
from backend.app.config import StructuredOutputMethod
from backend.app.knowledge.evidence import GUARD, number_sources, reference
from backend.app.orchestration.citations import context, unique_gaps, verify
from backend.app.orchestration.review import RESEARCH_FIELDS, before_revision, enforce
from backend.app.orchestration.web_search import supplemental_requests

SearchFunction = Callable[..., Awaitable[tuple[list[dict], list[str]]]]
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
    research_checks: list[dict]
    analysis_checks: list[dict]
    before_revision: dict
    revision_stopped: bool
    revision_no_new_evidence: bool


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
        lines.extend(
            [
                f"### {competitor.name}",
                competitor.overview.markdown(),
                f"目标用户：{competitor.target_users.markdown()}",
                "主要功能："
                + ("、".join(f.markdown() for f in competitor.key_features) or "资料不足"),
                "差异点："
                + ("、".join(f.markdown() for f in competitor.differentiators) or "待核实"),
                "",
            ]
        )
    lines.append("## 竞品比较")
    for row in report.analysis.comparison:
        lines.append("- " + row.markdown())
    lines.extend(["", "## MVP 建议", f"**目标用户：** {report.product_proposal.target_user}"])
    lines.append(f"**核心场景：** {report.product_proposal.primary_scenario}")
    lines.extend(f"- {feature}" for feature in report.product_proposal.mvp_features)
    lines.extend(["", "## 待验证假设"])
    lines.extend(f"- {item}" for item in report.product_proposal.assumptions)
    lines.extend(["", "## 质疑与证据缺口"])
    concerns = report.critique.concerns + report.critique.unsupported_claims
    if not report.critique.approved:
        lines.append("**审核未通过，下列问题仍需核实。**")
    lines.extend(f"- {item}" for item in unique_gaps(concerns + report.limitations))
    lines.extend(["", "## 来源"])
    lines.extend(reference(item) for item in report.sources)
    return "\n".join(lines).strip() + "\n"


def build_research_graph(
    model: Any,
    search: SearchFunction,
    progress: ProgressFunction,
    retry_limit: int = 1,
    checkpointer: Any | None = None,
    check_cancelled: Callable[[], Awaitable[bool]] | None = None,
    observe: Callable[[str, dict], None] | None = None,
    replay: bool = False,
    source_mode: str = "web",
    search_documents: Callable | None = None,
    output_method: StructuredOutputMethod = "auto",
):
    guard = GUARD
    ask = partial(invoke_structured, model, method=output_method, observe=observe)

    async def research(state: ResearchState) -> dict[str, Any]:
        await _ensure_not_cancelled(check_cancelled)
        await progress("research", "正在准备研究资料")
        query = f"{state['idea']} 竞品 产品 功能"
        for field in ("target_market", "research_focus"):
            if state.get(field):
                query += f" {state[field]}"
        requests = []
        edit_only = bool(
            state.get("revision_request")
            and not state.get("critique", {}).get("search_requests")
            and (
                RESEARCH_FIELDS.search(state["revision_request"])
                or state["revision_request"].startswith("删除或收窄")
            )
        )
        if state.get("revision_request") and not edit_only:
            await progress("research", "根据审核意见补充搜索资料")
            query += f" {state['revision_request']}"
            if source_mode != "documents":
                requests = supplemental_requests(state)
        warnings = []

        async def web():
            if source_mode == "documents":
                return []
            await progress(
                "research", "正在读取固定资料" if replay else "正在通过 Tavily 搜索竞品和公开资料"
            )
            try:
                rows, gaps = await search(state, ask, requests)
                warnings.extend(gaps)
                return rows
            except TavilySearchError:
                if source_mode == "combined":
                    warnings.append("联网搜索不可用，本次仅使用会话资料")
                    return []
                raise

        async def local():
            if source_mode == "web":
                return []
            try:
                result = await search_documents(query)
            except KnowledgeError as exc:
                if source_mode != "combined":
                    raise
                warnings.append(str(exc))
                return []
            warnings.extend(result.warnings)
            if not result.hits:
                warnings.append("所选资料中未检索到足够证据")
            return result.hits

        if source_mode != "web":
            await progress("research", "正在检索勾选的会话资料")
        results, hits = ([], []) if edit_only else await asyncio.gather(web(), local())
        if source_mode != "web":
            await progress("research", f"本轮检索获得 {len(hits)} 条文档摘录")
        for warning in warnings:
            await progress("research", warning)
        sources = number_sources(state.get("sources", []), results, hits)
        no_new_evidence = bool(
            state.get("revision_request")
            and not edit_only
            and len(sources) == len(state.get("sources", []))
        )
        if no_new_evidence:
            await progress("research", "本轮补搜未获得新增证据，改为删除或收窄无依据断言")
        if not sources and source_mode != "web":
            raise KnowledgeError("，".join(warnings) or "资料不足，无法生成研究报告")
        await progress("research", f"搜索完成，找到 {len(sources)} 条资料，正在识别竞品")
        prompt = (
            guard + "你是竞品研究员。只根据给定搜索资料识别最多三款竞品。不得补造事实；"
            "概览、目标用户、每个功能和差异点各用一条独立的 text 陈述，分别填入自己的 "
            "source_ids，不能只给竞品整体引用。资料不足请列入 evidence_gaps。\n"
            'overview 和 target_users 都必须分别输出 {"text":"摘录中可核实的一项陈述",'
            '"source_ids":["S1"]} 结构，编号使用本产品的真实证据。禁止字符串简写。'
            "每项只写一个短事实，尽量沿用原文，保留数字的条件。不得跨产品或跨模块拼接。"
            "没有依据时写资料未披露且引用留空，目标用户推断放入缺口。"
            "origin 表示来源主体，vendor_candidate 表示候选厂商域名，page_type 表示页面类型。"
            "A 为候选厂商功能资料，B 为机构或白皮书，C 为文章、营销或测评，D 为社区。"
            "section 只代表页面中与该产品有关的小节。产品限制与定价优先核对帮助文档及价格页。"
            "仍须核对原文，不能将测评意见当作产品事实。无证据的内容保留缺口，禁止推断。\n"
            f"审核要求：{state.get('revision_request', '')}\n检索缺口：{warnings}\n"
            f"产品想法：{state['idea']}\n目标市场：{state.get('target_market', '')}\n"
            f"研究重点：{state.get('research_focus', '')}\n"
            f"搜索资料：{context(sources, query)}"
        )
        if no_new_evidence:
            prompt += (
                "\n本轮补搜没有新增证据。你必须基于现有资料重写竞品事实：删除或收窄无法由资料支持的内容，"
                "不得保留或换说法保留未证实的数字、绝对化结论和推断，也不得新增没有来源的事实；"
                "上一轮要求补充证据但资料没有提供的内容，只能写入 evidence_gaps，不能编造。\n"
                f"必须移除或收窄的断言：{state.get('critique', {}).get('unsupported_claims', [])}"
            )
        findings = await ask(ResearchFindings, prompt)
        await progress("research", f"已整理 {len(findings.competitors)} 款候选竞品及来源")
        findings.evidence_gaps.extend(warnings)
        checks = verify(findings, sources)
        updated = {"sources": sources, "findings": _json(findings), "research_checks": checks}
        if no_new_evidence:
            updated["revision_no_new_evidence"] = True
        return updated

    async def analyze(state: ResearchState) -> dict[str, Any]:
        await _ensure_not_cancelled(check_cancelled)
        await progress("analysis", "正在比较竞品差异")
        result = await ask(
            CompetitorAnalysis,
            guard + "你是产品分析师。comparison 中每项写一条包含竞品名的比较事实 text 和对应 "
            "source_ids。分析判断放在 market_patterns 和 opportunities，证据不足列入缺口。\n"
            "每项只比较一个产品的一项能力，禁止将待核实、无引用的描述当作事实。"
            f"想法：{state['idea']}\n"
            f"竞品：{state.get('findings', {})}\n"
            f"研究重点：{state.get('research_focus', '')}\n"
            f"来源：{context(state['sources'], state['idea'], state['findings'])}"
            f"\n审核意见：{state.get('revision_request', '')}",
        )
        await progress("analysis", "竞品对比已整理，正在交给产品 Agent")
        checks = verify(result, state["sources"], state["findings"]["competitors"])
        return {"analysis": _json(result), "analysis_checks": checks}

    async def propose(state: ResearchState) -> dict[str, Any]:
        await _ensure_not_cancelled(check_cancelled)
        await progress("product", "正在形成第一版产品建议")
        result = await ask(
            ProductProposal,
            "你是产品经理。基于用户想法和竞品分析提出可验证的 MVP 建议。建议与事实分开，"
            "不确定的业务前提放入 assumptions。\n"
            f"想法：{state['idea']}\n目标市场：{state.get('target_market', '')}\n"
            f"研究重点：{state.get('research_focus', '')}\n"
            f"竞品分析：{state.get('analysis', {})}"
            f"\n审核意见：{state.get('revision_request', '')}",
        )
        await progress("product", "产品建议已生成，正在交给质疑 Agent")
        return {"proposal": _json(result)}

    async def critique(state: ResearchState) -> dict[str, Any]:
        await _ensure_not_cancelled(check_cancelled)
        await progress("critique", "正在检查来源与未验证假设")
        evidence = context(state["sources"], state["idea"], state["findings"], state["analysis"])
        prompt = (
            guard + "你是严格的证据审查者。逐条核对竞品及比较事实的来源编号与对应摘录，"
            "列出未经支持的断言、"
            "冲突和资料缺口。只有发现会影响核心结论、且能用公开资料补充或能具体修正的错误才建议返工；"
            "尚需访谈验证的假设、需要内部资料的细节或非核心的补充要求，直接写入 concerns，"
            "不阻断通过，也不要放进 search_requests 或 unsupported_claims。"
            "revision_target 只能是 none、research、analysis、product；"
            "改竞品概览、用户、功能、差异点回 research，改比较回 analysis，改方案回 product。"
            "只在需要新证据时给出最多三条 search_requests。每条只问一个动作和对象，"
            "不引入需求未指定的厂商或型号，不把建议的 MVP 当成竞品已实现的功能。"
            "unsupported_claims 只列必须移除的事实原句。普通限制写 concerns。"
            "通过时不得有未处理的断言或修改请求。逐条写明竞品原名 competitor 和"
            "可检索的具体问题 question。其他情况返回空列表。"
            "需要返工时提供具体 revision_request，否则设为 none。\n"
            f"上轮要求：{state.get('revision_request', '')}\n"
            f"来源：{evidence}\n"
            f"竞品：{state.get('findings', {})}\n"
            f"分析：{state.get('analysis', {})}\n方案：{state.get('proposal', {})}"
        )
        if state.get("revision_no_new_evidence"):
            prompt += (
                "\n上一轮补搜没有获得新增证据。本轮不得再提出 search_requests；"
                "请核对上一轮要求删除或收窄的断言是否已从事实字段消失。"
                "仍无法用现有资料确认的细节写入 concerns，不阻断通过；"
                "但如果报告中仍有作为确定事实保留且没有依据的核心断言，"
                "仍需不通过并在 unsupported_claims 列出原句。"
            )
        result = await ask(Critique, prompt)
        await progress("critique", "来源检查完成，正在判断是否需要补充资料")
        enforce(result, state)
        if observe:
            observe("critique", _json(result))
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
        if observe:
            observe("revise", {"target": target, "reason": request})
        await progress(target, f"审核发现需要修正：{request[:160]}")
        return {
            "retry_count": state.get("retry_count", 0) + 1,
            "before_revision": before_revision(state),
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
            limitations=unique_gaps(findings.evidence_gaps + analysis.evidence_gaps),
            citation_checks=state.get("research_checks", []) + state.get("analysis_checks", []),
            revision_stopped=state.get("revision_stopped", False),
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
    graph.add_conditional_edges(
        "research",
        lambda state: "report" if state.get("revision_stopped") else "analysis",
        {"report": "report", "analysis": "analysis"},
    )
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
