"""Connection pool for the auditor's memory database."""

from psycopg_pool import AsyncConnectionPool


def create_app_pool(dsn: str) -> AsyncConnectionPool:
    if not dsn:
        raise ValueError("APP_DB_DSN es obligatorio")
    return AsyncConnectionPool(dsn, min_size=1, max_size=5, open=False, timeout=5)
