from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.services.model_provider import MockModelProvider, OpenAIProvider, redact


def settings() -> Settings:
    return Settings(
        DATABASE_URL="postgresql+asyncpg://example:example@localhost/opspilot_dev",
        JWT_SECRET_KEY="test-secret-for-local-provider-tests",
        OPENAI_API_KEY="test-only-key",
        LLM_INPUT_TOKEN_BUDGET=100,
        EMBEDDING_DIMENSIONS=3,
        LLM_INPUT_USD_PER_MILLION=1,
        LLM_OUTPUT_USD_PER_MILLION=2,
        EMBEDDING_USD_PER_MILLION=3,
    )


def test_redaction_before_provider_calls() -> None:
    prompt = "email jane@example.com ip 192.0.2.1 token=secret123 card 4111 1111 1111 1111"
    result = redact(prompt)
    assert "jane@example.com" not in result
    assert "192.0.2.1" not in result
    assert "secret123" not in result
    assert "4111 1111 1111 1111" not in result
    mock = MockModelProvider(dimensions=3)
    assert len(mock.embed(prompt, organization_id=uuid4()).vector) == 3
    assert "secret123" not in mock.requests[0]


def test_budget_cost_and_cache_are_enforced() -> None:
    client = MagicMock()
    client.chat.completions.create.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="answer"))],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )
    client.embeddings.create.return_value = SimpleNamespace(
        data=[SimpleNamespace(embedding=[0.1, 0.2, 0.3])],
        usage=SimpleNamespace(prompt_tokens=4),
    )
    cache = MagicMock()
    cache.get.side_effect = [None, b"[0.1, 0.2, 0.3]"]
    configuration = settings()
    assert "test-only-key" not in repr(configuration)
    with patch("app.services.model_provider.OpenAI", return_value=client):
        provider = OpenAIProvider(configuration, cache)
        generated = provider.generate("Hello jane@example.com")
        assert generated.usage.estimated_usd == 0.00002
        assert "jane@example.com" not in str(client.chat.completions.create.call_args)
        with pytest.raises(ValueError, match="token budget"):
            provider.generate("x" * 101)
        with pytest.raises(ValueError, match="Tool-call limit"):
            provider.generate("hello", tool_calls=5)
        org = uuid4()
        first = provider.embed("document", organization_id=org)
        second = provider.embed("document", organization_id=org)
        assert first.usage.estimated_usd == 0.000012
        assert second.cached
        client.embeddings.create.assert_called_once()


def test_batch_embedding_uses_one_request_and_cached_entries() -> None:
    client = MagicMock()
    client.embeddings.create.return_value = SimpleNamespace(
        data=[SimpleNamespace(index=0, embedding=[0.1, 0.2, 0.3]), SimpleNamespace(index=1, embedding=[0.4, 0.5, 0.6])],
        usage=SimpleNamespace(prompt_tokens=8),
    )
    cache = MagicMock()
    cache.get.side_effect = [None, None, b"[0.1, 0.2, 0.3]", b"[0.4, 0.5, 0.6]"]
    with patch("app.services.model_provider.OpenAI", return_value=client):
        provider = OpenAIProvider(settings(), cache)
        org = uuid4()
        first = provider.embed_many(["database", "payment"], organization_id=org)
        second = provider.embed_many(["database", "payment"], organization_id=org)
    assert [row.vector for row in first] == [[0.1, 0.2, 0.3], [0.4, 0.5, 0.6]]
    assert all(row.cached for row in second)
    client.embeddings.create.assert_called_once()


def test_structured_model_output_tracks_usage_without_external_requests() -> None:
    from pydantic import BaseModel

    class Answer(BaseModel):
        status: str

    client = MagicMock()
    client.beta.chat.completions.parse.return_value = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(parsed=Answer(status="INCONCLUSIVE")))],
        usage=SimpleNamespace(prompt_tokens=12, completion_tokens=4),
    )
    with patch("app.services.model_provider.OpenAI", return_value=client):
        provider = OpenAIProvider(settings(), MagicMock())
        result = provider.generate_structured("Investigate token=secret123", Answer, complex_case=True)
    assert result.model == settings().LLM_COMPLEX_MODEL
    assert result.usage.input_tokens == 12
    assert result.usage.estimated_usd == 0.00002
    assert "secret123" not in str(client.beta.chat.completions.parse.call_args)
