"""Correlate audits and provider observations."""

import asyncio
import re
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass

from langfuse import (
    Langfuse,
    LangfuseChain,
    LangfuseEmbedding,
    LangfuseGeneration,
    LangfuseRetriever,
    is_langfuse_span,
    propagate_attributes,
)
from langfuse.types import TraceContext as LangfuseTraceContext

from app.config import Settings

_active_trace: ContextVar[str | None] = ContextVar("active_audit_trace", default=None)
_SECRET_FIELD = re.compile(
    r'(?i)(["\']?(?:api[_-]?key|authorization|password|secret|token|credential)["\']?\s*[:=]\s*)'
    r'(?:"[^"]*"|\'[^\']*\'|[^\s,}]+)'
)
_SECRET_TOKEN = re.compile(r"(?i)\b(?:sk-[a-z0-9_-]{8,}|Bearer\s+\S+)\b")
_URL_CREDENTIALS = re.compile(r"(://[^:/\s]+:)[^@\s]+(@)")
_VECTOR = re.compile(
    r"\[\s*-?\d+(?:\.\d+)?(?:e[+-]?\d+)?(?:\s*,\s*-?\d+(?:\.\d+)?(?:e[+-]?\d+)?){3,}\s*\]", re.I
)


def safe_io(value: str, limit: int = 500) -> str:
    """Only bounded text, with known credential shapes removed; never accept vectors here."""
    redacted = _VECTOR.sub("[EMBEDDING_REDACTED]", value)
    redacted = _SECRET_FIELD.sub(r"\1[REDACTED]", redacted)
    redacted = _SECRET_TOKEN.sub("[REDACTED]", redacted)
    redacted = _URL_CREDENTIALS.sub(r"\1[REDACTED]\2", redacted)
    return redacted[:limit] + ("…[truncated]" if len(redacted) > limit else "")


def safe_error(error: BaseException) -> str:
    """Provider error bodies can contain requests and secrets; report only type and status."""
    status = getattr(error, "status_code", None)
    return (
        f"{type(error).__name__} (HTTP {status})"
        if isinstance(status, int)
        else type(error).__name__
    )


@dataclass(frozen=True)
class TraceContext:
    thread_id: str
    run_id: str
    config_profile: str

    def metadata(self) -> dict[str, str]:
        return asdict(self)


class AuditTracing:
    def __init__(self, settings: Settings) -> None:
        self.capture_io = settings.langfuse_capture_io
        self._secrets = tuple(
            secret
            for secret in (
                *(
                    value.get_secret_value()
                    for value in (
                        settings.openai_api_key,
                        settings.anthropic_api_key,
                        settings.gemini_api_key,
                        settings.deepseek_api_key,
                    )
                    if value is not None
                ),
                settings.langfuse_public_key,
                settings.langfuse_secret_key,
            )
            if secret
        )
        missing = [
            name.upper()
            for name in ("langfuse_public_key", "langfuse_secret_key")
            if not getattr(settings, name)
        ]
        if missing:
            raise ValueError(f"Missing Langfuse environment variables: {', '.join(missing)}")
        self.client = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key,
            base_url=settings.langfuse_base_url,
            should_export_span=is_langfuse_span,
        )

    def trace_id(self, context: TraceContext) -> str:
        return self.client.create_trace_id(seed=context.run_id)

    def capture_text(self, value: str) -> str:
        for secret in self._secrets:
            value = value.replace(secret, "[REDACTED]")
        return safe_io(value)

    def _parent(self, context: TraceContext) -> LangfuseTraceContext | None:
        trace_id = self.trace_id(context)
        if _active_trace.get() == trace_id:
            return None
        return {"trace_id": trace_id}

    @contextmanager
    def operation(
        self, name: str, *, context: TraceContext, summary: dict[str, object]
    ) -> Iterator[LangfuseChain]:
        parent = self._parent(context)
        with self._observe(
            self.client.start_as_current_observation(
                name=name,
                as_type="chain",
                input=summary,
                trace_context=parent,
            ),
            context=context,
            trace_name=name if parent else None,
        ) as span:
            yield span

    @contextmanager
    def retrieval(
        self, *, context: TraceContext, summary: dict[str, object]
    ) -> Iterator[LangfuseRetriever]:
        name = "guidelines.retrieve"
        parent = self._parent(context)
        with self._observe(
            self.client.start_as_current_observation(
                name=name,
                as_type="retriever",
                input=summary,
                trace_context=parent,
            ),
            context=context,
            trace_name=name if parent else None,
        ) as span:
            yield span

    @contextmanager
    def generation(
        self,
        name: str,
        *,
        context: TraceContext,
        model: str,
        attempt: int,
        prompt: str | None = None,
    ) -> Iterator[LangfuseGeneration]:
        parent = self._parent(context)
        with self._observe(
            self.client.start_as_current_observation(
                name=name,
                as_type="generation",
                model=model,
                input={
                    "attempt": attempt,
                    **(
                        {"prompt": self.capture_text(prompt)}
                        if self.capture_io and prompt is not None
                        else {}
                    ),
                },
                trace_context=parent,
            ),
            context=context,
            trace_name=name if parent else None,
        ) as span:
            yield span

    @contextmanager
    def embedding(
        self, name: str, *, context: TraceContext, model: str, count: int
    ) -> Iterator[LangfuseEmbedding]:
        parent = self._parent(context)
        with self._observe(
            self.client.start_as_current_observation(
                name=name,
                as_type="embedding",
                model=model,
                input={"count": count},
                cost_details={"total": 0.0},
                trace_context=parent,
            ),
            context=context,
            trace_name=name if parent else None,
        ) as span:
            yield span

    @contextmanager
    def _observe[SpanT: (LangfuseChain, LangfuseRetriever, LangfuseGeneration, LangfuseEmbedding)](
        self,
        manager: AbstractContextManager[SpanT],
        *,
        context: TraceContext,
        trace_name: str | None,
    ) -> Iterator[SpanT]:
        failure: BaseException | None = None
        with (
            manager as span,
            propagate_attributes(
                session_id=context.thread_id,
                metadata=context.metadata(),
                trace_name=trace_name,
            ),
        ):
            # v3 stores propagated attributes on the trace; keep them on observations too.
            span.update(metadata=context.metadata())
            token = _active_trace.set(self.trace_id(context))
            try:
                yield span
            except (Exception, asyncio.CancelledError) as error:
                # Keep exception messages and stacks out of the exported observation.
                span.update(level="ERROR", status_message=safe_error(error))
                failure = error
            finally:
                _active_trace.reset(token)
        if failure is not None:
            raise failure

    def flush(self) -> None:
        self.client.flush()
