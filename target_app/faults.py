"""Authenticated, short-lived fault scenarios for the development target."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, tzinfo
from enum import StrEnum
from secrets import compare_digest
from time import perf_counter
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, model_validator


class FaultKind(StrEnum):
    HTTP_500 = "http_500"
    LATENCY = "latency"
    UNAVAILABLE = "unavailable"
    DATABASE_TIMEOUT = "database_timeout"
    PAYMENT_DECLINE = "payment_decline"
    DEPENDENCY_TIMEOUT = "dependency_timeout"
    CPU_PRESSURE = "cpu_pressure"
    MEMORY_PRESSURE = "memory_pressure"
    DEPLOYMENT_REGRESSION = "deployment_regression"


SYMPTOMS = {
    FaultKind.HTTP_500: "HTTP 500 on business routes",
    FaultKind.LATENCY: "Higher latency on business routes",
    FaultKind.UNAVAILABLE: "HTTP 503 and unavailable readiness",
    FaultKind.DATABASE_TIMEOUT: "Simulated database timeout, HTTP 503, unavailable readiness",
    FaultKind.PAYMENT_DECLINE: "New simulated payments decline",
    FaultKind.DEPENDENCY_TIMEOUT: "Order dependency calls time out and retry with backoff",
    FaultKind.CPU_PRESSURE: "Bounded processing delay and degraded readiness",
    FaultKind.MEMORY_PRESSURE: "Brief bounded memory allocations and degraded readiness",
    FaultKind.DEPLOYMENT_REGRESSION: "Write endpoints return HTTP 422 and readiness degrades",
}

LIMITS = {
    FaultKind.LATENCY: (20, 500),
    FaultKind.CPU_PRESSURE: (1, 5),
    FaultKind.MEMORY_PRESSURE: (1, 4),
}


class FaultRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: FaultKind
    duration_seconds: int = Field(ge=1, le=120)
    intensity: int | None = None
    latency_position: Literal["before", "after"] | None = None

    @model_validator(mode="after")
    def check_intensity(self) -> FaultRequest:
        if self.latency_position is not None and self.kind != FaultKind.LATENCY:
            raise ValueError("Latency position applies only to the latency scenario.")
        limits = LIMITS.get(self.kind)
        if limits is None:
            if self.intensity is not None:
                raise ValueError("This scenario uses duration_seconds only.")
        elif self.intensity is None or not limits[0] <= self.intensity <= limits[1]:
            raise ValueError(f"Intensity must be between {limits[0]} and {limits[1]}.")
        return self


class Scenario(FaultRequest):
    id: UUID
    target_service: str
    started_at: datetime
    expires_at: datetime
    expected_symptoms: str


class FaultRegistry:
    def __init__(
        self, service: str, *, clock: Callable[[tzinfo | None], datetime] = datetime.now
    ) -> None:
        self.service = service
        self.clock = clock
        self.scenario: Scenario | None = None
        self.pressure = asyncio.Lock()

    def active(self) -> Scenario | None:
        if self.scenario and self.scenario.expires_at <= self.clock(UTC):
            self.scenario = None
        return self.scenario

    def is_active(self, kind: FaultKind) -> bool:
        scenario = self.active()
        return scenario is not None and scenario.kind == kind

    def start(self, request: FaultRequest) -> Scenario:
        required_service = {
            FaultKind.PAYMENT_DECLINE: "payment",
            FaultKind.DEPENDENCY_TIMEOUT: "order",
        }.get(request.kind)
        if required_service and self.service != required_service:
            raise HTTPException(422, "scenario_not_supported_by_service")
        if self.active() is not None:
            raise HTTPException(409, "scenario_already_active")
        started = self.clock(UTC)
        self.scenario = Scenario(
            **request.model_dump(),
            id=uuid4(),
            target_service=self.service,
            started_at=started,
            expires_at=started + timedelta(seconds=request.duration_seconds),
            expected_symptoms=SYMPTOMS[request.kind],
        )
        return self.scenario

    async def apply(self, method: str) -> None:
        scenario = self.active()
        if scenario is None:
            return
        kind, intensity = scenario.kind, scenario.intensity
        if kind == FaultKind.HTTP_500:
            raise HTTPException(500, "internal_error")
        if kind == FaultKind.UNAVAILABLE:
            raise HTTPException(503, "service_unavailable")
        if kind == FaultKind.DATABASE_TIMEOUT:
            await asyncio.sleep(0.05)
            raise HTTPException(503, "database_timeout")
        if kind == FaultKind.DEPLOYMENT_REGRESSION and method in {"POST", "PUT", "PATCH", "DELETE"}:
            raise HTTPException(422, "request_rejected")
        if (
            kind == FaultKind.LATENCY
            and intensity is not None
            and scenario.latency_position != "after"
        ):
            await asyncio.sleep(intensity / 1000)
        if intensity is None or self.pressure.locked():
            return
        if kind == FaultKind.CPU_PRESSURE:
            async with self.pressure:
                until = perf_counter() + intensity / 1000
                while perf_counter() < until:
                    pass
        if kind == FaultKind.MEMORY_PRESSURE:
            async with self.pressure:
                # Touch the pages once and release the allocation after a bounded interval.
                buffer = bytearray(b"\x01") * (intensity * 1024 * 1024)
                await asyncio.sleep(0.02)
                del buffer

    async def delay_response(self) -> None:
        scenario = self.active()
        if (
            scenario is not None
            and scenario.kind == FaultKind.LATENCY
            and scenario.latency_position == "after"
            and scenario.intensity is not None
        ):
            await asyncio.sleep(scenario.intensity / 1000)


def control_router(registry: FaultRegistry) -> APIRouter:
    router = APIRouter(prefix="/_control/scenarios", tags=["Development fault control"])
    bearer = HTTPBearer(auto_error=False)

    def authorize(
        credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    ) -> None:
        if (
            os.getenv("TARGET_ENV", "development") != "development"
            or os.getenv("TARGET_FAULTS_ENABLED") != "true"
        ):
            raise HTTPException(404, "not_found")
        token = os.getenv("TARGET_FAULT_TOKEN", "")
        if (
            not token
            or credentials is None
            or not compare_digest(token.encode(), credentials.credentials.encode())
        ):
            raise HTTPException(401, "invalid_control_credentials")

    @router.post("", status_code=201, dependencies=[Depends(authorize)])
    async def start(payload: FaultRequest) -> Scenario:
        return registry.start(payload)

    @router.get("", dependencies=[Depends(authorize)])
    async def active() -> Scenario | None:
        return registry.active()

    @router.delete("/{scenario_id}", status_code=204, dependencies=[Depends(authorize)])
    async def stop(scenario_id: UUID) -> Response:
        scenario = registry.active()
        if scenario is not None and scenario.id != scenario_id:
            raise HTTPException(409, "scenario_changed")
        registry.scenario = None
        return Response(status_code=204)

    return router
