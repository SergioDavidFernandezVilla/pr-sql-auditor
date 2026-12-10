"""Run the benchmark inside the already configured application network."""

import asyncio
import os
import shutil
from contextlib import AsyncExitStack
from importlib.metadata import version
from pathlib import Path
from time import perf_counter
from typing import Literal
from uuid import uuid4

import httpx
from langgraph.graph.state import CompiledStateGraph
from pydantic_settings import SettingsConfigDict
from redis.asyncio import Redis

from app.config import Settings
from app.db.postgres import create_app_pool
from app.graph.state import Profile
from app.llm.embeddings import FastEmbedProvider
from app.llm.router import ModelRouter
from app.observability.langfuse_client import AuditTracing, TraceContext, safe_error
from app.tools.knowledge_rag import KnowledgeRag
from evals.frozen import ROOT, frozen_dataset
from evals.graph import (
    MODEL_WALL_TIMEOUT_SECONDS,
    EvalState,
    EvaluationNodes,
    build_eval_graph,
    verify_empty_sandbox,
)
from evals.metrics import CaseResult, calculate_metrics
from evals.report import ProfileRun, write_report
from evals.validate_dataset import Case, migration_statements, read_cases


class BenchmarkSettings(Settings):
    model_config = SettingsConfigDict(env_file=None)


def choose_cases(cases: list[Case], limit: int, sql_cases: set[str]) -> list[Case]:
    """Interleave categories to give small runs both SQL and code coverage."""
    groups: tuple[list[Case], ...] = ([], [], [], [])
    for case in cases:
        category = case["category"]
        group = (
            0
            if category == "sql_migration"
            else 1
            if category == "code_diff"
            else 2
            if case["id"] in sql_cases
            else 3
        )
        groups[group].append(case)
    return [
        group[index]
        for index in range(max(map(len, groups)))
        for group in groups
        if index < len(group)
    ][:limit]


async def run_cases(
    graph: CompiledStateGraph[EvalState, None, EvalState, EvalState],
    trace: AuditTracing,
    profile: Profile,
    cases: list[Case],
    sql_cases: set[str],
    benchmark: str,
    temperature: Literal["cold", "warm"],
    concurrency: int,
) -> list[CaseResult]:
    limit = asyncio.Semaphore(concurrency)

    async def run_case(case: Case) -> CaseResult:
        async with limit:
            context = TraceContext(uuid4().hex, uuid4().hex, profile)
            result = CaseResult(
                case_id=case["id"],
                category=case["category"],
                expected_findings=case["expected_findings"],
                expected_block=case["expected_block"],
                expected_sqlstate=case["expected_sqlstate"],
                thread_id=context.thread_id,
                run_id=context.run_id,
                trace_id=trace.trace_id(context),
            )
            started = perf_counter()
            with trace.operation(
                "eval-audit",
                context=context,
                summary={
                    "benchmark_id": benchmark,
                    "case_id": case["id"],
                    "temperature": temperature,
                },
            ) as span:
                try:
                    output = await graph.ainvoke(
                        EvalState(
                            case=case,
                            context=context,
                            result=result,
                            sql_bearing=case["id"] in sql_cases,
                        )
                    )
                    result = output["result"]
                except Exception as error:
                    result.errors["graph"] = safe_error(error)
                span.update(
                    output={
                        "cache_hit": result.cache_hit,
                        "would_trigger_hitl": result.would_trigger_hitl,
                        "errors": result.errors,
                        "finding_codes": result.predicted_findings,
                    }
                )
            result.latency_ms = (perf_counter() - started) * 1000
            print(
                f"{profile}/{temperature} {result.case_id}: {'error' if result.errors else 'ok'}",
                flush=True,
            )
            return result

    return list(await asyncio.gather(*(run_case(case) for case in cases)))


async def benchmark(
    profiles: tuple[Profile, ...], limit: int, concurrency: int, warm_sample: int
) -> int:
    raw, digest = frozen_dataset()
    settings = BenchmarkSettings(langfuse_capture_io=False)
    fast, strong = settings.llm_fast_model.strip(), settings.llm_strong_model.strip()
    if not fast or not strong or fast.casefold() == strong.casefold():
        raise ValueError(
            "Configure distinct LLM_FAST_MODEL and LLM_STRONG_MODEL values before evaluation"
        )
    cases = read_cases(raw)
    sql_cases = {case["id"] for case in cases if migration_statements(case)}
    selected = choose_cases(cases, limit, sql_cases)
    trace = AuditTracing(settings)
    embeddings = FastEmbedProvider(
        settings.embedding_model, settings.embedding_dim, settings.embedding_cache
    )
    router = ModelRouter(settings, trace, embeddings)
    carried: dict[Profile, tuple[Path, ProfileRun]] = {}
    resume = ROOT / "resume"
    if resume.is_dir():
        for path in sorted(resume.glob("*_cold.json")):
            run = ProfileRun.model_validate_json(path.read_text(encoding="utf-8"))
            if (
                run.profile not in profiles
                or run.profile in carried
                or run.profile == "hybrid_cached"
                or run.temperature != "cold"
                or run.dataset_sha256 != digest
                or (run.llm_fast_model, run.llm_strong_model) != (fast, strong)
                or run.concurrency != concurrency
                or [row.case_id for row in run.cases] != [case["id"] for case in selected]
                or any(row.cache_hit for row in run.cases)
            ):
                raise ValueError("A retained cold profile does not match the current benchmark")
            carried[run.profile] = (path, run)
        if len({run.benchmark_id for _, run in carried.values()}) != 1:
            raise ValueError("Retained profiles must belong to the same original benchmark")
    benchmark_id = next(iter(carried.values()))[1].benchmark_id if carried else uuid4().hex
    destination = ROOT / "results"
    destination.mkdir(exist_ok=True)
    saved_paths: list[Path] = []
    cold_results: list[CaseResult] = []
    warm_results: list[CaseResult] = []
    versions = {name: version(name) for name in ("langgraph", "litellm", "langfuse")}
    print(f"Configured tiers are {fast} (fast) and {strong} (strong).", flush=True)

    def save(profile: Profile, kind: Literal["cold", "warm"], rows: list[CaseResult]) -> None:
        file = destination / f"{profile}_{kind}.json"
        run = ProfileRun(
            profile=profile,
            temperature=kind,
            benchmark_id=benchmark_id,
            dataset_sha256=digest,
            llm_fast_model=fast,
            llm_strong_model=strong,
            concurrency=concurrency,
            source_revision=os.environ.get("AUDIT_EVAL_REVISION", "unknown"),
            versions=versions,
            model_wall_timeout_seconds=MODEL_WALL_TIMEOUT_SECONDS,
            cases=rows,
        )
        file.write_text(run.model_dump_json(indent=2) + "\n", encoding="utf-8", newline="\n")
        saved_paths.append(file)

    async with AsyncExitStack() as resources:
        pg = await resources.enter_async_context(create_app_pool(settings.app_db_dsn))
        redis = await resources.enter_async_context(
            Redis.from_url(settings.redis_url, socket_connect_timeout=3, socket_timeout=5)
        )
        client = await resources.enter_async_context(
            httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(uds=os.environ["AUDIT_EVAL_SOCKET"]),
                base_url="http://sandbox-evaluation",
                headers={"Authorization": f"Bearer {settings.sandbox_rpc_token}"},
                timeout=65,
            )
        )
        await verify_empty_sandbox(client)
        try:
            for profile in profiles:
                if profile in carried:
                    path, previous = carried[profile]
                    destination_path = destination / f"{profile}_cold.json"
                    shutil.copyfile(path, destination_path)
                    saved_paths.append(destination_path)
                    cold_results.extend(previous.cases)
                    print(f"Reused {len(previous.cases)} completed cold cases for {profile}.")
                    continue
                namespace = f"auditor:evals:v1:{uuid4().hex}:{profile}:{digest}"
                nodes = EvaluationNodes(
                    router,
                    KnowledgeRag(pg, embeddings, trace),
                    client,
                    redis,
                    trace,
                    namespace,
                    profile,
                )
                graph = build_eval_graph(nodes)
                try:
                    cold = await run_cases(
                        graph,
                        trace,
                        profile,
                        selected,
                        sql_cases,
                        benchmark_id,
                        "cold",
                        concurrency,
                    )
                    cold_results.extend(cold)
                    save(profile, "cold", cold)
                    if (
                        profile == "hybrid_cached"
                        and warm_sample
                        and not any(row.errors for row in cold[:warm_sample])
                    ):
                        warm_results = await run_cases(
                            graph,
                            trace,
                            profile,
                            selected[:warm_sample],
                            sql_cases,
                            benchmark_id,
                            "warm",
                            concurrency,
                        )
                        save(profile, "warm", warm_results)
                finally:
                    if profile == "hybrid_cached":
                        await redis.delete(*(nodes.key(case) for case in selected))
        finally:
            try:
                await verify_empty_sandbox(client)
                print("Residual audit schemas: 0.")
            finally:
                await asyncio.to_thread(trace.flush)
                if saved_paths:
                    write_report(saved_paths, destination / "summary.md")

    models_by_tier = {
        tier: {
            call.model
            for row in cold_results
            for call in row.calls
            if call.tier == tier and call.model is not None
        }
        for tier in ("fast", "strong")
    }
    print(f"Effective model IDs by tier: {models_by_tier}")
    if models_by_tier["fast"] & models_by_tier["strong"]:
        print("The provider reported a shared effective model for both tiers.")
        return 1
    for path in saved_paths:
        run = ProfileRun.model_validate_json(path.read_text(encoding="utf-8"))
        failures = calculate_metrics(run.cases).case_errors
        print(f"{path.name}: {len(run.cases)} cases, {failures} errors")
    if any(row.cache_hit for row in cold_results):
        print("Unexpected cache hit in a cold run.")
        return 1
    if warm_sample and (
        len(warm_results) != warm_sample or not all(row.cache_hit for row in warm_results)
    ):
        print("The requested warm sample did not complete with all Redis hits.")
        return 1
    return int(any(row.errors for row in cold_results + warm_results))
