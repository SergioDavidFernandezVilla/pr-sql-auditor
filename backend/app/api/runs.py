"""Local audit API with checkpoint-based SSE reconciliation."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Annotated, cast
from uuid import UUID, uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from langchain_core.runnables import RunnableConfig
from langgraph.types import Command, StateSnapshot
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, StringConstraints, TypeAdapter
from redis.exceptions import RedisError

from app.cache.redis import RunEvents
from app.graph.builder import AuditGraph
from app.graph.nodes import trace_context
from app.graph.state import (
    AuditState,
    Decision,
    Finding,
    Profile,
    Proposal,
    RunStatus,
    SandboxStep,
    UsageSummary,
)
from app.observability.langfuse_client import AuditTracing
from app.tools.diff_parser import parse_diff

router = APIRouter(prefix="/api/runs")
_LOG = logging.getLogger(__name__)
_DECISION = TypeAdapter(Decision)


class NewRun(BaseModel):
    diff: Annotated[str, StringConstraints(min_length=1, max_length=150_000)]
    config_profile: Profile = "cheap_tools"


class Accepted(BaseModel):
    thread_id: str
    run_id: str
    events_url: str


class RunSummary(BaseModel):
    thread_id: str
    run_id: str
    config_profile: Profile
    status: RunStatus


class RunView(RunSummary):
    diff: str
    trace_id: str
    proposal: Proposal | None = None
    findings: list[Finding] = []
    sandbox: list[SandboxStep] = []
    usage: UsageSummary | None = None
    decision: Decision | None = None
    final_patch: str | None = None
    error: str | None = None
    revision: str


class RunEvent(RunSummary):
    revision: str


def graph_config(thread_id: str) -> RunnableConfig:
    return {"configurable": {"thread_id": thread_id}}


def _checkpoint_status(snapshot: StateSnapshot, recorded: str) -> RunStatus:
    if snapshot.interrupts:
        return "interrupted"
    if snapshot.values.get("status") == "completed":
        return "completed"
    return "failed" if recorded == "failed" else "running"


class AuditRuns:
    def __init__(
        self,
        pool: AsyncConnectionPool,
        graph: AuditGraph,
        events: RunEvents,
        tracing: AuditTracing,
    ) -> None:
        self.pool = pool
        self.graph = graph
        self.events = events
        self.tracing = tracing
        self.tasks: set[asyncio.Task[None]] = set()

    async def setup(self) -> None:
        async with self.pool.connection() as conn:
            await conn.execute("""
                CREATE TABLE IF NOT EXISTS audit_runs (
                    thread_id text PRIMARY KEY,
                    input jsonb NOT NULL,
                    status text NOT NULL,
                    created_at timestamptz NOT NULL DEFAULT now()
                )
            """)
            cursor = await conn.execute("SELECT thread_id FROM audit_runs WHERE status = 'running'")
            pending = await cursor.fetchall()
        for (thread_id,) in pending:
            self._launch(thread_id)

    async def close(self) -> None:
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    def _launch(self, thread_id: str) -> None:
        task = asyncio.create_task(self._start(thread_id))
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def create(self, request: NewRun) -> Accepted:
        if not parse_diff(request.diff).files:
            raise HTTPException(400, "A unified Git diff is required")
        thread_id, run_id = uuid4().hex, uuid4().hex
        initial: AuditState = {
            "thread_id": thread_id,
            "run_id": run_id,
            "config_profile": request.config_profile,
            "diff": request.diff,
            "status": "running",
        }
        async with self.pool.connection() as conn:
            await conn.execute(
                "INSERT INTO audit_runs (thread_id, input, status) VALUES (%s, %s, 'running')",
                (thread_id, Jsonb(initial)),
            )
        self._launch(thread_id)
        return Accepted(
            thread_id=thread_id, run_id=run_id, events_url=f"/api/runs/{thread_id}/events"
        )

    async def _record(self, thread_id: str) -> tuple[AuditState, str]:
        async with self.pool.connection() as conn:
            cursor = await conn.execute(
                "SELECT input, status FROM audit_runs WHERE thread_id = %s", (thread_id,)
            )
            row = await cursor.fetchone()
        if row is None:
            raise HTTPException(404, "Audit not found")
        return cast(AuditState, row[0]), str(row[1])

    @asynccontextmanager
    async def _lease(self, thread_id: str) -> AsyncIterator[AsyncConnection]:
        async with await AsyncConnection.connect(
            cast(str, self.pool.conninfo), connect_timeout=5
        ) as conn:
            # A transaction-scoped advisory lock prevents a second process from resuming
            # the same thread while the checkpoint is being updated on another connection.
            async with conn.transaction():
                cursor = await conn.execute(
                    "SELECT pg_try_advisory_xact_lock(hashtextextended(%s, 0))", (thread_id,)
                )
                if await cursor.fetchone() != (True,):
                    raise HTTPException(409, "The audit is already running")
                yield conn

    async def _start(self, thread_id: str) -> None:
        try:
            async with self._lease(thread_id) as conn:
                initial, recorded = await self._record(thread_id)
                snapshot = await self.graph.aget_state(graph_config(thread_id))
                status = _checkpoint_status(snapshot, recorded)
                if status == "running":
                    await self._invoke(initial, initial if not snapshot.values else None)
                    status = _checkpoint_status(
                        await self.graph.aget_state(graph_config(thread_id)), "running"
                    )
                await conn.execute(
                    "UPDATE audit_runs SET status = %s WHERE thread_id = %s", (status, thread_id)
                )
        except HTTPException as error:
            if error.status_code != 409:
                raise
            return
        except Exception as error:
            _LOG.warning("Audit %s failed with %s", thread_id, type(error).__name__)
            async with self.pool.connection() as conn:
                await conn.execute(
                    "UPDATE audit_runs SET status = 'failed' WHERE thread_id = %s", (thread_id,)
                )
        await self._notify(thread_id)

    async def _invoke(self, state: AuditState, value: AuditState | Command[str] | None) -> None:
        context = trace_context(state)
        with self.tracing.operation(
            "audit-run" if not isinstance(value, Command) else "audit-resume",
            context=context,
            summary={"profile": context.config_profile},
        ) as span:
            result = await self.graph.ainvoke(
                value, graph_config(context.thread_id), durability="sync"
            )
            span.update(
                output={
                    "status": "interrupted"
                    if result.get("__interrupt__")
                    else result.get("status"),
                }
            )

    async def _notify(self, thread_id: str) -> None:
        with suppress(RedisError):
            await self.events.publish(thread_id)

    async def get(self, thread_id: str) -> RunView:
        initial, recorded = await self._record(thread_id)
        snapshot = await self.graph.aget_state(graph_config(thread_id))
        state = cast(AuditState, snapshot.values or initial)
        status = _checkpoint_status(snapshot, recorded)
        revision = f"{snapshot.config.get('configurable', {}).get('checkpoint_id', 'new')}:{status}"
        return RunView(
            thread_id=thread_id,
            run_id=initial["run_id"],
            config_profile=initial["config_profile"],
            status=status,
            diff=initial["diff"],
            trace_id=self.tracing.trace_id(trace_context(initial)),
            revision=revision,
            proposal=Proposal.model_validate(state["proposal"]) if "proposal" in state else None,
            findings=[Finding.model_validate(item) for item in state.get("static_findings", [])],
            sandbox=[SandboxStep.model_validate(item) for item in state.get("sandbox", [])],
            usage=UsageSummary.model_validate(state["usage"]) if "usage" in state else None,
            decision=_DECISION.validate_python(state["decision"]) if "decision" in state else None,
            final_patch=state.get("final_patch"),
            error="The audit could not be completed" if status == "failed" else None,
        )

    async def recent(self) -> list[RunSummary]:
        async with self.pool.connection() as conn, conn.cursor(row_factory=dict_row) as cursor:
            await cursor.execute("""
                SELECT thread_id, input->>'run_id' AS run_id,
                       input->>'config_profile' AS config_profile, status
                FROM audit_runs ORDER BY created_at DESC LIMIT 50
            """)
            runs = [RunSummary.model_validate(row) for row in await cursor.fetchall()]
        for run in runs:
            if run.status in {"running", "interrupted"}:
                snapshot = await self.graph.aget_state(graph_config(run.thread_id))
                run.status = _checkpoint_status(snapshot, run.status)
        return runs

    async def decide(self, thread_id: str, decision: Decision) -> RunView:
        initial, recorded = await self._record(thread_id)
        async with self._lease(thread_id) as conn:
            snapshot = await self.graph.aget_state(graph_config(thread_id))
            if _checkpoint_status(snapshot, recorded) != "interrupted":
                raise HTTPException(409, "The audit is not awaiting a decision")
            await self._invoke(initial, Command(resume=decision.model_dump(mode="json")))
            await conn.execute(
                "UPDATE audit_runs SET status = 'completed' WHERE thread_id = %s", (thread_id,)
            )
        await self._notify(thread_id)
        return await self.get(thread_id)

    async def stream(self, thread_id: str, request: Request) -> AsyncIterator[str]:
        revision = request.headers.get("last-event-id")
        async with self.events.client.pubsub() as subscriber:
            subscribing = True
            try:
                await subscriber.subscribe(self.events.channel(thread_id))
            except RedisError:
                subscribing = False
            while not await request.is_disconnected():
                view = await self.get(thread_id)
                if revision != view.revision:
                    event = RunEvent.model_validate(view.model_dump())
                    yield f"id: {view.revision}\nevent: status\ndata: {event.model_dump_json()}\n\n"
                    revision = view.revision
                if view.status in {"completed", "failed"}:
                    return
                if subscribing:
                    try:
                        await subscriber.get_message(ignore_subscribe_messages=True, timeout=5)
                    except RedisError:
                        subscribing = False
                else:
                    await asyncio.sleep(5)
                yield ": heartbeat\n\n"


def _runs(request: Request) -> AuditRuns:
    runs = getattr(request.app.state, "audit_runs", None)
    if runs is None:
        raise HTTPException(503, "The audit service requires configuration")
    return cast(AuditRuns, runs)


@router.post("", status_code=202)
async def create_run(body: NewRun, request: Request) -> Accepted:
    return await _runs(request).create(body)


@router.get("")
async def list_runs(request: Request) -> list[RunSummary]:
    return await _runs(request).recent()


@router.get("/{thread_id}")
async def get_run(thread_id: UUID, request: Request) -> RunView:
    return await _runs(request).get(thread_id.hex)


@router.post("/{thread_id}/decision")
async def decide_run(thread_id: UUID, decision: Decision, request: Request) -> RunView:
    return await _runs(request).decide(thread_id.hex, decision)


@router.get("/{thread_id}/events")
async def run_events(thread_id: UUID, request: Request) -> StreamingResponse:
    runs = _runs(request)
    await runs.get(thread_id.hex)
    return StreamingResponse(
        runs.stream(thread_id.hex, request),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
