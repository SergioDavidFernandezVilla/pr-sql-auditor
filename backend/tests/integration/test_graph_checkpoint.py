import asyncio

import httpx
import pytest
from langgraph.types import Command
from psycopg import AsyncConnection

from app.api.runs import NewRun, graph_config
from app.config import Settings
from app.graph.nodes import trace_context
from app.main import audit_runtime

pytestmark = [pytest.mark.integration, pytest.mark.anyio]
SQL_DIFF = """diff --git a/migrations/001.sql b/migrations/001.sql
new file mode 100644
--- /dev/null
+++ b/migrations/001.sql
@@ -0,0 +1,3 @@
+CREATE TABLE orders (id integer);
+ALTER TABLE orders ADD COLUMN description text;
+SELECT id FROM orders;
"""


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.parametrize(
    ("profile", "decision"),
    [
        ("baseline", {"decision": "approved"}),
        ("cheap_tools", {"decision": "edited", "text": "Manual test review"}),
        ("hybrid_cached", {"decision": "rejected", "reason": "Integration review"}),
    ],
)
@pytest.mark.live_llm
async def test_postgres_checkpoint_survives_new_graph_instance(profile, decision) -> None:
    settings = Settings()
    async with audit_runtime(settings) as first:
        accepted = await first.create(NewRun(diff=SQL_DIFF, config_profile=profile))
        async with asyncio.timeout(90):
            while (view := await first.get(accepted.thread_id)).status == "running":
                await asyncio.sleep(0.05)
        assert view.status == "interrupted" and view.proposal and view.usage
        assert any("AccessExclusiveLock" in step.locks for step in view.sandbox)
        assert any(step.plan_nodes for step in view.sandbox)
        original = await first.graph.aget_state(graph_config(accepted.thread_id))
        assert original.interrupts and original.config["configurable"]["checkpoint_id"]
    # Both pools and graph runtime have closed. Check the checkpoint with a fresh connection.
    async with await AsyncConnection.connect(settings.app_db_dsn) as connection:
        cursor = await connection.execute(
            "SELECT count(*) FROM checkpoints WHERE thread_id = %s", (accepted.thread_id,)
        )
        assert (await cursor.fetchone())[0] > 0
    async with audit_runtime(settings) as second:
        resumed = await second.graph.aget_state(graph_config(accepted.thread_id))
        assert second.graph is not first.graph
        assert (
            resumed.config["configurable"]["checkpoint_id"]
            == (original.config["configurable"]["checkpoint_id"])
        )
        result = await second.graph.ainvoke(
            Command(resume=decision), graph_config(accepted.thread_id), durability="sync"
        )
        assert result["status"] == "completed" and result["decision"] == decision
        assert result["proposal"] == original.values["proposal"]
        assert result["usage"] == original.values["usage"]
        assert result["sandbox"] == original.values["sandbox"]
        expected = {
            "approved": view.proposal.patch,
            "edited": "Manual test review",
            "rejected": None,
        }[decision["decision"]]
        assert result["final_patch"] == expected
        context = trace_context(result)
        trace_id = second.tracing.trace_id(context)
    async with (
        httpx.AsyncClient(
            base_url=settings.langfuse_base_url,
            auth=(settings.langfuse_public_key, settings.langfuse_secret_key),
        ) as client,
        asyncio.timeout(40),
    ):
        while True:
            response = await client.get(f"/api/public/traces/{trace_id}")
            if response.status_code != 404:
                response.raise_for_status()
                trace = response.json()
                generations = [
                    item
                    for item in trace.get("observations", [])
                    if item["name"] == "litellm.completion"
                ]
                if generations:
                    assert trace["sessionId"] == accepted.thread_id
                    assert all(
                        generations[0]["metadata"][key] == value
                        for key, value in context.metadata().items()
                    )
                    break
            await asyncio.sleep(0.5)
    print(
        f"{profile}: interrupted → new instance → {decision['decision']} → completed; "
        f"verified checkpoint and trace {trace_id}"
    )
