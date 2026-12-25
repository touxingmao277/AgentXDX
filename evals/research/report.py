"""同一批题、同一资料版本才作数值比较。"""

from evals.research.metrics import summarize
from evals.research.storage import baseline_key

LABELS = {
    "success": "有效任务成功率",
    "overall_success": "全量成功率（已结束题）",
    "fixture_coverage": "资料可用率（Replay）",
    "vendor_share": "候选厂商域名来源占比（已分类网页）",
    "official_share": "A 级来源占比",
    "review_pass": "最终审核通过率",
    "repair_success": "返工修复成功率",
    "coverage": "事实引用覆盖率",
    "ownership": "原始引用归属正确率（可判定引用）",
    "support": "事实引用支持率（局部文本规则）",
    "revision": "质疑返工率",
    "seconds": "成功题平均耗时（秒）",
    "avg_input": "单题输入 Token",
    "avg_output": "单题输出 Token",
    "avg_tokens": "单题总 Token",
    "avg_cost": "单题模型费用",
    "cost": "模型费用合计",
}
RATES = {
    "success",
    "coverage",
    "ownership",
    "support",
    "revision",
    "overall_success",
    "fixture_coverage",
    "official_share",
    "vendor_share",
    "review_pass",
    "repair_success",
}


def format_methods(stats):
    return (
        "、".join(f"{name} × {count}" for name, count in stats.get("output_methods", {}).items())
        or "—"
    )


def output_summary(run, stats):
    if "structured_output_method" not in run:
        return "旧版未记录"
    return (
        f"{run['structured_output_method']} · 实际请求 {format_methods(stats)} · "
        f"降级 {stats['fallbacks']} 次"
    )


def format_diagnostic(detail):
    labels = {
        "search": "搜索资料",
        "model_request": "模型请求",
        "structured_output": "结构化输出解析",
    }
    operation = labels.get(detail["operation"], detail["operation"])
    status = f" HTTP {detail['http_status']}" if detail["http_status"] else ""
    delay = detail["delay_seconds"]
    action = f"{delay} 秒后自动重试" if delay is not None else "停止"
    return (
        f"{detail['failed_stage']} · 第 {detail['attempt']} 次尝试 · {operation}失败 · "
        f"{detail['error_code']}{status} · {' → '.join(detail['exceptions'])} · {action}"
    )


def fmt(value, key="", delta=False):
    if value is None:
        return "—"
    sign = "+" if delta else ""
    if key in RATES:
        return f"{value * 100:{sign}.2f}" + (" 个百分点" if delta else "%")
    precision = 8 if "cost" in key else 2
    return f"{value:{sign}.{precision}f}"


def regressions(old, row, same_currency):
    if old.get("fixture_error") or row.get("fixture_error"):
        return ["存在资料异常，跳过质量比较"]
    if old["ok"] and not row["ok"]:
        return ["从成功变为失败"]
    if not (old["ok"] and row["ok"]):
        return []
    changes = []
    for key, name in (
        ("coverage", "覆盖率下降"),
        ("tokens", "Token 增加"),
        ("seconds", "耗时增加"),
        ("cost", "费用增加"),
    ):
        if (key == "cost" and not same_currency) or old[key] is None or row[key] is None:
            continue
        worse = row[key] < old[key] if key == "coverage" else row[key] > old[key]
        if worse:
            changes.append(name)
    if not old["revisions"] and row["revisions"]:
        changes.append("新增返工")
    if old["reviews"][-1]["approved"] and not row["reviews"][-1]["approved"]:
        changes.append("审核未通过")
    return changes


def render(run, reference=None):
    rows = run["rows"]
    current = summarize(rows.values())
    before = {}
    previous = {}
    currency = (run["price"] or {}).get("currency", "未配置")
    same_currency = False
    lines = [
        f"# AgentD 研究评测 · {run['id']}",
        "",
        f"- 模式 {run['mode']} · 评分 V{run['scoring']} · {run['model']}"
        f" · 并发 {run['concurrency']}",
        f"- 结构化输出配置 {output_summary(run, current)}",
        f"- 流程与提示词版本 {run['prompt_hash'][:12]} · 模型费用币种 {currency}",
        f"- 已完成 {len(rows)}/{len(run['cases'])} · "
        + ("全量" if run["complete"] else "部分结果，不可设为基线"),
    ]
    if run["fixtures_hash"]:
        lines.append(
            f"- 固定资料 {run['fixtures']} · 格式 V{run.get('fixtures_format', 1)}"
            f" · {run['fixtures_hash'][:12]}"
        )
    if reference:
        if baseline_key(run) != baseline_key(reference):
            raise ValueError("模式、题集、评分规则或回放资料不一致，不能比较")
        previous = reference["rows"]
        if not set(rows).issubset(previous):
            raise ValueError("对照组缺少当前题目")
        before = summarize(previous[k] for k in rows)
        same_currency = currency == (reference["price"] or {}).get("currency")
        lines.append(f"- 对照 {reference['id']} · {reference['model']} · 仅比较同一批题")
        lines.append(f"- 对照输出配置 {output_summary(reference, before)}")
        if reference["price"] != run["price"]:
            lines.append("- 价格配置不同，费用变化包含单价影响。币种不同时隐藏对照费用。")
        if reference["concurrency"] != run["concurrency"]:
            lines.append("- 并发设置不同，耗时请谨慎比较。")
    else:
        lines.append("- 尚未指定匹配基线。")
    lines += ["", "## 总览", "", "| 指标 | 对照 | 本轮 | 差值 |", "|---|---:|---:|---:|"]
    for key, name in LABELS.items():
        if key == "fixture_coverage" and run["mode"] != "replay":
            continue
        a, b = before.get(key), current[key]
        if "cost" in key and not same_currency:
            a = None
        diff = b - a if a is not None and b is not None else None
        lines.append(f"| {name} | {fmt(a, key)} | {fmt(b, key)} | {fmt(diff, key, True)} |")
    s = current
    lines += [
        "",
        f"成功 {s['successes']}/{s['n']}，有效任务 {s['valid']}，资料异常 {s['fixture_errors']}，"
        f"有来源事实 {s['covered']}/{s['facts']}，"
        f"无事实报告 {s['no_facts']}，返工 {s['revised']}/{s['reviewed']}，"
        f"返工后通过 {s['approved_after_revision']}，最终审核未通过 {s['unapproved']}。",
        f"联网搜索请求 {s['search_count']} 次，系统重试 {s['retries']} 次，"
        f"失败耗时 {s['failed_seconds']:.2f} 秒。"
        f"可计费调用 {s['priced_calls']}/{s['call_count']}，"
        f"已知费用小计 {fmt(s['known_cost'], 'cost') if s['priced_calls'] else '—'}。",
        "— 表示无数据、分母为零或用量不完整。只估算模型费用。引用覆盖率不验证证据内容。",
        "",
        "## 各 Agent",
        "",
        "| Agent | 执行次数 | 次均秒数 | 输入 Token 合计 | 输出 Token 合计 | 费用 | 返工次数 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name, a in s["agents"].items():
        lines.append(
            f"| {name} | {a['executions']} | {fmt(a['seconds'])} | "
            f"{fmt(a['input'])} | {fmt(a['output'])} | {fmt(a['cost'], 'cost')} | "
            f"{a['revisions']} |"
        )
    lines += [
        "",
        "## 逐题结果",
        "",
        "| 题号 | 结果或错误 | 秒 | 引用 | 返工对象 | Token | 费用 | 输出模式 | 降级次数 |",
        "|---|---|---:|---:|---|---:|---:|---|---:|",
    ]
    changes, failures, diagnostics, invalid, gaps = [], [], [], [], []
    for key, row in rows.items():
        status = "成功" if row["ok"] else row["error"]
        targets = ", ".join(r["target"] for r in row["revisions"]) or "—"
        lines.append(
            f"| {key} | {status} | {row['seconds']:.2f} | "
            f"{row['covered']}/{row['facts']} | {targets} | "
            f"{fmt(row['tokens'])} | {fmt(row['cost'], 'cost')} | "
            f"{format_methods(row)} | {row.get('fallbacks', '—')} |"
        )
        if row.get("fixture_error"):
            invalid.append(f"- {key} · {status} · {' '.join(row['errors'])}")
        elif not row["ok"]:
            failures.append(f"- {key} · {row['idea']} · {status} {' '.join(row['errors'])}")
        for step in row.get("searches", {}).values():
            gaps.extend(f"- {key} · {gap}" for gap in step.get("gaps", []))
        for detail in row.get("diagnostics", []):
            diagnostics.append(f"- {key} · {format_diagnostic(detail)}")
        if key in previous:
            issues = regressions(previous[key], row, same_currency)
            if issues:
                changes.append(f"- {key} · {'、'.join(issues)}")
    lines += [
        "",
        "## 引用核查与返工",
        "",
        f"未获新增证据而提前停止返工 {s['revision_stopped']} 题。"
        "归属仅统计可确定竞品的原始引用，支持率按最终事实逐项核对摘录，均为启发式检查。",
        "",
        "| 题号 | 原始缺引 | 无效编号 | 错配/可判定 | 弱关联 | 自动补引 | 支持/事实 | 最终审核 |",
        "|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for key, row in rows.items():
        c = row.get("citations")
        if not c:
            continue
        status = "通过" if row["reviews"][-1]["approved"] else "未通过"
        if row.get("revision_stopped"):
            status += "（无新证据，停止）"
        lines.append(
            f"| {key} | {c['missing']} | {c['invalid']} | {c['wrong']}/{c['checked']} | "
            f"{c['weak']} | {c['recovered']} | {c['supported']}/{c['total']} | {status} |"
        )
    lines += [
        "",
        "## 资料异常（不计入有效任务成功率）",
        "",
        *(invalid or ["无"]),
        "",
        "## 补搜证据缺口",
        "",
        *(gaps or ["无"]),
        "",
        "## 失败任务",
        "",
        *(failures or ["无"]),
        "",
        "## 异常与重试记录",
        "",
        *(diagnostics or ["无记录"]),
        "",
        "## 退步与需复核的变化",
        "",
        *(changes or ["无" if previous else "暂无对照"]),
        "",
    ]
    return "\n".join(lines)
