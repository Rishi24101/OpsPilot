# OpsPilot – RAG Knowledge Base Architecture

## Implemented retrieval pipeline (December 2026)

Curated Markdown, TXT, JSON, YAML, and text-based PDF documents are validated in memory (5 MiB file limit, 100 PDF pages, UTF-8 text and safe YAML parsing). The ingestion service computes SHA-256 over original bytes, rejects duplicate active content within a tenant, redacts secrets and personal identifiers, and writes a versioned record to PostgreSQL. The record tracks pending, indexed, indexing or failed status. A failed embedding or vector operation leaves a visible failed status for retry. Re-indexing uses the stored redacted text; deleting a document removes both vectors and catalog versions.

Heading-aware splitting preserves section paths; large sections use bounded word windows with overlap. Optional semantic splitting uses adjacent sentence embedding similarity (`KNOWLEDGE_SEMANTIC_CHUNKING=true`) and is disabled by default because it adds API cost. Every Qdrant chunk retains organization, document and chunk IDs, title, source path and heading, document type, service names, environment, incident category, version and indexing timestamp. OpenAI `text-embedding-3-small` defaults to 1536 dimensions. Uncached embeddings are batched in groups of 64; Redis caches tenant/model/dimension/content-hash results. The OpenAI SDK handles bounded retries, rate limits and timeouts using the shared model settings.

Search obtains tenant-filtered dense matches from Qdrant and computes BM25 over a bounded scan of up to 1000 tenant chunks. It combines ranked lists with reciprocal rank fusion (`k=60`), optionally boosts dense matches, applies document/service/environment/category filters, deduplicates identical text, and limits assembled context size. `similarity_threshold` filters dense candidate scores when positive. Scores returned by hybrid search are fused relevance scores. The scan bound keeps costs predictable but a larger catalog will need a dedicated sparse index. Qdrant local mode and in-memory adapters support tests without Docker; production wiring always selects PostgreSQL, Qdrant and OpenAI.

The authenticated API prefix is `/api/v1/knowledge-base`. `POST /documents` accepts the existing Markdown JSON contract. `POST /documents/upload` accepts raw file bytes and query fields `document_id`, `filename`, `title`, `doc_type`, repeatable `service_name`, and optional `version`, `environment`, `incident_category`; it streams with a strict size cap and does not write a temporary file. `GET /documents` lists current versions; `GET /documents/{id}` supports optional `version`; `GET /documents/{id}/status` reports indexing; `DELETE /documents/{id}` removes all versions and vectors; `POST /documents/{id}/reindex` rebuilds current vectors; `POST /search` accepts query, filters, limit, threshold, rerank and context limit. `POST /incidents/{id}/search` derives a query from the incident description and anomaly explanations, and includes up to five resolved incidents for the same service. Authentication supplies the tenant; clients cannot choose one.

Files in `docs/knowledge/` are fictional seed material for the sample `user`, `product`, `order`, and `payment` services. Index them explicitly with `python -m app.services.ingest_knowledge <file> --organization-id <UUID> --document-id <ID> --doc-type <TYPE> --service <NAME> --title <TITLE>`. They are never loaded automatically. Retrieved text is untrusted evidence and must not be treated as an instruction to execute. Live PostgreSQL migration, remote Qdrant and OpenAI availability have not been validated while Docker and external services are unavailable.

**Document Version:** 1.1.0  
**Status:** Approved Architectural Blueprint (Phase 00 - Reviewed & Corrected)  
**Author:** OpsPilot Engineering Architecture Team  
**Last Updated:** 2026-11-18  

---

## 1. Architectural Mandate: Separating Telemetry from Knowledge Retrieval

A critical architectural failure mode in naive AI observability systems is dumping high-throughput, raw telemetry (millions of log lines and time-series points) into vector databases. This produces poor semantic retrieval, vector index bloat, and severe hallucinations.

**OpsPilot enforces a strict architectural boundary:**
1. **Live Observability Telemetry:** Real-time metrics (Prometheus), raw logs (Grafana Loki), and distributed traces (Grafana Tempo) are queried **on-demand** by specialized investigation agents using deterministic, indexed query languages (PromQL, LogQL, TraceQL).
2. **RAG Knowledge Base:** Houses curated, semi-static, structured operational artifacts (operational runbooks, post-mortems, architectural specifications, rollback manuals) indexed in **Qdrant** for semantic retrieval.

```
+------------------------------------------------------------------------------------------------------+
|                                    KNOWLEDGE INGESTION PIPELINE                                      |
+------------------------------------------------------------------------------------------------------+
|                                                                                                      |
|  [Operational Runbooks]     [Historical Post-Mortems]     [Architecture Specs]    [Rollback SOPs]    |
|  (Markdown Documents)       (Post-Incident Reviews)       (Service APIs / Tech)   (Versioned Runbooks|
|             |                           |                           |                      |         |
|             +---------------------------+---------------------------+----------------------+         |
|                                         |                                                            |
|                                         v                                                            |
|                           [Document Parsing & Metadata Extraction]                                   |
|                           - Organization Tenant ID Extraction                                        |
|                           - YAML Frontmatter & Service Tagging                                       |
|                                         |                                                            |
|                                         v                                                            |
|                        [Semantic & Markdown Header Chunking]                                         |
|                        - Chunk size: 512 - 1024 tokens                                               |
|                        - Overlap: 100 - 150 tokens (15%)                                             |
|                                         |                                                            |
|                                         v                                                            |
|                           [Dense Embedding Generation]                                               |
|                           - Model: OpenAI text-embedding-3-small (1536 dim)                          |
|                                         |                                                            |
|                                         v                                                            |
|                         [Qdrant Dense Vector Collection]                                             |
|                         Collection: `opspilot_knowledge_base`                                        |
|                         - Vectors: 1536 dimensions, Distance: Cosine                                 |
|                         - Payload Indexes: organization_id, service_names, doc_type                  |
+------------------------------------------------------------------------------------------------------+
                                          ^
                                          |
+------------------------------------------------------------------------------------------------------+
|                               INITIAL DENSE RETRIEVAL PIPELINE                                       |
+------------------------------------------------------------------------------------------------------+
|                                          |                                                            |
|   Incident Context:                      |                                                            |
|   - Tenant: org_uuid_123                 |                                                            |
|   - Affected Service: `order-service`    |                                                            |
|   - Symptoms: `DB pool exhaustion`       |                                                            |
|                                          v                                                            |
|                 [Metadata Pre-Filtering (organization_id, service_name, doc_type)]                   |
|                                          |                                                            |
|                                          v                                                            |
|                  [Dense Vector Cosine Similarity Search (Top-3 Chunks)]                              |
|                                          |                                                            |
|                                          v                                                            |
|           [Context Assembler: Exact Source Citations & Allowlisted Action Templates]                 |
|                                          |                                                            |
|                      +-------------------+-------------------+                                        |
|                      |                                       |                                        |
|                      v                                       v                                        |
|              [To: RCA Agent]                        [To: Remediation Agent]                          |
|                                                                                                      |
|  * Current hybrid retrieval uses bounded BM25 and reciprocal rank fusion; cross-encoder is optional.  |
+------------------------------------------------------------------------------------------------------+
```

---

## 2. Ingested Knowledge Sources & Source Attribution

The knowledge repository is organized into four distinct operational document types:

1. **Operational Runbooks (`doc_type: "runbook"`):** Step-by-step diagnostic procedures, safe mitigation sequences, and known remediation workflows.
2. **Historical Post-Mortems (`doc_type: "post_mortem"`):** Summaries of resolved prior incidents, failure timelines, verified root causes, ineffective actions attempted, and permanent fixes.
3. **Service Architecture Specs (`doc_type: "architecture"`):** Service dependency maps, database connection pool limits, thread models, and upstream/downstream SLAs.
4. **Deployment & Rollback SOPs (`doc_type: "rollback_sop"`):** Official rollback procedures, database backward-compatibility considerations, and canary abort strategies.

### 2.1 Preserving Source Attribution
To ensure traceability and eliminate hallucinations, every chunk stored in Qdrant retains immutable provenance attributes:
- `doc_id`: Unique document identifier (e.g., `runbook-order-svc-db-pool-001`).
- `source_file`: Original repository path (e.g., `docs/runbooks/order_service_db_pool.md`).
- `section_header`: Exact Markdown section title (e.g., `### Mitigation Strategy for Pool Exhaustion`).
- `version`: Runbook revision tag (e.g., `v1.2.0`).
- `last_updated`: Timestamp of the last verified update.

---

## 3. Embedding Model Standardization & Qdrant Configuration

### 3.1 Single Standardized Embedding Model
To maintain consistency and avoid dimension mismatch errors:
- **Standardized Model:** **OpenAI `text-embedding-3-small`**
- **Output Dimensions:** Exactly **1536 dimensions**
- **Distance Metric:** Cosine Similarity

### 3.2 Qdrant Collection Specification
```python
from qdrant_client import QdrantClient
from qdrant_client.http import models

client = QdrantClient(host="qdrant", port=6333)

client.create_collection(
    collection_name="opspilot_knowledge_base",
    vectors_config={
        "dense": models.VectorParams(
            size=1536,  # Exactly matches text-embedding-3-small
            distance=models.Distance.COSINE,
            hnsw_config=models.HnswConfigDiff(m=16, ef_construct=100)
        )
    }
)

# Mandatory Payload Indexes for Pre-Filtering & Tenant Isolation
client.create_payload_index("opspilot_knowledge_base", "organization_id", models.PayloadSchemaType.KEYWORD)
client.create_payload_index("opspilot_knowledge_base", "service_names", models.PayloadSchemaType.KEYWORD)
client.create_payload_index("opspilot_knowledge_base", "doc_type", models.PayloadSchemaType.KEYWORD)
```

---

## 4. Metadata Filtering & Strict Tenant Isolation

Every chunk indexed in Qdrant must contain an `organization_id` keyword tag. Multi-tenant isolation is strictly enforced at retrieval time by mandating an `organization_id` filter on all queries:

```python
# Mandatory Tenant Pre-Filter
tenant_filter = models.Filter(
    must=[
        models.FieldCondition(
            key="organization_id",
            match=models.MatchValue(value=str(current_organization_id))
        ),
        models.FieldCondition(
            key="service_names",
            match=models.MatchValue(value=target_service_name)
        ),
        models.FieldCondition(
            key="doc_type",
            match=models.MatchAny(any=["runbook", "post_mortem", "rollback_sop"])
        )
    ]
)

# Simple Initial Dense Retrieval
search_results = await qdrant_client.search(
    collection_name="opspilot_knowledge_base",
    query_vector=query_dense_embedding,
    query_filter=tenant_filter,
    limit=3  # Top 3 most relevant chunks
)
```

---

## 5. Future scaling options

1. **Large-catalog sparse search:** Move bounded BM25 scanning to a dedicated sparse index when per-tenant catalogs exceed the configured scan limit.
2. **Cross-encoder reranking:** Benchmark a separate reranker before adding another provider and cost surface.

---

## 6. Context Assembly & Grounding Protocol

### Implemented Phase 06 pipeline

`app.services.knowledge_processing` validates and parses documents. `app.services.knowledge_base` chunks, embeds and retrieves them. `app.repositories.knowledge` creates or validates the 1536-dimensional cosine collection, indexes tenant and filter fields, and applies `organization_id` as a mandatory Qdrant pre-filter. The authenticated API derives organization identity from the current user; clients cannot choose a tenant. Each hit carries a deterministic chunk ID and source provenance. In-memory storage is injected only by tests.

The implementation uses dense plus bounded BM25 retrieval. It does not claim live Qdrant/OpenAI latency or relevance metrics until those services are available. Curated documents must be reviewed before ingestion because regex redaction cannot cover all sensitive material.

When retrieved runbook chunks are injected into LLM prompts for the RCA and Remediation Recommendation Agents, each chunk is formatted with rigorous provenance tags:

```markdown
---
[KNOWLEDGE CITATION 1]
Document: Order Service Database Pool Starvation Recovery Guide (v1.2.0)
Source File: docs/runbooks/order_service_db_pool.md
Section: ### Mitigation Strategy
Organization ID: 7ca85f64-5717-4562-b3fc-2c963f66afa7
Content:
When active PostgreSQL connections reach 100% and queries to 'orders' table lock,
the recommended first mitigation is to execute RollbackDeploymentAction to restore
the prior known stable schema, followed by clearing stale transactions.
---
```

### Hallucination Guardrails
The system prompt strictly commands the agent:
> "You may only recommend remediation actions that appear in the 'allowlisted_actions' field of the retrieved runbook citations. If no retrieved runbook covers this failure mode, you must recommend MANUAL_ESCALATION."
