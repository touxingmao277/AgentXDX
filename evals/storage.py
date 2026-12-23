"""版本校验与原子存档。题集和结果目录相对本模块定位。"""

import hashlib
import json
import re
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "results"
BASELINES = ROOT / "baselines"
DATA_HASH = "ade4c640b7c9afeec011b5aa8149785e5ff8a33d958b5f46f5c749c4ddf54c95"


def digest(value) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save(path, data):
    path.parent.mkdir(exist_ok=True, parents=True)
    # 基线文件名本身已是长哈希，临时文件名独立生成以免超出 Windows 路径限制。
    tmp = path.with_name(f".{uuid4().hex}.tmp")
    if not isinstance(data, str):
        data = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    tmp.write_text(data, encoding="utf-8")
    tmp.replace(path)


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
