"""所有模型及搜索均用本地替身。真实队列测试仅在指定独立测试库时运行。"""

import asyncio
import os
from collections import Counter
from contextlib import asynccontextmanager

import httpx
import pytest
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult, LLMResult
from langchain_openai.chat_models.base import OpenAITimeoutError
from sqlalchemy import text

from backend.app.agents.schemas import Competitor, Fact, SearchRequest, evidence_ids
from backend.app.workers import research
from evals.research import metrics, runner, storage
from evals.research.execution import NoFixture, Trace
from evals.research.report import render


@pytest.fixture
def local_files(monkeypatch, tmp_path):
    monkeypatch.setattr(storage, "RESULTS", tmp_path / "results")
    monkeypatch.setattr(storage, "BASELINES", tmp_path / "baselines")
    monkeypatch.setattr(runner, "FIXTURES", tmp_path / "fixtures")
    monkeypatch.setattr(research.settings, "openai_model", "example-model")
    monkeypatch.setattr(research.settings, "openai_structured_output_method", "auto")
    monkeypatch.setattr(research.settings, "openai_api_key", "fake")
    monkeypatch.setattr(research.settings, "openai_base_url", "http://127.0.0.1:1/v1")


def test_dataset_fixed_and_balanced():
    cases = storage.dataset()
    assert list(cases) == [f"case_{i:03d}" for i in range(1, 31)]
    assert Counter(r["difficulty"] for r in cases.values()) == dict(easy=10, medium=10, hard=10)
    assert list(Counter(r["industry"] for r in cases.values()).values()) == [5] * 6
    assert all(r["review"] and r["idea"] and r["research_focus"] for r in cases.values())


def test_citations_need_valid_evidence_and_legacy_refs_are_not_inherited():
    assert evidence_ids(
        [
            {"id": "S1", "url": "https://example.org", "snippet": "ok"},
            {"id": "S2", "url": "https://example.org", "snippet": " "},
            {"id": "S3", "url": "", "snippet": "missing url"},
        ]
    ) == {"S1"}
    legacy = Competitor(name="X", overview="介绍", target_users="用户", source_ids=["S1"])
    assert all(not fact.source_ids for fact in legacy.facts())
    assert "[S1]" in Fact(text="功能", source_ids=["S1"]).markdown()


async def test_missing_supplement_never_falls_back_to_live():
    trace = Trace({"first": {"results": []}}, "no-network", None)
    assert await trace.search({"idea": "first"}, None, []) == ([], [])
    trace.observe("revise", {"target": "research"})
    with pytest.raises(NoFixture):
        await trace.search({}, None, [SearchRequest(competitor="A", question="second")])


def test_incomplete_usage_not_zero():
    used = metrics.usage(
        [{"input": 10, "output": 3, "cost": 1}, {"input": 20, "output": None, "cost": None}]
    )
    assert used["tokens"] is used["cost"] is None
    assert used["known_cost"] == 1 and used["priced_calls"] == 1
    assert metrics.summarize([])["revision"] is None
    assert runner.price_for("not-a-model") is None


@pytest.mark.parametrize(
    "tokens,standard,cached,output",
    [
        (128000, 0.8, 0.16, 2),
        (128001, 2.4, 0.48, 20),
        (256000, 2.4, 0.48, 20),
        (256001, 4.8, 0.96, 48),
    ],
)
def test_qwen_per_request_price(tokens, standard, cached, output):
    trace = Trace({}, None, runner.price_for("qwen-plus"))
    msg = AIMessage(
        content="",
        usage_metadata={
            "input_tokens": tokens,
            "output_tokens": 100,
            "total_tokens": tokens + 100,
            "input_token_details": {"cache_read": 1000},
        },
    )
    trace.on_chat_model_start({}, [], run_id="request")
    trace.on_llm_end(LLMResult(generations=[[ChatGeneration(message=msg)]]), run_id="request")
    call = trace.calls["request"]
    assert call["cached_input"] == 1000
    assert call["cost"] == pytest.approx(
        ((tokens - 1000) * standard + 1000 * cached + 100 * output) / 1_000_000
    )


def test_invalid_arguments_and_partial_baseline(local_files):
    with pytest.raises(ValueError):
        storage.promote({"complete": False})
    for argv in (
        ["--mode", "live", "--cases", "case_999"],
        ["--mode", "replay", "--limit", "1"],
        ["--mode", "live", "--limit", "1", "--cases", "case_001"],
        ["--resume", "invalid", "--limit", "2"],
    ):
        with pytest.raises(SystemExit):
            runner.main(argv)


def fake_row(case):
    return metrics.grade(
        {
            "id": case["id"],
            "idea": case["idea"],
            "error": None,
            "calls": [{"agent": "analysis", "input": 10, "output": 5, "cost": 0.01}],
            "stages": [],
            "reviews": [{"approved": True}],
            "revisions": [],
            "errors": [],
            "seconds": 1,
            "retries": 0,
            "searches": {"first": {"results": []}},
            "report": {
                "idea": case["idea"],
                "target_market": "中国",
                "researched_at": "now",
                "competitors": [],
                "limitations": ["资料不足"],
                "sources": [],
                "analysis": {},
                "critique": {"approved": True},
                "product_proposal": {
                    "target_user": "用户",
                    "primary_scenario": "场景",
                    "mvp_features": ["待验证功能"],
                },
            },
        }
    )


async def test_batch_resume_baselines_replay_and_compare(local_files, monkeypatch):
    seen = []

    @asynccontextmanager
    async def offline():
        yield None

    async def simulate(env, case, fixed, url, price):
        seen.append(case["id"])
        if len(seen) == 3:
            raise InterruptedError()
        row = fake_row(case)
        if case["id"] == "case_001":
            row["calls"][0].update(method="function_calling", fallback_from="json_schema")
            row["calls"].insert(
                0, dict(agent="analysis", method="json_schema", input=None, output=None, cost=None)
            )
            row.update(metrics.usage(row["calls"]))
        if case["id"] == "case_002":
            row.update(ok=False, error="task_timeout")
        return row

    monkeypatch.setattr(runner, "environment", offline)
    monkeypatch.setattr(runner, "execute", simulate)
    parse = runner.parser().parse_args
    with pytest.raises(InterruptedError):
        await runner.start(parse(["--mode", "live"]))
    run_id = next(storage.RESULTS.iterdir()).name
    first = storage.load_run(run_id)
    assert len(first["rows"]) == 2 and not first["complete"]
    assert first["structured_output_method"] == "auto"
    assert first["summary"]["fallbacks"] == 1 and first["summary"]["retries"] == 0
    doc = render(first)
    assert "function_calling × 1" in doc and "降级 1 次" in doc
    with monkeypatch.context() as patch:
        patch.setattr(research.settings, "openai_structured_output_method", "json_mode")
        with pytest.raises(ValueError, match="输出模式"):
            await runner.start(parse(["--resume", run_id]))
    assert await runner.start(parse(["--resume", run_id])) == 1
    live = storage.load_run(run_id)
    assert seen.count("case_001") == seen.count("case_002") == 1
    assert len(live["rows"]) == 30 and live["summary"]["successes"] == 29
    assert live["summary"]["coverage"] is None
    assert runner.main(["--baseline", run_id]) == 0
    assert storage.baseline(live)["id"] == run_id
    # 历史 Live 快照仍可通过显式编号读取，不再自动成为默认资料。
    items = {"case_001": {"first": {"results": [{"title": "A"}]}}}
    storage.save(
        runner.FIXTURES / f"{run_id}.json",
        {"items": items, "dataset": storage.DATA_HASH, "hash": storage.digest(items)},
    )
    await runner.start(parse(["--mode", "replay", "--fixtures", run_id, "--cases", "case_001"]))
    replay = storage.load_run(next(p.name for p in storage.RESULTS.iterdir() if p.name != run_id))
    assert replay["fixtures"] == run_id and storage.baseline(replay) is None
    with pytest.raises(ValueError):
        render(replay, live)
    with pytest.raises(ValueError):
        storage.promote(replay)
    assert runner.main(["--compare", run_id, run_id]) == 0
    assert runner.main(["--list"]) == 0
    stored = runner.FIXTURES / f"{run_id}.json"
    altered = storage.read(stored)
    altered["items"].pop("case_001")
    storage.save(stored, altered)
    with pytest.raises(ValueError, match="修改"):
        runner.read_fixtures(run_id, ["case_001"])


@pytest.mark.skipif(
    os.getenv("AGENTD_EVAL_INTEGRATION") != "1", reason="需要独立 PostgreSQL 与 Redis"
)
async def test_first_request_timeout_and_invalid_output(local_files, monkeypatch, capsys):
    queries = []

    async def search(query, url, *, max_results):
        queries.append(query)
        return [{"title": "A", "url": "https://example.org", "snippet": "证据"}]

    async def timeout(self, messages, **kwargs):
        assert self.request_timeout == 90 and self.max_retries == 0
        request = httpx.Request("POST", "https://example.invalid")
        raise OpenAITimeoutError(request) from httpx.ReadTimeout("private detail")

    async def invalid(self, messages, **kwargs):
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="private detail"))])

    monkeypatch.setattr(research, "RETRY_DELAYS", (0.1, 0.2))
    monkeypatch.setattr(research, "_search_with_mcp", search)
    monkeypatch.setattr(research.ChatOpenAI, "_agenerate", timeout)
    args = runner.parser().parse_args(["--mode", "live", "--cases", "case_001"])
    assert await runner.start(args) == 1
    directory = next(storage.RESULTS.iterdir())
    row = storage.load_run(directory.name)["rows"]["case_001"]
    assert row["error"] == "task_timeout" and row["retries"] == 2
    assert len(queries) == 1 and row["call_count"] == 3
    assert row["tokens"] is None and row["cost"] is None
    assert [d["delay_seconds"] for d in row["diagnostics"]] == [0.1, 0.2, None]
    for log in (capsys.readouterr().out, (directory / "report.md").read_text(encoding="utf8")):
        assert "模型请求失败" in log and "OpenAITimeoutError → ReadTimeout" in log
        assert "第 3 次尝试" in log and "private detail" not in log

    monkeypatch.setattr(research.ChatOpenAI, "_agenerate", invalid)
    async with runner.environment() as env:
        bad = await runner.execute(env, storage.dataset()["case_001"], None, "local", None)
    assert bad["error"] == "structured_output" and bad["retries"] == 0
    assert bad["diagnostics"][0]["operation"] == "structured_output"
    assert "private detail" not in capsys.readouterr().out


@pytest.mark.skipif(
    os.getenv("AGENTD_EVAL_INTEGRATION") != "1", reason="需要独立 PostgreSQL 与 Redis"
)
async def test_real_queue_with_fake_chat_and_search(local_files, monkeypatch):
    seen = []
    prompts = []

    async def fake_search(query, url, *, max_results, **filters):
        seen.append(query)
        page = "extra" if "官方文档" in query else "info" if "官网" in query else "first"
        snippet = (
            "本地录音上传时长上限为十分钟"
            if "本地录音上传时长上限" in query
            else f"介绍 · 具备功能 · 证据 {page}"
        )
        return [{"title": "A", "url": f"https://example.org/{page}", "snippet": snippet}]

    async def fake_generate(self, messages, **kwargs):
        prompt = messages[-1].content
        prompts.append(prompt)
        if "你是竞品发现助手" in prompt:
            parsed = {"candidates": [{"name": "A", "official_domain": "example.org"}]}
        elif "你是竞品研究员" in prompt:
            parsed = {
                "competitors": [
                    {
                        "name": "A",
                        "overview": {"text": "介绍", "source_ids": ["S1"]},
                        "target_users": {"text": "用户", "source_ids": ["S9"]},
                    }
                ]
            }
        elif "你是产品分析师" in prompt:
            parsed = {"comparison": [{"text": "A 具备功能", "source_ids": ["S1"]}]}
        elif "你是产品经理" in prompt:
            parsed = {"target_user": "团队", "primary_scenario": "会议", "mvp_features": ["转写"]}
        else:
            parsed = {
                "approved": False,
                "revision_request": "补充证据",
                "revision_target": "research",
                "search_requests": [{"competitor": "A", "question": "本地录音上传时长上限"}],
            }
        msg = AIMessage(
            content="",
            additional_kwargs={"parsed": parsed},
            usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
        )
        return ChatResult(generations=[ChatGeneration(message=msg)])

    monkeypatch.setattr(research, "_search_with_mcp", fake_search)
    monkeypatch.setattr(research.ChatOpenAI, "_agenerate", fake_generate)
    case = storage.dataset()["case_001"]
    async with runner.environment() as env:
        async with env[0]() as db:
            original = await db.scalar(text("select count(*) from public.sessions"))
        flat_price = {"input_per_million": 1, "output_per_million": 4, "currency": "CNY"}
        row = await runner.execute(env, case, None, "local", flat_price)
        assert row["ok"], row
        assert set(row["searches"]) == {"first", "revision"}
        assert "本地录音上传时长上限" in seen[-1]
        assert [s["id"] for s in row["report"]["sources"]] == ["S1", "S2", "S3"]
        assert row["tokens"] == 990
        assert row["output_methods"] == {"json_schema": 9} and row["fallbacks"] == 0
        assert row["cost"] == pytest.approx(9 * 140 / 1_000_000)
        assert row["coverage"] == pytest.approx(2 / 3)
        assert row["revisions"] == [{"target": "research", "reason": "补充证据"}]
        assert not any("飞书妙记" in prompt for prompt in prompts)
        replay, missing = await asyncio.gather(
            runner.execute(env, case, row["searches"], "no-network", None),
            runner.execute(env, case, {"first": row["searches"]["first"]}, "no-network", None),
        )
        assert not missing["ok"] and missing["error"] == "missing_revision_fixture"
        assert missing["fixture_error"]
        assert missing["tokens"] == 440
        assert replay["ok"] and replay["tokens"] == 880 and replay["cost"] is None
        assert metrics.summarize([row, replay])["revision"] == 1
        assert len(seen) == row["search_count"] == 3
        attempts = 0

        async def temporary_failure(self, messages, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts == 2:
                raise TimeoutError()
            return await fake_generate(self, messages, **kwargs)

        monkeypatch.setattr(research, "RETRY_DELAYS", (0.1,))
        monkeypatch.setattr(research.ChatOpenAI, "_agenerate", temporary_failure)
        retried = await runner.execute(env, case, row["searches"], "no-network", None)
        assert retried["ok"] and retried["retries"] == 1
        assert retried["call_count"] == 9
        assert retried["tokens"] is None
        assert len(retried["revisions"]) == 1
        assert retried["diagnostics"][0]["failed_stage"] == "analysis"

        async def temporary_search_failure(query, url, *, max_results, **filters):
            if not seen:
                seen.append(query)
                raise httpx.ReadTimeout("timeout")
            return await fake_search(query, url, max_results=max_results)

        seen.clear()
        monkeypatch.setattr(research, "_search_with_mcp", temporary_search_failure)
        monkeypatch.setattr(research.ChatOpenAI, "_agenerate", fake_generate)
        recovered = await runner.execute(env, case, None, "local", flat_price)
        assert recovered["ok"] and recovered["retries"] == 1
        assert recovered["diagnostics"][0]["operation"] == "search"
        assert recovered["diagnostics"][0]["error_code"] == "tavily_search"
        assert len(seen) == 4 and seen[0] == seen[1] != seen[2]
        async with env[0]() as db:
            assert await db.scalar(text("select count(*) from public.sessions")) == original

    # 完整 30 题走真实队列，模型与搜索仍全部由本地替身提供。
    monkeypatch.setattr(research, "_search_with_mcp", fake_search)
    parse = runner.parser().parse_args
    seen.clear()
    for mode in ("live", "replay"):
        seen.clear()
        action = ["--mode", "live"] if mode == "live" else ["--prepare-and-replay"]
        assert await runner.start(parse([*action, "--concurrency", "4"])) == 0
        runs = [storage.read(p) for p in storage.RESULTS.glob("*/result.json")]
        full = next(run for run in runs if run["mode"] == mode)
        assert full["complete"] and full["summary"]["successes"] == 30
        assert full["summary"]["tokens"] == 30 * (990 if mode == "live" else 880)
        assert full["summary"]["search_count"] == (90 if mode == "live" else 0)
        if mode == "replay":
            manifest, _, errors = runner.fixtures_v2.load(runner.FIXTURES, full["fixtures"])
            assert not errors and manifest["search_count"] == 90
            assert full["fixtures_hash"] == manifest["hash"] and full["baseline"] is None
            first = full["rows"]["case_001"]
            assert first["searches"]["revision"]["results"] == []
            assert any("固定资料未匹配到" in gap for gap in first["report"]["limitations"])
            assert [s["id"] for s in first["report"]["sources"]] == ["S1", "S2"]
            assert full["summary"]["fixture_errors"] == 0
            assert full["summary"]["revision_stopped"] == 0
            assert full["summary"]["review_pass"] == 0
        assert full["summary"]["coverage"] == pytest.approx(2 / 3)
        assert len(seen) == 90
        assert runner.main(["--baseline", full["id"]]) == 0
    assert await runner.start(parse(["--mode", "replay", "--cases", "case_002"])) == 0
    runs = [storage.read(p) for p in storage.RESULTS.glob("*/result.json")]
    partial = next(run for run in runs if not run["complete"])
    assert partial["baseline"] == full["id"]
    doc = (storage.run_dir(partial["id"]) / "report.md").read_text(encoding="utf8")
    assert "case_002" in doc and "case_001" not in doc and full["id"] in doc
    assert len(seen) == 90
