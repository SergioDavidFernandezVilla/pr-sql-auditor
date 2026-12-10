import pytest

from app.tools.diff_parser import parse_diff
from app.tools.static_rules import analyze


def _new_file(path: str, body: str) -> str:
    lines = body.splitlines()
    return "\n".join(
        (
            f"diff --git a/{path} b/{path}",
            "--- /dev/null",
            f"+++ b/{path}",
            f"@@ -0,0 +1,{len(lines)} @@",
            *(f"+{line}" for line in lines),
        )
    )


def test_diff_handles_rename_deleted_file_and_separate_hunks() -> None:
    diff = parse_diff(
        """diff --git a/old name.sql b/new name.sql
rename from old name.sql
rename to new name.sql
--- a/old name.sql
+++ b/new name.sql
@@ -1,1 +1,2 @@
 CREATE TABLE demo (id int);
+ALTER TABLE demo ADD COLUMN name text;
@@ -20 +21 @@
-SELECT id FROM demo;
+SELECT name FROM demo;
diff --git a/dead.py b/dead.py
deleted file mode 100644
--- a/dead.py
+++ /dev/null
@@ -1 +0,0 @@
-pass"""
    )
    renamed, deleted = diff.files
    assert (renamed.old_path, renamed.new_path, renamed.change) == (
        "old name.sql",
        "new name.sql",
        "renamed",
    )
    assert [line.number for line in renamed.added_lines] == [2, 21]
    assert [(block.start_line, block.end_line) for block in renamed.sql_blocks] == [
        (1, 2),
        (21, 21),
    ]
    assert deleted.change == "deleted" and deleted.new_path is None and not deleted.added_lines


def test_diff_extracts_complete_and_open_fenced_sql() -> None:
    diff = parse_diff(_new_file("notes.md", "~~~sql\nSELECT 1;\n~~~\n~~~sql\nSELECT 2;"))
    assert [(block.sql, block.partial) for block in diff.files[0].sql_blocks] == [
        ("SELECT 1;", False),
        ("SELECT 2;", True),
    ]


@pytest.mark.parametrize(
    ("risky", "clean", "code"),
    [
        (
            "ALTER TABLE t ADD COLUMN x int NOT NULL;",
            "ALTER TABLE t ADD COLUMN x int DEFAULT 0 NOT NULL;",
            "PG_NOT_NULL_NO_DEFAULT",
        ),
        (
            "CREATE INDEX x ON t (id);",
            "CREATE INDEX CONCURRENTLY x ON t (id);",
            "PG_INDEX_NOT_CONCURRENTLY",
        ),
        ("ALTER TABLE t DROP COLUMN x;", "ALTER TABLE t ADD COLUMN x int;", "PG_DESTRUCTIVE_DROP"),
        (
            "ALTER TABLE t ALTER COLUMN x TYPE text;",
            "ALTER TABLE t ALTER COLUMN x SET DEFAULT 1;",
            "PG_ALTER_TYPE_REWRITE",
        ),
        (
            "ALTER TABLE t ADD FOREIGN KEY (user_id) REFERENCES users(id);",
            "ALTER TABLE t ADD FOREIGN KEY (user_id) REFERENCES users(id) NOT VALID;",
            "PG_FK_WITHOUT_NOT_VALID",
        ),
    ],
)
def test_postgres_rules(risky: str, clean: str, code: str) -> None:
    assert code in {item.code for item in analyze(parse_diff(_new_file("test.sql", risky)))}
    assert code not in {item.code for item in analyze(parse_diff(_new_file("test.sql", clean)))}


@pytest.mark.parametrize(
    ("risky", "clean", "code"),
    [
        ('db.execute(f"SELECT {name}")', 'db.execute("SELECT %s", (name,))', "SQL_INJECTION"),
        (
            "for record in records:\n    db.query(record)",
            "db.query_many(records)",
            "N_PLUS_ONE_QUERY",
        ),
        ("conn = pool.connect()", "conn = pool.connect()\nconn.close()", "CONNECTION_LEAK"),
        (
            "api_key = 'example-local-token'",
            "api_key = os.environ['APP_TOKEN']",
            "HARDCODED_SECRET",
        ),
    ],
)
def test_backend_rules(risky: str, clean: str, code: str) -> None:
    findings = analyze(parse_diff(_new_file("example.py", risky)))
    assert code in {item.code for item in findings}
    assert all("example-local-token" not in item.evidence for item in findings)
    assert code not in {item.code for item in analyze(parse_diff(_new_file("example.py", clean)))}
