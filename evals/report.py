"""Generate the evaluation report exclusively from saved case observations."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from app.graph.state import Profile
from evals.metrics import CaseResult, calculate_metrics


class ProfileRun(BaseModel):
    profile: Profile
    temperature: Literal["cold", "warm"]
    benchmark_id: str
    dataset_sha256: str
    llm_fast_model: str
    llm_strong_model: str
    concurrency: int
    source_revision: str
    versions: dict[str, str]
    model_wall_timeout_seconds: int | None = None
    cases: list[CaseResult]


def write_report(paths: list[Path], destination: Path) -> None:
    runs = [ProfileRun.model_validate_json(path.read_text(encoding="utf-8")) for path in paths]
    if not runs:
        raise ValueError("No profile results to report")
    if len({(run.dataset_sha256, run.benchmark_id) for run in runs}) != 1:
        raise ValueError("Cannot combine raw results from separate benchmarks")
    run_id = runs[0].benchmark_id
    dataset = runs[0].dataset_sha256
    fast, strong = runs[0].llm_fast_model, runs[0].llm_strong_model
    lines = [
        "# Evaluation summary",
        "",
        f"Benchmark `{run_id}` used dataset `{dataset}` with concurrency {runs[0].concurrency}.",
        f"Configured model tiers were `{fast}` (fast) and `{strong}` (strong).",
        "",
        "| Run | Cases | Errors | Precision | Recall | F1 | Block accuracy | Clean FPR | "
        "Tool accuracy | SQL outcome accuracy | p50 ms | p95 ms | Tokens | USD / 100 PRs | "
        "Cache hits |",
        "| --- " + "| ---: " * 14 + "|",
    ]

    def rate(value: float | None) -> str:
        return "N/A" if value is None else f"{value:.2%}"

    def cost(value: float | None) -> str:
        return "Unknown" if value is None else f"${value:.6f}"

    for run in runs:
        m = calculate_metrics(run.cases)
        tokens = str(m.total_tokens) if m.total_tokens is not None else "Unknown"
        lines.append(
            f"| {run.profile} {run.temperature} | {m.cases} | {m.case_errors} | "
            f"{rate(m.precision)} | {rate(m.recall)} | {rate(m.f1)} | {rate(m.block_accuracy)} | "
            f"{rate(m.clean_trap_fpr)} | {rate(m.tool_calling_accuracy)} | "
            f"{rate(m.sql_outcome_accuracy)} | "
            f"{m.latency_p50_ms:.2f} | {m.latency_p95_ms:.2f} | {tokens} | "
            f"{cost(m.cost_per_100_prs_usd)} | {rate(m.cache_hit_rate)} |"
        )

    lines += [
        "",
        "## Coverage",
        "",
        "| Run | Clean traps | Cases with live tool calls | Known USD | "
        "Cases with unknown billing |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    for run in runs:
        m = calculate_metrics(run.cases)
        lines.append(
            f"| {run.profile} {run.temperature} | {m.clean_traps} | {m.tool_eligible_cases} | "
            f"{cost(m.known_cost_usd)} | {m.unknown_cost_cases} |"
        )
    lines += [
        "",
        "Finding metrics micro-average per-case catalog sets. A clean trap is a false positive "
        "when it has a finding, an unclassified risk, or a block. The error column records "
        "execution failures. Tool accuracy covers cases with live static, SQL, or retrieval "
        "calls and requires all attempted tools to succeed. Native SQL failures can be valid "
        "tool outcomes. SQL outcome accuracy compares observed SQLSTATE with the dataset label "
        "and includes replayed outcomes on warm hits. Latency uses linear interpolation over "
        "execution times after admission to the concurrency pool. Missing cost or token reports "
        "make the corresponding totals unknown.",
    ]

    if len({run.source_revision for run in runs}) > 1:
        lines += [
            "",
            "## Run provenance",
            "",
            "The benchmark resumed from completed profile artifacts. The retained observations "
            "keep their original source fingerprints.",
            "",
        ]
        for run in runs:
            deadline = (
                f"{run.model_wall_timeout_seconds} s per model call"
                if run.model_wall_timeout_seconds is not None
                else "provider client timeout only"
            )
            lines.append(f"- {run.profile} {run.temperature}: `{run.source_revision}`, {deadline}.")

    cold = next((r for r in runs if r.profile == "hybrid_cached" and r.temperature == "cold"), None)
    warm = next((r for r in runs if r.temperature == "warm"), None)
    if cold and warm:
        by_id = {case.case_id: case for case in cold.cases}
        c = calculate_metrics([by_id[case.case_id] for case in warm.cases])
        w = calculate_metrics(warm.cases)
        reduction = 1 - w.latency_p95_ms / c.latency_p95_ms if c.latency_p95_ms else None
        savings = (
            c.cost_per_100_prs_usd - w.cost_per_100_prs_usd
            if c.cost_per_100_prs_usd is not None and w.cost_per_100_prs_usd is not None
            else None
        )
        lines += [
            "",
            "## Paired Redis re-audit benchmark",
            "",
            "| Cases | Cache hit rate | Cold p95 ms | Warm p95 ms | p95 reduction | "
            "Cold USD / 100 PRs | Warm USD / 100 PRs | Savings per 100 PRs |",
            "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            f"| {w.cases} | {rate(w.cache_hit_rate)} | {c.latency_p95_ms:.2f} | "
            f"{w.latency_p95_ms:.2f} | {rate(reduction)} | {cost(c.cost_per_100_prs_usd)} | "
            f"{cost(w.cost_per_100_prs_usd)} | {cost(savings)} |",
        ]
        if w.clean_trap_fpr is not None and c.clean_trap_fpr is not None:
            warm_false_positives = round(w.clean_trap_fpr * w.clean_traps)
            cold_false_positives = round(c.clean_trap_fpr * c.clean_traps)
            lines += [
                "",
                f"The warm sample includes {w.clean_traps} clean traps among {w.cases} cases. "
                f"Warm clean-trap FPR is {warm_false_positives}/{w.clean_traps} "
                f"({rate(w.clean_trap_fpr)}). The same cases in the cold hybrid run had "
                f"{cold_false_positives}/{c.clean_traps} false positives "
                f"({rate(c.clean_trap_fpr)}).",
            ]
            if all(
                case.cache_hit
                and case.predicted_findings == by_id[case.case_id].predicted_findings
                and case.block == by_id[case.case_id].block
                and case.unclassified_risk == by_id[case.case_id].unclassified_risk
                for case in warm.cases
            ):
                lines.append("All warm cases replayed their cold verdicts from Redis.")
    failures = [(run, case) for run in runs for case in run.cases if case.errors]
    if failures:
        lines += ["", "## Execution errors", ""]
        for run, case in failures:
            errors = ", ".join(f"{stage}={error}" for stage, error in sorted(case.errors.items()))
            lines.append(f"- `{case.case_id}` ({run.profile} {run.temperature}) reported {errors}.")
    destination.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
