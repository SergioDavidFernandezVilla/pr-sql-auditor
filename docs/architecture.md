# PR and SQL Migration Auditor Architecture

The local environment includes the health API, the guideline catalog, and the Phase 2 analysis tools. The diagram shows how the auditor orchestrates them.

## Graph and human review

Phase 3 runs the graph stages with LangGraph and `AsyncPostgresSaver`. Each audit retains its `thread_id` from creation through resumption. The approval gate calls `interrupt()` and processes an approval, edit, or rejection when it resumes with `Command(resume=...)`.

```mermaid
flowchart TD
    API["FastAPI receives the pull request diff"] --> PARSE["Extract changes and SQL statements"]
    PARSE --> STATIC["Run static rules"]
    STATIC --> HAS_SQL{"Does the diff contain a SQL migration?"}
    HAS_SQL -->|Yes| DRY["Dry run, EXPLAIN where applicable, and lock analysis"]
    HAS_SQL -->|No| RAG["Retrieve relevant incidents and rules"]
    DRY --> RAG
    RAG --> LLM["LiteLLM classifies risks and proposes diagnoses or patches"]
    LLM --> REVIEW{"Is human review required?"}
    REVIEW -->|No| REPORT["Publish the audit result"]
    REVIEW -->|Yes| PAUSE["LangGraph saves the checkpoint and pauses with interrupt()"]
    PAUSE --> UI["React displays the diff, findings, patch, and traces"]
    UI --> RESUME["FastAPI validates the decision and resumes the same thread_id"]
    RESUME --> DECISION{"Decision"}
    DECISION -->|Approve| ACCEPT["Record the approved patch"]
    DECISION -->|Edit| EDIT["Validate the edited patch"]
    DECISION -->|Reject| REJECT["Record the rejection"]
    ACCEPT --> REPORT
    EDIT --> REPORT
    REJECT --> REPORT
    PAUSE -. Status .-> SSE["Redis distributes SSE updates to the UI"]
    REPORT -. Result .-> SSE
```

- **Primary PostgreSQL.** `app-db` stores LangGraph checkpoints and uses pgvector for hybrid retrieval of rules and incidents. The initialization script enables the `vector` extension when it creates the database.
- **SQL sandbox.** `sandbox-pg` and the sandbox runner share an internal network with no published ports. The runner uses a dedicated role and one `audit_<uuid>` schema per request. Transactional segments apply `SET LOCAL lock_timeout = '2s'` and `SET LOCAL statement_timeout = '5s'`. Supported concurrent DDL runs in autocommit with the same session timeouts. The runner removes the schema after each request.
- **Health checks.** The API checks primary PostgreSQL, Redis, and a dedicated sandbox PostgreSQL probe concurrently. The probe runs on the internal network and responds over a shared Unix socket. The API remains on the application network and returns HTTP 503 when a dependency fails.
- **Redis.** The API uses Redis for caching and live SSE updates. Langfuse uses the same instance for queues. Rate limiting is planned.
- **Langfuse.** The application and worker use dedicated PostgreSQL, ClickHouse, and MinIO. Graph runs and LiteLLM calls send `thread_id`, `run_id`, and `config_profile` to correlate spans.
- **LiteLLM.** Routes calls by profile, records costs, and falls back when appropriate. Diff parsing, syntax rules, and SQL execution are deterministic.

The API publishes changes through Redis after saving the checkpoint. SSE sends the status and checkpoint revision, and the client fetches details with GET. A PostgreSQL advisory lock prevents two processes from resuming the same thread simultaneously. The runner accepts only authenticated requests through the shared Unix socket and retains its isolated network.

## Local environment

Copy `.env.example` to `.env` and populate the required service credentials before running Compose. Run these commands from the repository root with Docker Desktop in Linux container mode and uv available.

```powershell
docker compose --env-file .env config --quiet
docker compose --env-file .env up -d --build --wait --wait-timeout 300
docker compose --env-file .env ps
curl.exe -s http://localhost:8000/health
docker compose --env-file .env exec -T api python -m app.db.seed_guidelines
uv sync --project backend --locked
```

With the default ports, Langfuse is available at `http://localhost:3000`. Primary PostgreSQL, Redis, and the MinIO endpoint also publish ports only on loopback.

`EMBEDDING_MODEL` and `EMBEDDING_DIM` default to `BAAI/bge-small-en-v1.5` and 384. The seed command downloads the ONNX model on first use, generates vectors locally, and records each vector's model. Changing the dimension of an existing table requires a migration. [FastEmbed models](https://qdrant.tech/documentation/embeddings/fastembed/)

### Dry runs and integration tests

The runner accepts JSON on standard input. When a migration alters an existing table, include the table's setup DDL before the migration statements.

```powershell
'{"statements":["CREATE TABLE orders (id integer)","ALTER TABLE orders ADD COLUMN note text"]}' |
  docker compose --env-file .env run --rm -T --build sandbox-runner

docker compose --env-file .env build sandbox-tests app-db-tests observability-tests
docker compose --env-file .env run --rm -T sandbox-tests uv run --locked --no-sync pytest -rs -s tests/integration/test_sql_sandbox.py
docker compose --env-file .env run --rm -T app-db-tests uv run --locked --no-sync pytest -rs -s tests/integration/test_knowledge_rag.py
docker compose --env-file .env run --rm -T observability-tests uv run --locked --no-sync pytest -rs -s tests/integration/test_langfuse_trace.py
```

To test a real trace, configure a Langfuse project and the provider selected by `LLM_FAST_MODEL` and `LLM_STRONG_MODEL` in `.env`. The OpenAI models in the example use `OPENAI_API_KEY`. Langfuse uses `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY`.

### Model and retrieval traces

Each run is correlated by `run_id`, and Langfuse groups runs by `thread_id` as a session. Every observation also records `config_profile`. Classification uses a parent span with one generation per LiteLLM attempt. Rule retrieval uses a retriever observation with a child embedding span for the FastEmbed query.

Observations include input and result summaries, the model, retry attempts, reported tokens, and USD cost when available. Prompts and validated generation output are excluded by default. Optional bounded generation capture is controlled by `LANGFUSE_CAPTURE_IO`. Diffs, raw queries, vectors, credentials, and unfiltered errors are excluded. The instrumentation exports explicit auditor spans to preserve the hierarchy and control their contents. [Langfuse tracing best practices](https://langfuse.com/docs/observability/best-practices)

The project uses the Python SDK v4 for compatibility with self-hosted Langfuse v3. The integration test uses Observations API v2 when available and fetches the trace by ID on the local v3 deployment. Run the authenticated check with the populated local `.env` file.

```powershell
docker compose --env-file .env build observability-tests
docker compose --env-file .env run --rm -T observability-tests uv run --locked --no-sync pytest -rs -s tests/integration/test_langfuse_trace.py
```

### Review interface

With the API running, execute `npm ci` and `npm run dev` in `web/`. Open `http://localhost:5173/`. Vite proxies `/api` to FastAPI on port 8000.

The observability deployment follows the [official Langfuse v3 configuration](https://github.com/langfuse/langfuse/blob/v3.227.1/docker-compose.yml).
