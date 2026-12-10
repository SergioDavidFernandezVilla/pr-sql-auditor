"""Auditor API and dependency health endpoint."""

import asyncio
from functools import partial

from fastapi import FastAPI, Response, status
from pydantic import BaseModel

from app.health import CheckStatus, Probe, check, postgres_ready, redis_ready, sandbox_ready


class HealthResponse(BaseModel):
    status: CheckStatus
    checks: dict[str, CheckStatus]


def create_app(probes: dict[str, Probe]) -> FastAPI:
    api = FastAPI(title="PR SQL Auditor")

    @api.get("/health", responses={503: {"model": HealthResponse}})
    async def health(response: Response) -> HealthResponse:
        results = await asyncio.gather(*(check(probe) for probe in probes.values()))
        checks = dict(zip(probes, results, strict=True))
        if "unavailable" in checks.values():
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return HealthResponse(status="unavailable", checks=checks)
        return HealthResponse(status="ok", checks=checks)

    return api


app = create_app(
    {
        "app-db": partial(postgres_ready, "APP_DB_DSN"),
        "sandbox-pg": sandbox_ready,
        "redis": redis_ready,
    }
)
