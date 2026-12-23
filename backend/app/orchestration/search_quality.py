"""网页证据归属、来源与相关性。仅处理搜索结果，绝不访问模型提供的地址。"""

import re
import unicodedata
from urllib.parse import urlsplit

COMMUNITIES = ("zhihu.com", "reddit.com", "tieba.baidu.com", "v2ex.com", "linux.do")
BLOGS = (
    "cnblogs.com",
    "csdn.net",
    "sohu.com",
    "medium.com",
    "juejin.cn",
    "mp.weixin.qq.com",
    "github.io",
)
PORTALS = (
    "baidu.com",
    "google.com",
    "bing.com",
    "github.com",
    "co.uk",
    "com.cn",
    "org.cn",
    "net.cn",
)
MEDIA = ("reuters.com", "36kr.com", "caict.ac.cn", "gov.cn")


def compact(text):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def within(host, domain):
    return bool(domain) and (host == domain or host.endswith("." + domain))


def vendor_domain(value):
    """只允许裸域名或官网根地址，排除用户投稿平台、公共后缀和非域名参数。"""
    value = value.strip().lower().removeprefix("https://").removeprefix("http://")
    value = value.removeprefix("www.").rstrip("/.")
    if not re.fullmatch(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}", value):
        return ""
    if value in PORTALS or any(within(value, d) for d in COMMUNITIES + BLOGS):
        return ""
    return value


def names(name, aliases=()):
    """只去掉明确的产品后缀，不做任意包含匹配。"""
    key = compact(name)
    choices = {key}
    for value in (key, *(compact(a) for a in aliases)):
        if len(value) >= 3:
            choices.add(value)
        base = re.sub(r"(?:ai(?:智能)?(?:助手|小助手|纪要)?|智能助手|小助手|智能纪要)$", "", value)
        if len(base) >= 3:
            choices.add(base)
    return choices - {""}


def resolve_name(requested, candidates):
    target = compact(requested)
    matches = [c for c in candidates if compact(c.name) == target]
    if not matches:
        matches = [c for c in candidates if names(c.name, c.aliases) & names(requested)]
    return matches[0] if len(matches) == 1 else None


def attribution(title, text, candidate):
    """返回归属及相关正文。丢弃导航、页尾推荐与其他产品页中的顺带提及。"""
    variants = names(candidate.name, candidate.aliases)

    def mentions(s):
        value = compact(s)
        return any(
            n in value
            if not n.isascii()
            else re.search(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])", value)
            or re.search(r"(?<![a-z0-9])" + re.escape(n) + r"(?![a-z0-9])", s.casefold())
            for n in variants
        )

    body = re.split(
        r"(?:^|\s)(?:#{1,6}\s*)?(?:替代方案|相关推荐|推荐阅读|猜你喜欢|更多推荐"
        r"|related products|alternatives to)(?=[:：\s]|$)",
        text,
        maxsplit=1,
        flags=re.I,
    )[0].strip()
    if not body:
        return None
    # 保留产品小节下的操作步骤，遇到同级或更高层级标题时停止。
    headings = list(re.finditer(r"(?<!\S)(#{1,6})\s+", body))
    sections = []
    end = 0
    for i, heading in enumerate(headings):
        if heading.start() < end:
            continue
        stop = headings[i + 1].start() if i + 1 < len(headings) else len(body)
        topic = body[heading.end() : stop][:45].split("\n")[0]
        if not mentions(topic) or re.search(r"横评|逐个对比|排行榜|\d+款", topic):
            continue
        end = next(
            (h.start() for h in headings[i + 1 :] if len(h[1]) <= len(heading[1])), len(body)
        )
        sections.append(body[heading.start() : end].strip())
    if sections and (not mentions(title) or re.search(r"对比|横评|排行|\d+款", title)):
        return "section", "\n".join(sections)
    if mentions(title):
        return "primary", body
    if not mentions(body):
        return None
    # 多产品横评只提取对应的小节或表格行，避免串入其他产品的功能。
    parts = re.split(r"(?=\s#{1,5}\s)|(?<=\|)\s+(?=\|)|\n+", body)
    relevant = [p.strip() for p in parts if mentions(p) and len(p.strip()) >= 24]
    if not relevant:
        return None
    excerpt = "\n".join(relevant)
    if not (
        re.search(r"对比|比较|横评|测评|选型|推荐|指南|清单|评测|排行|工具|方案|盘点|\d+款", title)
        or any(mentions(p[:60]) for p in relevant)
        or sum(compact(excerpt).count(n) for n in variants) >= 2
    ):
        return None
    return "section", excerpt


def classify(url, title, text, candidate):
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    path = parsed.path.lower()
    vendor = candidate and within(host, vendor_domain(candidate.official_domain))
    if any(within(host, d) for d in COMMUNITIES) or re.search(
        r"(^|[./])(community|forum|bbs|developer|users?)([./]|$)", host + path
    ):
        return "community", "discussion", "D"
    if any(within(host, d) for d in BLOGS):
        return "third_party", "blog", "C"
    if any(within(host, d) for d in MEDIA):
        return "media", "report", "B"
    origin = "vendor_candidate" if vendor else "third_party"
    if re.search(r"公司动态|入选|获奖|融资|签约|大会圆满|成功举办|新闻稿|荣获|获评", title):
        return origin, "news", "C"
    if re.search(r"对比|横评|评测|测评|工具选型|排行榜|推荐榜|实测", title):
        return origin, "comparison", "C"
    if re.search(r"白皮书|whitepaper", title + path, re.I):
        return origin, "whitepaper", "B" if vendor else "C"
    if not vendor:
        if re.search(r"/(?:tools?|item)/|工具导航|入口|网页版在线|下载站", path + " " + title):
            return origin, "directory", "C"
        if re.search(r"/blog/|博客|教程|指南", path + " " + title):
            return origin, "blog", "C"
        if re.search(r"官网|官方网站", title):
            return "unknown", "unverified", "unknown"
        return origin, "other", "unknown"
    # 厂商站内也有营销稿、百科、新闻和第三方来稿；域名命中本身不足以获得 A。
    if re.search(r"定价|价格表|收费标准|套餐价格|/pricing|/plans", title + path, re.I):
        return origin, "pricing", "A"
    if re.search(
        r"帮助中心|帮助文档|产品文档|操作手册|常见问题|使用说明|FAQ|技术文档", title, re.I
    ) or re.search(r"(?:^|[./])(?:docs?|help|support|manual|faq)(?:[./]|$)", host + path):
        return origin, "documentation", "A"
    if re.search(r"/blog/|/encyclopedia/|营销|最佳策略|深度解读|如何.*提效", path + " " + title):
        return origin, "marketing", "C"
    if re.search(r"实操流程|操作步骤|操作指南|使用教程|点击.{0,30}按钮", text) and not re.search(
        r"多少钱|收费模式|计费方式|选购指南", title
    ):
        return origin, "guide", "A"
    if (
        path in ("", "/")
        or re.search(r"/products?/|/features?/", path)
        or re.search(r"功能详解|功能介绍|产品概览|产品介绍", title)
    ):
        return origin, "product", "A"
    return origin, "article", "C"


def keywords(text):
    words = re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]+", text.casefold())
    terms = set()
    for word in words:
        if word.isascii():
            if len(word) > 1:
                terms.add(word)
        else:
            terms.update(word[i : i + 2] for i in range(len(word) - 1))
    return terms - {
        "是否",
        "支持",
        "可以",
        "功能",
        "相关",
        "提供",
        "如何",
        "能够",
        "请问",
        "官方",
        "帮助",
        "资料",
        "产品",
        "能否",
        "可否",
        "自动",
        "生成",
        "具备",
        "查看",
        "允许",
        "进行",
        "用户",
        "系统",
        "操作",
        "使用",
        "公司",
        "the",
        "and",
        "for",
        "can",
        "with",
    }


def excerpt(text, focus, limit, competitor=""):
    """在全文中选择最相关的连续窗口，尽量对齐句界，保持原文顺序。"""
    if len(text) <= limit:
        return text
    terms = keywords(focus)
    starts = {0, len(text) - limit}
    starts.update(range(0, len(text) - limit, max(1, limit // 4)))
    last = 0
    for m in re.finditer(r"[。！？\n]|(?=#{2,4} )", text):
        if last + max(1, limit // 10) <= m.end() <= len(text) - limit:
            starts.add(m.end())
            last = m.end()

    def score(start):
        part = text[start : start + limit]
        overlap = len(terms & keywords(part))
        brand = bool(competitor and compact(competitor) in compact(part))
        boundary = start == 0 or text[start - 1] in "。！？\n"
        return (overlap + 2 * brand, boundary, -start)

    start = max(starts, key=score)
    return text[start : start + limit].strip()


# 不同说法指向同一能力。问到多个关键条件时，单个泛词不能替代其余条件。
CONCEPTS = (
    r"上传|导入|upload|import",
    r"录音|音频|音视频|录制|audio|recording",
    r"负责人|指派给|责任人|分派给|assignee",
    r"时长上限|最长|时长限制|限时|(?:最多|不超过).{0,5}(?:小时|分钟)",
    r"跨公司|跨企业|跨组织|跨主体|多主体|不同公司",
    r"拦截|阻止|拒绝提交|提醒|预警|告警",
    r"待办|行动项|任务清单|action items?",
    r"说话人|发言人|声纹|speaker",
    r"查重|重复报销|重复提交|重复发票|重复开票|去重",
    r"验真|真伪|查验|真伪查验",
    r"独立|分别设置|单独配置|分开设置|分开使用",
    r"审批进度|审批状态|流程进度|审批节点|审批流程查询",
    r"含税|税价|税率|税点",
    r"交期|交货期|交付日期|到货时间|交货时间",
    r"起订量|起购量|最小订单量|最低订货量|moq",
    r"采购单|采购订单|转订单|转为订单|生成[^\s。]{0,4}订单|\bpo\b|生成\s*po",
    r"(?:转(?:换为|换|成|为)?|生成|创建|下推|开立)\s*(?:采购订单|采购单|订单|po\b)",
    r"报价|询比价|询价",
    r"寻源|定标",
    r"自动(?:对比|比较|比价)|自动化比价|智能比价|一键比价",
    r"隐私|privacy",
    r"价格|定价|套餐|收费|费用标准|pricing",
    r"离线|断网|无网|无互联网|offline",
    r"导出|export",
    r"同步|sync",
    r"退款|退回原账户|退费|refund",
    r"库存|余量|存货",
    r"恢复|还原|找回|restore",
    r"候补|候选队列|排队等候|waitlist",
    r"冲突|并发修改|同时编辑|conflict",
    r"权限|访问控制|授权|permission",
    r"批量|批处理|batch",
    r"加密|encrypt",
)


# 一页往往同时讨论多个动作。关键关系需要在同一语句内出现，不能跨章节拼出。
RELATIONS = (
    (r"导入|上传|upload|import", r"音频|录音|录制|音视频|mp3|wav|recording|audio"),
    (r"独立|单独|分开|分别", r"查重|验真|查验|重复检测"),
    (r"指派|分配|分派", r"负责人|责任人|assignee"),
    (r"提取|抽取|生成|识别|整理|添加", r"待办|任务清单|行动项"),
    (r"识别|区分|辨别|分离|标注", r"发言人|说话人|声纹"),
    (
        r"报价|比价|询价|寻源",
        r"(?:转(?:换为|换|成|为)?|生成|创建|下推)\s*(?:采购)?(?:订单|单|po\b)",
    ),
    (r"加权|权重|折算", r"起订量|起购量|最低订货量|moq"),
)


def relations_present(question, text):
    for action, obj in RELATIONS:
        if not re.search(action, question) or not re.search(obj, question):
            continue
        if not any(
            re.search(action, part) and re.search(obj, part)
            for part in re.split(r"[。！？；;\n]|\[\.\.\.\]", text)
        ):
            return False
    return True


def match_score(question, title, body):
    """正文必须提供局部证据，标题只参与排序。跨页摘录的省略号视为边界。"""
    q = unicodedata.normalize("NFKC", question).casefold()
    text = unicodedata.normalize("NFKC", body).casefold()
    scores = []
    for part in re.split(r"\[\.\.\.\]|\n#{1,2}\s+", text):
        for start in range(0, len(part), 260):
            window = part[start : start + 520]
            if relations_present(q, window):
                scores.append(_window_score(q, title, window))
            if start + 520 >= len(part):
                break
    return max(scores, default=0)


def _window_score(q, title, text):
    needed = [p for p in CONCEPTS if re.search(p, q)]
    fmt = r"(?<![a-z0-9])(?:mp3|wav|m4a|pdf|docx|xlsx|csv)(?![a-z0-9])"
    formats = set(re.findall(fmt, q))
    if not all(re.search(p, text) for p in needed) or formats - set(re.findall(fmt, text)):
        return 0
    q = re.sub(r"是否|能否|可否|支持|可以|如何|请问|查看|能够|自动|进行|还是|提供|功能", " ", q)
    terms = keywords(q)
    available = keywords(text)
    hits = terms & available
    coverage = len(hits) / max(1, len(terms))
    if needed or formats:
        # 命中通用动作后仍需检查具体对象，避免仅凭“导出”匹配“导出用户批注”。
        other = keywords(re.sub("|".join([fmt, *needed]), " ", q))
        if len(other) >= 2 and len(other & available) / len(other) < 0.35:
            return 0
    elif (len(hits) < 2 and len(terms) > 1) or coverage < 0.4:
        return 0
    return coverage + len(needed) + len(formats) + 0.2 * len(hits & keywords(title))


def facets(focus):
    return [s.strip() for s in re.split(r"[、，,；;。？！\n]", focus) if keywords(s)]


def _missing_topic(focus, candidate, core, used=()):
    """返回补充搜索词和选中的基础主题。"""
    rows = [r for r in core if r["competitor"] == candidate.name]
    topics = facets(focus)
    hint = candidate.evidence_focus.strip()
    if not topics:
        return (hint[:90] or focus[:90]), None

    def priority(topic):
        count = sum(bool(match_score(topic, "", r["snippet"])) for r in rows)
        action = bool(
            re.search(
                r"转订单|转采购|转人工|转为|触发|冲突|撤销|恢复|生成|同步|核销|审批进度", topic
            )
        )
        overlap = len(keywords(topic) & keywords(hint))
        # 同一批竞品尽量覆盖不同主题，避免三个产品都补搜同一个泛词。
        return (compact(topic) in used, count, not action, -overlap)

    topic = min(topics, key=priority)
    question = topic
    if hint and compact(hint) not in compact(topic):
        question += " " + hint[:80]
    return question[:180], topic


def missing_topic(focus, candidate, core, used=()):
    """按当前竞品已有证据选择主题，优先补齐未覆盖的流程动作。"""
    return _missing_topic(focus, candidate, core, used)[0]


def missing_topics(focus, candidates, core):
    """为一组竞品分别选择补充主题，同一题内尽量不重复。"""
    used = set()
    result = []
    for candidate in candidates:
        question, topic = _missing_topic(focus, candidate, core, used)
        result.append(question)
        if topic:
            used.add(compact(topic))
    return result


def relevant(row, focus):
    """过滤与需求无关的同站页面，正文至少支持一个子主题。"""
    text = row["snippet"]
    if re.search(r"/(?:privacy|terms|legal)(?:[./_-]|$)", row["url"], re.I) and not re.search(
        r"隐私|条款|合规|安全|privacy", focus, re.I
    ):
        return False
    return any(match_score(topic, "", text) for topic in facets(focus))
