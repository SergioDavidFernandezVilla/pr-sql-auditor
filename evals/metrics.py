"""Typed per-case observations and deterministic benchmark metrics."""

import math
from collections.abc import Sequence
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field


class ModelCall(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    tier: str
    requested_model: str
    model: str | None = None
    tokens: int | None = None
    cost_usd: float | None = None


class CaseResult(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")

    case_id: str
    category: str
    expected_findings: list[str]
    expected_block: bool
    expected_sqlstate: str | None
    thread_id: str
    run_id: str
    trace_id: str
    predicted_findings: list[str] = Field(default_factory=list)
    block: bool | None = None
    would_trigger_hitl: bool | None = None
    unclassified_risk: bool = False
    confidence: float | None = None
    escalation_reasons: list[str] = Field(default_factory=list)
    latency_ms: float = 0.0
    cache_hit: bool = False
    tools: dict[str, bool] = Field(default_factory=dict)
    sqlstate: str | None = None
    sql_matches: bool | None = None
    calls: list[ModelCall] = Field(default_factory=list)
    errors: dict[str, str] = Field(default_factory=dict)


@dataclass(frozen=True)
class Metrics:
    cases: int
    case_errors: int
    precision: float
    recall: float
    f1: float
    block_accuracy: float
    clean_trap_fpr: float | None
    clean_traps: int
    tool_calling_accuracy: float | None
    tool_eligible_cases: int
    sql_outcome_accuracy: float | None
    latency_p50_ms: float
    latency_p95_ms: float
    total_tokens: int | None
    cost_per_100_prs_usd: float | None
    known_cost_usd: float
    unknown_cost_cases: int
    cache_hit_rate: float


def percentile(values: Sequence[float], percent: float) -> float:
    """Return the linearly interpolated percentile, including sample endpoints."""
    if not values or not 0 <= percent <= 100:
        raise ValueError("Percentiles require a nonempty sample and a percentile from 0 to 100")
    ordered = sorted(values)
    position = (len(ordered) - 1) * percent / 100
    lower = math.floor(position)
    return ordered[lower] + (ordered[math.ceil(position)] - ordered[lower]) * (position - lower)


def calculate_metrics(results: Sequence[CaseResult]) -> Metrics:
    """Score per-case code sets and report service and billing coverage separately."""
    count = len(results)
    if not count:
        raise ValueError("Cannot calculate metrics from an empty run")

    tp = fp = fn = 0
    for result in results:
        actual, expected = set(result.predicted_findings), set(result.expected_findings)
        tp += len(actual & expected)
        fp += len(actual - expected)
        fn += len(expected - actual)

    precision = tp / (tp + fp) if tp + fp else 0.0
    recall = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else 0.0
    clean = [case for case in results if case.category == "clean_trap"]
    tools = [case.tools for case in results if case.tools]
    sql = [case.sql_matches for case in results if case.sql_matches is not None]
    latencies = [case.latency_ms for case in results]
    calls = [call for case in results for call in case.calls]
    unknown_cost_cases = sum(any(call.cost_usd is None for call in case.calls) for case in results)
    known_cost = math.fsum(call.cost_usd for call in calls if call.cost_usd is not None)
    return Metrics(
        cases=count,
        case_errors=sum(bool(case.errors) for case in results),
        precision=precision,
        recall=recall,
        f1=f1,
        block_accuracy=sum(case.block == case.expected_block for case in results) / count,
        clean_trap_fpr=(
            sum(
                bool(case.predicted_findings or case.unclassified_risk or case.block)
                for case in clean
            )
            / len(clean)
            if clean
            else None
        ),
        clean_traps=len(clean),
        tool_calling_accuracy=sum(all(case.values()) for case in tools) / len(tools)
        if tools
        else None,
        tool_eligible_cases=len(tools),
        sql_outcome_accuracy=sum(value is True for value in sql) / len(sql) if sql else None,
        latency_p50_ms=percentile(latencies, 50),
        latency_p95_ms=percentile(latencies, 95),
        total_tokens=(
            None
            if any(call.tokens is None for call in calls)
            else sum(call.tokens for call in calls if call.tokens is not None)
        ),
        cost_per_100_prs_usd=None if unknown_cost_cases else 100 * known_cost / count,
        known_cost_usd=known_cost,
        unknown_cost_cases=unknown_cost_cases,
        cache_hit_rate=sum(case.cache_hit for case in results) / count,
    )
