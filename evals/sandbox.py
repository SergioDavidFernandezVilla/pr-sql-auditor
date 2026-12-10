"""Sandbox-only evaluation RPC for SQL from the frozen corpus."""

import os
from pathlib import Path
from secrets import compare_digest
from typing import Annotated

import uvicorn
from fastapi import Depends, FastAPI, Header, HTTPException
from psycopg import AsyncConnection
from pydantic import BaseModel

from evals.frozen import frozen_dataset
from evals.validate_dataset import execute_sql, migration_statements, read_cases, sandbox_dsn


class SqlOutcome(BaseModel):
    sqlstate: str | None


class SchemaCount(BaseModel):
    count: int


app = FastAPI()
_cases = read_cases(frozen_dataset()[0])
_sql_cases = {
    case["id"]: (case, statements) for case in _cases if (statements := migration_statements(case))
}


def authenticate(authorization: Annotated[str, Header(max_length=512)] = "") -> None:
    token = os.getenv("SANDBOX_RPC_TOKEN")
    if not token or not compare_digest(authorization.encode(), f"Bearer {token}".encode()):
        raise HTTPException(401, "Invalid evaluation sandbox authentication")


@app.post("/cases/{case_id}", dependencies=[Depends(authenticate)])
async def run_sql(case_id: str) -> SqlOutcome:
    fixture = _sql_cases.get(case_id)
    if fixture is None:
        raise HTTPException(404, "Unknown SQL evaluation case")
    case, statements = fixture
    try:
        sqlstate = await execute_sql(sandbox_dsn(), case, statements)
    except Exception:
        raise HTTPException(503, "The sandbox could not invoke the SQL tool") from None
    return SqlOutcome(sqlstate=sqlstate)


@app.get("/schemas", dependencies=[Depends(authenticate)])
async def schema_count() -> SchemaCount:
    try:
        async with await AsyncConnection.connect(
            sandbox_dsn(), autocommit=True, connect_timeout=3
        ) as conn:
            if conn.info.server_version // 10000 != 16:
                raise ValueError("Evaluation requires PostgreSQL 16")
            cursor = await conn.execute(
                "SELECT count(*) FROM pg_namespace WHERE left(nspname, 6) = 'audit_'"
            )
            row = await cursor.fetchone()
            if row is None:
                raise ValueError("Missing audit schema count")
            return SchemaCount(count=int(row[0]))
    except Exception:
        raise HTTPException(503, "Could not verify evaluation sandbox cleanup") from None


if __name__ == "__main__":
    socket = Path(os.environ["AUDIT_EVAL_SOCKET"])
    Path("sandbox.pid").write_text(str(os.getpid()), encoding="ascii")
    try:
        uvicorn.run(app, uds=str(socket), access_log=False, log_level="warning")
    finally:
        socket.unlink(missing_ok=True)
