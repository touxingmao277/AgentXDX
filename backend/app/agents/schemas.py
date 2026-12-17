from typing import Literal

from pydantic import BaseModel, Field


class Competitor(BaseModel):
    name: str
    overview: str
    target_users: str
    key_features: list[str] = Field(default_factory=list)
    differentiators: list[str] = Field(default_factory=list)
    source_ids: list[str] = Field(default_factory=list)


class ResearchFindings(BaseModel):
    competitors: list[Competitor] = Field(default_factory=list)
    evidence_gaps: list[str] = Field(default_factory=list)


class CompetitorAnalysis(BaseModel):
    comparison: list[dict[str, str]] = Field(default_factory=list)
    market_patterns: list[str] = Field(default_factory=list)
    opportunities: list[str] = Field(default_factory=list)
    evidence_gaps: list[str] = Field(default_factory=list)


class ProductProposal(BaseModel):
    target_user: str
    primary_scenario: str
    mvp_features: list[str] = Field(default_factory=list)
    later_features: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)


class Critique(BaseModel):
    approved: bool
    concerns: list[str] = Field(default_factory=list)
    unsupported_claims: list[str] = Field(default_factory=list)
    revision_request: str = ""
    revision_target: Literal["none", "research", "analysis", "product"] = "none"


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
