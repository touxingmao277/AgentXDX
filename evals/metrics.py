"""评分规则 V3。单独统计原始引用归属、修正后覆盖和局部证据支持。"""

from collections import Counter

from backend.app.agents.schemas import ResearchReport, evidence_ids

AGENTS = ("research", "analysis", "product", "critique")


def ratio(numerator, denominator):
    return numerator / denominator if denominator else None


def usage(calls):
    totals = {}
    for key in ("input", "output", "cost"):
        values = [c[key] for c in calls if c[key] is not None]
        totals[key] = sum(values) if calls and len(values) == len(calls) else None
    totals["tokens"] = (
        totals["input"] + totals["output"]
        if totals["input"] is not None and totals["output"] is not None
        else None
    )
    totals["known_cost"] = sum(c["cost"] for c in calls if c["cost"] is not None)
    totals["priced_calls"] = sum(c["cost"] is not None for c in calls)
    totals["call_count"] = len(calls)
    totals["output_methods"] = dict(Counter(c["method"] for c in calls if c.get("method")))
    totals["fallbacks"] = sum(bool(c.get("fallback_from")) for c in calls)
    return totals


def grade(row):
    row.update(ok=False, covered=0, facts=0, coverage=None, **usage(row["calls"]))
    if row["error"]:
        return row
    try:
        report = ResearchReport.model_validate(row["report"])
    except ValueError:
        row["error"] = "invalid_report"
        return row
    proposal = report.product_proposal
    analysis = report.analysis
    gaps = any(gap.strip() for gap in report.limitations)
    if not (
        report.idea.strip()
        and proposal.target_user.strip()
        and proposal.primary_scenario.strip()
        and any(f.strip() for f in proposal.mvp_features)
        and (report.competitors or gaps)
        and (analysis.comparison or analysis.market_patterns or analysis.opportunities or gaps)
        and row["reviews"]
    ):
        row["error"] = "empty_report"
        return row
    valid = evidence_ids(report.sources)
    facts = {}
    for name, items in [
        *((c.name, c.facts()) for c in report.competitors),
        ("比较", analysis.comparison),
    ]:
        for fact in items:
            key = (name, fact.text.strip())
            facts[key] = facts.get(key, False) or bool(valid.intersection(fact.source_ids))
    covered = sum(facts.values())
    row.update(ok=True, covered=covered, facts=len(facts), coverage=ratio(covered, len(facts)))
    checks = report.citation_checks
    row["citations"] = dict(
        total=len(checks),
        supported=sum(c["supported"] for c in checks),
        checked=sum(c["checked"] for c in checks),
        wrong=sum(len(c["wrong"]) for c in checks),
        invalid=sum(len(c["invalid"]) for c in checks),
        missing=sum(not c["original"] for c in checks),
        weak=sum(len(c["weak"]) for c in checks),
        recovered=sum(bool(c["recovered"]) for c in checks),
    )
    row["revision_stopped"] = report.revision_stopped
    return row


def summarize(rows):
    rows = list(rows)
    valid = [r for r in rows if not r.get("fixture_error")]
    good = [r for r in rows if r["ok"]]
    reviews = [r for r in valid if r["reviews"]]
    revised = [r for r in reviews if r["revisions"]]
    covered = sum(r["covered"] for r in good)
    facts = sum(r["facts"] for r in good)
    citations = Counter()
    for r in good:
        citations.update(r.get("citations", {}))
    calls = [c for r in rows for c in r["calls"]]
    sources = [
        s
        for r in rows
        for step in r.get("searches", {}).values()
        for s in step.get("results", [])
        if s.get("grade")
    ]
    totals = usage(calls)
    agents = {}
    for name in AGENTS:
        stages = [s for r in rows for s in r["stages"] if s["agent"] == name]
        agents[name] = {
            **usage([c for c in calls if c["agent"] == name]),
            "executions": len(stages),
            "seconds": ratio(sum(s["seconds"] for s in stages), len(stages)),
            "revisions": sum(v["target"] == name for r in rows for v in r["revisions"]),
        }
    return {
        **totals,
        "n": len(rows),
        "successes": len(good),
        "valid": len(valid),
        "fixture_errors": len(rows) - len(valid),
        "success": ratio(len(good), len(valid)),
        "overall_success": ratio(len(good), len(rows)),
        "fixture_coverage": ratio(len(valid), len(rows)),
        "search_count": sum(r.get("search_count", 0) for r in rows),
        "official_share": ratio(sum(s["grade"] == "A" for s in sources), len(sources)),
        "vendor_share": ratio(
            sum(s.get("origin") == "vendor_candidate" for s in sources),
            sum("origin" in s for s in sources),
        ),
        "review_pass": ratio(sum(r["reviews"][-1]["approved"] for r in good), len(good)),
        "repair_success": ratio(
            sum(len(r["reviews"]) > 1 and r["reviews"][-1]["approved"] for r in revised),
            len(revised),
        ),
        "covered": covered,
        "facts": facts,
        "coverage": ratio(covered, facts),
        "citations": dict(citations),
        "ownership": ratio(citations["checked"] - citations["wrong"], citations["checked"]),
        "support": ratio(citations["supported"], citations["total"]),
        "revision_stopped": sum(bool(r.get("revision_stopped")) for r in good),
        "no_facts": sum(not r["facts"] for r in good),
        "reviewed": len(reviews),
        "revised": len(revised),
        "revision": ratio(len(revised), len(reviews)),
        "approved_after_revision": sum(
            len(r["reviews"]) > 1 and r["reviews"][-1]["approved"] for r in revised
        ),
        "unapproved": sum(not r["reviews"][-1]["approved"] for r in good),
        "seconds": ratio(sum(r["seconds"] for r in good), len(good)),
        "failed_seconds": sum(r["seconds"] for r in rows if not r["ok"]),
        "agents": agents,
        "retries": sum(r["retries"] for r in rows),
        **{
            f"avg_{key}": ratio(totals[key], len(rows)) if totals[key] is not None else None
            for key in ("input", "output", "tokens", "cost")
        },
    }
