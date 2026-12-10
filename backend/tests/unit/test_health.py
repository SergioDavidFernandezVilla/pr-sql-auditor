import asyncio

import httpx
import pytest

from app.main import create_app


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_health_runs_the_three_probes_concurrently() -> None:
    started = 0
    all_started = asyncio.Event()

    async def ready() -> bool:
        nonlocal started
        started += 1
        if started == 3:
            all_started.set()
        await all_started.wait()
        return True

    probes = dict.fromkeys(("app-db", "sandbox-pg", "redis"), ready)
    transport = httpx.ASGITransport(app=create_app(probes))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "checks": {"app-db": "ok", "sandbox-pg": "ok", "redis": "ok"},
    }


@pytest.mark.anyio
async def test_health_reports_individual_failures_without_connection_details() -> None:
    async def ready() -> bool:
        return True

    async def unavailable() -> bool:
        return False

    async def disconnected() -> bool:
        raise OSError("private connection details")

    probes = {"app-db": ready, "sandbox-pg": disconnected, "redis": unavailable}
    transport = httpx.ASGITransport(app=create_app(probes))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")

    assert response.status_code == 503
    assert response.json() == {
        "status": "unavailable",
        "checks": {"app-db": "ok", "sandbox-pg": "unavailable", "redis": "unavailable"},
    }
