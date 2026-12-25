"""独立采集、校验与修复固定搜索资料。每次写入新目录，不运行完整研究图。"""

import re
from datetime import UTC, datetime
from functools import partial

from backend.app.agents.schemas import Candidate, SearchRequest
from backend.app.agents.structured import invoke_structured
from backend.app.orchestration.search_quality import missing_topics
from backend.app.orchestration.web_search import (
    GRADES,
    clean,
    normalize_url,
    rank,
    settings_snapshot,
)
from backend.app.workers import research
from evals.research import storage
from evals.research.execution import Trace
from evals.research.metrics import usage

POOLS = ("discovery", "research", "revision")
REQUIRED = ("title", "url", "snippet", "retrieved_at", "query", "grade")


def validate(item, key):
    if not isinstance(item, dict) or item.get("format") != 2 or item.get("id") != key:
        return "资料格式或题号错误"
    try:
        candidates = [Candidate.model_validate(c) for c in item.get("candidates", [])]
    except (TypeError, ValueError):
        return "竞品信息无效"
    names = {c.name for c in candidates}
    if not names or len(names) != len(candidates):
        return "竞品缺失或重复"
    urls = set()
    for pool in POOLS:
        rows = item.get(pool)
        if (
            pool == "revision"
            and rows == []
            and item.get("revision_status") == "no_relevant_results"
            and item.get("revision_topics")
        ):
            continue
        if not isinstance(rows, list) or not rows:
            return f"缺少 {pool} 资料"
        if pool != "revision":
            urls.clear()
        for r in rows:
            if not isinstance(r, dict) or any(
                not isinstance(r.get(k), str) or not r[k].strip() for k in REQUIRED
            ):
                return f"{pool} 资料字段缺失"
            # V2 格式的旧快照按冻结时的 URL 规则验证，新去重只在入池时生效。
            url = normalize_url(r["url"], legacy=True)
            if not url or url in urls or r["grade"] not in GRADES:
                return f"{pool} URL 无效、重复或等级错误"
            if pool != "discovery" and r.get("competitor") not in names:
                return f"{pool} 所属竞品缺失或未知"
            urls.add(url)
    return None


def load(root, version):
    if not re.fullmatch(r"v[1-9]\d*", version):
        raise ValueError("V2 固定资料版本号应为 v1、v2 等")
    directory = root / version
    path = directory / "manifest.json"
    if not path.is_file():
        raise ValueError(f"评测资料环境异常，找不到 {version} 的清单")
    manifest = storage.read(path)
    if not isinstance(manifest, dict):
        raise ValueError("评测资料环境异常，清单格式错误")
    digest = manifest.pop("hash", None)
    if (
        storage.digest(manifest) != digest
        or manifest.get("format") != 2
        or manifest.get("id") != version
        or manifest.get("dataset") != storage.DATA_HASH
    ):
        raise ValueError("评测资料环境异常，清单已修改或题集不匹配")
    manifest["hash"] = digest
    if not manifest.get("cases") or set(manifest["cases"]).difference(storage.dataset()):
        raise ValueError("固定资料包含未知题号或题号为空")
    items, errors = {}, {}
    for key in manifest["cases"]:
        entry = manifest["files"].get(key)
        if not entry or entry.get("error"):
            errors[key] = entry["error"] if entry else "未完成采集"
            continue
        try:
            item = storage.read(directory / f"{key}.json")
            if storage.digest(item) != entry["hash"]:
                errors[key] = "题目文件哈希不匹配"
            elif error := validate(item, key):
                errors[key] = error
            else:
                items[key] = item
        except (OSError, ValueError, KeyError):
            errors[key] = "文件丢失或无法读取"
    return manifest, items, errors


def check(root, version):
    manifest, items, errors = load(root, version)
    docs = [r for item in items.values() for pool in ("research", "revision") for r in item[pool]]
    official = sum(r["grade"] == "A" for r in docs)
    print(f"{version} · V2 · 清单哈希通过 · 可用 {len(items)}/{len(manifest['cases'])} 题")
    full = len(items) == len(storage.dataset())
    vendor = sum(r.get("origin") == "vendor_candidate" for r in docs)
    classified = sum("origin" in r for r in docs)
    share = f"{vendor}/{classified}" if classified else "旧版未分类"
    print(
        f"候选厂商域名 {share} · A 级 {official}/{len(docs)} · "
        f"完整基线资料 {'是' if full else '否'}"
    )
    if manifest.get("refined_from"):
        print(f"离线清洗自 {manifest['refined_from']}，沿用原网页摘录，未联网补齐缺失内容")
    for key in manifest["cases"]:
        if key in errors:
            print(f"{key} · 资料异常 · {errors[key]}")
        else:
            print(key, " · ".join(f"{p} {len(items[key][p])}" for p in POOLS), "· 哈希通过")
            for c in items[key]["candidates"]:
                name = c["name"]
                core, reserve = [
                    [r for r in items[key][p] if r["competitor"] == name]
                    for p in ("research", "revision")
                ]
                count = sum(r["grade"] == "A" for r in core + reserve)
                warnings = []
                if not core:
                    warnings.append("缺首轮资料")
                if not reserve:
                    warnings.append("缺补充资料")
                if not count:
                    warnings.append("缺 A 级来源")
                print(
                    f"  {name} · 首轮 {len(core)} · 补充 {len(reserve)} · A 级 {count}",
                    "、".join(warnings),
                )
    return int(bool(errors))


def refine_item(item, focus):
    candidates = [Candidate.model_validate(c) for c in item["candidates"]]
    result = {**item}
    cfg = settings_snapshot()
    for pool in ("research", "revision"):
        groups = [
            [
                row
                for raw in item[pool]
                if raw["competitor"] == candidate.name
                for row in clean([raw], raw["query"], candidate)
            ]
            for candidate in candidates
        ]
        previous = result["research"] if pool == "revision" else ()
        result[pool] = rank(groups, cfg[pool], focus, previous, reserve=pool == "revision")
        if pool == "revision" and not result[pool] and item[pool]:
            result.update(revision_status="no_relevant_results", revision_topics=[focus])
    return result


def refine(root, version):
    parent, items, errors = load(root, version)
    if errors:
        raise ValueError(f"原资料异常，无法清洗：{errors}")
    dataset = storage.dataset()
    refined = {}
    for key, item in items.items():
        refined[key] = refine_item(item, dataset[key]["research_focus"])
        if problem := validate(refined[key], key):
            raise ValueError(f"{key} 清洗后不可回放，保留原版：{problem}")
    directory = new_directory(root)
    now = datetime.now(UTC).isoformat()
    manifest = {
        **{k: v for k, v in parent.items() if k != "hash"},
        "id": directory.name,
        "refined_from": version,
        "parent": version,
        "parent_hash": parent["hash"],
        "refinement_settings": settings_snapshot(),
        "files": {},
        "created_at": now,
        "finished_at": now,
        "usage": usage([]),
        "search_count": 0,
    }
    for key, item in refined.items():
        storage.save(directory / f"{key}.json", item)
        manifest["files"][key] = dict(
            hash=storage.digest(item),
            collected_at=parent["files"][key]["collected_at"],
            counts={p: len(item[p]) for p in POOLS},
            search_count=0,
            queries=[],
            search_filters=[],
            usage=usage([]),
        )
    storage.save(directory / "manifest.json", {**manifest, "hash": storage.digest(manifest)})
    return check(root, directory.name)


def new_directory(root):
    root.mkdir(parents=True, exist_ok=True)
    number = 1 + max(
        (int(p.name[1:]) for p in root.iterdir() if re.fullmatch(r"v[1-9]\d*", p.name)), default=0
    )
    directory = root / f"v{number}"
    directory.mkdir()
    return directory


async def collect_one(case, trace, method):
    trace.stage("research")
    model = research.research_model(trace)
    ask = partial(invoke_structured, model, method=method, observe=trace.observe)
    live = trace.live
    core = await live.initial(case, ask)
    topics = missing_topics(case["research_focus"], live.candidates, core)
    requests = [
        SearchRequest(competitor=c.name, question=question)
        for c, question in zip(live.candidates, topics)
    ]
    extra = await live.supplement(requests, core, preparing=True, focus=case["research_focus"])
    return dict(
        format=2,
        id=case["id"],
        discovery=live.discovery,
        research=core,
        revision=extra,
        revision_status="ready" if extra else "no_relevant_results",
        revision_topics=[r.model_dump() for r in requests],
        candidates=[c.model_dump() for c in live.candidates],
    )


async def collect(root, dataset, keys, meta, url, retry=None):
    previous = {}
    if retry:
        parent, previous, errors = load(root, retry)
        if not errors:
            print("资料已完整，无需重新采集")
            return 0, retry
        if any(
            parent[k] != meta[k]
            for k in (
                "model",
                "provider_hash",
                "structured_output_method",
                "prompt_hash",
                "search_settings",
            )
        ):
            raise ValueError("采集模型或策略已改变，请重新采集")
        keys = parent["cases"]
    directory = new_directory(root)
    manifest = dict(
        **meta,
        format=2,
        id=directory.name,
        cases=keys,
        files={},
        parent=retry,
        created_at=datetime.now(UTC).isoformat(),
    )
    print(
        f"采集固定资料 {directory.name} · 需采集 {len(keys) - len(previous)} 题"
        " · 会实际搜索并调用模型",
        flush=True,
    )

    def save():
        storage.save(directory / "manifest.json", {**manifest, "hash": storage.digest(manifest)})

    # 先复制已验证文件，再触发外部调用。任一步中断都能从此版本修复。
    pending = []
    for key in keys:
        if key not in previous:
            pending.append(key)
            continue
        storage.save(directory / f"{key}.json", previous[key])
        manifest["files"][key] = {**parent["files"][key], "copied_from": retry}
    save()
    calls = []
    searches = 0
    for key in pending:
        trace = Trace(None, url, meta["price"], key)
        entry = {}
        try:
            item = await collect_one(dataset[key], trace, meta["structured_output_method"])
        except Exception as exc:
            entry["error"] = type(exc).__name__
        else:
            storage.save(directory / f"{key}.json", item)
            entry.update(
                hash=storage.digest(item),
                counts={p: len(item[p]) for p in POOLS},
                error=validate(item, key),
            )
        records = list(trace.calls.values())
        calls.extend(records)
        searches += len(trace.live.queries)
        entry.update(
            search_count=len(trace.live.queries),
            queries=trace.live.queries,
            search_filters=trace.live.filters,
            usage=usage(records),
            collected_at=datetime.now(UTC).isoformat(),
        )
        manifest["files"][key] = entry
        manifest.update(usage=usage(calls), search_count=searches)
        save()
        print(
            f"[{key}] {entry.get('error') or entry['counts']} · 搜索 {entry['search_count']} 次",
            flush=True,
        )
    manifest["finished_at"] = datetime.now(UTC).isoformat()
    save()
    status = check(root, directory.name)
    if not status and set(keys) == set(dataset) and not (root / "default_v2.json").exists():
        storage.save(root / "default_v2.json", {"id": directory.name})
    print(f"本轮搜索 {searches} 次 · 模型调用 {len(calls)} 次 · {directory / 'manifest.json'}")
    if status:
        print(f"重采异常题并保留原版本 · --retry-fixtures {directory.name}")
    return status, directory.name
