"""
OpsPilot – API v1 Router Aggregator
=====================================
Assembles all versioned API endpoint routers under ``API_V1_PREFIX`` (``/api/v1``).
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.endpoints.anomaly import router as anomaly_router
from app.api.v1.endpoints.auth import router as auth_router
from app.api.v1.endpoints.incidents import router as incident_router
from app.api.v1.endpoints.investigations import router as investigation_router
from app.api.v1.endpoints.knowledge_base import router as knowledge_router
from app.api.v1.endpoints.remediation import router as remediation_router
from app.api.v1.endpoints.telemetry import router as telemetry_router

api_v1_router = APIRouter()

# ── Authentication & Identity (Phase 01) ──────────────────────────────────────
api_v1_router.include_router(auth_router, prefix="/auth", tags=["Authentication"])
api_v1_router.include_router(telemetry_router)
api_v1_router.include_router(anomaly_router)
api_v1_router.include_router(incident_router)
api_v1_router.include_router(investigation_router)
api_v1_router.include_router(knowledge_router)
api_v1_router.include_router(remediation_router)
