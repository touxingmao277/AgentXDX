"""提供受控的 Tavily 搜索 MCP 工具，不执行搜索结果中的内容。"""

from typing import Literal

from mcp.server.fastmcp import FastMCP
from tavily import TavilyClient

from backend.app.config import get_settings
from backend.app.orchestration.search_quality import vendor_domain

mcp = FastMCP("competitor-research-tools", host="0.0.0.0", port=8001)


@mcp.tool()
def search_web(
    query: str,
    max_results: int = 8,
    domain: str = "",
    domain_mode: Literal["restrict", "prefer"] = "prefer",
) -> dict:
    """搜索公开网页，返回标题、链接、摘录及获取时间。"""
    settings = get_settings()
    if not settings.tavily_api_key:
        raise ValueError("未配置 TAVILY_API_KEY，无法执行联网搜索")
    safe_query = query.strip()[:500]
    if not safe_query:
        raise ValueError("搜索词不能为空")
    client = TavilyClient(api_key=settings.tavily_api_key)
    options = {}
    if domain:
        verified = vendor_domain(domain)
        if not verified:
            raise ValueError("无效的检索域名")
        options = {"include_domains": [verified], "include_domains_mode": domain_mode}
    response = client.search(query=safe_query, max_results=max(1, min(max_results, 10)), **options)
    results = []
    for item in response.get("results", [])[:10]:
        results.append(
            {
                "title": str(item.get("title", ""))[:500],
                "url": str(item.get("url", ""))[:2000],
                "snippet": str(item.get("content", ""))[:16000],
                "score": item.get("score"),
            }
        )
    return {"query": safe_query, "results": results}


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
