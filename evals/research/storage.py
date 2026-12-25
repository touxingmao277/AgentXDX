"""研究题集校验、运行记录和基线管理。"""

import hashlib
import json
import re

from evals.common.storage import ARTIFACTS, ROOT, read, save

DIRECTORY = ARTIFACTS / "research"
RESULTS = DIRECTORY / "results"
BASELINES = DIRECTORY / "baselines"
DATA_HASH = "ade4c640b7c9afeec011b5aa8149785e5ff8a33d958b5f46f5c749c4ddf54c95"


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def dataset():
    rows = read(ROOT / "datasets/research_v1.json")
    if digest(rows) != DATA_HASH:
        raise ValueError("V1 题集已改变，请恢复已确认的文件或另建新版本。")
    return {row["id"]: row for row in rows}


def run_dir(run_id: str):
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", run_id):
        raise ValueError("无效的运行编号")
    return RESULTS / run_id


def load_run(run_id):
    result = read(run_dir(run_id) / "result.json")
    if result["id"] != run_id:
        raise ValueError("结果与运行编号不匹配")
    return result


def baseline_key(run):
    keys = [run[k] for k in ("mode", "dataset", "scoring", "fixtures_hash")]
    if "fixtures_format" in run:
        keys.append(run["fixtures_format"])
    return digest(keys)


def baseline(run):
    pointer = BASELINES / f"{baseline_key(run)}.json"
    if pointer.exists():
        return load_run(read(pointer)["id"])


def promote(run):
    if not run["complete"] or set(run["rows"]) != set(dataset()) or run["dataset"] != DATA_HASH:
        raise ValueError("仅可将完成全部 30 道 V1 题的运行设为基线")
    if not any(row["ok"] for row in run["rows"].values()):
        raise ValueError("没有有效报告，不能设为基线")
    if any(row.get("fixture_error") for row in run["rows"].values()):
        raise ValueError("存在资料异常，不能设为基线")
    key = baseline_key(run)
    pointer = {"id": run["id"], "mode": run["mode"], "key": key}
    save(BASELINES / "history" / f"{run['id']}.json", pointer)
    save(BASELINES / f"{key}.json", pointer)
