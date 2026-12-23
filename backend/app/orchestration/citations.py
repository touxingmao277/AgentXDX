"""按事实核对来源。规则只检验局部文本支持，不代表独立事实核查。"""

import re
import unicodedata

from backend.app.agents.schemas import evidence_ids
from backend.app.orchestration.search_quality import (
    compact,
    excerpt,
    keywords,
    names,
    relations_present,
)

NUMBER = re.compile(r"(?<![a-z0-9])\d+(?:\.\d+)?(?:%|gb|mb|元|天|小时|分钟|秒|人|次|种)?")
NEGATIVE = re.compile(r"不支持|无法|不能|不允许|暂不|禁止|尚未|不可|未提供|不具备")


def unique_gaps(gaps):
    result = []
    for gap in gaps:
        key = compact(gap)
        if not key or any(key in compact(x) for x in result):
            continue
        result = [x for x in result if compact(x) not in key]
        result.append(gap)
    return result


def normalize(value):
    return unicodedata.normalize("NFKC", value).casefold()


def windows(text):
    # 禁止用相隔很远的数字、动作和产品名拼接证据。
    for part in re.split(r"\[\.\.\.\]|\n#{1,4}\s+", normalize(text)):
        for start in range(0, len(part), 120):
            yield part[start : start + 240]
            if start + 240 >= len(part):
                break


def strength(statement, snippet):
    statement = normalize(statement)
    terms = keywords(statement)
    numbers = set(NUMBER.findall(statement))
    if not terms or not snippet:
        return 0
    best = 0
    for part in windows(snippet):
        if numbers - set(NUMBER.findall(part)) or not relations_present(statement, part):
            continue
        if bool(NEGATIVE.search(statement)) != bool(NEGATIVE.search(part)):
            continue
        if compact(statement) in compact(part):
            return 1
        overlap = len(terms & keywords(part))
        if overlap >= 2:
            best = max(best, overlap / len(terms))
    return best


def mentions(text, name):
    return any(
        re.search(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])", normalize(text))
        if n.isascii()
        else n in compact(text)
        for n in names(name)
    )


def ownership(row, owners):
    product = row.get("competitor")
    if not product or not owners or row.get("kind") == "document":
        return None
    return any(names(product) & names(owner) for owner in owners)


def check_fact(fact, field, owners, sources):
    """移除错配或缺乏关联的引用。只允许同产品高置信原文补引。"""
    original = list(dict.fromkeys(fact.source_ids))
    valid, wrong, weak, invalid = [], [], [], []
    checked = 0
    claim = fact.text
    for owner in owners:
        if owner.isascii():
            claim = re.sub(
                r"(?<![a-z0-9])" + re.escape(owner) + r"(?![a-z0-9])", " ", claim, flags=re.I
            )
        else:
            claim = claim.replace(owner, " ")
    claim = claim.strip()
    # 多项事实要求每个分句都有证据。模型仍须优先拆成一项一事。
    clauses = [x.strip() for x in re.split(r"[；;。！？\n]", claim) if keywords(x)]
    scores = {}
    for sid in original:
        row = sources.get(sid)
        if not row:
            invalid.append(sid)
            continue
        belongs = ownership(row, owners)
        if belongs is not None:
            checked += 1
        if belongs is False:
            wrong.append(sid)
            continue
        scores[sid] = [strength(c, row["snippet"]) for c in clauses]
        if max(scores[sid], default=0) < 0.28:
            weak.append(sid)
        else:
            valid.append(sid)
    recovered = []
    if not valid and len(owners) == 1 and len(compact(claim)) >= 5 and clauses:
        for sid, row in sources.items():
            if ownership(row, owners) is not True:
                continue
            values = [strength(c, row["snippet"]) for c in clauses]
            if min(values) >= 0.86:
                valid.append(sid)
                recovered.append(sid)
                scores[sid] = values
                break
    supported = bool(valid) and all(
        max(scores[s][i] for s in valid) >= 0.5 for i in range(len(clauses))
    )
    if len(owners) > 1 and not all(
        any(ownership(sources[s], [o]) is True for s in valid) for o in owners
    ):
        supported = False
    # 不将局部证据作为整条复合事实或未证实的数字的依据。
    if not supported and (
        wrong or len(clauses) > 1 or NUMBER.search(normalize(claim)) or len(owners) > 1
    ):
        weak.extend(valid)
        valid = []
    fact.source_ids = valid
    return dict(
        field=field,
        text=fact.text,
        owners=owners,
        original=original,
        invalid=invalid,
        wrong=wrong,
        checked=checked,
        weak=weak,
        recovered=recovered,
        retained=valid,
        supported=supported,
    )


def verify(content, sources, competitors=None):
    ids = evidence_ids(sources)
    by_id = {r["id"]: r for r in sources if r["id"] in ids}
    checks = []
    if competitors is None:
        for c in content.competitors:
            start = len(checks)
            for key in ("overview", "target_users", "key_features", "differentiators"):
                value = getattr(c, key)
                for fact in value if isinstance(value, list) else [value]:
                    checks.append(check_fact(fact, key, [c.name], by_id))
            # 竞品整体关联可用于定位产品页，绝不直接复制到各事实。
            refs = [
                s for s in c.source_ids if s in by_id and ownership(by_id[s], [c.name]) is not False
            ]
            c.source_ids = list(dict.fromkeys(refs + [s for f in c.facts() for s in f.source_ids]))
            missing = list(dict.fromkeys(x["field"] for x in checks[start:] if not x["supported"]))
            if missing:
                content.evidence_gaps.append(f"{c.name} 以下字段含待核实事实：{'、'.join(missing)}")
    else:
        for fact in content.comparison:
            owners = [c["name"] for c in competitors if mentions(fact.text, c["name"])]
            if not owners and len(competitors) == 1:
                owners = [competitors[0]["name"]]
            if not owners and len(competitors) > 1:
                # 无法确认主语的比较不能从被引用页面反推归属。
                fact.source_ids = []
            check = check_fact(fact, "comparison", owners, by_id)
            checks.append(check)
            if not check["supported"]:
                content.evidence_gaps.append(f"竞品比较有待核实的陈述：{fact.text[:100]}")
    content.evidence_gaps = unique_gaps(content.evidence_gaps)
    return checks


def context(sources, focus, findings=None, analysis=None):
    """模型上下文仅传证据字段。审查阶段按引用选段，原始快照不变。"""
    refs = {}
    for c in (findings or {}).get("competitors", []):
        for fact in [c["overview"], c["target_users"], *c["key_features"], *c["differentiators"]]:
            for sid in fact["source_ids"]:
                refs.setdefault(sid, []).append(fact["text"])
    for fact in (analysis or {}).get("comparison", []):
        for sid in fact["source_ids"]:
            refs.setdefault(sid, []).append(fact["text"])
    result = []
    for row in sources:
        sid = row["id"]
        if analysis is not None and refs and sid not in refs:
            continue
        topic = " ".join(refs.get(sid, [])) or focus
        limit = 1000 if findings is None else 580 if sid in refs else 260
        result.append(
            {
                **{
                    k: row[k]
                    for k in (
                        "id",
                        "title",
                        "competitor",
                        "grade",
                        "origin",
                        "page_type",
                        "subject",
                        "kind",
                    )
                    if k in row
                },
                "snippet": excerpt(row["snippet"], topic, limit),
            }
        )
    return result
