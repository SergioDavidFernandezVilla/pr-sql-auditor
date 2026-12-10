import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from pydantic import BaseModel

from app.config import Settings
from app.db.postgres import create_app_pool
from app.llm.embeddings import FastEmbedProvider
from app.llm.router import CompletionRequest, ModelRouter
from app.observability.langfuse_client import AuditTracing, TraceContext
from app.tools.knowledge_rag import KnowledgeRag

pytestmark = [pytest.mark.integration, pytest.mark.anyio]
_KEYS = {
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
    "gemini": "GEMINI_API_KEY",
    "deepseek": "DEEPSEEK_API_KEY",
}


class TraceAnswer(BaseModel):
    technology: str


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def test_langfuse_is_reachable() -> None:
    async with httpx.AsyncClient(base_url=Settings().langfuse_base_url) as client:
        response = await client.get("/api/public/health")
        assert response.status_code == 200
        assert response.json()["status"] == "OK"
        print(f"Langfuse health={response.json()}")


async def _observations(settings: Settings, trace_id: str, minimum: int) -> list[dict]:
    now = datetime.now(UTC)
    params = {
        "traceId": trace_id,
        "limit": "20",
        "fields": "core,basic,io,metadata,model,trace_context",
        "fromStartTime": (now - timedelta(minutes=5)).isoformat(),
        "toStartTime": (now + timedelta(minutes=1)).isoformat(),
    }
    async with (
        httpx.AsyncClient(
            base_url=settings.langfuse_base_url,
            auth=(settings.langfuse_public_key, settings.langfuse_secret_key),
        ) as client,
        asyncio.timeout(45),
    ):
        response = await client.get("/api/public/v2/observations", params=params)
        # The deployed v3 server returns 404 for Observations API v2.
        legacy = response.status_code == 404
        while True:
            if legacy:
                response = await client.get(f"/api/public/traces/{trace_id}")
                if response.status_code != 404:
                    response.raise_for_status()
                    trace = response.json()
                    observations = trace.get("observations", [])
                    if len(observations) >= minimum:
                        for observation in observations:
                            observation.setdefault("sessionId", trace.get("sessionId"))
                        print(f"Langfuse project={trace.get('projectId')}, trace={trace_id}")
                        return observations
            else:
                response.raise_for_status()
                observations = response.json().get("data", [])
                if len(observations) >= minimum:
                    print(f"Langfuse trace={trace_id}")
                    return observations
            await asyncio.sleep(1)
            if not legacy:
                response = await client.get("/api/public/v2/observations", params=params)


async def test_real_retrieval_trace_has_typed_children_and_private_payloads() -> None:
    settings = Settings()
    if not settings.langfuse_public_key or not settings.langfuse_secret_key:
        pytest.skip("Missing environment variables: LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY")
    tracer = AuditTracing(settings)
    provider = FastEmbedProvider(
        settings.embedding_model, settings.embedding_dim, settings.embedding_cache
    )
    context = TraceContext(f"integration-{uuid4().hex}", uuid4().hex, "integration")
    query = "Prevent SQL injection using bound parameters in SQL queries"
    with tracer.operation("audit-guideline-lookup", context=context, summary={"limit": 3}) as root:
        async with create_app_pool(settings.app_db_dsn) as pool:
            results = await KnowledgeRag(pool, provider, tracer).search(
                query, limit=3, category="backend_security", context=context
            )
        root.update(output={"match_count": len(results)})

    await asyncio.to_thread(tracer.flush)
    observations = await _observations(settings, tracer.trace_id(context), minimum=3)
    spans = {span["name"]: span for span in observations}
    assert results[0].code == "SQL_INJECTION"
    assert set(spans) == {"audit-guideline-lookup", "guidelines.retrieve", "fastembed.query"}
    chain, retriever, embedding = (
        spans["audit-guideline-lookup"],
        spans["guidelines.retrieve"],
        spans["fastembed.query"],
    )
    assert [span["type"].lower() for span in (chain, retriever, embedding)] == [
        "chain",
        "retriever",
        "embedding",
    ]
    assert retriever["parentObservationId"] == chain["id"]
    assert embedding["parentObservationId"] == retriever["id"]
    for span in spans.values():
        assert span["sessionId"] == context.thread_id
        assert all(span["metadata"][key] == value for key, value in context.metadata().items())
    assert query not in json.dumps(observations)
    assert embedding["model"] == provider.model
    print("chain → retriever → embedding; correlation, model, and payload exclusion verified")


@pytest.mark.live_llm
async def test_real_litellm_call_generates_langfuse_trace() -> None:
    settings = Settings()
    missing = [
        name.upper()
        for name in (
            "llm_fast_model",
            "llm_strong_model",
            "langfuse_public_key",
            "langfuse_secret_key",
        )
        if not getattr(settings, name)
    ]
    for model in (settings.llm_fast_model, settings.llm_strong_model):
        key = _KEYS.get(model.partition("/")[0])
        configured = getattr(settings, key.lower(), None) if key else None
        if key and not configured and not os.getenv(key) and key not in missing:
            missing.append(key)
    if missing:
        pytest.skip("Missing environment variables: " + ", ".join(missing))

    tracer = AuditTracing(settings)
    provider = FastEmbedProvider(settings.embedding_model, settings.embedding_dim)
    context = TraceContext(f"integration-{uuid4().hex}", uuid4().hex, "integration")
    prompt = "Respond with PostgreSQL as the technology name."
    completion = await ModelRouter(settings, tracer, provider).complete(
        CompletionRequest(prompt, TraceAnswer), context, "fast"
    )
    await asyncio.to_thread(tracer.flush)

    spans = {
        span["name"]: span
        for span in await _observations(settings, tracer.trace_id(context), minimum=2)
    }
    generation = spans["litellm.completion"]
    assert generation["sessionId"] == context.thread_id
    assert all(generation["metadata"][key] == value for key, value in context.metadata().items())
    assert generation["parentObservationId"] == spans["audit-model-completion"]["id"]
    if settings.langfuse_capture_io:
        assert prompt in json.dumps(generation["input"])
        assert "PostgreSQL" in json.dumps(generation["output"])
    else:
        assert prompt not in json.dumps(spans)
    assert completion.output.technology.lower() == "postgresql"
    assert completion.usage.input_tokens and completion.usage.output_tokens
    assert completion.usage.cost_usd is not None and completion.usage.cost_usd > 0
    print(
        f"Langfuse successful trace={completion.trace_id}, thread_id={context.thread_id}, "
        f"run_id={context.run_id}, config_profile={context.config_profile}, "
        f"model={completion.model}, tokens_in={completion.usage.input_tokens}, "
        f"tokens_out={completion.usage.output_tokens}, cost_usd={completion.usage.cost_usd}"
    )
