"""审核意见约束和返工复核。"""

import re

from backend.app.orchestration.search_quality import compact, keywords

RESEARCH_FIELDS = re.compile(
    r"overview|target_users|key_features|differentiators|产品概览|竞品概览|竞品介绍|竞品目标用户"
    r"|核心功能字段|差异点字段",
    re.I,
)
SECTIONS = {"research": "findings", "analysis": "analysis", "product": "proposal"}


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
    checks = state.get("research_checks", []) + state.get("analysis_checks", [])
    # 被移除的错引、无效编号、缺少来源的量化结论不能被模型的通过标志掩盖。
    blocking = [
        c
        for c in checks
        if not c["supported"]
        and (
            c["wrong"] or c["invalid"] or re.search(r"\d+(?:\.\d+)?[%％]|准确率|最广泛", c["text"])
        )
    ]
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
