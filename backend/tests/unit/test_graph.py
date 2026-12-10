import pytest
from pydantic import TypeAdapter, ValidationError

from app.cache.redis import guideline_key
from app.graph.nodes import finalize, inspect_diff
from app.graph.state import AuditState, Decision


def test_inspect_diff_preserves_statement_order_and_source_lines() -> None:
    result = inspect_diff(
        {
            "diff": "diff --git a/change.sql b/change.sql\nnew file mode 100644\n"
            "--- /dev/null\n+++ b/change.sql\n@@ -0,0 +1,2 @@\n"
            "+CREATE TABLE sample (id integer);\n"
            "+ALTER TABLE sample ADD COLUMN required text NOT NULL;\n"
        }
    )
    assert [item["line"] for item in result["sql"]] == [1, 2]
    assert result["static_findings"][0]["code"] == "PG_NOT_NULL_NO_DEFAULT"


@pytest.mark.parametrize(
    ("decision", "expected"),
    [
        ({"decision": "approved"}, "original"),
        ({"decision": "edited", "text": "revisado"}, "revisado"),
        ({"decision": "rejected"}, None),
    ],
)
def test_finalize_uses_human_decision(decision: dict[str, object], expected: str | None) -> None:
    state: AuditState = {
        "decision": decision,
        "proposal": {"summary": "Review", "patch": "original", "findings": []},
    }
    assert finalize(state) == {"status": "completed", "final_patch": expected}


def test_decision_and_cache_contracts() -> None:
    with pytest.raises(ValidationError):
        TypeAdapter(Decision).validate_python({"decision": "edited", "text": " "})
    assert guideline_key("profile:model:rules-v1:query") != guideline_key(
        "profile:model:rules-v2:query"
    )
    assert "query" not in guideline_key("query")
