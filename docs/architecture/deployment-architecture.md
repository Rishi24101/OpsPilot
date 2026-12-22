# OpsPilot – Deployment Architecture Specification

**Document Version:** 1.1.0  
**Status:** Approved Architectural Blueprint (Phase 00 - Reviewed & Corrected)  
**Author:** OpsPilot Engineering Architecture Team  
**Last Updated:** 2026-11-18  

---

## 1. Deployment Topology Overview

OpsPilot is engineered with a cloud-native, container-first deployment model supporting two primary environments:
1. **Local Development Environment (Resource-Aware Docker Compose):** Partitioned into lightweight Compose profiles (`core`, `observability`, `target-app`), enabling developers to run the core platform on standard workstations without cloud dependencies.
2. **Production Enterprise Environment (AWS-Ready):** Highly available, multi-AZ deployment leveraging managed cloud infrastructure (Amazon ECS on AWS Fargate, Aurora PostgreSQL, ElastiCache Redis, and S3/CloudFront).

> **Architectural Note:** Production AWS infrastructure is a planned target design for Phase 10 enterprise deployment. It is **not** a prerequisite for local engineering, testing, or agentic workflow development.

---

## 2. Resource-Aware Local Development (Docker Compose Profiles)

To prevent resource exhaustion on local developer machines, `docker-compose.yml` divides services into three granular, independent profiles:

```
+---------------------------------------------------------------------------------------------------+
|                                DOCKER COMPOSE PROFILES OVERVIEW                                   |
+---------------------------------------------------------------------------------------------------+
|                                                                                                   |
|  [Profile 1: core] (~2.5 GB RAM Footprint)                                                        |
|  - opspilot-api (FastAPI Monolith)          - opspilot-worker (Celery Background Worker)          |
|  - postgres (PostgreSQL 16 Relational DB)    - redis (Redis 7 Cache, Broker, Stream Buffer)        |
|  - qdrant (Qdrant Vector DB - 1536 dim)     - opspilot-frontend (React Vite / Nginx)              |
|                                                                                                   |
|  [Profile 2: observability] (~2.0 GB RAM Footprint) [Optional / Incremental]                      |
|  - otel-collector (OpenTelemetry Collector) - prometheus (Prometheus Metrics Server)             |
|  - loki (Grafana Loki Structured Log Store) - tempo (Grafana Tempo Distributed Traces)            |
|  - grafana (Grafana Visualization Console)                                                        |
|                                                                                                   |
|  [Profile 3: target-app] (~1.5 GB RAM Footprint) [Optional / Fault Injection Testbed]              |
|  - user-service                             - product-service                                     |
|  - order-service                            - payment-service                                     |
|  - ecommerce-db (PostgreSQL Target Store)                                                         |
|                                                                                                   |
+---------------------------------------------------------------------------------------------------+
```

### 2.1 Profile Startup Modes
Developers can spin up only the components required for their immediate task:

The sample commerce application is available through its [standalone Phase 02 Compose stack](../phase-02-target-app.md). The full profile combinations below describe the deployment roadmap.

```bash
# Mode 1: Core Platform Development (Backend, Database, Vectors, Frontend)
docker compose --profile core up -d

# Mode 2: Observability Integration (Core + Telemetry Stack)
docker compose --profile core --profile observability up -d

# Mode 3: Full End-to-End Testbed (Core + Observability + Target E-Commerce App)
docker compose --profile core --profile observability --profile target-app up -d
```

### 2.2 Local Port & Resource Allocation Matrix

| Service | Profile | Port | CPU Limit | Memory Limit | Purpose |
| :--- | :---: | :---: | :---: | :---: | :--- |
| `opspilot-api` | `core` | `8000` | 1.0 vCPU | 1024 MB | FastAPI ASGI web server & ingestion |
| `opspilot-worker` | `core` | - | 1.5 vCPU | 1536 MB | Celery worker (LangGraph & ML) |
| `postgres` | `core` | `5432` | 1.0 vCPU | 512 MB | Relational metadata & audit logs |
| `redis` | `core` | `6379` | 0.5 vCPU | 256 MB | Broker, stream buffer & pub/sub |
| `qdrant` | `core` | `6333` | 0.5 vCPU | 512 MB | Vector knowledge base |
| `opspilot-frontend` | `core` | `5173` | 0.5 vCPU | 256 MB | Vite dev server / React SPA |
| `otel-collector` | `observability` | `4317/4318`| 0.5 vCPU | 256 MB | OpenTelemetry ingestion |
| `prometheus` | `observability` | `9090` | 1.0 vCPU | 512 MB | Time-series metrics |
| `loki` | `observability` | `3100` | 1.0 vCPU | 512 MB | Structured log aggregation |
| `tempo` | `observability` | `3200` | 0.5 vCPU | 256 MB | Distributed trace store |
| `grafana` | `observability` | `3001` | 0.5 vCPU | 256 MB | Observability dashboards |
| `target-microservices`| `target-app` | `8080-8083`| 1.0 vCPU | 1024 MB | Sample e-commerce workload |

---

## 3. Production Architecture (AWS-Ready)

In a production cloud deployment on Amazon Web Services (AWS), the architecture is partitioned across Public, Private, and Isolated subnets across three Availability Zones (Multi-AZ):

```
+-------------------------------------------------------------------------------------------------------+
|                                    AWS MULTI-AZ ARCHITECTURE                                          |
+-------------------------------------------------------------------------------------------------------+
|  Internet Clients / SRE Operators                                                                     |
|         |                                                                                             |
|         v                                                                                             |
|  +-------------------------------------------------------------------------------------------------+  |
|  | AWS CloudFront (CDN) + Amazon S3 (Static React Assets) & AWS WAF (Web Application Firewall)      |  |
|  +-------------------------------------------------------------------------------------------------+  |
|         |                                                                                             |
|         v                                                                                             |
|  +-------------------------------------------------------------------------------------------------+  |
|  | Application Load Balancer (ALB) - Public Subnet (TLS 1.3 Termination, Route53, ACM SSL)         |  |
|  +-------------------------------------------------------------------------------------------------+  |
|         |                                                                                             |
|         +--------------------------------------+                                                      |
|         |                                      |                                                      |
|         v                                      v                                                      |
|  +-----------------------------------+  +-----------------------------------+                         |
|  | Private App Subnet (AZ-A)         |  | Private App Subnet (AZ-B)         |                         |
|  | - ECS Fargate: opspilot-api (1..N)|  | - ECS Fargate: opspilot-api (1..N)|                         |
|  | - ECS Fargate: opspilot-workers   |  | - ECS Fargate: opspilot-workers   |                         |
|  +-----------------------------------+  +-----------------------------------+                         |
|         |                                      |                                                      |
|         +--------------------------------------+                                                      |
|         |                                                                                             |
|         v                                                                                             |
|  +-------------------------------------------------------------------------------------------------+  |
|  | Isolated Data Subnet (No Internet Access)                                                       |  |
|  | - Amazon Aurora PostgreSQL (Multi-AZ Cluster with Read Replica)                                 |  |
|  | - Amazon ElastiCache for Redis (Cluster Mode with Multi-AZ Replication)                         |  |
|  | - Qdrant Cloud or ECS Dedicated Qdrant Cluster with EBS gp3 Storage                             |  |
|  +-------------------------------------------------------------------------------------------------+  |
|         ^                                                                                             |
|         |                                                                                             |
|  +-------------------------------------------------------------------------------------------------+  |
|  | Observability Infrastructure                                                                    |  |
|  | - AWS Managed Prometheus (AMP) / Amazon OpenSearch Service / Grafana Loki Enterprise            |  |
|  | - AWS Secrets Manager (Dynamic credential rotation)                                             |  |
|  +-------------------------------------------------------------------------------------------------+  |
+-------------------------------------------------------------------------------------------------------+
```
