"""Auditor API."""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from functools import partial
from typing import Literal

from fastapi import FastAPI, Response, status
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg import AsyncConnection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel
from redis.asyncio import Redis
from starlette.types import Lifespan

from app.api.runs import AuditRuns
from app.api.runs import router as runs_router
from app.cache.redis import RunEvents
from app.config import Settings
from app.db.postgres import create_app_pool
from app.graph.builder import build_graph
from app.graph.nodes import AuditNodes
from app.health import CheckStatus, Probe, check, postgres_ready, redis_ready, sandbox_ready
from app.llm.embeddings import FastEmbedProvider
from app.llm.router import ModelRouter
from app.observability.langfuse_client import AuditTracing
from app.tools.knowledge_rag import KnowledgeRag
from app.tools.sandbox_client import SandboxClient


class HealthResponse(BaseModel):
    status: Literal["ok", "unavailable"]
    checks: dict[str, CheckStatus]


def create_app(probes: dict[str, Probe], lifespan: Lifespan[FastAPI] | None = None) -> FastAPI:
    api = FastAPI(title="PR SQL Auditor", lifespan=lifespan)

    @api.get("/health", responses={503: {"model": HealthResponse}})
    async def health(response: Response) -> HealthResponse:
        results = await asyncio.gather(*(check(probe) for probe in probes.values()))
        checks = dict(zip(probes, results, strict=True))
        if "unavailable" in checks.values():
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return HealthResponse(status="unavailable", checks=checks)
        return HealthResponse(status="ok", checks=checks)

    return api


@asynccontextmanager
async def audit_runtime(settings: Settings) -> AsyncIterator[AuditRuns]:
    tracing = AuditTracing(settings)
    embeddings = FastEmbedProvider(
        settings.embedding_model, settings.embedding_dim, settings.embedding_cache
    )
    model_router = ModelRouter(settings, tracing, embeddings)
    async with (
        create_app_pool(settings.app_db_dsn) as pool,
        AsyncConnectionPool[AsyncConnection[DictRow]](
            settings.app_db_dsn,
            open=False,
            min_size=1,
            max_size=5,
            kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0},
        ) as checkpoint_pool,
        Redis.from_url(settings.redis_url, socket_connect_timeout=3, socket_timeout=7) as redis,
    ):
        checkpointer = AsyncPostgresSaver(
            checkpoint_pool, serde=JsonPlusSerializer(allowed_msgpack_modules=[])
        )
        await checkpointer.setup()
        events = RunEvents(redis)
        nodes = AuditNodes(
            model_router,
            KnowledgeRag(pool, embeddings, tracing),
            SandboxClient(settings.sandbox_rpc_token),
            tracing,
            events,
        )
        service = AuditRuns(pool, build_graph(nodes, checkpointer), events, tracing)
        await service.setup()
        try:
            yield service
        finally:
            await service.close()
            await asyncio.to_thread(tracing.flush)


@asynccontextmanager
async def audit_lifespan(api: FastAPI) -> AsyncIterator[None]:
    settings = Settings()
    if not all(
        (
            settings.app_db_dsn,
            settings.redis_url,
            settings.sandbox_rpc_token,
            settings.llm_fast_model,
            settings.llm_strong_model,
            settings.langfuse_public_key,
            settings.langfuse_secret_key,
        )
    ):
        yield
        return
    async with audit_runtime(settings) as service:
        api.state.audit_runs = service
        yield


app = create_app(
    {
        "app-db": partial(postgres_ready, "APP_DB_DSN"),
        "sandbox-pg": sandbox_ready,
        "redis": redis_ready,
    },
    audit_lifespan,
)
app.include_router(runs_router)
