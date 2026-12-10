"""Validate the evaluation corpus against the isolated Docker PostgreSQL 16 service."""

import asyncio
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import TypedDict, cast
from uuid import uuid4

DATASET = Path(__file__).with_name("dataset.jsonl")
COUNTS = {"sql_migration": 20, "code_diff": 15, "clean_trap": 15}


class Case(TypedDict):
    id: str
    category: str
    diff: str
    notes: str
    expected_findings: list[str]
    expected_block: bool
    is_clean_trap: bool
    setup_sql: list[str]
    expected_sqlstate: str | None


def read_cases(raw: bytes) -> list[Case]:
    from app.db.seed_guidelines import GUIDELINES

    lines = raw.decode("utf-8").splitlines()
    if len(lines) != sum(COUNTS.values()):
        raise ValueError(f"Expected 50 JSONL records, found {len(lines)}")

    catalog = {code for code, *_ in GUIDELINES}
    cases: list[Case] = []
    ids: set[str] = set()
    diffs: set[str] = set()
    for number, line in enumerate(lines, 1):
        try:
            item = json.loads(line)
        except json.JSONDecodeError as error:
            raise ValueError(f"Line {number}: invalid JSON ({error.msg})") from None
        if not isinstance(item, dict) or item.keys() != Case.__required_keys__:
            raise ValueError(f"Line {number}: fields do not match the dataset schema")
        for field in ("id", "category", "diff", "notes"):
            if not isinstance(item[field], str) or not item[field].strip():
                raise ValueError(f"Line {number}: {field} must be a nonempty string")
        for field in ("expected_block", "is_clean_trap"):
            if not isinstance(item[field], bool):
                raise ValueError(f"Line {number}: {field} must be a boolean")
        for field in ("expected_findings", "setup_sql"):
            if not isinstance(item[field], list) or any(
                not isinstance(value, str) or not value.strip() for value in item[field]
            ):
                raise ValueError(f"Line {number}: {field} must be a list of nonempty strings")

        case = cast(Case, item)
        name, category = case["id"], case["category"]
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name) or name in ids:
            raise ValueError(f"Line {number}: invalid or duplicate ID {name!r}")
        if case["diff"] in diffs or not case["diff"].startswith("diff --git "):
            raise ValueError(f"{name}: invalid or duplicate Git diff")
        codes = case["expected_findings"]
        if len(codes) != len(set(codes)) or set(codes) - catalog:
            raise ValueError(f"{name}: duplicate or unknown finding codes")
        state = case["expected_sqlstate"]
        if state is not None and (
            not isinstance(state, str) or not re.fullmatch(r"[0-9A-Z]{5}", state)
        ):
            raise ValueError(f"{name}: invalid SQLSTATE")
        clean = category == "clean_trap"
        if case["is_clean_trap"] != clean or case["expected_block"] == clean:
            raise ValueError(f"{name}: category, clean-trap flag, and block expectation disagree")
        if clean and (codes or state):
            raise ValueError(f"{name}: clean traps must have no findings or SQL errors")
        ids.add(name)
        diffs.add(case["diff"])
        cases.append(case)

    counts = Counter(case["category"] for case in cases)
    if counts != COUNTS:
        raise ValueError(f"Expected category counts {COUNTS}, found {dict(counts)}")
    print("Dataset: 50 unique records (20 SQL migrations, 15 code diffs, 15 clean traps).")
    print(f"Finding codes validated against {len(catalog)} official catalog entries.")
    return cases


def migration_statements(case: Case) -> tuple[str, ...]:
    from pglast.parser import split

    from app.tools.diff_parser import parse_diff

    files = parse_diff(case["diff"]).files
    if not files or any(not file.added_lines for file in files):
        raise ValueError(f"{case['id']}: diff has no reviewable additions")
    blocks = [block for file in files for block in file.sql_blocks]
    if any(block.partial for block in blocks):
        raise ValueError(f"{case['id']}: incomplete SQL block in diff")
    if any((file.new_path or "").endswith(".sql") and not file.sql_blocks for file in files):
        raise ValueError(f"{case['id']}: SQL file has no executable statements")
    statements = tuple(statement for block in blocks for statement in split(block.sql))
    category = case["category"]
    if (category == "sql_migration" and not statements) or (category == "code_diff" and statements):
        raise ValueError(f"{case['id']}: SQL content disagrees with the category")
    if not statements and (case["setup_sql"] or case["expected_sqlstate"]):
        raise ValueError(f"{case['id']}: SQL metadata requires SQL in the diff")
    return statements


async def wrapped_index_sqlstate(
    dsn: str, setup: list[str], migration: tuple[str, ...]
) -> str | None:
    from psycopg import AsyncConnection, Error, sql

    from app.tools.sql_sandbox import _statement

    # The production runner owns transaction boundaries. Reproduce only this fixture's
    # explicit wrapper so PostgreSQL can reject the concurrent index itself.
    schema = f"audit_{uuid4().hex}"
    index, concurrent, _ = _statement(migration[1], schema)
    prerequisites = [_statement(text, schema) for text in setup]
    if (
        not concurrent
        or not index.upper().startswith("CREATE ")
        or any(autocommit for _, autocommit, _ in prerequisites)
    ):
        raise ValueError("The wrapper requires a concurrent index and transactional prerequisites")
    stage = "setup"
    try:
        async with await AsyncConnection.connect(dsn, autocommit=True, connect_timeout=3) as conn:
            async with conn.transaction(force_rollback=True):
                await conn.execute("SET LOCAL lock_timeout = '2s'")
                await conn.execute("SET LOCAL statement_timeout = '5s'")
                identifier = sql.Identifier(schema)
                await conn.execute(sql.SQL("CREATE SCHEMA {}").format(identifier))
                await conn.execute(
                    sql.SQL("SET LOCAL search_path TO {}, pg_catalog, pg_temp").format(identifier)
                )
                for statement, _, _ in prerequisites:
                    await conn.execute(sql.SQL(statement))
                stage = "index"
                await conn.execute(sql.SQL(index), prepare=True)
                stage = "cleanup"
    except Error as error:
        if stage != "index" or not error.sqlstate:
            raise RuntimeError(f"Wrapped index fixture failed during {stage}") from None
        return error.sqlstate
    return None


async def execute_sql(dsn: str, case: Case, migration: tuple[str, ...]) -> str | None:
    from app.tools.sql_sandbox import DryRunRequest, dry_run

    setup = case["setup_sql"]
    if len(migration) == 3 and migration[0].upper() == "BEGIN" and migration[2].upper() == "COMMIT":
        return await wrapped_index_sqlstate(dsn, setup, migration)

    result = await dry_run(DryRunRequest((*setup, *migration)), dsn=dsn)
    if len(result.statements) != len(setup) + len(migration):
        raise ValueError(f"{case['id']}: incomplete sandbox response")
    for index, statement in enumerate(result.statements):
        if statement.status == "ok":
            continue
        if (
            index == len(result.statements) - 1
            and index >= len(setup)
            and statement.status == "sql_error"
            and statement.error
            and statement.error.sqlstate
        ):
            return statement.error.sqlstate
        raise ValueError(
            f"{case['id']}: unexpected {statement.status} at SQL statement {index + 1}"
        )
    return None


def sandbox_dsn() -> str:
    from psycopg.conninfo import conninfo_to_dict

    dsn = os.environ["SANDBOX_RUNNER_DSN"]
    target = conninfo_to_dict(dsn)
    if (target.get("host"), target.get("dbname"), target.get("user")) != (
        "sandbox-pg",
        "sandbox",
        "sandbox_runner",
    ) or target.get("hostaddr"):
        raise ValueError("Expected the isolated sandbox-pg service and its restricted runner role")
    return dsn


async def validate_postgres(cases: list[Case]) -> None:
    from psycopg import AsyncConnection

    dsn = sandbox_dsn()
    async with await AsyncConnection.connect(dsn, autocommit=True, connect_timeout=3) as conn:
        if conn.info.server_version // 10000 != 16:
            raise ValueError("Dataset validation requires PostgreSQL 16")
        version = conn.info.server_version

        attempted = clean_sql = expected_failures = 0
        errors: list[str] = []
        for case in cases:
            migration = migration_statements(case)
            if not migration:
                continue
            attempted += 1
            try:
                actual = await execute_sql(dsn, case, migration)
            except (ValueError, RuntimeError) as error:
                errors.append(f"{case['id']}: {error}")
                continue
            expected = case["expected_sqlstate"]
            if actual != expected:
                errors.append(
                    f"{case['id']}: expected {expected or 'success'}, got {actual or 'success'}"
                )
            elif case["is_clean_trap"]:
                clean_sql += 1
            elif actual:
                expected_failures += 1
                print(f"{case['id']}: PostgreSQL returned expected SQLSTATE {actual}.")

        cursor = await conn.execute(
            "SELECT count(*) FROM pg_namespace WHERE left(nspname, 6) = 'audit_'"
        )
        row = await cursor.fetchone()
        if row != (0,):
            errors.append(f"Expected 0 residual audit schemas, found {row}")
        if not clean_sql or not expected_failures:
            errors.append("Expected successful SQL clean traps and native PostgreSQL failures")
        if errors:
            raise ValueError("\n".join(errors))
        print(f"PostgreSQL {version // 10000}.{version % 10000}: executed {attempted} SQL cases.")
        print(f"SQL clean traps: {clean_sql} passed, 0 errors.")
        print(f"Expected PostgreSQL failures: {expected_failures} matched exactly.")
        print("Residual audit schemas: 0.")


def main() -> int:
    if sys.argv[1:] == ["--inside-sandbox"]:
        raw = DATASET.read_bytes()
        try:
            asyncio.run(validate_postgres(read_cases(raw)))
        except (KeyError, ValueError, RuntimeError) as error:
            print(f"Dataset validation failed: {error}", file=sys.stderr)
            return 1
        print(f"SHA-256: {hashlib.sha256(raw).hexdigest()}")
        return 0

    if sys.argv[1:]:
        print("Usage: uv run python evals/validate_dataset.py", file=sys.stderr)
        return 2
    root = DATASET.resolve().parent.parent
    project = f"pr-sql-auditor-evals-{uuid4().hex[:12]}"
    compose = ["docker", "compose", "--env-file", ".env.example", "--project-name", project]
    # Compose resolves the whole manifest, including services the validator never starts.
    required = re.findall(r"\$\{([A-Z_]+):\?", (root / "docker-compose.yml").read_text("utf-8"))
    environment = os.environ | {name: secrets.token_hex(32) for name in set(required)}
    try:
        result = subprocess.run(
            compose
            + [
                "run",
                "--rm",
                "-T",
                "--build",
                "--volume",
                f"{DATASET.parent.resolve()}:/srv/backend/evals:ro",
                "sandbox-tests",
                "python",
                "-m",
                "evals.validate_dataset",
                "--inside-sandbox",
            ],
            cwd=root,
            env=environment,
            check=False,
        )
        cleanup = subprocess.run(
            compose + ["down", "--rmi", "local"],
            cwd=root,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        if cleanup.returncode:
            print("Could not remove the temporary Compose project.", file=sys.stderr)
        return result.returncode or cleanup.returncode
    except FileNotFoundError:
        print("Docker Compose is required to validate SQL on sandbox-pg.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
