"""Serializable graph and human review contracts."""

from typing import Annotated, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Profile = Literal["baseline", "cheap_tools", "hybrid_cached"]
RunStatus = Literal["running", "interrupted", "completed", "failed"]


class Approved(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approved"]


class Edited(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["edited"]
    text: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30_000)]


class Rejected(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["rejected"]
    reason: Annotated[str, StringConstraints(max_length=2_000)] | None = None


Decision = Annotated[Approved | Edited | Rejected, Field(discriminator="decision")]


class Finding(BaseModel):
    code: str
    severity: Literal["low", "medium", "high"]
    path: str
    line: int
    evidence: str


class ContextFinding(BaseModel):
    title: str
    severity: Literal["low", "medium", "high"]
    rationale: str


class Proposal(BaseModel):
    summary: str
    patch: str
    findings: list[ContextFinding]


class SandboxStep(BaseModel):
    status: str
    autocommit: bool
    sqlstate: str | None
    locks: list[str]
    plan_nodes: list[str]


class UsageSummary(BaseModel):
    model: str
    attempts: int
    input_tokens: int | None
    output_tokens: int | None
    cost_usd: float | None


class AuditState(TypedDict, total=False):
    thread_id: str
    run_id: str
    config_profile: Profile
    diff: str
    sql: list[dict[str, str | int]]
    static_findings: list[dict[str, str | int]]
    guidelines: list[dict[str, str]]
    sandbox: list[dict[str, object]]
    usage: dict[str, object]
    proposal: dict[str, object]
    decision: dict[str, object]
    final_patch: str | None
    status: RunStatus
