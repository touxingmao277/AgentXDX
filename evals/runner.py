"""手动运行 python -m evals.runner --help。查询、比较和设基线均不启动 Worker。"""

import argparse
import asyncio
import math
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from asyncpg.exceptions import PostgresError
from redis.exceptions import RedisError
from sqlalchemy.exc import SQLAlchemyError

from backend.app import config
from backend.app.agents import schemas, structured
from backend.app.orchestration import citations, graph, review, search_quality, web_search
from evals import fixtures_v2, storage
from evals.execution import environment, execute
from evals.metrics import grade, summarize
from evals.report import render

FIXTURES = storage.ROOT / "fixtures"


def price_for(model):
    price = storage.read(storage.ROOT / "pricing.json").get(model)
    if price is None:
        return None
    tiers = price.get("tiers", [])
    if not isinstance(tiers, list) or not all(isinstance(tier, dict) for tier in tiers):
        raise ValueError("tiers 应为价格档位列表")
    previous = 0
    for tier in tiers:
        cutoff = tier.get("above_input_tokens")
        if type(cutoff) is not int or cutoff <= previous:
            raise ValueError("above_input_tokens 必须为严格递增的正整数")
        previous = cutoff
    for rates in [price, *tiers]:
        for key in ("input_per_million", "output_per_million", "cached_input_per_million"):
            if key == "cached_input_per_million" and key not in rates:
                continue
            value = rates.get(key)
            if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
                raise ValueError(f"无效价格 {key}")
    if not isinstance(price.get("currency"), str) or not price["currency"].strip():
        raise ValueError("请填写价格币种 currency")
    return price


def version(settings):
    return {
        "dataset": storage.DATA_HASH,
        "scoring": 3,
        "search_settings": web_search.settings_snapshot(),
        "prompt_hash": storage.digest(
            [
                Path(m.__file__).read_text(encoding="utf-8")
                for m in (
                    schemas,
                    graph,
                    structured,
                    web_search,
                    search_quality,
                    fixtures_v2,
                    citations,
                    review,
                )
            ]
        ),
        "model": settings.openai_model,
        "structured_output_method": settings.openai_structured_output_method,
        "provider_hash": storage.digest(settings.openai_base_url),
        "temperature": 0,
        "price": price_for(settings.openai_model),
    }


def read_fixtures(name, cases):
    if not name:
        pointer = FIXTURES / "default_v2.json"
        if not pointer.exists():
            raise ValueError(
                "尚无默认 V2 资料。请先 --prepare-fixtures 或用 --fixtures 指定资料版本。"
            )
        name = storage.read(pointer)["id"]
    storage.run_dir(name)  # 校验编号，禁止任意路径
    if name.startswith("v") and name[1:].isdigit():
        manifest, items, errors = fixtures_v2.load(FIXTURES, name)
        for key in cases:
            if key not in items:
                items[key] = {"fixture_error": errors.get(key, "该版本未采集此题")}
        return name, manifest["hash"], items
    path = FIXTURES / f"{name}.json"
    if not path.exists():
        raise ValueError(f"评测资料环境异常，找不到版本 {name}")
    pack = storage.read(path)
    if pack["dataset"] != storage.DATA_HASH or storage.digest(pack["items"]) != pack["hash"]:
        raise ValueError("固定资料已修改或题集不匹配")
    for key in cases:
        if not pack["items"].get(key, {}).get("first", {}).get("results"):
            pack["items"][key] = {"fixture_error": "旧资料缺少首次搜索结果"}
    return name, pack["hash"], pack["items"]


def select_cases(args, dataset):
    cases = args.cases or list(dataset)[: args.limit]
    if len(cases) != len(set(cases)) or set(cases).difference(dataset):
        raise ValueError("题号重复或不存在，请使用 case_001 至 case_030")
    return cases


def persist(run, reference):
    directory = storage.run_dir(run["id"])
    run["summary"] = summarize(run["rows"].values())
    storage.save(directory / "result.json", run)
    storage.save(directory / "report.md", render(run, reference))


def prepare(args, dataset, settings):
    meta = version(settings)
    fixtures = None
    if args.resume:
        run = storage.load_run(args.resume)
        if run.get("finished_at"):
            raise ValueError("本轮已经结束，失败题也已存档，无需续跑")
        if any(run.get(k) != value for k, value in meta.items()):
            raise ValueError("模型、输出模式、提示词、评分规则、题集或价格已改变，请新开一轮")
        if run["mode"] == "replay":
            _, checksum, fixtures = read_fixtures(run["fixtures"], run["cases"])
            if checksum != run["fixtures_hash"]:
                raise ValueError("续跑资料已改变")
    else:
        cases = select_cases(args, dataset)
        now = datetime.now(UTC)
        run = {
            **meta,
            "id": f"{now:%Y%m%dT%H%M%SZ}_{uuid4().hex[:8]}",
            "created_at": now.isoformat(),
            "mode": args.mode,
            "cases": cases,
            "rows": {},
            "concurrency": args.concurrency or 1,
            "fixtures": None,
            "fixtures_hash": None,
            "complete": False,
        }
        if args.mode == "replay":
            run["fixtures"], run["fixtures_hash"], fixtures = read_fixtures(args.fixtures, cases)
            run["fixtures_format"] = 2 if (FIXTURES / run["fixtures"]).is_dir() else 1
        ref = storage.baseline(run)
        run["baseline"] = ref["id"] if ref else None
    return run, fixtures


async def start(args):
    settings = config.get_settings()
    dataset = storage.dataset()
    url = settings.mcp_server_url
    if url == "http://mcp:8001/mcp":
        url = "http://127.0.0.1:8001/mcp"  # 命令行在宿主机运行
    if args.prepare_fixtures or args.retry_fixtures or args.prepare_and_replay:
        if not settings.openai_model or not settings.openai_api_key:
            raise ValueError("请先配置 OPENAI_MODEL 和 OPENAI_API_KEY")
        status, version_id = await fixtures_v2.collect(
            FIXTURES,
            dataset,
            select_cases(args, dataset),
            version(settings),
            url,
            args.retry_fixtures,
        )
        if status or not args.prepare_and_replay:
            return status
        args.mode = "replay"
        args.fixtures = version_id
    run, fixtures = prepare(args, dataset, settings)
    reference = storage.load_run(run["baseline"]) if run["baseline"] else None
    directory = storage.run_dir(run["id"])
    count = len(run["cases"])
    rows = run["rows"]
    if fixtures is not None:
        for key in run["cases"]:
            if key in rows or "fixture_error" not in fixtures[key]:
                continue
            reason = fixtures[key]["fixture_error"]
            print(f"[{key}] 资料异常，跳过模型调用 · {reason}")
            rows[key] = grade(
                dict(
                    id=key,
                    idea=dataset[key]["idea"],
                    error="invalid_fixture",
                    fixture_error=True,
                    errors=[reason],
                    seconds=0,
                    retries=0,
                    report=None,
                    calls=[],
                    revisions=[],
                    reviews=[],
                    stages=[],
                    searches={},
                    search_count=0,
                )
            )
    if len(rows) < count and (not settings.openai_model or not settings.openai_api_key):
        raise ValueError("请先配置 OPENAI_MODEL 和 OPENAI_API_KEY")
    print(f"{run['mode']} · {run['id']} · {run['model']} · {count} 题 · 会实际调用模型", flush=True)
    if not run["price"]:
        print("模型未配置单价，报告仅统计 Token。")
    # 逐题独立落盘，终止后只重跑尚无结果的题（包括中断时正在执行的题）。
    persist(run, reference)
    remaining = iter(k for k in run["cases"] if k not in rows)

    async def consume():
        for key in remaining:
            case = dataset[key]
            print(f"[{key}] 开始 · {case['idea']}", flush=True)
            fixed = fixtures[key] if fixtures is not None else None
            row = await execute(env, case, fixed, url, run["price"])
            rows[key] = row
            persist(run, reference)
            status = "成功" if row["ok"] else f"失败 {row['error']}"
            print(f"[{len(rows)}/{count}] {key} {status} {row['seconds']:.1f}s", flush=True)

    if len(rows) < count:
        async with environment() as env:
            workers = [asyncio.create_task(consume()) for _ in range(run["concurrency"])]
            try:
                await asyncio.gather(*workers)
            finally:
                for worker in workers:
                    worker.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
    run["complete"] = set(rows) == set(dataset)
    run["finished_at"] = datetime.now(UTC).isoformat()
    run["rows"] = {key: rows[key] for key in run["cases"]}
    persist(run, reference)
    summary = run["summary"]
    print(
        f"成功 {summary['successes']}/{count} · 有效任务 {summary['valid']} · "
        f"资料异常 {summary['fixture_errors']} · {directory / 'report.md'}"
    )
    if run["complete"] and not summary["fixture_errors"] and summary["successes"]:
        print(f"检查报告后可手动设置基线 · uv run python -m evals.runner --baseline {run['id']}")
    return 0 if all(row["ok"] for row in rows.values()) else 1


def parser():
    cli = argparse.ArgumentParser(description="AgentD 手动评测（live 和 replay 均会调用模型）")
    action = cli.add_mutually_exclusive_group(required=True)
    action.add_argument("--prepare-fixtures", action="store_true", help="联网采集独立 V2 固定资料")
    action.add_argument(
        "--prepare-and-replay",
        action="store_true",
        help="采集全部 30 题，校验后用本次新版本运行 Replay，不自动设基线",
    )
    action.add_argument("--check-fixtures", metavar="VERSION", help="离线检查 V2 资料")
    action.add_argument("--refine-fixtures", metavar="VERSION", help="离线清洗已有快照并生成新版本")
    action.add_argument("--retry-fixtures", metavar="VERSION", help="重采异常题并生成新版本")
    action.add_argument("--mode", choices=["live", "replay"], help="联网或固定资料评测")
    action.add_argument("--resume", metavar="ID", help="继续未完成的运行")
    action.add_argument("--list", action="store_true", help="查看历史记录")
    action.add_argument("--baseline", metavar="ID", help="将指定全量结果设为基线")
    action.add_argument("--compare", nargs=2, metavar=("OLD", "NEW"), help="生成历史对照报告")
    subset = cli.add_mutually_exclusive_group()
    subset.add_argument(
        "--limit", type=int, choices=range(1, 31), metavar="N", help="只运行前 N 题"
    )
    subset.add_argument("--cases", nargs="+", help="指定题号，如 case_001 case_003")
    cli.add_argument("--fixtures", metavar="VERSION", help="指定固定资料版本或历史 Live 编号")
    cli.add_argument("--concurrency", type=int, choices=range(1, 5), help="并发题数，默认 1")
    return cli


def main(argv=None):
    cli = parser()
    args = cli.parse_args(argv)
    if args.fixtures and args.mode != "replay":
        cli.error("--fixtures 仅用于新建 replay")
    if (not (args.mode or args.prepare_and_replay) and args.concurrency) or (
        not (args.mode or args.prepare_fixtures) and (args.limit or args.cases)
    ):
        cli.error("续跑与历史管理不能修改题目或并发数")
    try:
        if args.check_fixtures:
            return fixtures_v2.check(FIXTURES, args.check_fixtures)
        if args.refine_fixtures:
            return fixtures_v2.refine(FIXTURES, args.refine_fixtures)
        if args.list:
            for path in sorted(storage.RESULTS.glob("*/result.json")):
                run = storage.read(path)
                ref = storage.baseline(run)
                mark = "当前基线" if ref and ref["id"] == run["id"] else ""
                print(
                    run["id"],
                    run["mode"],
                    run["model"],
                    f"{len(run['rows'])}/{len(run['cases'])}",
                    run["fixtures"] or "",
                    mark,
                )
        elif args.baseline:
            run = storage.load_run(args.baseline)
            if run["mode"] == "replay" and run.get("fixtures_format") == 2:
                manifest, _, errors = fixtures_v2.load(FIXTURES, run["fixtures"])
                if errors or manifest["hash"] != run["fixtures_hash"]:
                    raise ValueError("固定资料与评测运行不一致或已损坏，无法设为基线")
            storage.promote(run)
            print("已设置基线", run["mode"], run["id"])
        elif args.compare:
            old, new = map(storage.load_run, args.compare)
            path = storage.run_dir(new["id"]) / f"vs_{old['id']}.md"
            storage.save(path, render(new, old))
            print(path)
        else:
            return asyncio.run(start(args))
    except KeyboardInterrupt:
        if (
            args.prepare_fixtures
            or args.retry_fixtures
            or (args.prepare_and_replay and not args.mode)
        ):
            print("采集中断。使用 --retry-fixtures 版本号 重采未完成题。")
            return 130
        print("评测已中断，已完成题目保留。使用 --resume 运行编号 继续。")
        return 130
    except (PostgresError, SQLAlchemyError, RedisError, ConnectionError, TimeoutError) as exc:
        cli.error(
            f"评测环境连接异常（{type(exc).__name__}），请检查 PostgreSQL、Redis 和建表权限。"
        )
    except (ValueError, OSError, KeyError) as exc:
        cli.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
