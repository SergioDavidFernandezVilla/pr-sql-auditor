"""PostgreSQL probe on the internal sandbox network."""

import asyncio
import os
from dataclasses import asdict
from functools import partial
from secrets import compare_digest
from typing import Annotated

from fastapi import Header, HTTPException
from pydantic import BaseModel, Field

from app.health import postgres_ready
from app.main import create_app
from app.tools.sql_sandbox import DryRunRequest, SandboxInfrastructureError, SqlInput, dry_run

app = create_app({"sandbox-pg": partial(postgres_ready, "SANDBOX_DB_DSN")})


class SandboxPayload(BaseModel):
    statements: list[SqlInput] = Field(min_length=1, max_length=24)


@app.post("/dry-run")
async def execute_audit(
    payload: SandboxPayload,
    authorization: Annotated[str, Header(max_length=512)] = "",
) -> dict[str, object]:
    secret = os.getenv("SANDBOX_RPC_TOKEN", "")
    if not secret or not compare_digest(authorization.encode(), f"Bearer {secret}".encode()):
        raise HTTPException(401, "Invalid sandbox runner authentication")
    if sum(map(lambda item: len(item.text), payload.statements)) > 100_000:
        raise HTTPException(413, "SQL exceeds the sandbox runner limit")
    try:
        async with asyncio.timeout(60):
            result = await dry_run(
                DryRunRequest(tuple(payload.statements)), dsn=os.environ["SANDBOX_RUNNER_DSN"]
            )
    except (SandboxInfrastructureError, TimeoutError):
        raise HTTPException(503, "The sandbox runner could not complete the audit") from None
    return asdict(result)
