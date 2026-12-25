"""冻结题集和价格表随代码保存，可变的评测产物统一写入 artifacts。"""

import json
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "artifacts"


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
