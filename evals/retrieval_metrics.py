"""先固定检索结果，再读取标注评分。无答案题独立统计。"""

from statistics import mean


def compact(text):
    return "".join(text.split())


def matches(hit, span):
    return (
        hit["doc"] == span["document_id"]
        and hit["page"] == span["page"]
        and compact(hit["section"]) == compact(span["section"])
        and compact(span["quote"]) in compact(hit["snippet"])
    )


def score(hits, gold):
    if not gold["answerable"]:
        return {"false_return": int(bool(hits))}
    documents = set(gold["expected_documents"])
    spans = gold["required_evidence"]
    ranks = [next((i for i, h in enumerate(hits, 1) if matches(h, s)), 0) for s in spans]
    first = min((r for r in ranks if r), default=0)
    return {
        "recall": len(documents.intersection(h["doc"] for h in hits)) / len(documents),
        "hit": int(bool(first)),
        "mrr": 1 / first if first else 0,
        "covered": sum(bool(r) for r in ranks),
        "required": len(spans),
        "ranks": ranks,
    }


def summary(rows):
    ok = [r for r in rows if not r.get("error")]
    metrics = {}
    for key in ("recall", "hit", "mrr", "false_return", "ms"):
        values = [r[key] for r in ok if key in r]
        metrics[key] = mean(values) if values else None
    required = sum(r.get("required", 0) for r in ok)
    metrics["coverage"] = sum(r.get("covered", 0) for r in ok) / required if required else None
    metrics["errors"] = len(rows) - len(ok)
    metrics["degraded"] = sum(bool(r["warnings"]) for r in ok)
    for key in ("embedding_tokens", "rerank_tokens", "cny"):
        metrics[key] = (
            sum(r[key] for r in ok) if all(r.get(key) is not None for r in rows) else None
        )
    return metrics


LABELS = {
    "recall": "Recall@5",
    "hit": "Hit Rate@5",
    "mrr": "MRR@5",
    "coverage": "证据覆盖",
    "false_return": "无答案误召回",
    "ms": "平均 ms",
    "cny": "查询总费用（元）",
    "degraded": "降级题数",
    "errors": "失败题数",
}


def render(run):
    def fmt(value):
        return "—" if value is None else f"{value:.6g}"

    lines = [
        "# 会话资料检索评测 V1",
        "",
        f"运行 {run['id']} · 每组 {len(run['cases'])} 题",
        f"共享建库 {fmt(run['index_tokens'])} tokens，约 {fmt(run['index_cny'])} 元。",
        "失败题不计入质量均值，降级题保留。缺少用量或价格时费用显示为 —。",
        "",
        "|策略|" + "|".join(LABELS.values()) + "|",
        "|---" + "|---:" * len(LABELS) + "|",
    ]
    for name, metrics in run["summary"].items():
        lines.append("|" + name + "|" + "|".join(fmt(metrics[k]) for k in LABELS) + "|")
        if name in run["delta"]:
            lines.append(
                "|相对基线变化|" + "|".join(fmt(run["delta"][name][k]) for k in LABELS) + "|"
            )
    lines += ["", "## 配置", "", str(run["config"]), "", f"基线记录 {run['baseline']}"]
    for name, rows in run["rows"].items():
        lines += [
            "",
            f"## {name} 逐题结果",
            "",
            "|题目|召回文档（按片段）|标准证据排名（0 为未命中）|诊断|",
            "|---|---|---|---|",
        ]
        for row in rows:
            docs = " · ".join(h["doc"] for h in row.get("hits", []))
            ranks = row.get("ranks", "无答案题")
            notes = row.get("error") or "，".join(row["warnings"])
            lines.append(f"|{row['id']} {row['question']}|{docs}|{ranks}|{notes}|")
    return "\n".join(lines) + "\n"
