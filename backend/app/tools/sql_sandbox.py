"""Execute migrations within the run's private schema."""

import asyncio
import json
import sys
from dataclasses import asdict, dataclass, field
from typing import Literal
from uuid import uuid4

from pglast import ast, parse_sql
from pglast.parser import ParseError
from psycopg import AsyncConnection, Error, sql
from psycopg.rows import class_row

from app.config import Settings

_DML = (ast.SelectStmt, ast.InsertStmt, ast.UpdateStmt, ast.DeleteStmt, ast.MergeStmt)
_RELATION_DDL = (ast.CreateStmt, ast.AlterTableStmt, ast.IndexStmt, ast.TruncateStmt)
_ALTER = {
    "AT_AddColumn",
    "AT_AddConstraint",
    "AT_AlterColumnType",
    "AT_ColumnDefault",
    "AT_DropColumn",
    "AT_DropConstraint",
    "AT_DropNotNull",
    "AT_SetNotNull",
    "AT_DetachPartition",
    "AT_DetachPartitionFinalize",
    "AT_ValidateConstraint",
    "AT_SetStatistics",
}
_BUILTINS = {
    "abs",
    "avg",
    "btrim",
    "ceil",
    "char_length",
    "count",
    "current_date",
    "date_trunc",
    "floor",
    "gen_random_uuid",
    "length",
    "lower",
    "max",
    "min",
    "now",
    "round",
    "sum",
    "upper",
    "generate_series",
}

SandboxStatus = Literal["ok", "sql_error", "unsupported", "skipped"]


@dataclass(frozen=True)
class SqlInput:
    text: str
    path: str
    line: int


@dataclass(frozen=True)
class DryRunRequest:
    statements: tuple[str | SqlInput, ...]


@dataclass(frozen=True)
class LockObservation:
    locktype: str
    mode: str
    granted: bool
    relation_oid: int | None
    relation_name: str | None
    blockers: list[int]


@dataclass(frozen=True)
class SqlError:
    sqlstate: str | None
    message: str
    position: int | None


@dataclass
class StatementResult:
    statement: str
    status: SandboxStatus
    autocommit: bool = False
    plan: object = None
    locks: list[LockObservation] = field(default_factory=list)
    error: SqlError | None = None
    source: SqlInput | None = None


@dataclass(frozen=True)
class DryRunResult:
    schema: str
    statements: list[StatementResult]


class SandboxInfrastructureError(RuntimeError):
    """Execution or cleanup could not be verified."""


def _local_name(parts: tuple[ast.String, ...], schema: str) -> bool:
    return len(parts) == 1 or (len(parts) == 2 and parts[0].sval == schema)


def _check_node(node: object, schema: str) -> None:
    if isinstance(node, ast.RangeVar) and (
        node.catalogname
        or node.schemaname not in (None, schema)
        or node.relpersistence not in ("p", "u")
    ):
        raise ValueError("The relation must belong to the audit schema")
    if isinstance(node, ast.FuncCall):
        names = tuple(part.sval for part in node.funcname)
        if names[-1] not in _BUILTINS or names[:-1] not in ((), ("pg_catalog",)):
            raise ValueError("Function is outside the sandbox scope")
    if isinstance(node, ast.TypeName) and not (
        len(node.names or ()) == 1
        or (len(node.names or ()) == 2 and node.names[0].sval == "pg_catalog")
    ):
        raise ValueError("Type is outside the sandbox scope")
    if isinstance(node, ast.AlterTableCmd) and node.subtype.name not in _ALTER:
        raise ValueError("ALTER TABLE operation is outside the sandbox scope")
    if isinstance(node, ast.SelectStmt) and node.intoClause:
        raise ValueError("SELECT INTO is outside the sandbox scope")
    if isinstance(node, ast.CreateStmt) and node.tablespacename:
        raise ValueError("TABLESPACE is outside the sandbox scope")
    if isinstance(node, ast.IndexStmt) and node.tableSpace:
        raise ValueError("TABLESPACE is outside the sandbox scope")
    if isinstance(node, ast.Node):
        for member in node:
            _check_node(getattr(node, member), schema)
    elif isinstance(node, (list, tuple)):
        for child in node:
            _check_node(child, schema)


def _statement(text: str, schema: str) -> tuple[str, bool, bool]:
    parsed = parse_sql(text)
    if len(parsed) != 1:
        raise ValueError("Each input must contain exactly one SQL statement")
    node = parsed[0].stmt
    autocommit = False
    if isinstance(node, ast.IndexStmt):
        autocommit = bool(node.concurrent)
    elif isinstance(node, ast.AlterTableStmt):
        autocommit = any(
            command.subtype.name == "AT_DetachPartition"
            and isinstance(command.def_, ast.PartitionCmd)
            and command.def_.concurrent
            for command in node.cmds or ()
        )
    elif isinstance(node, ast.DropStmt):
        if node.removeType.name not in {"OBJECT_INDEX", "OBJECT_TABLE"} or not all(
            isinstance(name, tuple) and _local_name(name, schema) for name in node.objects
        ):
            raise ValueError("DROP is outside the sandbox scope")
        autocommit = bool(node.concurrent)
    elif isinstance(node, ast.ReindexStmt):
        if (
            node.kind.name not in {"REINDEX_OBJECT_INDEX", "REINDEX_OBJECT_TABLE"}
            or not node.relation
        ):
            raise ValueError("REINDEX is outside the sandbox scope")
        if any(param.defname not in {"concurrently", "verbose"} for param in node.params or ()):
            raise ValueError("REINDEX option is outside the sandbox scope")
        autocommit = any(param.defname == "concurrently" for param in node.params or ())
    elif not isinstance(node, _DML + _RELATION_DDL):
        raise ValueError("Statement is outside the sandbox scope")
    _check_node(node, schema)
    return text, autocommit, isinstance(node, _DML)


async def _locks(observer: AsyncConnection, pid: int) -> list[LockObservation]:
    async with observer.cursor(row_factory=class_row(LockObservation)) as cursor:
        await cursor.execute(
            """
            SELECT locktype, mode, granted, relation::bigint AS relation_oid,
                   c.relname AS relation_name,
                   CASE WHEN granted THEN ARRAY[]::integer[]
                        ELSE pg_blocking_pids(pid) END AS blockers
            FROM pg_locks LEFT JOIN pg_class c ON c.oid = relation
            WHERE pid = %s AND (relation IS NOT NULL OR NOT granted)
            ORDER BY locktype, relation, mode, granted
            """,
            (pid,),
        )
        return await cursor.fetchall()


async def _observe(
    conn: AsyncConnection, observer: AsyncConnection, statement: str, result: StatementResult
) -> None:
    pending = asyncio.create_task(conn.execute(sql.SQL(statement), prepare=True))
    seen: dict[tuple[str, str, bool, int | None], LockObservation] = {}
    try:
        while not pending.done():
            await asyncio.wait((pending,), timeout=0.05)
            for lock in await _locks(observer, conn.info.backend_pid):
                seen[(lock.locktype, lock.mode, lock.granted, lock.relation_oid)] = lock
        await pending
    finally:
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
        result.locks = list(seen.values())


async def _begin(conn: AsyncConnection) -> None:
    await conn.execute("BEGIN")
    await conn.execute("SET LOCAL lock_timeout = '2s'")
    await conn.execute("SET LOCAL statement_timeout = '5s'")


async def _execute(dsn: str, schema: str, request: DryRunRequest) -> list[StatementResult]:
    results: list[StatementResult] = []
    async with (
        await AsyncConnection.connect(dsn, autocommit=True, connect_timeout=3) as conn,
        await AsyncConnection.connect(dsn, autocommit=True, connect_timeout=3) as observer,
    ):
        identifier = sql.Identifier(schema)
        await conn.execute("SET lock_timeout = '2s'")
        await conn.execute("SET statement_timeout = '5s'")
        await observer.execute("SET statement_timeout = '5s'")
        await conn.execute(sql.SQL("CREATE SCHEMA {}").format(identifier))
        await conn.execute(sql.SQL("SET search_path TO {}, pg_catalog, pg_temp").format(identifier))
        transaction = False
        stopped = False
        try:
            for item in request.statements:
                if isinstance(item, SqlInput):
                    source, text = item, item.text
                else:
                    source, text = None, item
                if stopped:
                    results.append(StatementResult(text, "skipped", source=source))
                    continue
                try:
                    statement, autocommit, explain = _statement(text, schema)
                except (ValueError, ParseError) as error:
                    results.append(
                        StatementResult(
                            text,
                            "unsupported",
                            error=SqlError(None, str(error), None),
                            source=source,
                        )
                    )
                    stopped = True
                    continue
                result = StatementResult(text, "ok", autocommit, source=source)
                results.append(result)
                if autocommit and transaction:
                    await conn.execute("COMMIT")
                    transaction = False
                elif not autocommit and not transaction:
                    await _begin(conn)
                    transaction = True
                try:
                    if explain:
                        plan = await conn.execute(
                            sql.SQL("EXPLAIN (FORMAT JSON) ") + sql.SQL(statement), prepare=True
                        )
                        row = await plan.fetchone()
                        result.plan = row[0] if row else None
                    await _observe(conn, observer, statement, result)
                except Error as error:
                    if error.sqlstate is None or error.sqlstate.startswith(("08", "57P")):
                        raise
                    position = error.diag.statement_position
                    result.status = "sql_error"
                    result.error = SqlError(
                        error.sqlstate,
                        error.diag.message_primary or str(error),
                        int(position) if position else None,
                    )
                    stopped = True
        finally:
            if transaction and not conn.closed:
                await conn.execute("ROLLBACK")
    return results


async def _cleanup(dsn: str, schema: str) -> None:
    try:
        async with await AsyncConnection.connect(dsn, autocommit=True, connect_timeout=3) as conn:
            await conn.execute("SET lock_timeout = '2s'")
            await conn.execute("SET statement_timeout = '5s'")
            await conn.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema))
            )
    except Error as error:
        raise SandboxInfrastructureError(f"Could not remove schema {schema}") from error


async def dry_run(request: DryRunRequest, *, dsn: str) -> DryRunResult:
    if not dsn:
        raise ValueError("SANDBOX_RUNNER_DSN is required")
    schema = f"audit_{uuid4().hex}"
    try:
        try:
            return DryRunResult(schema, await _execute(dsn, schema, request))
        except Error as error:
            raise SandboxInfrastructureError(f"Execution failed in schema {schema}") from error
    finally:
        cleanup = asyncio.create_task(_cleanup(dsn, schema))
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await cleanup
            raise


if __name__ == "__main__":
    payload = json.load(sys.stdin)
    request = DryRunRequest(
        tuple(
            SqlInput(**item) if isinstance(item, dict) else item for item in payload["statements"]
        )
    )
    print(json.dumps(asdict(asyncio.run(dry_run(request, dsn=Settings().sandbox_runner_dsn)))))
