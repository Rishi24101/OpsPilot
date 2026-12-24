# OpenAI integration preparation

OpsPilot reads `OPENAI_API_KEY` from the process environment or an approved secret store that supplies that environment variable. The central settings object masks the key in representations. The default models are `gpt-4.1-mini` for routine investigations, `gpt-4.1` for complex RCA, and `text-embedding-3-small` with 1536 dimensions for embeddings.

`backend/app/services/model_provider.py` defines the provider interface and a network-free mock. The OpenAI implementation applies redaction before requests, rejects inputs exceeding a conservative byte-based token bound, enforces output and tool-call limits, and uses SDK timeouts and bounded retries. Each result returns token usage and an estimated cost calculated from configured rates per million tokens. Rates default to zero until supplied by the operator. Embeddings can be cached in Redis using a tenant-scoped, content-hashed key with a bounded TTL. The cache contains vectors and no raw text.

Set `OPENAI_API_KEY` in the local environment, then run from `backend`:

```powershell
python -m app.services.verify_models
```

The command retrieves metadata for all three configured models and creates one short embedding to check its vector length. It prints model identifiers and dimensions. It never prints the key. A missing key produces a skipped verification message. [Model retrieval API](https://developers.openai.com/api/reference/resources/models/methods/retrieve), [embedding API](https://developers.openai.com/api/reference/resources/embeddings/methods/create)

Configuration variables are listed in `.env.example`. The SDK is pinned in `backend/requirements.txt`. LangChain, LangChain OpenAI, LangGraph, LangChain Qdrant, and Qdrant Client will be pinned with the RAG and agent implementations that use them. RAG behavior and agent execution are introduced in their respective later phases.
