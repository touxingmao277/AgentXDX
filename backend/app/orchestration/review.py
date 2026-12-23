"""审核意见约束和返工复核。"""

import re

from backend.app.orchestration.search_quality import compact, keywords

RESEARCH_FIELDS = re.compile(
    r"overview|target_users|key_features|differentiators|产品概览|竞品概览|竞品介绍|竞品目标用户"
    r"|核心功能字段|差异点字段",
    re.I,
)
SECTIONS = {"research": "findings", "analysis": "analysis", "product": "proposal"}
HARD_TEXT = re.compile(r"\d+(?:\.\d+)?[%％]|准确率|最广泛")


def actionable(request):
    return compact(request) not in {"", "none", "无", "无需修改", "无需返工", "不需要返工"}


def claims(state):
    for c in state.get("findings", {}).get("competitors", []):
        for f in [c["overview"], c["target_users"], *c["key_features"], *c["differentiators"]]:
            yield "research", f
    for f in state.get("analysis", {}).get("comparison", []):
        yield "analysis", f


def relevant_claims(state, review):
    issues = review.get("unsupported_claims", [])
    for node, f in claims(state):
        text = compact(f["text"])
        if any(
            compact(issue)
            and (
                compact(issue) in text
                or text in compact(issue)
                or len(keywords(issue) & keywords(f["text"])) >= max(3, len(keywords(issue)) * 0.65)
            )
            for issue in issues
        ):
            yield node, f


def enforce(result, state):
    """将可执行的未解决项视为阻断，普通 concerns 可保留为非阻断限制。"""
    exhausted = bool(state.get("revision_no_new_evidence"))
    if exhausted and result.search_requests:
        # 补搜已经尝试过且没有新增证据，剩余缺口只能作为限制，不再阻断。
        result.concerns.extend(
            f"未能在固定资料中补充：{item.competitor} {item.question}"
            for item in result.search_requests
        )
        result.search_requests = []
    if exhausted and result.unsupported_claims:
        # 只保留仍存在于当前研究/分析事实中的待移除断言，避免旧返工要求重复阻断。
        present = [fact for _, fact in claims(state)]

        def still_present(issue):
            issue_key = compact(issue)
            return bool(issue_key) and any(
                issue_key in compact(fact["text"])
                or compact(fact["text"]) in issue_key
                or len(keywords(issue) & keywords(fact["text"]))
                >= max(3, len(keywords(issue)) * 0.65)
                for fact in present
            )

        result.unsupported_claims = [
            issue for issue in result.unsupported_claims if still_present(issue)
        ]
    checks = state.get("research_checks", []) + state.get("analysis_checks", [])
    # 被移除的错引、无效编号、缺少来源的量化结论不能被模型的通过标志掩盖。
    blocking = [
        c
        for c in checks
        if not c["supported"] and (c["wrong"] or c["invalid"] or HARD_TEXT.search(c["text"]))
    ]
    # 已做过一轮返工后，仍保留来源的硬错误或数字/绝对化断言继续阻断；
    # 错引已从事实中移除、仅剩待核实表述的情况改为限制说明。
    hard_blocking = [c for c in blocking if c.get("retained") or HARD_TEXT.search(c["text"])]
    if blocking:
        result.approved = False
        result.unsupported_claims = list(
            dict.fromkeys(result.unsupported_claims + [c["text"] for c in blocking])
        )
        if not result.search_requests and not state.get("before_revision"):
            target = "research" if any(c["field"] != "comparison" for c in blocking) else "analysis"
            result.revision_target = target
            detail = "；".join(
                f"{'/'.join(c['owners'])} {c['field']} {c['text'][:85]}" for c in blocking[:4]
            )
            result.revision_request = (
                "删除或收窄无证据断言：" + detail + "。" + result.revision_request
            )
    request = result.revision_request
    if result.unsupported_claims or actionable(request) or result.search_requests:
        result.approved = False
    if result.search_requests and not actionable(request):
        result.revision_target = "research"
        result.revision_request = "；".join(x.question for x in result.search_requests)
        request = result.revision_request
    if not result.approved and actionable(request):
        if RESEARCH_FIELDS.search(request) or (
            result.revision_target != "research"
            and any(node == "research" for node, _ in relevant_claims(state, result.model_dump()))
        ):
            result.revision_target = "research"
    if not result.approved and result.unsupported_claims and not actionable(request):
        result.revision_request = "删除或收窄无证据断言：" + "；".join(result.unsupported_claims)
        result.revision_target = next(
            (node for node, _ in relevant_claims(state, result.model_dump())), "none"
        )
    previous = state.get("before_revision")
    if previous and result.approved:
        target = previous["target"]
        if state.get(SECTIONS[target]) == previous["section"]:
            result.approved = False
            result.concerns.append("返工目标内容未发生变化，不能确认修复")
        if any(f in previous["blocked"] for _, f in claims(state)):
            result.approved = False
            result.concerns.append("上一轮要求修正的事实与引用仍未变化")
    if (
        previous
        and not hard_blocking
        and state.get(SECTIONS[previous["target"]]) != previous["section"]
        and not any(f in previous["blocked"] for _, f in claims(state))
    ):
        # 已完成一轮返工。真正的硬错误仍由上面的 blocking/hard_blocking 拦截；
        # 其余模型仍存疑的表述降级为限制说明，不再阻断最终报告。
        if result.unsupported_claims:
            result.concerns.extend(
                f"未能在现有资料中核实：{claim}" for claim in result.unsupported_claims
            )
            result.unsupported_claims = []
        if result.search_requests:
            result.concerns.extend(
                f"未能在现有资料中补充：{item.competitor} {item.question}"
                for item in result.search_requests
            )
            result.search_requests = []
        if actionable(result.revision_request):
            result.concerns.append(f"未能解决：{result.revision_request}")
        result.approved = True
        result.revision_target = "none"
        result.revision_request = ""
    if result.approved:
        result.revision_target = "none"
        result.revision_request = ""
        result.search_requests = []


def before_revision(state):
    review = state["critique"]
    target = review["revision_target"]
    return dict(
        target=target,
        section=state.get(SECTIONS[target]),
        blocked=[f for node, f in relevant_claims(state, review) if node == target],
    )
