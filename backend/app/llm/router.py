"""Typed LiteLLM calls, bounded fallback, and usage accounting."""

import asyncio
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import litellm
from litellm.exceptions import (
    APIConnectionError,
    InternalServerError,
    NotFoundError,
    RateLimitError,
    ServiceUnavailableError,
    Timeout,
)
from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.llm.embeddings import Embeddings
from app.observability.langfuse_client import AuditTracing, TraceContext, safe_error

_LOG = logging.getLogger(__name__)
_TRANSIENT = (
    Timeout,
    RateLimitError,
    APIConnectionError,
    ServiceUnavailableError,
    InternalServerError,
)
Tier = Literal["fast", "strong"]


@dataclass(frozen=True)
class CompletionRequest[ResultT: BaseModel]:
    prompt: str
    response_model: type[ResultT]
    timeout_seconds: float = 30.0


@dataclass(frozen=True)
class Usage:
    input_tokens: int | None
    output_tokens: int | None
    total_tokens: int | None
    cost_usd: float | None


@dataclass(frozen=True)
class CompletionResult[ResultT: BaseModel]:
    output: ResultT
    model: str
    attempts: int
    usage: Usage
    trace_id: str


@dataclass(frozen=True)
class EmbeddingResult:
    vectors: list[list[float]]
    model: str
    dimension: int


class ModelRouter:
    def __init__(self, settings: Settings, tracing: AuditTracing, embeddings: Embeddings) -> None:
        self.models = {"fast": settings.llm_fast_model, "strong": settings.llm_strong_model}
        if not all(self.models.values()):
            raise ValueError("LLM_FAST_MODEL and LLM_STRONG_MODEL are required")
        self.tracing = tracing
        self.embeddings = embeddings
        self.api_keys = {
            "openai": settings.openai_api_key,
            "anthropic": settings.anthropic_api_key,
            "gemini": settings.gemini_api_key,
            "deepseek": settings.deepseek_api_key,
        }

    async def complete[ResultT: BaseModel](
        self,
        request: CompletionRequest[ResultT],
        context: TraceContext,
        tier: Tier,
        *,
        allow_fallback: bool = True,
        on_usage: Callable[[str, Usage], None] | None = None,
    ) -> CompletionResult[ResultT]:
        primary = self.models[tier]
        fallback = self.models["strong" if tier == "fast" else "fast"]
        with self.tracing.operation(
            "audit-model-completion",
            context=context,
            summary={"tier": tier, "response_schema": request.response_model.__name__},
        ) as span:
            try:
                result = await self._attempt(request, context, primary, 1, on_usage)
            except _TRANSIENT:
                if not allow_fallback or fallback == primary:
                    raise
                result = await self._attempt(request, context, fallback, 2, on_usage)
            span.update(output={"status": "ok", "model": result.model, "attempts": result.attempts})
            return result

    async def _attempt[ResultT: BaseModel](
        self,
        request: CompletionRequest[ResultT],
        context: TraceContext,
        model: str,
        attempt: int,
        on_usage: Callable[[str, Usage], None] | None,
    ) -> CompletionResult[ResultT]:
        with self.tracing.generation(
            "litellm.completion",
            context=context,
            model=model,
            attempt=attempt,
            prompt=request.prompt,
        ) as span:
            try:
                provider = model.partition("/")[0]
                key = self.api_keys.get(provider)
                messages = [{"role": "user", "content": request.prompt}]
                response_format: type[ResultT] | dict[str, str] = request.response_model
                if provider == "deepseek":
                    schema = json.dumps(request.response_model.model_json_schema())
                    messages.insert(
                        0,
                        {
                            "role": "system",
                            "content": f"Return only JSON matching this schema: {schema}",
                        },
                    )
                    response_format = {"type": "json_object"}
                response = await litellm.acompletion(
                    model=model,
                    messages=messages,
                    response_format=response_format,
                    timeout=request.timeout_seconds,
                    num_retries=0,
                    api_key=key.get_secret_value() if key else None,
                )
            except Exception as error:
                span.update(level="ERROR", status_message=safe_error(error))
                _LOG.info(
                    "LiteLLM model=%s attempt=%d error=%s",
                    model,
                    attempt,
                    type(error).__name__,
                    extra=context.metadata(),
                )
                # Re-raise outside provider telemetry to keep the exception local.
                failure = error
            else:
                model_used = response.model or model
                reported = getattr(response, "usage", None)
                input_tokens = getattr(reported, "prompt_tokens", None)
                output_tokens = getattr(reported, "completion_tokens", None)
                cost = None
                if isinstance(input_tokens, int) and isinstance(output_tokens, int):
                    try:
                        cost = float(litellm.completion_cost(completion_response=response))
                    except (ValueError, KeyError, TypeError, NotFoundError):
                        pass
                usage = Usage(
                    input_tokens,
                    output_tokens,
                    getattr(reported, "total_tokens", None),
                    cost,
                )
                if on_usage is not None:
                    on_usage(model_used, usage)
                details = {
                    key: value
                    for key, value in (
                        ("input", usage.input_tokens),
                        ("output", usage.output_tokens),
                        ("total", usage.total_tokens),
                    )
                    if value is not None
                }
                span.update(
                    model=model_used,
                    usage_details=details,
                    cost_details={"total": cost} if cost is not None else None,
                )
                _LOG.info(
                    "LiteLLM model=%s attempt=%d tokens=%s cost_usd=%s",
                    model_used,
                    attempt,
                    details,
                    cost,
                    extra=context.metadata(),
                )
                try:
                    content = response.choices[0].message.content if response.choices else None
                    output = request.response_model.model_validate_json(content or "")
                except ValidationError as error:
                    span.update(level="ERROR", status_message="Structured output validation failed")
                    failure = error
                else:
                    span.update(
                        output={
                            "validated": True,
                            **(
                                {"content": self.tracing.capture_text(content or "")}
                                if self.tracing.capture_io
                                else {}
                            ),
                        }
                    )
                    return CompletionResult(output, model_used, attempt, usage, span.trace_id)
        raise failure

    async def embed(self, texts: list[str], context: TraceContext) -> EmbeddingResult:
        with self.tracing.embedding(
            "fastembed.documents", context=context, model=self.embeddings.model, count=len(texts)
        ) as span:
            vectors = await asyncio.to_thread(self.embeddings.documents, texts)
            span.update(
                output={"document_count": len(vectors), "dimension": self.embeddings.dimension},
            )
        return EmbeddingResult(vectors, self.embeddings.model, self.embeddings.dimension)
