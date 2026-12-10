"""Tests for per-case scoring, denominators, billing coverage, and dataset integrity."""

import pytest
from evals.metrics import CaseResult, ModelCall, calculate_metrics, percentile


def row(
    case_id: str,
    *,
    expected: list[str],
    actual: list[str],
    clean: bool = False,
    block: bool | None = None,
    latency: float = 0,
) -> CaseResult:
    return CaseResult(
        case_id=case_id,
        category="clean_trap" if clean else "code_diff",
        expected_findings=expected,
        expected_block=not clean,
        expected_sqlstate=None,
        thread_id=f"thread-{case_id}",
        run_id=f"run-{case_id}",
        trace_id=f"trace-{case_id}",
        predicted_findings=actual,
        block=block,
        latency_ms=latency,
    )


def test_micro_scores_count_codes_per_case_and_deduplicate() -> None:
    results = [
        row("a", expected=["X", "Y"], actual=["X", "X"], block=True),
        row("b", expected=["Y"], actual=["X"], block=False),
        row("c", expected=[], actual=["Y"], clean=True, block=False),
    ]
    m = calculate_metrics(results)
    assert m.precision == pytest.approx(1 / 3)
    assert m.recall == pytest.approx(1 / 3)
    assert m.f1 == pytest.approx(1 / 3)
    assert m.block_accuracy == pytest.approx(2 / 3)
    assert m.clean_trap_fpr == 1


def test_clean_false_positives_include_blocks_and_unclassified_risks() -> None:
    results = [
        row("a", expected=[], actual=[], clean=True, block=True),
        row("b", expected=[], actual=[], clean=True, block=False),
        row("c", expected=[], actual=[], clean=True, block=False),
        row("d", expected=[], actual=[], clean=True, block=None),
    ]
    results[1].unclassified_risk = True
    results[3].errors["model"] = "ValidationError"
    m = calculate_metrics(results)
    assert m.clean_trap_fpr == pytest.approx(2 / 4)
    assert m.block_accuracy == pytest.approx(2 / 4)
    assert m.case_errors == 1


def test_tool_status_and_sql_outcome_have_separate_denominators() -> None:
    cold = row("a", expected=[], actual=[], latency=10)
    failed = row("b", expected=[], actual=[], latency=30)
    cached = row("c", expected=[], actual=[], latency=20)
    cold.tools = {"static_rules": True, "sql_sandbox": True}
    cold.sql_matches = True
    failed.tools = {"static_rules": True, "pgvector": False}
    cached.cache_hit = True
    m = calculate_metrics([cold, failed, cached])
    assert m.tool_calling_accuracy == 0.5
    assert m.tool_eligible_cases == 2
    assert m.sql_outcome_accuracy == 1
    assert m.cache_hit_rate == pytest.approx(1 / 3)
    assert m.latency_p50_ms == 20
    assert m.latency_p95_ms == 29
    assert calculate_metrics([cached]).tool_calling_accuracy is None


def test_usage_counts_escalations_and_cache_savings_and_preserves_unknowns() -> None:
    paid = row("a", expected=[], actual=[])
    cached = row("b", expected=[], actual=[])
    paid.calls = [
        ModelCall(tier="fast", requested_model="fast", cost_usd=0.01, tokens=120),
        ModelCall(tier="strong", requested_model="strong", cost_usd=0.03, tokens=280),
    ]
    cached.cache_hit = True
    m = calculate_metrics([paid, cached])
    assert m.total_tokens == 400
    assert m.cost_per_100_prs_usd == pytest.approx(2)
    assert calculate_metrics([cached]).cost_per_100_prs_usd == 0
    paid.calls[0].cost_usd = None
    paid.calls[0].tokens = None
    m = calculate_metrics([paid, cached])
    assert m.total_tokens is None
    assert m.cost_per_100_prs_usd is None
    assert m.known_cost_usd == pytest.approx(0.03)
    assert m.unknown_cost_cases == 1


def test_percentile_validates_sample_and_includes_endpoints() -> None:
    assert percentile([42], 95) == 42
    assert percentile([100, 0], 0) == 0
    assert percentile([100, 0], 100) == 100
    with pytest.raises(ValueError):
        percentile([], 50)


def test_frozen_corpus_rejects_byte_changes(tmp_path, monkeypatch) -> None:
    from evals import frozen

    original, digest = frozen.frozen_dataset()
    (tmp_path / "dataset.jsonl").write_bytes(original + b"\n")
    (tmp_path / "dataset.sha256").write_text(f"{digest}  dataset.jsonl\n", encoding="ascii")
    monkeypatch.setattr(frozen, "ROOT", tmp_path)
    with pytest.raises(ValueError, match="frozen SHA-256"):
        frozen.frozen_dataset()
