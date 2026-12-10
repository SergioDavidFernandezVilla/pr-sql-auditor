import asyncio
import json
import os

import httpx
import pytest

pytestmark = [pytest.mark.integration, pytest.mark.anyio]
SQL_DIFF = """diff --git a/migrations/live.sql b/migrations/live.sql
new file mode 100644
--- /dev/null
+++ b/migrations/live.sql
@@ -0,0 +1,3 @@
+CREATE TABLE example (id integer);
+CREATE INDEX CONCURRENTLY example_idx ON example(id);
+ALTER TABLE example ADD COLUMN note text;
"""


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _wait_status(
    client: httpx.AsyncClient, path: str, status: str, after: str | None = None
) -> str:
    headers = {"Last-Event-ID": after} if after else None
    async with asyncio.timeout(90), client.stream("GET", path, headers=headers) as stream:
        assert stream.status_code == 200
        assert stream.headers["content-type"].startswith("text/event-stream")
        async for line in stream.aiter_lines():
            if line.startswith("data: "):
                event = json.loads(line[6:])
                assert set(event) == {"thread_id", "run_id", "config_profile", "status", "revision"}
                assert event["status"] != "failed"
                if event["status"] == status:
                    return event["revision"]
    raise AssertionError(f"SSE did not publish {status}")


@pytest.mark.live_llm
async def test_http_post_sse_reconnect_and_human_decision() -> None:
    async with httpx.AsyncClient(base_url=os.environ["AUDIT_TEST_API_URL"], timeout=95) as client:
        missing = await client.get("/api/runs/11111111-1111-4111-8111-111111111111")
        assert missing.status_code == 404
        invalid = await client.post("/api/runs", json={"diff": "missing diff"})
        assert invalid.status_code == 400
        response = await client.post(
            "/api/runs", json={"diff": SQL_DIFF, "config_profile": "cheap_tools"}
        )
        assert response.status_code == 202
        created = response.json()
        path, events = f"/api/runs/{created['thread_id']}", created["events_url"]
        interrupted = await _wait_status(client, events, "interrupted")
        review = (await client.get(path)).json()
        assert review["status"] == "interrupted" and review["proposal"]
        assert any(step["autocommit"] and step["status"] == "ok" for step in review["sandbox"])
        decision = await client.post(f"{path}/decision", json={"decision": "approved"})
        assert decision.status_code == 200
        completed = await _wait_status(client, events, "completed", after=interrupted)
        assert completed != interrupted
        assert (await client.get(path)).json()["status"] == "completed"
        assert (
            await client.post(f"{path}/decision", json={"decision": "approved"})
        ).status_code == 409
        print("HTTP 202 → SSE interrupted → Command(resume=...) → SSE completed → HTTP 409")
