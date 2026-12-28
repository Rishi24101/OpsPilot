"""Production knowledge service wiring shared by API and workers."""

from __future__ import annotations

from functools import lru_cache

from app.core.config import get_settings
from app.repositories.knowledge import QdrantKnowledgeStore
from app.repositories.knowledge_catalog import PostgresKnowledgeCatalog
from app.services.knowledge_base import KnowledgeService
from app.services.model_provider import OpenAIProvider


@lru_cache(maxsize=1)
def get_knowledge_service() -> KnowledgeService:
    """Fail closed when OpenAI or Qdrant is unavailable."""
    settings = get_settings()
    key = settings.QDRANT_API_KEY
    return KnowledgeService(
        QdrantKnowledgeStore(
            url=settings.QDRANT_URL,
            api_key=key.get_secret_value() if key else None,
            collection=settings.QDRANT_COLLECTION,
            dimensions=settings.EMBEDDING_DIMENSIONS,
            timeout=settings.QDRANT_TIMEOUT_SECONDS,
        ),
        OpenAIProvider(settings),
        dimensions=settings.EMBEDDING_DIMENSIONS,
        catalog=PostgresKnowledgeCatalog(),
        chunk_words=settings.KNOWLEDGE_CHUNK_WORDS,
        chunk_overlap=settings.KNOWLEDGE_CHUNK_OVERLAP,
        semantic_chunking=settings.KNOWLEDGE_SEMANTIC_CHUNKING,
    )
