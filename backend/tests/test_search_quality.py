from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from backend.app.agents.schemas import Candidate, Discovery, SearchRequest
from backend.app.orchestration.search_quality import (
    classify,
    excerpt,
    match_score,
    resolve_name,
    vendor_domain,
)
from backend.app.orchestration.web_search import (
    LiveSearch,
    clean,
    match_revision,
    select_unique,
)
from backend.app.workers import research
from backend.mcp_server import server


@pytest.mark.parametrize(
    "host, path, title, expected",
    [
        ("help.vendor.cn", "/price", "妙记价格", ("vendor_candidate", "documentation", "A")),
        ("cloud.vendor.cn", "/developer/article/1", "妙记官方", ("community", "discussion", "D")),
        ("notvendor.cn", "/help", "妙记官方", ("third_party", "other", "unknown")),
        ("36kr.com", "/p/1", "资讯", ("media", "report", "B")),
        ("foo.cnblogs.com", "/1", "妙记官方", ("third_party", "blog", "C")),
        ("docs.vendor.cn", "/install", "安装", ("vendor_candidate", "documentation", "A")),
        ("vendor.cn", "/features/abc", "功能", ("vendor_candidate", "product", "A")),
        ("vendor.cn", "/plans", "价格", ("vendor_candidate", "pricing", "A")),
        ("vendor.cn", "/blog/123", "提效", ("vendor_candidate", "marketing", "C")),
        ("vendor.cn", "/x", "公司动态", ("vendor_candidate", "news", "C")),
        ("vendor.cn", "/forum/abc", "官网", ("community", "discussion", "D")),
        ("vendor.cn.net", "/help", "帮助中心", ("third_party", "other", "unknown")),
        ("vendor.cn", "/article", "平台白皮书", ("vendor_candidate", "whitepaper", "B")),
        ("site.cn", "/tool/vendor", "妙记官网", ("third_party", "directory", "C")),
    ],
)
def test_page_classification(host, path, title, expected):
    candidate = Candidate(name="妙记", official_domain="https://www.vendor.cn/")
    assert classify("https://" + host + path, title, "", candidate) == expected


@pytest.mark.parametrize(
    "host", ["a.zhihu.com", "com.cn", "bad@x.cn", "127.0.0.1", "x.cn/d", "", "x.cn:80"]
)
def test_domain_hint_validation(host):
    assert not vendor_domain(host)


def test_product_specific_section_keeps_child_headings_and_discards_neighbors():
    c = Candidate(name="飞书妙记", official_domain="feishu.cn")
    row = dict(
        title="音频转换技巧",
        url="https://www.feishu.cn/article/1",
        snippet="## 飞书妙记 #### 批量转写实操流程 点击导入本地MP3、WAV文件 "
        "### 待办管理 指派负责人 ## 其他工具 支持 XLSX 导出",
    )
    source = clean([row], "query", c)[0]
    assert source["grade"] == "A" and source["subject"] == "section"
    assert "XLSX" not in source["snippet"]
    assert match_score("导入MP3和WAV文件并指派负责人", "", source["snippet"])
    assert not clean(
        [{**row, "title": "MeetGeek", "snippet": "录音 ### 替代方案 飞书妙记 " * 4}], "q", c
    )
    assert not clean([{**row, "title": "飞书妙记公司动态"}], "q", c)


def test_duplicate_path_and_content_not_same_title():
    rows = [
        dict(title="同一模板标题", snippet=str(n) * 30, url="https://site.cn/" + path)
        for n, path in enumerate(("blog/tool/thing", "tool/thing", "news/11", "news/22"))
    ]
    assert select_unique(rows, 9) == [rows[0], *rows[2:]]


def test_alias_resolution_and_legacy_misattribution():
    c = Candidate(name="腾讯会议AI", aliases=["Tencent Meeting"])
    assert resolve_name("腾讯会议", [c]) == resolve_name("Tencent Meeting", [c]) == c
    assert resolve_name("腾讯会议", [c, Candidate(name="腾讯会议智能助手")]) is None
    old = dict(
        competitor=c.name,
        title="Otter.ai",
        url="https://a.cn",
        grade="C",
        snippet="支持上传历史录音生成会议纪要 ### 替代方案 腾讯会议AI",
    )
    ask = SearchRequest(competitor="腾讯会议", question="上传历史录音生成会议纪要")
    assert not match_revision([old], [ask], candidates=[c])[0]
    good = {**old, "title": "腾讯会议功能"}
    assert match_revision([good], [ask], candidates=[c]) == ([good], [])


@pytest.mark.parametrize(
    "question,weak,strong",
    [
        ("选定报价后生成采购单", "仅报价，支持采购订单跟踪", "确认报价后一键生成采购单"),
        ("报价转订单", "报价分析，订单协同", "供应商报价转为订单"),
        ("能否提取待办并指派负责人", "提取待办", "提取待办事项后指派负责人"),
        ("跨公司重复报销提醒", "重复报销提醒", "跨公司发现重复报销将提醒"),
        ("是否支持导入MP3和WAV文件", "可导入 MP3", "导入 MP3 或 WAV 格式音频"),
        ("是否支持发票查重和验真", "发票可查重", "发票查重、验真"),
        ("能否查看审批进度", "支持审批", "可查看审批状态"),
        ("含税价和最小起订量自动对比", "含税报价自动对比", "含税价和最小起订量可自动比价"),
        ("支持数据脱敏吗", "支持数据上传", "可配置数据脱敏"),
        ("导出用户批注记录", "可导出数据", "用户批注记录支持导出"),
        ("离线编辑后同步", "在线编辑后同步", "离线编辑后可以同步"),
        ("缺货后支持退款吗", "支持退款政策", "缺货后支持退款"),
        ("取消预约后通知候补", "预约消息通知", "取消预约后通知候补名单第一人"),
    ],
)
def test_action_or_format_cannot_be_replaced_by_generic_words(question, weak, strong):
    assert not match_score(question, "", weak)
    assert match_score(question, "", strong)


def test_excerpt_can_reach_beyond_old_mcp_cutoff():
    text = "无关的导航文字。" * 720 + "发票查重和审批进度可查询。" + "旧闻。" * 500
    selected = excerpt(text, "发票查重、审批进度", 200)
    assert "发票查重和审批进度" in selected and selected in text and len(selected) <= 200


async def test_real_mcp_argument_contract_with_local_tavily_stub(monkeypatch):
    client = Mock()
    client.search.return_value = {
        "results": [dict(title="甲产品", url="https://example.cn", content="资料" * 9000)]
    }
    monkeypatch.setattr(server, "TavilyClient", lambda api_key: client)
    monkeypatch.setattr(server, "get_settings", lambda: SimpleNamespace(tavily_api_key="fake"))

    async def send(params):
        return server.search_web(**params)

    tool = SimpleNamespace(
        name="search_web", args={"domain": {}}, ainvoke=AsyncMock(side_effect=send)
    )
    monkeypatch.setattr(
        research,
        "MultiServerMCPClient",
        lambda _: SimpleNamespace(get_tools=AsyncMock(return_value=[tool])),
    )
    rows = await research._search_with_mcp("q", domain="www.example.cn", domain_mode="restrict")
    assert len(rows[0]["snippet"]) == 16000
    client.search.assert_called_once_with(
        query="q", max_results=8, include_domains=["example.cn"], include_domains_mode="restrict"
    )
    tool.args = {}
    await research._search_with_mcp("q", domain="example.cn", domain_mode="restrict")
    assert client.search.call_args.kwargs["query"] == "site:example.cn q"
    await research._search_with_mcp("q", domain="example.cn", domain_mode="prefer")
    assert client.search.call_args.kwargs["query"] == "q"


async def test_empty_restricted_search_reuses_discovery_and_broadens_revision():
    async def fetch(query, *, max_results, **filters):
        if not filters:
            return [
                dict(title="甲产品", url="https://other.cn/main", snippet="甲产品可以发起采购审批")
            ]
        if filters["domain_mode"] == "restrict":
            return [dict(title="甲产品", url="https://wrong.cn", snippet="域名不符")]
        return [dict(title="甲产品", url="https://other.cn/help", snippet="支持发票查重和验真")]

    live = LiveSearch(fetch)
    ask = AsyncMock(
        return_value=Discovery(candidates=[Candidate(name="甲产品", official_domain="v.cn")])
    )
    first = await live.initial({"idea": "报销"}, ask)
    assert [r["url"] for r in first] == ["https://other.cn/main"]
    req = [SearchRequest(competitor="甲产品", question="发票查重和验真")]
    extra = await live.supplement(req, first)
    assert len(extra) == 1
    assert live.filters == [
        {},
        {"domain": "v.cn", "domain_mode": "restrict"},
        {"domain": "v.cn", "domain_mode": "prefer"},
    ]
