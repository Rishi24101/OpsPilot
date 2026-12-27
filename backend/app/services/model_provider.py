"""Bounded, redacted model access shared by later RAG and investigation phases."""

from __future__ import annotations

import hashlib
import json
import math
import re
from contextlib import suppress
from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from openai import OpenAI
from pydantic import BaseModel
from redis import Redis
from redis.exceptions import RedisError

from app.core.config import ModelSettings, Settings, get_settings

EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")
SECRET = re.compile(r"(?i)(?:\bbearer\s+\S+|\b(?:api[_-]?key|password|token|secret)[\"']?\s*[:=]\s*[\"']?[^\s,}\"']+|\bsk-[A-Za-z0-9_-]{16,})")
CARD = re.compile(r"\b(?:\d[ -]*?){13,19}\b")


def redact(value: str) -> str:
    """Remove common secrets and personal identifiers before external requests."""
    for pattern, replacement in (
        (SECRET, "[REDACTED_SECRET]"),
        (EMAIL, "[REDACTED_EMAIL]"),
        (IPV4, "[REDACTED_IP]"),
        (CARD, "[REDACTED_CARD]"),
    ):
        value = pattern.sub(replacement, value)
    return value


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int
    estimated_usd: float


@dataclass(frozen=True)
class ModelResult:
    text: str
    model: str
    usage: Usage


@dataclass(frozen=True)
class EmbeddingResult:
    vector: list[float]
    model: str
    usage: Usage
    cached: bool = False


class ModelProvider(Protocol):
    def generate(
        self, prompt: str, *, complex_case: bool = False, tool_calls: int = 0
    ) -> ModelResult: ...
    def embed(self, text: str, *, organization_id: UUID) -> EmbeddingResult: ...


class OpenAIProvider:
    def __init__(self, settings: ModelSettings | None = None, cache: Redis | None = None) -> None:
        self.settings = settings or get_settings()
        key = self.settings.OPENAI_API_KEY
        if key is None or not key.get_secret_value():
            raise ValueError("OPENAI_API_KEY is required for OpenAI requests.")
        self.client = OpenAI(
            api_key=key.get_secret_value(),
            timeout=self.settings.LLM_TIMEOUT_SECONDS,
            max_retries=self.settings.LLM_MAX_RETRIES,
        )
        self.cache = cache
        if self.cache is None and isinstance(self.settings, Settings):
            self.cache = Redis.from_url(self.settings.REDIS_URL)

    def _bounded(self, text: str, *, limit: int | None = None) -> str:
        value = redact(text)
        # UTF-8 byte count is a conservative upper bound for BPE token count.
        if not value.strip() or len(value.encode("utf-8")) > (
            limit or self.settings.LLM_INPUT_TOKEN_BUDGET
        ):
            raise ValueError("Input exceeds the configured token budget or is empty.")
        return value

    def generate(
        self, prompt: str, *, complex_case: bool = False, tool_calls: int = 0
    ) -> ModelResult:
        if tool_calls < 0 or tool_calls > self.settings.LLM_MAX_TOOL_CALLS:
            raise ValueError("Tool-call limit exceeded.")
        if tool_calls:
            raise ValueError("Tool execution is introduced with the investigation workflow.")
        model = self.settings.LLM_COMPLEX_MODEL if complex_case else self.settings.LLM_ROUTINE_MODEL
        response = self.client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": self._bounded(prompt)}],
            max_completion_tokens=self.settings.LLM_OUTPUT_TOKEN_BUDGET,
            store=False,
        )
        tokens_in = response.usage.prompt_tokens if response.usage else 0
        tokens_out = response.usage.completion_tokens if response.usage else 0
        cost = (
            tokens_in * self.settings.LLM_INPUT_USD_PER_MILLION
            + tokens_out * self.settings.LLM_OUTPUT_USD_PER_MILLION
        ) / 1_000_000
        return ModelResult(
            response.choices[0].message.content or "", model, Usage(tokens_in, tokens_out, cost)
        )

    def generate_structured(
        self, prompt: str, schema: type[BaseModel], *, complex_case: bool = False
    ) -> ModelResult:
        """Ask OpenAI for a Pydantic response, then leave evidence checks to the caller."""
        model = self.settings.LLM_COMPLEX_MODEL if complex_case else self.settings.LLM_ROUTINE_MODEL
        response = self.client.beta.chat.completions.parse(
            model=model,
            messages=[{"role": "user", "content": self._bounded(prompt)}],
            response_format=schema,
            max_completion_tokens=self.settings.LLM_OUTPUT_TOKEN_BUDGET,
            store=False,
        )
        parsed = response.choices[0].message.parsed
        if parsed is None:
            raise ValueError("Structured model response was empty or refused.")
        tokens_in = response.usage.prompt_tokens if response.usage else 0
        tokens_out = response.usage.completion_tokens if response.usage else 0
        cost = (tokens_in * self.settings.LLM_INPUT_USD_PER_MILLION + tokens_out * self.settings.LLM_OUTPUT_USD_PER_MILLION) / 1_000_000
        return ModelResult(parsed.model_dump_json(), model, Usage(tokens_in, tokens_out, cost))

    def embed(self, text: str, *, organization_id: UUID) -> EmbeddingResult:
        value = self._bounded(text, limit=min(self.settings.LLM_INPUT_TOKEN_BUDGET, 8192))
        model = self.settings.EMBEDDING_MODEL
        dimensions = self.settings.EMBEDDING_DIMENSIONS
        digest = hashlib.sha256(
            f"{organization_id}:{model}:{dimensions}:{value}".encode()
        ).hexdigest()
        key = f"opspilot:embedding:{digest}"
        if self.cache is not None:
            try:
                cached = self.cache.get(key)
                if isinstance(cached, (str, bytes, bytearray)):
                    vector = json.loads(cached)
                    if (
                        isinstance(vector, list)
                        and len(vector) == dimensions
                        and all(
                            isinstance(item, (int, float)) and math.isfinite(item)
                            for item in vector
                        )
                    ):
                        return EmbeddingResult(vector, model, Usage(0, 0, 0), cached=True)
            except (RedisError, ValueError, TypeError):
                pass
        response = self.client.embeddings.create(model=model, input=value, dimensions=dimensions)
        vector = response.data[0].embedding
        if len(vector) != dimensions:
            raise ValueError("Embedding dimensions do not match configuration.")
        if self.cache is not None:
            with suppress(RedisError):
                self.cache.setex(key, self.settings.EMBEDDING_CACHE_TTL_SECONDS, json.dumps(vector))
        tokens = response.usage.prompt_tokens
        return EmbeddingResult(
            vector,
            model,
            Usage(tokens, 0, tokens * self.settings.EMBEDDING_USD_PER_MILLION / 1_000_000),
        )

    def embed_many(self, texts: list[str], *, organization_id: UUID) -> list[EmbeddingResult]:
        """Batch uncached embeddings while retaining tenant-scoped content hashes."""
        if not texts or len(texts) > 512:
            raise ValueError("Embedding batch must contain 1 to 512 texts.")
        values = [self._bounded(text, limit=min(self.settings.LLM_INPUT_TOKEN_BUDGET, 8192)) for text in texts]
        model, dimensions = self.settings.EMBEDDING_MODEL, self.settings.EMBEDDING_DIMENSIONS
        keys = [f"opspilot:embedding:{hashlib.sha256(f'{organization_id}:{model}:{dimensions}:{value}'.encode()).hexdigest()}" for value in values]
        results: list[EmbeddingResult | None] = [None] * len(values)
        misses: list[int] = []
        for index, key in enumerate(keys):
            cached = None
            if self.cache is not None:
                with suppress(RedisError):
                    cached = self.cache.get(key)
            try:
                vector = json.loads(cached) if cached is not None else None
                if isinstance(vector, list) and len(vector) == dimensions and all(isinstance(v, (int, float)) and math.isfinite(v) for v in vector):
                    results[index] = EmbeddingResult(vector, model, Usage(0, 0, 0), cached=True)
                    continue
            except (TypeError, ValueError):
                pass
            misses.append(index)
        for start in range(0, len(misses), 64):
            positions = misses[start:start + 64]
            response = self.client.embeddings.create(model=model, input=[values[index] for index in positions], dimensions=dimensions)
            if len(response.data) != len(positions):
                raise ValueError("Embedding batch response count mismatch.")
            token_share = response.usage.prompt_tokens / len(positions) if response.usage else 0
            for item in response.data:
                position = positions[item.index]
                if len(item.embedding) != dimensions:
                    raise ValueError("Embedding dimensions do not match configuration.")
                results[position] = EmbeddingResult(item.embedding, model, Usage(int(token_share), 0, token_share * self.settings.EMBEDDING_USD_PER_MILLION / 1_000_000))
                if self.cache is not None:
                    with suppress(RedisError):
                        self.cache.setex(keys[position], self.settings.EMBEDDING_CACHE_TTL_SECONDS, json.dumps(item.embedding))
        return [result for result in results if result is not None]


class MockModelProvider:
    """Deterministic, network-free provider for automated tests."""

    def __init__(self, dimensions: int = 1536) -> None:
        self.dimensions = dimensions
        self.requests: list[str] = []

    def generate(
        self, prompt: str, *, complex_case: bool = False, tool_calls: int = 0
    ) -> ModelResult:
        self.requests.append(redact(prompt))
        return ModelResult(
            "mock response", "mock-complex" if complex_case else "mock-routine", Usage(0, 0, 0)
        )

    def embed(self, text: str, *, organization_id: UUID) -> EmbeddingResult:
        self.requests.append(redact(text))
        return EmbeddingResult([0.0] * self.dimensions, "mock-embedding", Usage(0, 0, 0))

    def embed_many(self, texts: list[str], *, organization_id: UUID) -> list[EmbeddingResult]:
        return [self.embed(text, organization_id=organization_id) for text in texts]
