import httpx
import pytest

from app.main import app


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_run_request_validation_and_missing_runtime_are_explicit() -> None:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        invalid = await client.post("/api/runs", json={"diff": "x", "config_profile": "wrong"})
        assert invalid.status_code == 422
        unconfigured = await client.get("/api/runs")
        assert unconfigured.status_code == 503
        invalid_id = await client.get("/api/runs/not-a-uuid")
        assert invalid_id.status_code == 422
