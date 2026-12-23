import asyncio

from backend.app.agents.schemas import Candidate, Discovery, SearchRequest
from backend.app.config import get_settings
from backend.app.knowledge.evidence import number_sources
from backend.app.orchestration.web_search import (
    LiveSearch,
    clean,
    grade_source,
    match_revision,
    normalize_url,
    select_unique,
)


def test_evidence_identity_and_origin():
    candidate = Candidate(name="妙记", official_domain="example.com")
    assert grade_source("https://help.example.com/price", "妙记价格", candidate) == "A"
    assert (
        grade_source("https://cloud.example.com/developer/article/1", "妙记官方", candidate) == "D"
    )
    assert grade_source("https://notexample.com/help", "妙记官方", candidate) == "unknown"
    assert grade_source("https://36kr.com/p/1", "资讯", candidate) == "B"
    assert grade_source("https://foo.cnblogs.com/1", "妙记官方", candidate) == "C"
    assert (
        normalize_url("https://EXAMPLE.com:443/x/?utm_source=test&b=2&a=1#part")
        == "https://example.com/x?a=1&b=2"
    )
    text = "妙记提供根据会议录音生成待办清单并标记所属负责人的能力。" * 5
    rows = clean(
        [
            dict(title="妙记", url=url, snippet=s)
            for url, s in [
                ("https://example.com/news", text),
                ("https://example.com/news?utm_medium=ad", "另一段文字"),
                ("https://example.org/copy", text + "转载"),
                ("ftp://example.com/news", "无效链接"),
                ("https://example.com/other", "其他产品的说明"),
            ]
        ],
        "查询",
        candidate,
    )
    assert len(select_unique(rows, 12)) == 2
    original = number_sources([], rows[:1], [])
    added = select_unique(rows, 9, original)
    merged = number_sources(original, added, [])
    assert merged[0] == original[0] and [r["id"] for r in merged] == ["S1", "S2"]


async def test_two_stage_parallel_and_bounded_search(monkeypatch):
    monkeypatch.setattr(get_settings(), "web_snippet_chars", 200)
    monkeypatch.setattr(get_settings(), "web_research_limit", 3)
    calls = []
    active = peak = 0
    names = ["Alpha", "Bravo", "Charlie"]

    async def fetch(query, *, max_results, **filters):
        nonlocal active, peak
        calls.append((query, max_results))
        active += 1
        peak = max(active, peak)
        await asyncio.sleep(0)
        active -= 1
        if max_results == 8:
            return [dict(title="产品对比", url="https://news.test/", snippet="Alpha Bravo Charlie")]
        name = query.split()[0]
        page = "upload" if "官方文档" in query else "pricing"
        return [
            dict(
                title=f"{name} 官网",
                url=f"https://{name}.test/{page}",
                snippet=f"{name} {page} 文档 " * 40,
            ),
            dict(title="其他产品", url="https://unrelated.test", snippet="无关"),
        ]

    async def ask(schema, prompt):
        assert schema is Discovery and "人工核查答案" not in prompt
        return Discovery(
            candidates=[Candidate(name=n, official_domain=n.lower() + ".test") for n in names]
        )

    live = LiveSearch(fetch)
    case = {"idea": "软件", "research_focus": "定价", "review": "人工核查答案"}
    first = await live.initial(case, ask)
    assert peak == 3 and [n for _, n in calls] == [8, 4, 4, 4]
    assert {r["competitor"] for r in first} == set(names)
    assert all(r["grade"] == "A" and len(r["snippet"]) <= 200 for r in first)
    assert await live.initial(case, ask) == first
    requests = [SearchRequest(competitor=n, question="上传") for n in names]
    extra = await live.supplement(requests, first)
    assert len(calls) == 7 and len(extra) == 3
    assert all("官方文档" in query for query, _ in calls[4:])


def test_match_uses_actual_evidence_not_query_or_other_competitor():
    pool = [
        dict(
            title="甲产品",
            competitor="甲产品",
            snippet="支持本地 MP3 上传",
            url="https://a.test",
            query="价格",
            grade="B",
        ),
        dict(
            title="乙产品",
            competitor="乙产品",
            snippet="套餐价格",
            url="https://b.test",
            query="价格",
            grade="A",
        ),
    ]
    questions = [
        SearchRequest(competitor="甲产品", question=q) for q in ("是否支持 MP3 上传", "套餐价格")
    ]
    rows, gaps = match_revision(pool, questions)
    assert rows == pool[:1] and len(gaps) == 1 and "套餐价格" in gaps[0]
    assert match_revision(pool, questions) == (rows, gaps)
