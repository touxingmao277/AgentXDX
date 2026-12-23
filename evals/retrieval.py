"""手动运行 python -m evals.retrieval --help。建库、查询与业务共用实现。"""

import argparse
import asyncio
import hashlib
import re
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from time import perf_counter
from uuid import uuid4

from sqlalchemy import delete
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.schema import CreateSchema

from backend.app.application.task_errors import KnowledgeError
from backend.app.config import get_settings
from backend.app.domain.models import Base, Document, DocumentChunk, Session
from backend.app.infrastructure import embeddings
from backend.app.knowledge import reranker
from backend.app.knowledge.ingestion import index_document
from backend.app.knowledge.retrieval import retrieve
from evals import storage
from evals.retrieval_metrics import render, score, summary
from evals.runner import price_for

DATA = storage.ROOT / "datasets/retrieval_v1"
HASH = "0bfeeab707a0f48388553c41267492a5d53e672681f474609b6c81727edfdcf3"
STRATEGIES = ("keyword", "vector", "hybrid", "rerank")


def dataset():
    files = [DATA / name for name in ("manifest.json", "questions.json", "gold.json")]
    if (
        hashlib.sha256(b"".join(p.read_bytes().replace(b"\r\n", b"\n") for p in files)).hexdigest()
        != HASH
    ):
        raise ValueError("检索评测集 V1 已改变，请恢复原文件")
    manifest, questions, gold = map(storage.read, files)
    docs = manifest["documents"]
    for d in docs:
        if hashlib.sha256((DATA / d["file"]).read_bytes()).hexdigest() != d["sha256"]:
            raise ValueError(f"{d['id']} 文件校验失败")
    return docs, {q["id"]: q["question"] for q in questions}, {r["id"]: r for r in gold}


@asynccontextmanager
async def environment():
    schema = "agentd_retrieval"
    engine = create_async_engine(
        get_settings().database_url, execution_options={"schema_translate_map": {None: schema}}
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    session_id = uuid4()
    try:
        async with engine.begin() as conn:
            await conn.execute(CreateSchema(schema, if_not_exists=True))
            await conn.run_sync(
                Base.metadata.create_all,
                tables=[m.__table__ for m in (Session, Document, DocumentChunk)],
            )
        async with sessions.begin() as db:
            db.add(Session(id=session_id, title="检索评测 V1"))
        try:
            yield sessions, session_id
        finally:
            async with sessions.begin() as db:
                await db.execute(delete(Session).where(Session.id == session_id))
    finally:
        await engine.dispose()


async def build(sessions, session_id, docs, keyword_only):
    mapping = {}
    usage = []
    for d in docs:
        path = DATA / d["file"]
        doc = Document(
            session_id=session_id, title=path.name, raw=path.read_bytes(), content_hash=d["sha256"]
        )
        async with sessions.begin() as db:
            db.add(doc)
        mapping[str(doc.id)] = d["id"]
        try:
            usage.append(
                await index_document(
                    {"sessions": sessions, "evaluation": True},
                    str(doc.id),
                    keyword_only=keyword_only,
                )
            )
        except Exception as exc:
            raise ValueError(
                f"{d['id']} 建库失败，请检查解析和向量配置（{type(exc).__name__}）"
            ) from None
    return mapping, sum(usage) if None not in usage else None


def cost(tokens, price):
    if tokens == 0:
        return 0
    if tokens is not None and price and price["currency"] == "CNY":
        return tokens * price["input_per_million"] / 1000000


async def evaluate(sessions, sid, mapping, question, strategy, prices):
    started = perf_counter()
    try:
        async with sessions() as db:
            result = await retrieve(db, sid, list(mapping), question, strategy)
    except (KnowledgeError, SQLAlchemyError) as exc:
        return {"error": str(exc) if isinstance(exc, KnowledgeError) else "数据库查询失败"}
    elapsed = round((perf_counter() - started) * 1000, 2)
    hits = [
        dict(
            doc=mapping[h["document_id"]],
            page=int(h["page"]) if h["page"] else None,
            section=h["section"],
            snippet=h["snippet"],
            position=h["position"],
        )
        for h in result.hits
    ]
    fees = [cost(result.embedding_tokens, prices[0]), cost(result.rerank_tokens, prices[1])]
    return dict(
        ms=elapsed,
        hits=hits,
        warnings=result.warnings,
        candidates=[(mapping[h["document_id"]], h["position"]) for h in result.candidates],
        embedding_tokens=result.embedding_tokens,
        rerank_tokens=result.rerank_tokens,
        cny=sum(fees) if None not in fees else None,
    )


def directory():
    return storage.RESULTS / "retrieval"


def baseline(name):
    return storage.BASELINES / f"retrieval_v1_{name}.json"


def promote(run_id):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", run_id):
        raise ValueError("无效运行编号")
    run = storage.read(directory() / run_id / "result.json")
    if (
        run["id"] != run_id
        or run["dataset"] != HASH
        or set(run["cases"]) != set(dataset()[1])
        or any(m["errors"] or m["degraded"] for m in run["summary"].values())
    ):
        raise ValueError("只有完整 50 题且无失败、无降级的 V1 运行才能设为基线")
    for name, metrics in run["summary"].items():
        if name not in STRATEGIES:
            raise ValueError("未知策略")
        storage.save(baseline(name), dict(id=run_id, metrics=metrics, dataset=HASH))


async def run(strategies, cases):
    docs, questions, gold = dataset()
    s = get_settings()
    if "rerank" in strategies and not s.rerank_enabled:
        raise ValueError("重排已关闭，请开启 RERANK_ENABLED 或单独选择其他策略")
    if set(strategies) != {"keyword"} and (error := embeddings.configuration_error(s)):
        raise ValueError(error)
    if "rerank" in strategies and (error := reranker.configuration_error(s)):
        raise ValueError(error)
    prices = [price_for(m) for m in (s.embedding_model, s.rerank_model)]
    config = s.model_dump(
        include={
            "embedding_model",
            "embedding_dimensions",
            "rerank_model",
            "rag_chunk_size",
            "rag_chunk_overlap",
            "rag_vector_min_score",
            "rerank_min_score",
        }
    )
    run_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex[:8]
    report = dict(
        id=run_id,
        config=config,
        prices=prices,
        dataset=HASH,
        cases=cases,
        rows={},
        summary={},
        baseline={},
        delta={},
    )
    folder = directory() / run_id
    print(f"运行 {run_id}，正在构建独立索引", flush=True)
    async with environment() as (sessions, sid):
        mapping, tokens = await build(sessions, sid, docs, set(strategies) == {"keyword"})
        report.update(index_tokens=tokens, index_cny=cost(tokens, prices[0]))
        for name in strategies:
            rows = report["rows"][name] = []
            for key in cases:
                print(name, key, flush=True)
                row = await evaluate(sessions, sid, mapping, questions[key], name, prices)
                if "hits" in row:
                    row.update(score(row["hits"], gold[key]))
                rows.append(
                    dict(id=key, question=questions[key], category=gold[key]["category"], **row)
                )
            metrics = report["summary"][name] = summary(rows)
            if len(cases) == len(questions) and baseline(name).is_file():
                ref = storage.read(baseline(name))
                if ref["dataset"] == HASH:
                    report["baseline"][name] = ref["id"]
                    report["delta"][name] = {
                        k: v - ref["metrics"][k]
                        if v is not None and ref["metrics"].get(k) is not None
                        else None
                        for k, v in metrics.items()
                    }
    storage.save(folder / "result.json", report)
    storage.save(folder / "report.md", render(report))
    print(folder / "report.md")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--strategy", choices=(*STRATEGIES, "all"))
    action.add_argument("--list", action="store_true", help="查看历史评测")
    action.add_argument("--baseline", metavar="RUN_ID", help="将已完成的运行设为基线")
    subset = parser.add_mutually_exclusive_group()
    subset.add_argument("--limit", type=int)
    subset.add_argument("--cases", help="逗号分隔，如 R01,R07")
    args = parser.parse_args()
    try:
        if args.list:
            for path in sorted(directory().glob("*/result.json")):
                item = storage.read(path)
                print(item["id"], len(item["cases"]), ",".join(item["summary"]))
            return
        if args.baseline:
            promote(args.baseline)
            print("已设为基线", args.baseline)
            return
        questions = dataset()[1]
        cases = list(questions)
        if args.cases is not None:
            cases = list(dict.fromkeys(k.strip().upper() for k in args.cases.split(",")))
        if args.limit is not None:
            if not 1 <= args.limit <= len(questions):
                parser.error("题量应为 1 到 50")
            cases = cases[: args.limit]
        if not cases or not set(cases) <= questions.keys():
            parser.error("请指定有效的题号 R01 到 R50")
        strategies = STRATEGIES if args.strategy == "all" else [args.strategy]
        result = asyncio.run(run(strategies, cases))
        if any(m["errors"] or m["degraded"] for m in result["summary"].values()):
            parser.exit(1, "存在失败或降级，请查看逐题诊断。\n")
    except (OSError, SQLAlchemyError) as exc:
        parser.error(f"读写失败，请检查结果目录及 PostgreSQL 和 pgvector（{type(exc).__name__}）")
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
