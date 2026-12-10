"""Static findings with evidence limited to the diff."""

import re
from dataclasses import dataclass
from typing import Literal

from pglast import ast, parse_sql
from pglast.parser import ParseError

from app.tools.diff_parser import ParsedDiff, SqlBlock

Severity = Literal["medium", "high"]


@dataclass(frozen=True)
class Finding:
    code: str
    severity: Severity
    path: str
    line: int
    evidence: str


_EXEC = re.compile(r"\b(?:execute|executemany|raw|query)\s*\(", re.I)
_QUERY = re.compile(r"\b(?:execute|query|fetchone|fetchall|find_by_id|get_by_id)\s*\(", re.I)
_INTERPOLATED = re.compile(r"\(\s*f['\"]|\+|\.format\s*\(|\$\{")
_LOOP = re.compile(r"^\s*(?:async\s+)?(?:for|while)\b")
_CONNECT = re.compile(r"\b\w+\s*=\s*(?:await\s+)?[\w.]+\.connect\s*\(")
_SECRET = re.compile(
    r"\b(?:api[_-]?key|password|passwd|client[_-]?secret|access[_-]?token)\s*[:=]"
    r"\s*['\"][^'\"\s]{8,}['\"]",
    re.I,
)


def _sql_codes(stmt: object) -> list[tuple[str, Severity, str]]:
    findings: list[tuple[str, Severity, str]] = []
    if isinstance(stmt, ast.IndexStmt) and not stmt.concurrent:
        findings.append(
            ("PG_INDEX_NOT_CONCURRENTLY", "medium", "CREATE INDEX without CONCURRENTLY")
        )
    if isinstance(stmt, ast.DropStmt) and stmt.removeType.name in {
        "OBJECT_TABLE",
        "OBJECT_SCHEMA",
        "OBJECT_MATVIEW",
        "OBJECT_SEQUENCE",
        "OBJECT_VIEW",
    }:
        findings.append(("PG_DESTRUCTIVE_DROP", "high", "DROP of a persistent object"))
    if isinstance(stmt, ast.AlterTableStmt):
        for command in stmt.cmds or ():
            subtype = command.subtype.name
            definition = command.def_
            if subtype in {"AT_DropColumn", "AT_DropConstraint"}:
                findings.append(("PG_DESTRUCTIVE_DROP", "high", "ALTER TABLE DROP"))
            if subtype == "AT_AlterColumnType":
                findings.append(("PG_ALTER_TYPE_REWRITE", "medium", "ALTER COLUMN TYPE"))
            if subtype == "AT_AddColumn" and isinstance(definition, ast.ColumnDef):
                constraints = {
                    constraint.contype.name for constraint in definition.constraints or ()
                }
                if "CONSTR_NOTNULL" in constraints and not constraints & {
                    "CONSTR_DEFAULT",
                    "CONSTR_IDENTITY",
                    "CONSTR_GENERATED",
                }:
                    findings.append(
                        ("PG_NOT_NULL_NO_DEFAULT", "high", "ADD COLUMN NOT NULL without DEFAULT")
                    )
            if (
                subtype == "AT_AddConstraint"
                and isinstance(definition, ast.Constraint)
                and definition.contype.name == "CONSTR_FOREIGN"
                and not definition.skip_validation
            ):
                findings.append(
                    ("PG_FK_WITHOUT_NOT_VALID", "medium", "FOREIGN KEY without NOT VALID")
                )
    return findings


def _sql_findings(block: SqlBlock) -> list[Finding]:
    try:
        statements = parse_sql(block.sql)
    except ParseError:
        return []
    findings: list[Finding] = []
    for statement in statements:
        start = max(0, statement.stmt_location)
        end = start + statement.stmt_len if statement.stmt_len else len(block.sql)
        first = block.start_line + block.sql.count("\n", 0, start)
        last = block.start_line + block.sql.count("\n", 0, end)
        added = [line for line in block.added_lines if first <= line <= last]
        if not added:
            continue
        for code, severity, evidence in _sql_codes(statement.stmt):
            findings.append(Finding(code, severity, block.path, added[0], evidence))
    return findings


def analyze(diff: ParsedDiff) -> list[Finding]:
    findings: list[Finding] = []
    for file in diff.files:
        for block in file.sql_blocks:
            findings.extend(_sql_findings(block))
        if file.new_path and file.new_path.lower().endswith(".sql"):
            continue
        if not file.new_path:
            continue
        loop_indent: int | None = None
        previous_number = 0
        file_text = "\n".join(line.text for line in file.added_lines)
        closes_connection = bool(re.search(r"\.(?:close|release|aclose)\s*\(", file_text))
        for added in file.added_lines:
            text = added.text[:8192]
            indent = len(text) - len(text.lstrip())
            if added.number != previous_number + 1 or (
                text.strip() and loop_indent is not None and indent <= loop_indent
            ):
                loop_indent = None
            previous_number = added.number
            signals: list[tuple[str, Severity, str]] = []
            if _EXEC.search(text) and _INTERPOLATED.search(text):
                signals.append(("SQL_INJECTION", "high", "Dynamically constructed SQL call"))
            if _SECRET.search(text):
                signals.append(
                    ("HARDCODED_SECRET", "high", "Possible literal credential [redacted]")
                )
            if _CONNECT.search(text) and not closes_connection:
                signals.append(
                    ("CONNECTION_LEAK", "medium", "Connection acquired without visible cleanup")
                )
            if loop_indent is not None and _QUERY.search(text):
                signals.append(("N_PLUS_ONE_QUERY", "medium", "Data access inside a loop"))
            if _LOOP.search(text):
                loop_indent = indent
            findings.extend(
                Finding(code, severity, added.path, added.number, evidence)
                for code, severity, evidence in signals
            )
    return sorted(set(findings), key=lambda finding: (finding.path, finding.line, finding.code))
