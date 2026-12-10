from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import litellm
import pytest
from pydantic import BaseModel, ValidationError

from app.config import Settings
from app.llm.embeddings import FastEmbedProvider
from app.llm.router import CompletionRequest, ModelRouter
from app.observability.langfuse_client import TraceContext, safe_error, safe_io


class Answer(BaseModel):
    text: str


class Tracing:
    def __init__(self) -> None:
        self.capture_io = False
        self.attempts: list[tuple[TraceContext, str, int]] = []
        self.updates: list[dict[str, object]] = []

    @contextmanager
    def operation(self, name, *, context, summary):
        yield SimpleNamespace(update=lambda **data: None)

    @contextmanager
    def generation(self, name, *, context, model, attempt, prompt=None):
        self.attempts.append((context, model, attempt))
        yield SimpleNamespace(trace_id="unit", update=lambda **data: self.updates.append(data))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_fallback_preserves_correlation_and_uses_provider_usage(monkeypatch) -> None:
    tracing = Tracing()
    settings = Settings(llm_fast_model="openai/fast", llm_strong_model="openai/strong")
    router = ModelRouter(settings, tracing, FastEmbedProvider(settings.embedding_model, 384))
    context = TraceContext("thread", "run", "profile")
    transient = litellm.RateLimitError(
        message="rate limited", model="openai/fast", llm_provider="openai"
    )
    response = SimpleNamespace(
        model="openai/strong",
        usage=SimpleNamespace(prompt_tokens=3, completion_tokens=2, total_tokens=5),
        choices=[SimpleNamespace(message=SimpleNamespace(content='{"text":"ok"}'))],
    )
    monkeypatch.setattr(litellm, "acompletion", AsyncMock(side_effect=[transient, response]))
    monkeypatch.setattr(litellm, "completion_cost", lambda **_: 0.00012)
    result = await router.complete(CompletionRequest("prompt", Answer), context, "fast")
    assert result.output.text == "ok" and result.attempts == 2
    assert result.usage.cost_usd == 0.00012 and result.usage.total_tokens == 5
    assert tracing.attempts == [(context, "openai/fast", 1), (context, "openai/strong", 2)]


@pytest.mark.anyio
async def test_invalid_output_is_rejected_and_unknown_cost_is_omitted(monkeypatch) -> None:
    def unknown_cost(**kwargs):
        raise KeyError("unknown model")

    tracing = Tracing()
    settings = Settings(llm_fast_model="openai/fast", llm_strong_model="openai/strong")
    router = ModelRouter(settings, tracing, FastEmbedProvider(settings.embedding_model, 384))
    response = SimpleNamespace(model="unknown", usage=None, choices=[])
    monkeypatch.setattr(litellm, "acompletion", AsyncMock(return_value=response))
    monkeypatch.setattr(litellm, "completion_cost", unknown_cost)
    with pytest.raises(ValidationError):
        await router.complete(
            CompletionRequest("prompt", Answer), TraceContext("t", "r", "p"), "fast"
        )
    assert len(tracing.attempts) == 1
    assert tracing.updates[0]["cost_details"] is None


def test_capture_defaults_off_and_sanitizes_bounded_text() -> None:
    assert Settings.model_fields["langfuse_capture_io"].default is False
    text = 'api_key="secret-value" Bearer abcdefghi sk-1234567890 [0.1, 0.2, 0.3, 0.4] ' + "x" * 700
    result = safe_io(text)
    assert "secret-value" not in result
    assert "abcdefghi" not in result
    assert "sk-1234567890" not in result
    assert "[0.1, 0.2, 0.3, 0.4]" not in result
    assert result.endswith("…[truncated]")
    error = RuntimeError("api_key=secret-value")
    assert safe_error(error) == "RuntimeError"
