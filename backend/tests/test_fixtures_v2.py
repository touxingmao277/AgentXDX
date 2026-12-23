from unittest.mock import AsyncMock

import pytest

from backend.app.agents.schemas import Candidate, Discovery, SearchRequest
from backend.app.workers import research
from evals import fixtures_v2, metrics, runner, storage
from evals.execution import Trace


@pytest.fixture
def sandbox(monkeypatch, tmp_path):
    for key in ("RESULTS", "BASELINES"):
        monkeypatch.setattr(storage, key, tmp_path / key)
    monkeypatch.setattr(runner, "FIXTURES", tmp_path / "fixtures")
    monkeypatch.setattr(research.settings, "openai_api_key", "fake")
    monkeypatch.setattr(research.settings, "openai_model", "offline")
    monkeypatch.setattr(research, "research_model", lambda trace: object())
    calls = []

    async def search(query, url, *, max_results, **filters):
        calls.append(query)
        key = "upload" if "官方文档" in query else "pricing" if "官网" in query else "discover"
        return [
            dict(
                title="甲产品 官方帮助",
                url="https://vendor.test/" + key,
                snippet="甲产品 " + ("可上传音频" if key == "upload" else key),
            )
        ]

    async def discover(model, schema, prompt, **kwargs):
        assert "飞书妙记" not in prompt
        return Discovery(candidates=[Candidate(name="甲产品", official_domain="vendor.test")])

    monkeypatch.setattr(research, "_search_with_mcp", search)
    monkeypatch.setattr(fixtures_v2, "invoke_structured", discover)
    return calls


async def run(*args):
    return await runner.start(runner.parser().parse_args(args))


async def test_create_check_repair_and_local_only_replay(sandbox, monkeypatch):
    assert await run("--prepare-fixtures", "--limit", "2") == 0
    assert runner.main(["--check-fixtures", "v1"]) == 0
    root = runner.FIXTURES
    assert not (root / "default_v2.json").exists()
    manifest, items, errors = fixtures_v2.load(root, "v1")
    assert manifest["search_count"] == len(sandbox) == 6 and not errors
    assert manifest["format"] == 2 and set(items) == {"case_001", "case_002"}
    first = (root / "v1" / "case_001.json").read_bytes()
    (root / "v1" / "case_002.json").write_text("{}", encoding="utf8")
    assert runner.main(["--check-fixtures", "v1"]) == 1
    assert await run("--retry-fixtures", "v1") == 0
    assert len(sandbox) == 9
    assert (root / "v2" / "case_001.json").read_bytes() == first
    assert (root / "v1" / "case_002.json").read_text(encoding="utf8") == "{}"
    new, items, errors = fixtures_v2.load(root, "v2")
    assert new["hash"] != manifest["hash"] and new["search_count"] == 3 and not errors
    assert new["files"]["case_001"]["copied_from"] == "v1"
    monkeypatch.setattr(research, "_search_with_mcp", AsyncMock(side_effect=AssertionError))
    trace = Trace(items["case_001"], "no-network", None)
    state = {"idea": "测试"}
    assert (await trace.search(state, None, []))[0] == items["case_001"]["research"]
    request = SearchRequest(competitor="甲产品", question="可上传音频吗")
    rows, gaps = await trace.search(state, None, [request])
    assert len(rows) == 1 and not gaps
    rows, gaps = await trace.search(
        state, None, [SearchRequest(competitor="甲产品", question="数据加密")]
    )
    assert not rows and len(gaps) == 1
    research._search_with_mcp.assert_not_awaited()


async def test_refinement_is_offline_immutable_and_rejects_damage(sandbox, monkeypatch):
    assert await run("--prepare-fixtures", "--limit", "2") == 0
    root = runner.FIXTURES
    original = {p.name: p.read_bytes() for p in (root / "v1").iterdir()}
    monkeypatch.setattr(research, "_search_with_mcp", AsyncMock(side_effect=AssertionError))
    monkeypatch.setattr(research, "research_model", lambda trace: pytest.fail("调用模型"))
    assert runner.main(["--refine-fixtures", "v1"]) == 0
    parent = storage.read(root / "v1" / "manifest.json")
    meta, items, errors = fixtures_v2.load(root, "v2")
    assert not errors and len(items) == 2
    assert meta["parent_hash"] == parent["hash"]
    assert meta["search_count"] == meta["usage"]["call_count"] == 0
    assert original == {p.name: p.read_bytes() for p in (root / "v1").iterdir()}
    assert not (root / "default_v2.json").exists()
    research._search_with_mcp.assert_not_awaited()
    (root / "v2" / "case_001.json").write_text("{}", encoding="utf8")
    with pytest.raises(ValueError, match="原资料异常"):
        fixtures_v2.refine(root, "v2")
    assert not (root / "v3").exists()


async def test_missing_pool_skips_worker_and_manifest_damage_aborts(sandbox, monkeypatch):
    assert await run("--prepare-fixtures", "--limit", "1") == 0
    directory = runner.FIXTURES / "v1"
    file = directory / "case_001.json"
    item = storage.read(file)
    item["revision"] = []
    assert "revision" in fixtures_v2.validate(item, "case_001")
    file.unlink()
    monkeypatch.setattr(runner, "environment", lambda: pytest.fail("资料不完整时不得进入队列"))
    assert await run("--mode", "replay", "--fixtures", "v1", "--limit", "1") == 1
    result = storage.load_run(next(storage.RESULTS.iterdir()).name)
    summary = result["summary"]
    assert summary["fixture_errors"] == 1 and summary["valid"] == 0
    assert summary["success"] is None and summary["overall_success"] == 0
    assert summary["call_count"] == 0 and len(sandbox) == 3
    path = directory / "manifest.json"
    data = storage.read(path)
    data["model"] = "changed"
    storage.save(path, data)
    with pytest.raises(ValueError, match="清单"):
        runner.read_fixtures("v1", ["case_001"])


def test_fixture_errors_excluded_without_hiding_cost_or_task_failures():
    def row(**changes):
        return dict(
            {
                "ok": False,
                "reviews": [],
                "revisions": [],
                "calls": [],
                "stages": [],
                "facts": 1,
                "covered": 1,
                "seconds": 1,
                "retries": 0,
            },
            **changes,
        )

    rows = [
        row(ok=True, reviews=[{"approved": True}]),
        row(error="task_timeout"),
        row(fixture_error=True, calls=[dict(agent="research", input=8, output=2, cost=1)]),
    ]
    s = metrics.summarize(rows)
    assert s["success"] == 0.5 and s["overall_success"] == 1 / 3 and s["fixture_coverage"] == 2 / 3
    assert s["tokens"] == 10 and s["cost"] == 1
    dataset = storage.dataset()
    with pytest.raises(ValueError, match="资料异常"):
        storage.promote(
            dict(
                complete=True,
                cases=list(dataset),
                dataset=storage.DATA_HASH,
                rows={key: rows[i % 3] for i, key in enumerate(dataset)},
            )
        )
