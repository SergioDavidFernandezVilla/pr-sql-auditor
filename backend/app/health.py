"""Health probes with a deadline for each dependency."""

import asyncio
import os
from collections.abc import Awaitable, Callable
from typing import Literal, cast

import httpx
from psycopg import AsyncConnection
from psycopg import Error as PostgresError
from redis.asyncio import Redis
from redis.exceptions import RedisError

Probe = Callable[[], Awaitable[bool]]
CheckStatus = Literal["ok", "unavailable"]
SANDBOX_HEALTH_SOCKET = "/run/sandbox-health/health.sock"


async def check(probe: Probe) -> CheckStatus:
    try:
        async with asyncio.timeout(2):
            return "ok" if await probe() else "unavailable"
    except (OSError, PostgresError, RedisError, httpx.HTTPError):
        return "unavailable"


async def postgres_ready(dsn_setting: str) -> bool:
    dsn = os.getenv(dsn_setting)
    if not dsn:
        return False
    async with await AsyncConnection.connect(dsn, connect_timeout=2, autocommit=True) as conn:
        cursor = await conn.execute("SELECT 1")
        return await cursor.fetchone() == (1,)


async def redis_ready() -> bool:
    url = os.getenv("REDIS_URL")
    if not url:
        return False
    async with Redis.from_url(url, socket_timeout=2, socket_connect_timeout=2) as client:
        # Redis shares its ping signature between the sync and async clients.
        return await cast(Awaitable[bool], client.ping())


async def sandbox_ready() -> bool:
    transport = httpx.AsyncHTTPTransport(uds=SANDBOX_HEALTH_SOCKET)
    async with httpx.AsyncClient(transport=transport, base_url="http://sandbox-health") as client:
        response = await client.get("/health")
        return response.status_code == 200
