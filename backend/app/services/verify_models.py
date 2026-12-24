"""Minimal operator check for configured OpenAI models and embedding size."""

from app.core.config import ModelSettings
from app.services.model_provider import OpenAIProvider


def main() -> None:
    settings = ModelSettings()
    if settings.OPENAI_API_KEY is None or not settings.OPENAI_API_KEY.get_secret_value():
        print("OPENAI_API_KEY is unavailable; live model verification was skipped.")
        return
    provider = OpenAIProvider(settings)
    for name in (settings.LLM_ROUTINE_MODEL, settings.LLM_COMPLEX_MODEL, settings.EMBEDDING_MODEL):
        provider.client.models.retrieve(name)
        print(f"Model available: {name}")
    result = provider.client.embeddings.create(
        model=settings.EMBEDDING_MODEL,
        input="dimension check",
        dimensions=settings.EMBEDDING_DIMENSIONS,
    )
    actual = len(result.data[0].embedding)
    if actual != settings.EMBEDDING_DIMENSIONS:
        raise RuntimeError(
            f"Expected {settings.EMBEDDING_DIMENSIONS} embedding dimensions, received {actual}."
        )
    print(f"Embedding dimensions verified: {actual}")


if __name__ == "__main__":
    main()
