"""Connect to the isolated runner over the shared Unix socket."""

from dataclasses import asdict

import httpx
from pydantic import TypeAdapter

from app.health import SANDBOX_HEALTH_SOCKET
from app.tools.sql_sandbox import DryRunRequest, DryRunResult

_RESULT = TypeAdapter(DryRunResult)


class SandboxClient:
    def __init__(self, token: str) -> None:
        self.token = token

    async def run(self, request: DryRunRequest) -> DryRunResult:
        transport = httpx.AsyncHTTPTransport(uds=SANDBOX_HEALTH_SOCKET)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://sandbox-health", timeout=65
        ) as client:
            response = await client.post(
                "/dry-run",
                headers={"Authorization": f"Bearer {self.token}"},
                json=asdict(request),
            )
            response.raise_for_status()
            return _RESULT.validate_json(response.content)
