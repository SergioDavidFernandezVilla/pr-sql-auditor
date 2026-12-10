"""Parse unified diffs with positions in the new file."""

import ast
import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from pglast import parse_sql
from pglast.parser import ParseError

_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_FENCE = re.compile(r"^\s*(`{3,}|~{3,})\s*(sql|postgresql|postgres)\s*$", re.I)


@dataclass(frozen=True)
class AddedLine:
    path: str
    number: int
    text: str


@dataclass(frozen=True)
class SqlBlock:
    path: str
    start_line: int
    end_line: int
    sql: str
    partial: bool
    added_lines: tuple[int, ...] = ()


@dataclass
class FileDiff:
    old_path: str | None
    new_path: str | None
    change: str = "modified"
    added_lines: list[AddedLine] = field(default_factory=list)
    sql_blocks: list[SqlBlock] = field(default_factory=list)


@dataclass(frozen=True)
class ParsedDiff:
    files: list[FileDiff]


def _path(value: str, *, prefix: bool = True) -> str | None:
    value = value.split("\t", 1)[0]
    if value == "/dev/null":
        return None
    if value.startswith('"') and value.endswith('"'):
        try:
            value = bytes(ast.literal_eval(f"b{value}")).decode("utf-8", errors="surrogateescape")
        except (SyntaxError, ValueError):
            value = value[1:-1]
    return value[2:] if prefix and value.startswith(("a/", "b/")) else value


def _header(value: str) -> tuple[str | None, str | None]:
    match = re.match(r'^("(?:\\.|[^"])*") (.+)$', value)
    if match:
        return _path(match[1]), _path(match[2])
    old, separator, new = value.rpartition(" b/")
    if separator:
        return _path(old), _path("b/" + new)
    old, _, new = value.partition(" ")
    return _path(old), _path(new)


def _block(file: FileDiff, lines: list[tuple[int, str, bool]], *, partial: bool = False) -> None:
    added = tuple(number for number, _, is_added in lines if is_added)
    if not lines or not added or not file.new_path:
        return
    sql = "\n".join(text for _, text, _ in lines)
    try:
        if not parse_sql(sql):
            return
    except ParseError:
        partial = True
    file.sql_blocks.append(SqlBlock(file.new_path, lines[0][0], lines[-1][0], sql, partial, added))


def _extract_sql(file: FileDiff, lines: list[tuple[int, str, bool]]) -> None:
    if not file.new_path or not lines:
        return
    if PurePosixPath(file.new_path).suffix.lower() == ".sql":
        _block(file, lines)
        return
    fence = ""
    body: list[tuple[int, str, bool]] = []
    for line in lines:
        text = line[1].strip()
        if fence:
            if len(text) >= len(fence) and set(text) == {fence[0]}:
                _block(file, body)
                fence, body = "", []
            else:
                body.append(line)
        elif opening := _FENCE.match(text):
            fence = opening[1]
    if fence:
        _block(file, body, partial=True)


def parse_diff(text: str) -> ParsedDiff:
    files: list[FileDiff] = []
    current: FileDiff | None = None
    section: list[tuple[int, str, bool]] = []
    pending: list[tuple[int, str, bool]] = []
    old_left = new_left = number = 0

    for line in text.splitlines():
        if current and (old_left or new_left) and line.startswith((" ", "+", "-")):
            prefix, content = line[0], line[1:]
            if prefix != "+":
                old_left = max(0, old_left - 1)
            if prefix != "-":
                if prefix == "+" and current.new_path is not None:
                    current.added_lines.append(AddedLine(current.new_path, number, content))
                pending.append((number, content, prefix == "+"))
                number += 1
                new_left = max(0, new_left - 1)
            continue

        if pending:
            if section and section[-1][0] + 1 != pending[0][0] and current:
                _extract_sql(current, section)
                section = []
            section.extend(pending)
            pending = []

        if line.startswith("diff --git "):
            if current:
                _extract_sql(current, section)
            section = []
            current = FileDiff(*_header(line.removeprefix("diff --git ")))
            files.append(current)
            old_left = new_left = 0
        elif current and (hunk := _HUNK.match(line)):
            old_left, number, new_left = int(hunk[2] or 1), int(hunk[3]), int(hunk[4] or 1)
        elif current and line.startswith("--- "):
            current.old_path = _path(line[4:])
            if current.old_path is None:
                current.change = "added"
        elif current and line.startswith("+++ "):
            current.new_path = _path(line[4:])
            if current.new_path is None:
                current.change = "deleted"
        elif current and line.startswith("rename from "):
            current.old_path = _path(line[12:], prefix=False)
            current.change = "renamed"
        elif current and line.startswith("rename to "):
            current.new_path = _path(line[10:], prefix=False)
        elif current and line.startswith("new file mode "):
            current.change, current.old_path = "added", None
        elif current and line.startswith("deleted file mode "):
            current.change, current.new_path = "deleted", None

    if current:
        if section and pending and section[-1][0] + 1 != pending[0][0]:
            _extract_sql(current, section)
            section = []
        _extract_sql(current, section + pending)
    return ParsedDiff(files)
