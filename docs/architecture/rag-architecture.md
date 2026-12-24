# OpsPilot – RAG Knowledge Base Architecture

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
|  * Note: Hybrid BM25 Lexical Search & Cross-Encoder Reranking are architected as optional            |
|    future improvements for Phase 06 enhancement.                                                     |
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

## 5. Optional Future Enhancements (Phase 06 Scope)

The initial implementation deploys the clean, reliable dense retrieval pipeline detailed above. The architecture is prepared to support two advanced retrieval enhancements in Phase 06:
1. **Hybrid Search (Dense + Sparse BM25):** Integrating sparse keyword representations (via Qdrant sparse vectors or SPLADE) to optimize exact matching for obscure error codes and configuration keys.
2. **Cross-Encoder Reranking:** Adding a lightweight cross-encoder reranker (`bge-reranker-large` or Cohere Rerank API) to re-score the top 10 search candidates down to the top 3 chunks.

---

## 6. Context Assembly & Grounding Protocol

### Implemented Phase 06 pipeline

`app.services.knowledge_base` parses Markdown headings, applies bounded overlapping word windows, redacts common secrets, and embeds each chunk through the central OpenAI provider. `app.repositories.knowledge` creates or validates the 1536-dimensional cosine collection, indexes the tenant and filter fields, and applies `organization_id` as a mandatory Qdrant pre-filter for search and replacement. The authenticated API derives organization identity from the current user; clients cannot choose a tenant. Each hit carries a deterministic chunk ID and source provenance. The context assembler emits citations for later agent phases. In-memory storage is injected only by tests.

The initial release uses dense search only. It does not claim live Qdrant/OpenAI latency or relevance metrics until those services are available. Curated Markdown must be reviewed before ingestion because regex redaction cannot cover all sensitive material.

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
