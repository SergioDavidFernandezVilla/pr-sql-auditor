import asyncio
import os
from uuid import uuid4

import pytest
from psycopg import AsyncConnection, sql
from psycopg.errors import LockNotAvailable

from app.tools.sql_sandbox import DryRunRequest, SqlInput, StatementResult, _observe, dry_run

pytestmark = [pytest.mark.integration, pytest.mark.anyio]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def dsn() -> str:
    return os.environ["SANDBOX_RUNNER_DSN"]


async def _schema_exists(dsn: str, name: str) -> bool:
    async with await AsyncConnection.connect(dsn) as connection:
        cursor = await connection.execute(
            "SELECT EXISTS (SELECT FROM pg_namespace WHERE nspname = %s)", (name,)
        )
        return await cursor.fetchone() == (True,)


async def test_postgres_error_preserves_sqlstate_and_cleans_schema(dsn: str) -> None:
    source = SqlInput("ALTER TABLE missing ADD COLUMN note text", "migrations/missing.sql", 4)
    result = await dry_run(DryRunRequest((source,)), dsn=dsn)
    statement = result.statements[0]
    assert statement.status == "sql_error"
    assert statement.error and statement.error.sqlstate == "42P01"
    assert statement.source == source
    assert not await _schema_exists(dsn, result.schema)
    print(f"native error={statement.error.sqlstate}, schema_removed=True")


async def test_alter_table_records_locks_before_rollback(dsn: str) -> None:
    result = await dry_run(
        DryRunRequest(
            ("CREATE TABLE orders (id integer)", "ALTER TABLE orders ADD COLUMN note text")
        ),
        dsn=dsn,
    )
    assert all(statement.status == "ok" for statement in result.statements)
    locks = result.statements[1].locks
    assert any(
        lock.locktype == "relation" and lock.mode == "AccessExclusiveLock" and lock.granted
        for lock in locks
    )
    assert not await _schema_exists(dsn, result.schema)
    print(
        f"ALTER TABLE granted locks={sorted({lock.mode for lock in locks if lock.granted})}, "
        "schema_removed=True"
    )


async def test_concurrent_index_runs_in_autocommit_with_same_schema(dsn: str) -> None:
    result = await dry_run(
        DryRunRequest(
            (
                "CREATE TABLE orders (id integer)",
                "INSERT INTO orders VALUES (1)",
                "CREATE INDEX CONCURRENTLY orders_id_idx ON orders (id)",
                "REINDEX INDEX CONCURRENTLY orders_id_idx",
                "SELECT id FROM orders",
                "DROP INDEX CONCURRENTLY orders_id_idx",
            )
        ),
        dsn=dsn,
    )
    assert all(statement.status == "ok" for statement in result.statements), result
    assert [statement.autocommit for statement in result.statements] == [
        False,
        False,
        True,
        True,
        False,
        True,
    ]
    plan = result.statements[4].plan
    assert isinstance(plan, list) and "Plan" in plan[0]
    assert not await _schema_exists(dsn, result.schema)
    print(
        f"CREATE/REINDEX/DROP INDEX CONCURRENTLY=ok, EXPLAIN={plan[0]['Plan']['Node Type']}, "
        "schema_removed=True"
    )


async def test_concurrent_audits_are_isolated(dsn: str) -> None:
    request = DryRunRequest(("CREATE TABLE orders (id integer)", "SELECT id FROM orders"))
    first, second = await asyncio.gather(dry_run(request, dsn=dsn), dry_run(request, dsn=dsn))
    assert first.schema != second.schema
    for result in (first, second):
        assert all(statement.status == "ok" for statement in result.statements)
        assert not await _schema_exists(dsn, result.schema)


async def test_detach_partition_concurrently(dsn: str) -> None:
    result = await dry_run(
        DryRunRequest(
            (
                "CREATE TABLE logs (id integer) PARTITION BY RANGE (id)",
                "CREATE TABLE logs_a PARTITION OF logs FOR VALUES FROM (0) TO (100)",
                "ALTER TABLE logs DETACH PARTITION logs_a CONCURRENTLY",
            )
        ),
        dsn=dsn,
    )
    assert all(item.status == "ok" for item in result.statements), result
    assert result.statements[-1].autocommit
    assert not await _schema_exists(dsn, result.schema)
    print("DETACH PARTITION CONCURRENTLY=ok, schema_removed=True")


_LONG_QUERY = (
    "SELECT count(*) FROM generate_series(1, 99761) a CROSS JOIN generate_series(1, 100000) b"
)


async def test_statement_timeout_and_cleanup(dsn: str) -> None:
    result = await dry_run(DryRunRequest((_LONG_QUERY,)), dsn=dsn)
    item = result.statements[0]
    assert item.error and item.error.sqlstate == "57014"
    assert not await _schema_exists(dsn, result.schema)
    print("statement_timeout=57014, schema_removed=True")


async def test_cancellation_removes_schema_after_autocommit(dsn: str) -> None:
    async with await AsyncConnection.connect(dsn, autocommit=True) as conn:

        async def schemas() -> set[str]:
            cursor = await conn.execute(
                "SELECT nspname FROM pg_namespace WHERE nspname ~ %s", ("^audit_[0-9a-f]{32}$",)
            )
            return {row[0] for row in await cursor.fetchall()}

        before = await schemas()
        audit = asyncio.create_task(
            dry_run(
                DryRunRequest(
                    (
                        "CREATE TABLE orders (id integer)",
                        "CREATE INDEX CONCURRENTLY ix_orders ON orders (id)",
                        _LONG_QUERY,
                    )
                ),
                dsn=dsn,
            )
        )
        try:
            async with asyncio.timeout(4):
                while True:
                    cursor = await conn.execute(
                        "SELECT EXISTS (SELECT FROM pg_stat_activity WHERE state = 'active'"
                        " AND query = %s AND pid <> pg_backend_pid())",
                        (_LONG_QUERY,),
                    )
                    if await cursor.fetchone() == (True,):
                        break
                    await asyncio.sleep(0.025)
            assert len((await schemas()) - before) == 1
        finally:
            audit.cancel()
            with pytest.raises(asyncio.CancelledError):
                await audit
        assert await schemas() == before
        print("cancelled_after_autocommit=True, schema_removed=True")


async def test_real_lock_timeout_observes_waiting_lock(dsn: str) -> None:
    schema = sql.Identifier(f"audit_{uuid4().hex}")
    table = sql.SQL("{}.probe").format(schema)
    async with (
        await AsyncConnection.connect(dsn, autocommit=True) as blocker,
        await AsyncConnection.connect(dsn, autocommit=True) as worker,
        await AsyncConnection.connect(dsn, autocommit=True) as observer,
    ):
        await blocker.execute(sql.SQL("CREATE SCHEMA {}").format(schema))
        try:
            await blocker.execute(sql.SQL("CREATE TABLE {} (id integer)").format(table))
            await blocker.execute("BEGIN")
            await blocker.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(table))
            try:
                await worker.execute("SET lock_timeout = '2s'")
                await worker.execute("SET statement_timeout = '5s'")
                command = sql.SQL("ALTER TABLE {} ADD COLUMN note text").format(table)
                result = StatementResult(command.as_string(), "ok")
                with pytest.raises(LockNotAvailable) as error:
                    await _observe(worker, observer, command.as_string(), result)
                assert error.value.sqlstate == "55P03"
                assert any(
                    not lock.granted and blocker.info.backend_pid in lock.blockers
                    for lock in result.locks
                )
                print("lock_timeout=55P03, waiting_lock=True, blocker_pid=True")
            finally:
                await blocker.execute("ROLLBACK")
        finally:
            await blocker.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(schema))
