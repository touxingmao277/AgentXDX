import re
from typing import Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Fact(BaseModel):
    """一条可核查的陈述。旧版字符串没有独立证据，不能套用整款竞品的引用。"""

    # 生成端要求显式返回两项。读取旧报告仍兼容字符串和缺省引用。
    model_config = ConfigDict(json_schema_extra={"required": ["text", "source_ids"]})
    text: str = Field(min_length=1, description="单一可核查事实，保留原文限定条件")
    source_ids: list[str] = Field(
        default_factory=list, description="直接支持本条事实的本产品来源编号，缺证据填空数组"
    )

    @model_validator(mode="before")
    @classmethod
    def legacy(cls, value):
        if isinstance(value, str):
            return {"text": value}
        if isinstance(value, dict) and "text" not in value and "source_ids" not in value:
            return {"text": "；".join(f"{k}：{v}" for k, v in value.items())}
        return value

    def markdown(self) -> str:
        refs = " ".join(f"[{key}]" for key in self.source_ids)
        return f"{self.text} {refs}" if refs else f"待核实（缺少来源）· {self.text}"


def evidence_ids(sources: list[dict[str, str]]) -> set[str]:
    """校验网页地址或文档位置及摘录，语义是否相符仍需人工复核。"""
    valid = set()
    for item in sources:
        try:
            if item.get("kind") == "document":
                UUID(item.get("document_id", ""))
                UUID(item.get("chunk_id", ""))
                title = item.get("title", "").strip()
                if (
                    re.fullmatch(r"D[1-9]\d*", item.get("id", ""))
                    and re.fullmatch(r"[0-9a-f]{64}", item.get("version", ""))
                    and title
                    and item.get("snippet", "").strip()
                    and int(item.get("position", "0")) > 0
                    and (not title.lower().endswith(".pdf") or int(item.get("page", "0")) > 0)
                ):
                    valid.add(item["id"])
                continue
            url = urlsplit(item.get("url", ""))
        except (ValueError, TypeError, AttributeError):
            continue
        if (
            not item.get("id", "").startswith("D")
            and url.scheme in {"http", "https"}
            and url.hostname
            and item.get("snippet", "").strip()
        ):
            valid.add(item["id"])
    return valid


class Competitor(BaseModel):
    name: str
    overview: Fact
    target_users: Fact
    key_features: list[Fact] = Field(default_factory=list)
    differentiators: list[Fact] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)

    def facts(self) -> list[Fact]:
        return [self.overview, self.target_users, *self.key_features, *self.differentiators]


class ResearchFindings(BaseModel):
    competitors: list[Competitor] = Field(default_factory=list)
    evidence_gaps: list[str] = Field(default_factory=list)


class CompetitorAnalysis(BaseModel):
    comparison: list[Fact] = Field(default_factory=list)
    market_patterns: list[str] = Field(default_factory=list)
    opportunities: list[str] = Field(default_factory=list)
    evidence_gaps: list[str] = Field(default_factory=list)


class ProductProposal(BaseModel):
    target_user: str
    primary_scenario: str
    mvp_features: list[str] = Field(default_factory=list)
    later_features: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class SearchRequest(BaseModel):
    competitor: str = Field(min_length=1, max_length=100)
    question: str = Field(min_length=1, max_length=240)


class Candidate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    official_domain: str = ""
    aliases: list[str] = Field(default_factory=list, max_length=4)
    evidence_focus: str = ""


class Discovery(BaseModel):
    candidates: list[Candidate] = Field(max_length=3)


class Critique(BaseModel):
    approved: bool
    concerns: list[str] = Field(default_factory=list)
    unsupported_claims: list[str] = Field(default_factory=list)
    revision_request: str = ""
    revision_target: Literal["none", "research", "analysis", "product"] = "none"
    search_requests: list[SearchRequest] = Field(default_factory=list, max_length=3)


class MessageIntent(BaseModel):
    intent: Literal["chat", "follow_up", "research", "clarify"]
    reason: str = ""


class ResearchReport(BaseModel):
    idea: str
    target_market: str
    research_focus: str = ""
    researched_at: str
    competitors: list[Competitor]
    analysis: CompetitorAnalysis
    product_proposal: ProductProposal
    critique: Critique
    sources: list[dict[str, str]]
    limitations: list[str] = Field(default_factory=list)
    citation_checks: list[dict] = Field(default_factory=list)
    revision_stopped: bool = False
