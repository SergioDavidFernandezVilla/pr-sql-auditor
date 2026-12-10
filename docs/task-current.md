# PR and SQL Migration Auditor Work Plan

**Last completed and approved phases:** 2, 3, 4A, and 4B.
**Active approved phase:** 5 — GitHub Actions and engineering README.
**Frozen dataset SHA-256:** `e1f0558ae7986301667ea5ab57f02475d9b1fb24400630f211bcdd4e233975c7`.

**Authorized Phase 2 extension:** Install the official Langfuse skill, apply its instrumentation practices to the router and rule retrieval, and verify a trace against the local deployment.

At the end of each phase, record the commands, actual output, and any outstanding checks. Obtain human approval before starting the next phase.

| Phase | Scope | Acceptance checks |
| --- | --- | --- |
| 1. Infrastructure and project structure | Create `docker-compose.yml` and `.env.example`. Configure PostgreSQL 16 with pgvector, isolated PostgreSQL 16 for migrations, Redis 7, and self-hosted Langfuse with its supporting services. Set up Python 3.12+, uv, Ruff, pytest, and mypy. Document the planned graph and HITL flow in Mermaid. | Validate Compose, start the services, and verify health, pgvector, and sandbox isolation from the primary database. Verify the backend installation and tools with uv. |
| 2. Deterministic analysis and data | Implement deterministic tools, isolated dry runs, hybrid retrieval, the LiteLLM router, and the tracing client. | Run Ruff, mypy, and pytest. Verify the sandbox in real PostgreSQL, retrieval in pgvector, and a trace in Langfuse. |
| 3. Graph, API, and human review | Implement LangGraph with PostgreSQL checkpoints, HITL review, FastAPI/SSE, hybrid-profile caching, and the React/Vite/TypeScript interface. Integrate the Phase 2 tools, router, and traces. | Verify interruption, restart, and resume against real PostgreSQL, along with the HTTP/SSE flow and UI. |
| 4A. Dataset and validator | Author and validate 50 labeled cases. Apply the repository language policy. | Verify dataset structure, classifications, exact PostgreSQL outcomes, and cleanup. Record the candidate SHA-256 and request review. |
| 4B. Evaluation runner and benchmarks | Compare three profiles on the frozen dataset and measure paired warm Redis re-audits. Preserve raw JSON and a generated Markdown comparison. | Pass the five-case smoke, verify distinct effective models, execute the full 50-case benchmark and 10 paired warm cases, and check PostgreSQL cleanup. |
| 5. CI and engineering README | Add GitHub Actions, measured benchmark documentation, and trace case studies. | Verify local checks, audit the publication, and confirm the PR checks on GitHub. |

## Requirements across phases

- Keep diff parsing, syntax checks, and dry runs deterministic. Use the LLM for contextual risks, comparison with retrieved rules, and structured diagnoses or patches.
- Run migrations in the sandbox with `SET LOCAL lock_timeout = '2s'`, `SET LOCAL statement_timeout = '5s'`, and mandatory rollback for transactional segments. Use real PostgreSQL in integration tests and evaluations. Preserve the versioned dataset when evaluating changes.
- Propagate `thread_id`, `run_id`, and `config_profile` to Langfuse for every graph execution and LiteLLM call.

## Approved Phase 1 completion scope

- Publish `GET /health` with concurrent checks of primary PostgreSQL, sandbox PostgreSQL, and Redis. Verify with `curl` from the host and preserve sandbox network isolation.
- Create `public.guidelines` with `embedding vector(N)` controlled by `EMBEDDING_DIM`. Seed 15 rules idempotently and verify the result after two runs.
- Add and run at least two unit tests with `uv run pytest`. Document Phase 2 contracts and checks here.

## Approved Phase 2 plan

### Files and contracts

| File | Contract and behavior |
| --- | --- |
| `backend/app/tools/diff_parser.py` | `parse_diff(text: str) -> ParsedDiff` preserves file order, old and new paths, change type, and added lines with new-file positions. Extract SQL blocks from `.sql` migrations and explicit SQL fences. Preserve source ranges and mark blocks cut by a hunk as partial. Cover renames, deletions, multiple hunks, and paths with spaces. |
| `backend/app/tools/sql_sandbox.py` | `async dry_run(request: DryRunRequest, *, dsn: str) -> DryRunResult` accepts complete statements with optional path and line metadata. Controlled setup SQL precedes the migration. Return per-statement results, JSON plans, lock observations, and native SQLSTATE, message, and position when PostgreSQL provides them. Distinguish success, SQL errors, unsupported statements, and infrastructure failures. |
| `backend/app/tools/static_rules.py` | `analyze(diff: ParsedDiff) -> list[Finding]` returns stable codes, severity, path, line, and minimal evidence with sensitive values removed. Use a SQL AST for migration rules and bounded detectors for added code. Sort by path, line, and code. |
| `backend/app/llm/router.py` | `async complete(request: CompletionRequest, context: TraceContext, tier: Literal["fast", "strong"]) -> CompletionResult` and `async embed(texts: list[str], context: TraceContext) -> EmbeddingResult`. Configure LiteLLM, `LLM_FAST_MODEL`, `LLM_STRONG_MODEL`, `EMBEDDING_MODEL`, and `EMBEDDING_DIM`. Use the other configured tier after transient failures or model unavailability, with one fallback and bounded deadlines. Record the actual model, attempts, reported input and output tokens, and provider or LiteLLM cost. Preserve unknown cost as missing. Verify embedding counts and dimensions. |
| `backend/app/tools/knowledge_rag.py` | Async `KnowledgeRag.search(query: str, limit: int = 5, *, category: str | None = None)` returns `list[GuidelineMatch]`. Query `public.guidelines` with parameters. Combine title and body matching with pgvector cosine similarity and break ties by code. Include rows with pending embeddings in text results. Record each vector's model and compare vectors from the same model. |
| `backend/app/observability/langfuse_client.py` | Define `TraceContext(thread_id, run_id, config_profile)` and a span manager that propagates the metadata and uses the thread as the session. Keep the same context across LiteLLM attempts. Record the outcome, model, usage, and cost when available. Exclude credentials and sensitive payloads. |
| `backend/app/db/postgres.py`, `backend/app/config.py`, `.env.example`, `backend/pyproject.toml`, and `backend/uv.lock` | Add an async pool for the primary database, typed settings, and dependencies for the PostgreSQL AST, Psycopg pool, LiteLLM, and Langfuse. Match the provider dimension to the column. A dimension change requires a schema migration and regenerated embeddings. |
| `docker-compose.yml` and `backend/Dockerfile` | Run the SQL runner with a restricted role and access only to the internal sandbox network. Add integration targets on the appropriate networks with explicit connection configuration. |

### Static finding codes

| Code | Evidence |
| --- | --- |
| `PG_NOT_NULL_NO_DEFAULT` | A new `NOT NULL` column without a default. |
| `PG_INDEX_NOT_CONCURRENTLY` | An index on an existing table built without `CONCURRENTLY`. |
| `PG_DESTRUCTIVE_DROP` | A dropped object or column with potential data impact. |
| `PG_ALTER_TYPE_REWRITE` | A type change with evidence of a possible rewrite. |
| `PG_FK_WITHOUT_NOT_VALID` | A foreign key added to an existing table with immediate validation. |
| `SQL_INJECTION` | Input concatenated or interpolated into an executed SQL statement. |
| `N_PLUS_ONE_QUERY` | Repeated data access in a loop over results. |
| `CONNECTION_LEAK` | A connection acquired without visible cleanup on the paths under review. |
| `HARDCODED_SECRET` | A credential-like literal in added code, with evidence redacted. |

The full official catalog is defined by `GUIDELINES` in `backend/app/db/seed_guidelines.py`.

### SQL sandbox lifecycle

1. Generate `audit_<uuid>` internally and compose it as an identifier. Create a private schema on `sandbox-pg` using a restricted role. Constrain audit objects to that schema and validate permitted statements and references before executing them. Set the local lock and statement timeouts in every transactional segment.
2. Capture `EXPLAIN (FORMAT JSON)` without `ANALYZE` for compatible statements. Run supported transactional DDL in a transaction. For supported DDL that requires autocommit, commit prerequisites only inside the ephemeral schema and apply the same session timeouts. Observe transactional locks before commit or rollback.
3. Observe `pg_locks` from a separate connection by PID. Capture lock type, mode, whether it was granted or waiting, and blockers when available. Preserve SQLSTATE on failure so lock and statement timeouts can be distinguished.
4. Roll back any open segment and run `DROP SCHEMA IF EXISTS ... CASCADE` in `finally` for the generated schema. Cleanup also covers objects committed for autocommit statements. Report failed cleanup as an infrastructure error.

The default local provider is FastEmbed on CPU using `BAAI/bge-small-en-v1.5` and `EMBEDDING_DIM=384`. Seed all 15 rules with real vectors. The trace test uses a real LiteLLM provider and reports missing configuration variables.

### Acceptance checks

- From `backend`, run `uv run --locked ruff check .`, `uv run --locked ruff format --check .`, `uv run --locked mypy`, and `uv run --locked pytest tests/unit`. Cover all nine static finding codes with positive and negative cases, and test fallback, missing costs, and vector dimensions.
- Run `test_sql_sandbox.py` in `sandbox-tests` against real PostgreSQL in Docker. Verify JSON plans, lock measurement from a second session, coordinated lock contention, statement timeout, SQLSTATE, DDL rollback, and schema cleanup on success, failure, and cancellation. Verify isolation between runs.
- Run `test_knowledge_rag.py` in `app-db-tests` against primary PostgreSQL in Docker. Verify ranking, filtering, tie-breaking, rows with pending embeddings, and real provider generation.
- Run `test_langfuse_trace.py` in `observability-tests`, emit and flush a trace, and fetch it through the API within a bounded deadline. Verify the three correlation fields and reported usage. Use a configured test project and provider.
- Record commands and actual output and request review after verifying the sandbox and tracing.

## Historical verification

### Phase 1 — Docker Compose and services

- `docker compose --env-file .env.example config --quiet` exited with code 0.
- `docker compose --env-file .env.example up -d --wait --wait-timeout 300` exited with code 0 after the HTTP probes switched to container hostnames. The worker waits for the Langfuse web service to become healthy so migrations finish before jobs begin.
- `docker compose --env-file .env.example ps` showed `running / healthy` for `app-db`, `sandbox-pg`, `redis`, `langfuse`, `langfuse-worker`, `langfuse-db`, `clickhouse`, and `minio`.
- `GET /api/public/health` returned `{"status":"OK","version":"3.227.1"}`. `redis-cli ping` returned `PONG`.

### Phase 1 — PostgreSQL and network isolation

- `psql` on `app-db` reported `server_version = 16.14`, `vector = 0.8.2`, and `l2_distance = 0` for identical vectors.
- `psql` on `sandbox-pg` reported `server_version = 16.16`, `lock_timeout = 2s`, `statement_timeout = 5s`, and `rolled_back = t` after rolling back temp-table creation.
- `docker network inspect` reported `Internal = true` for the sandbox network. The container reported `{"5432/tcp":null}` for published ports.
- `pg_isready` from `sandbox-pg` reported `accepting connections` for local PostgreSQL and `no response` with status 2 for `app-db:5432`, the primary database's internal address, and `host.docker.internal:55432`.

### Phase 1 — Backend tooling

- `uv sync --project backend --locked --python 3.12` verified the lockfile and 13 installed packages under CPython 3.12.16.
- `uv run --locked ruff check .` reported `All checks passed!`. The format check reported `1 file already formatted`.
- `uv run --locked mypy` reported `Success: no issues found in 1 source file`. The tooling check reported `pytest 9.2.0`.

### Phase 1 completion — GET /health

`docker compose --env-file .env.example config --quiet` and `docker compose up -d --build --wait` exited with code 0. `curl -s http://localhost:8000/health` returned HTTP 200 with the following body.

```json
{"status":"ok","checks":{"app-db":"ok","sandbox-pg":"ok","redis":"ok"}}
```

`docker inspect` confirmed that `api` and `app-db` are only on `pr-sql-auditor_app`, and `sandbox-health` and `sandbox-pg` are only on `pr-sql-auditor_sandbox`. The API reaches the sandbox probe over a Unix socket.

### Phase 1 completion — Guideline catalog

Two consecutive runs of `docker compose --env-file .env.example exec -T api python -m app.db.seed_guidelines` returned:

```text
guidelines: COUNT(*)=15; embedding=vector(384)
guidelines: COUNT(*)=15; embedding=vector(384)
```

`psql` confirmed `COUNT(*) = 15`, `COUNT(DISTINCT code) = 15`, `COUNT(embedding) = 0`, and the type `vector(384)`. The guidelines were available to text search, with the embedding provider scheduled for Phase 2.

### Phase 1 completion — Unit tests

`uv run pytest` executed both tests in `backend/tests/unit/test_health.py` for concurrent dependency probes and HTTP 503 on partial failure without exposing connection details.

```text
tests\unit\test_health.py ..                                             [100%]
============================== 2 passed in 0.63s ==============================
All checks passed!
7 files already formatted
Success: no issues found in 6 source files
```

### Phase 2 — Ruff, mypy, and unit tests

From the root, `uv run --project backend --locked ruff check backend` and `uv run --project backend --locked pytest backend/tests/unit` ran. From `backend`, `uv run --locked mypy` ran.

```text
All checks passed!
============================= 15 passed in 6.37s ==============================
Success: no issues found in 15 source files
```

### Phase 2 — Real PostgreSQL integration

`docker compose --env-file .env.example config --quiet` and `docker compose --env-file .env.example up -d --build --wait --wait-timeout 180` exited with code 0. Integration ran by service to keep the sandbox runner on its internal network.

`docker compose --env-file .env.example run --rm -T sandbox-tests uv run --locked --no-sync pytest -rs -s tests/integration/test_sql_sandbox.py` returned:

```text
native error=42P01, schema_removed=True
ALTER TABLE granted locks=['AccessExclusiveLock', 'ShareLock'], schema_removed=True
CREATE/REINDEX/DROP INDEX CONCURRENTLY=ok, EXPLAIN=Seq Scan, schema_removed=True
DETACH PARTITION CONCURRENTLY=ok, schema_removed=True
statement_timeout=57014, schema_removed=True
cancelled_after_autocommit=True, schema_removed=True
lock_timeout=55P03, waiting_lock=True, blocker_pid=True
============================== 8 passed in 8.01s ==============================
```

### Phase 2 — Embeddings and pgvector retrieval

`docker compose --env-file .env.example exec -T api python -m app.db.seed_guidelines` returned `guidelines: COUNT(*)=15; embedded=15; embedding=vector(384)`. The count of non-null embeddings in `app-db` was 15, using dimension 384 and model `BAAI/bge-small-en-v1.5`.

`docker compose --env-file .env.example run --rm -T app-db-tests uv run --locked --no-sync pytest -rs -s tests/integration/test_knowledge_rag.py` returned:

```text
pgvector match=SQL_INJECTION, cosine_similarity=0.773212
============================== 1 passed in 1.76s ===============================
```

### Phase 2 — Langfuse and LiteLLM

`docker compose --env-file .env.example run --rm -T observability-tests uv run --locked --no-sync pytest -rs -s tests/integration/test_langfuse_trace.py` used example values and reported Langfuse health `{'status': 'OK', 'version': '3.227.1'}` and `1 passed, 1 skipped in 7.87s`. The skip at line 52 reported missing `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, and `OPENAI_API_KEY`.

### Phase 2 extension — Langfuse skill and instrumentation

The official skill was installed and its instrumentation guidance applied. The lockfile moved to Python SDK `4.18.0` for compatibility with local server `3.227.1`. Verification tries Observations API v2 and falls back to fetching the trace by ID when v2 returns 404.

Ruff and mypy passed. `uv run pytest backend/tests/unit` returned `15 passed`. The configured-provider test reported Langfuse health `{'status': 'OK', 'version': '3.227.1'}` and `2 passed, 1 skipped, 13 warnings in 11.08s`. The skip at line 176 followed HTTP 402 from DeepSeek.

- The retrieval trace confirmed pgvector retrieval and local embedding generation in the chain, retriever, and embedding hierarchy.
- The LiteLLM error trace confirmed the generation observation, the three correlation fields, and exclusion of the prompt and raw provider error. Successful usage and cost were pending at this point.

### Phase 2 completion attempt — Controlled capture and authenticated tests

- `LANGFUSE_CAPTURE_IO` in `backend/app/config.py` defaults to false and was enabled locally for verification. Only generation observations capture prompts and validated content, up to 500 characters, with configured keys, credential patterns, tokens, and numeric vectors redacted. Failed requests record the exception type and available HTTP status. Embedding observations record counts and dimensions.
- `uv run --project backend --locked ruff check backend` returned `All checks passed!`. Ruff reported `21 files already formatted`. Backend mypy reported `Success: no issues found in 15 source files`. Unit tests with `-q --tb=short` returned `16 passed in 6.66s`.
- The rebuilt `observability-tests` container ran `uv run --locked --no-sync pytest -rs -s tests/integration/test_langfuse_trace.py`. Langfuse health and retrieval trace [redacted] were verified. The run returned `1 failed, 2 passed, 13 warnings in 10.90s` with zero skips. `deepseek/deepseek-chat` returned `HTTP 402 Insufficient Balance`. Successful tokens, cost, and generation tracing were pending.
- After strengthening key redaction, local checks returned `16 passed in 6.36s`, `All checks passed!`, and `Success: no issues found in 15 source files`. The paid call was deferred until provider balance was restored. Subsequent provider tests used `--tb=no` because verbose exception tracebacks can include provider request headers.

### Phase 2 completion — Updated provider configuration

A fresh test container used the updated local configuration and ran with `--tb=no`. The run returned `3 passed, 13 warnings in 11.01s` with zero failures or skips. The successful Langfuse trace reported model `deepseek-flash`, `tokens_in=81`, `tokens_out=7`, and `cost_usd=3.2699999999999995e-05`.

## Approved Phase 3 plan

This phase covers the graph, API, and review UI.

### Files and contracts

| File | Contract |
| --- | --- |
| `backend/app/graph/state.py` | Typed `AuditState` with `thread_id`, `run_id`, `config_profile` (`baseline`, `cheap_tools`, `hybrid_cached`), diff, extracted SQL, static and contextual findings, retrieved rules, sandbox results, usage and cost, proposal, decision, and status. Checkpoints exclude keys, vectors, and DSNs. Pydantic decision types require edited text for `edited` and allow an optional reason for `rejected`. |
| `backend/app/graph/nodes.py` | Deterministic parsing, SQL, and rules, plus rule retrieval, structured LiteLLM classification, and proposal composition. The human approval gate calls `interrupt()` with the proposal, findings, and sandbox summary, then validates the decision on resume. Approval retains the proposal, editing retains the reviewed text, and rejection ends without applying the proposal. Propagate `TraceContext(thread_id, run_id, config_profile)` to every call and span. The API reaches the isolated runner over a bounded, authenticated channel. |
| `backend/app/graph/builder.py` | Compile LangGraph with `AsyncPostgresSaver` in `app-db` and `thread_id` in `configurable`. Run `checkpointer.setup()` idempotently at startup and close connections at shutdown. `baseline` uses the strong model and uncached retrieval. `cheap_tools` prioritizes deterministic tools and the fast model. `hybrid_cached` uses Redis with a versioned query/profile/model/rules key and bounded TTL. All profiles share the gate and output contracts. The cache excludes credentials and raw vectors. |
| `backend/app/api/runs.py`, `backend/app/main.py`, `backend/app/config.py` | `POST /api/runs` validates input and returns HTTP 202 with IDs and the events URL. `GET /api/runs/{thread_id}` exposes checkpoint state, proposal, findings, and a redacted sandbox summary, or 404. The events endpoint streams Redis-backed SSE with ID, event, data, heartbeat, disconnect handling, and snapshot recovery. The checkpoint is the source of truth. The decision endpoint accepts only the three documented decisions, responds with 409 to duplicates, and uses `Command(resume=...)` to resume the same thread. Preserve typed 400/404/409/422 errors and manage pools, graph, and Redis in the application lifespan. |
| `backend/app/cache/redis.py`, `backend/pyproject.toml`, `backend/uv.lock`, `docker-compose.yml` | Add async Redis caching with TTL and publication and subscription by thread, LangGraph and the PostgreSQL checkpointer, and a bounded, authenticated API-to-runner channel that preserves network isolation. |
| `web/package.json`, `web/index.html`, `web/tsconfig.json`, `web/vite.config.ts`, `web/src/main.tsx`, `web/src/App.tsx`, `web/src/api.ts`, `web/src/styles.css` | Build the React form for diff and profile selection, call `POST /api/runs`, and use `EventSource` plus GET for progress and reconnection. Display findings, proposal, sandbox errors, plans, and locks. Show review actions only when interrupted. Display errors and submission state, prevent duplicate submissions, and close SSE on unmount. Proxy `/api` to FastAPI and align types with Pydantic. |
| `backend/tests/unit/test_graph.py`, `backend/tests/unit/test_runs_api.py`, `backend/tests/integration/test_graph_checkpoint.py`, `backend/tests/integration/test_runs_e2e.py`, `web/src/App.test.tsx` | Cover state transitions, profiles, TTL, cache invalidation, redaction, validation, HTTP conflicts, and UI decisions after SSE. Integration uses real PostgreSQL, Redis, Langfuse, and configured LiteLLM. |

### Acceptance checks

1. Start Compose with `docker compose --env-file .env up -d --build --wait`. Verify health of `app-db`, Redis, and the sandbox, keeping the runner off the primary database network. Run locked Ruff check and format validation, mypy, and backend unit tests. From `web/`, run `npm ci`, `npm run build`, and `npm test`.
2. In `test_graph_checkpoint.py`, submit a real SQL diff, verify tool output and the interrupted checkpoint, and close all initial graph instances and connections. Create a fresh checkpointer and graph, load the same thread, resume with `Command(resume={"decision":"approved"})`, and verify completion and all three trace fields in Langfuse. Cover all three decisions and profiles and check that work before interruption runs only once.
3. In `test_runs_e2e.py`, verify POST, SSE, GET of the interrupted state, decision, completion SSE and GET, SSE reconnection, and HTTP 404 and 409. Use the real sandbox with rollback and preserve network isolation.
4. Record the actual commands and results and wait for Phase 4 approval.

### Phase 3 verification — Backend

Locked Ruff check and format validation, `pytest -q --tb=no backend/tests/unit`, and mypy returned:

```text
All checks passed!
31 files already formatted
22 passed in 6.28s
Success: no issues found in 21 source files
```

### Phase 3 verification — Checkpoint restart and HTTP/SSE

Compose started with `--env-file .env.example --env-file .env up -d --build --wait`. The `graph-tests` container ran `uv run --locked --no-sync pytest -q -s --tb=no --disable-warnings -rfs tests/integration/test_graph_checkpoint.py tests/integration/test_runs_e2e.py`.

| Profile | Verified transition | Trace ID |
| --- | --- | --- |
| `baseline` | Interrupted, new instance, approved, completed | [redacted] |
| `cheap_tools` | Interrupted, new instance, edited, completed | [redacted] |
| `hybrid_cached` | Interrupted, new instance, rejected, completed | [redacted] |

The HTTP flow returned 202, streamed the interruption, resumed using `Command(resume=...)`, streamed completion, and returned 409 on a duplicate decision. Pytest returned `4 passed, 13 warnings in 34.69s`. Each trace contained exactly one LiteLLM call and one sandbox execution. After recreating the API, the four audits were complete and the list matched the checkpoint details. Docker reported `sandbox internal=true`. PostgreSQL reported `remaining_audit_schemas = 0`.

### Phase 3 verification — Review interface

`npm ci --no-audit --no-fund`, `npm run lint`, `npm run build`, and `npm test` exited with code 0. Vite transformed 31 modules. Vitest reported `3 passed` for approving, editing, and rejecting after an SSE update. The form was inspected at 1440 × 900 and 390 × 844.

## Phase 4 plan

Phases 2, 3, and 4A received human approval. Phase 4B is authorized from `origin/main` at `2e06532`. The approved dataset is pinned in `evals/dataset.sha256`.

### Phase 4A — Dataset and validator

- Translate repository documentation and review UI copy into English and add the mandatory language policy to AGENTS.md.
- Add `evals/dataset.jsonl` with 20 SQL migrations, 15 code diffs, and 15 clean traps. Each record contains an ID, category, unified Git diff, English notes, finding codes, block expectation, and clean-trap flag. SQL records also carry prerequisite SQL and an optional expected SQLSTATE.
- Derive allowable codes from `app.db.seed_guidelines.GUIDELINES`. Represent PostgreSQL failures with SQLSTATE and cases with uncatalogued risks with the separate block expectation and notes. Keep those cases distinct from clean traps.
- Add `evals/validate_dataset.py` to validate the JSONL contract, unique cases and IDs, category counts, and finding codes. Run SQL from the diffs with their prerequisites on Docker-hosted PostgreSQL 16. Reuse the sandbox runner for regular operation. Verify explicitly wrapped concurrent DDL in a rollback-only transaction so PostgreSQL can report the native SQLSTATE. Check schema cleanup and print the SHA-256 of the input bytes.
- Run Ruff, mypy, existing backend and web tests, and the validator. Record actual output and present one example per category. Wait for approval before freezing the dataset or implementing Phase 4B.

### Phase 4B — Evaluation runner, metrics, and benchmarks

- Verify the frozen dataset before starting the runner or accessing services. Leave the approved JSONL bytes unchanged and preserve LF across platforms.
- Run a LangGraph evaluation workflow using the existing model router, static rules, SQL sandbox, and pgvector retrieval. Stop at the risk route and record whether the recommendation would trigger human review. Carry evaluation case and run IDs through Langfuse with the standard profile metadata.
- Compare strong-model-only baseline, fast model with tools, and a hybrid fast-first profile that escalates on confidence below 0.80 or conflict with tool evidence. Disable model fallback so provider failures and rate limits remain visible. Give each benchmark a fresh Redis namespace and measure exact-repeat cache hits on a paired warm subset.
- Define and unit-test micro precision, recall, and F1; block accuracy; clean-trap false-positive rate; tool calling accuracy; latency percentiles; tokens; and cost per 100 PRs. Record tool eligibility, actual SQLSTATE, observed costs and coverage, and failed executions separately.
- Run Ruff, mypy, and pytest, followed by the five-case smoke and its three paired warm cases. A clean smoke and distinct effective models are required before the 50-case benchmark and ten paired warm cases. Generate the Markdown report from the saved JSON.
- Check for residual audit schemas after each benchmark and preserve the sandbox network boundary. Use the existing deployment configuration without opening the local environment file. Keep trace data limited to structured outcomes and correlation IDs.
- Stop for review before opening a pull request or beginning Phase 5. Promptfoo, GitHub Actions, and the README case studies are Phase 5 follow-up work.

## Phase 4A verification — December 10, 2026

### Ruff and mypy

From `backend/`, ran `.venv/Scripts/ruff.exe check . ../evals/validate_dataset.py`, `.venv/Scripts/ruff.exe format --check . ../evals/validate_dataset.py`, and `.venv/Scripts/mypy.exe app ../evals/validate_dataset.py`.

```text
All checks passed!
32 files already formatted
Success: no issues found in 22 source files
```

### Dataset and PostgreSQL sandbox

From the repository root, ran `uv run python evals/validate_dataset.py`. The validator used the separate `pr-sql-auditor-evals` Compose project. Docker reported `Internal = true` for the sandbox network and `{"5432/tcp":null}` for the database port mapping.

```text
Dataset: 50 unique records (20 SQL migrations, 15 code diffs, 15 clean traps).
Finding codes validated against 15 official catalog entries.
orders-required-region: PostgreSQL returned expected SQLSTATE 23502.
shipments-required-provider: PostgreSQL returned expected SQLSTATE 23502.
wrapped-customer-index: PostgreSQL returned expected SQLSTATE 25001.
wrapped-job-index: PostgreSQL returned expected SQLSTATE 25001.
warehouse-missing-relation: PostgreSQL returned expected SQLSTATE 42P01.
vendor-missing-column: PostgreSQL returned expected SQLSTATE 42703.
drop-dependent-currency-table: PostgreSQL returned expected SQLSTATE 2BP01.
PostgreSQL 16.16: executed 28 SQL cases.
SQL clean traps: 8 passed, 0 errors.
Expected PostgreSQL failures: 7 matched exactly.
Residual audit schemas: 0.
SHA-256: e1f0558ae7986301667ea5ab57f02475d9b1fb24400630f211bcdd4e233975c7
```

An independent `Get-FileHash evals/dataset.jsonl -Algorithm SHA256` check returned the same digest. The eight clean SQL traps and seven clean code traps together make up the 15 clean cases. All 35 risk cases are labeled as blocking for this review corpus. Cases for races, silent errors, or native SQL failures without applicable official finding codes use the block label, the notes, and the SQLSTATE where applicable.

### Backend unit and SQL integration tests

Ran `docker compose --env-file .env.example --project-name pr-sql-auditor-evals run --rm -T --no-deps sandbox-tests uv run --locked --no-sync pytest -q -s --tb=no --disable-warnings tests/unit tests/integration/test_sql_sandbox.py`.

```text
native error=42P01, schema_removed=True
ALTER TABLE granted locks=['AccessExclusiveLock', 'ShareLock'], schema_removed=True
CREATE/REINDEX/DROP INDEX CONCURRENTLY=ok, EXPLAIN=Seq Scan, schema_removed=True
DETACH PARTITION CONCURRENTLY=ok, schema_removed=True
statement_timeout=57014, schema_removed=True
cancelled_after_autocommit=True, schema_removed=True
lock_timeout=55P03, waiting_lock=True, blocker_pid=True
30 passed in 15.11s
```

LiteLLM logged DNS retries for its remote price-map fetch inside the isolated network. All 30 tests passed.

### Configured backend integration tests

Ran `python -m pytest -q --tb=no --disable-warnings -rfs tests/integration/test_knowledge_rag.py tests/integration/test_langfuse_trace.py tests/integration/test_graph_checkpoint.py tests/integration/test_runs_e2e.py` from a temporary copy of the repository sources and tests inside the running API container. The tests used the container's configured services. The HTTP/SSE test targeted the already running API at `http://localhost:8000`. Removed the temporary test directory after execution.

```text
8 passed, 13 warnings in 40.99s
```

### Web lint, build, and tests

From `web/`, ran `npm.cmd run lint`, `npm.cmd run build`, and `npm.cmd test`. All three commands exited with code 0. The Windows sandbox blocked Vite's path traversal on the initial attempt. The retry ran with filesystem approval and returned:

```text
vite v7.3.8 building client environment for production...
✓ 31 modules transformed.
✓ built in 504ms
✓ src/App.test.tsx (3 tests) 213ms
Test Files  1 passed (1)
     Tests  3 passed (3)
```

### Review status

Phase 4A and its GitHub publication received approval. Phase 4B froze the approved dataset before implementation.

### Phase 4B execution procedure

Run the unit suite from `backend/`. Run the benchmark commands from the repository root with the
project's application and sandbox-health containers already running. The runner copies only source
files and the pinned corpus into temporary container directories, runs the evaluation over an
authenticated Unix socket on the isolated sandbox service, and copies the observed JSON and
generated report back to `evals/results/`. It leaves the deployment configuration in place.

```powershell
uv run python evals/runner.py --limit 5 --profiles baseline,cheap_tools,hybrid_cached --warm-cache-sample 3
uv run python evals/runner.py --limit 50 --profiles baseline,cheap_tools,hybrid_cached --warm-cache-sample 10
```

Use the full command only after the smoke exits successfully. The smoke selection interleaves SQL
migrations, code risks, SQL clean traps, and code clean traps. Both phases use the same deterministic
order. The warm sample replays the first selected hybrid cases in the same Redis namespace and
compares their observed latency and model spend against their cold records. Each invocation uses a
fresh namespace, and cleanup removes only its own keys.

With approval, set `AUDIT_EVAL_FAST_MODEL` and `AUDIT_EVAL_STRONG_MODEL` together to override the
two model names for the evaluation process. The runner checks the configured names at startup and
the effective provider model IDs after the smoke. It declines to report a shared effective model
as a valid comparison. The running deployment, provider credentials, and local environment file
stay separate from these overrides. Optional container-name overrides are
`AUDIT_EVAL_API_CONTAINER` and `AUDIT_EVAL_SANDBOX_CONTAINER`.

The evaluation graph records a block recommendation as the condition that would trigger human
review. Baseline uses the strong model with the diff and normalized catalog. Tool profiles combine
the deterministic findings and model classification, and treat native SQL failures as blocking
evidence. Expected SQLSTATE labels are used for scoring and are excluded from the model input.
Hybrid re-audits reuse the evaluated decision and SQL outcome, while their live tool and model
activity is scored separately. The raw results and summary identify model errors and incomplete
billing data explicitly.


## Phase 4B verification — December 10, 2026

### Static checks and unit tests

From `backend/`, ran `uv run --locked --no-sync ruff check . ../evals`,
`uv run --locked --no-sync ruff format --check . ../evals`,
`uv run --locked --no-sync mypy app ../evals` with the repository root on the import path,
and `uv run --locked --no-sync pytest -q --tb=no --disable-warnings tests/unit`.

```text
All checks passed!
43 files already formatted
Success: no issues found in 31 source files
30 passed in 5.43s
```

### Model gate and smoke

The first smoke produced 15 cold case records and three successful warm re-audits. Both
configured DeepSeek aliases returned the effective ID `deepseek-flash`, so the model
identity gate stopped that run before the full benchmark. The raw files and report are in
[`evals/results/legacy-alias-smoke/`](../evals/results/legacy-alias-smoke/summary.md).

The user approved temporary evaluation overrides for `deepseek/deepseek-flash` and
`deepseek/deepseek-v4-pro`. The second smoke completed all 15 cold cases and three paired
warm cases with zero parse errors, rate limits, or residual schemas. Provider responses
identified distinct effective models. The three warm cases were Redis hits. The full
benchmark started only after this successful check. The smoke observations are in
[`evals/results/smoke/`](../evals/results/smoke/summary.md).


### Recovery of the full benchmark

The first full attempt saved all 50 baseline cases and all 50 cheap-tools cases with zero
execution errors. A hybrid model call remained pending with an established provider
connection. The evaluation worker was cancelled after backing up the two completed
profiles, and its sandbox exit check returned zero residual schemas.

The runner can resume from completed cold JSON with `--resume-completed <directory>`.
It checks the dataset digest, model names, concurrency, case order, benchmark identity,
and cold cache flags before reusing any record. The completed profiles retain their
original raw bytes. A resumed hybrid profile uses a new Redis namespace. It applies a
180-second wall-clock deadline per model call in addition to the provider client timeout.
The generated report records the separate source fingerprints and timeout policies.


### Completed benchmark

The resumed run completed with distinct effective models (`deepseek-flash` and
`deepseek-v4-pro`) and concurrency 2. The runner reported:

```text
Residual audit schemas: 0.
Effective model IDs by tier: {'fast': {'deepseek-flash'}, 'strong': {'deepseek-v4-pro'}}
baseline_cold.json: 50 cases, 0 errors
cheap_tools_cold.json: 50 cases, 0 errors
hybrid_cached_cold.json: 50 cases, 0 errors
hybrid_cached_warm.json: 10 cases, 0 errors
```

An independent artifact check confirmed exact frozen case coverage, unique evaluation run
IDs, zero Redis hits in the cold runs, and ten Redis hits in the ten paired warm cases.
Both tool-enabled cold profiles matched all 28 SQL outcomes in PostgreSQL. The preserved
baseline and cheap-tools JSON files matched their original bytes. The final hybrid batch
recorded zero escalation triggers. The generated
[benchmark report](../evals/results/summary.md) contains the cold and paired warm
metrics, model spend coverage, and source fingerprints.

Three classification discrepancies were verified against Langfuse trace observations and
their run records.

- `warehouse-missing-relation`: baseline reported `PG_LOCK_TIMEOUT` and did not block.
  Both tool-enabled runs observed `42P01` and recommended a block.
- `concurrent-live-email-unique`: cheap-tools reported `PG_UNIQUE_PREFLIGHT` and blocked
  although the concurrent index succeeded and the historical duplicate fell outside its
  predicate. The hybrid profile also blocked this clean trap.
- `pg16-pinned-json-default`: cheap-tools reported `PG_LOCK_TIMEOUT` and blocked despite a
  successful SQL dry run. Baseline and hybrid classified the case as clean.

The retained baseline and cheap-tools snapshots predate an English-only update to the
missing database configuration diagnostic. The stored source fingerprints identify the exact runtime inputs.


### Final verification

Ruff lint and formatting passed on the final sources. Mypy reported no issues in 31 source
files. The locked unit suite passed 30 tests in 6.01 seconds.

The isolated PostgreSQL service ran `test_sql_sandbox.py`. The configured API service ran
`test_knowledge_rag.py`, `test_langfuse_trace.py`, `test_graph_checkpoint.py`, and
`test_runs_e2e.py` using its existing deployment settings.

```text
8 passed in 7.60s
8 passed, 13 warnings in 26.57s
Residual audit schemas after integration: 0
```

Git confirmed that the frozen JSONL is byte-identical to `origin/main` at `2e06532`.
The local Phase 4B branch is ready for review ahead of pull request and Phase 5 work.


### Pre-publication review of the cold and warm results

- The 100 cold case records and their Langfuse traces confirm one `deepseek-flash` generation
  per case in both tool profiles, zero `deepseek-v4-pro` generations, and zero escalation spans.
  The evaluation graph uses the same initial prompt, tools, and retrieval limit of five for both
  profiles. The hybrid graph adds a Redis lookup and a conditional escalation. The slowest cold
  Redis lookup took 5 ms. The production graph's retrieval limits are separate from this benchmark.
- Each profile used 56,252 input tokens. Flash returned 30,675 output tokens for `cheap_tools`
  and 42,723 for `hybrid_cached`, accounting for the entire 12,048-token increase. Recorded spend
  rose from USD 0.04728816 to USD 0.054633312 across the 50 cases. The largest token increases were
  `pg16-pinned-json-default` (+4,047), `pg16-constant-state-default` (+3,595),
  `concurrent-live-email-unique` (+1,850), and `receipts-parse-timestamp` (+1,637).
- Hybrid p95 interpolates between `pg16-constant-state-default` (20,277.73 ms) and
  `receipts-parse-timestamp` (21,237.17 ms). Their Flash generation spans took 20,208 ms and
  21,173 ms. The cheap-tools p95 interpolates between `receipts-parse-timestamp` (6,709.94 ms)
  and `typescript-bound-search-pattern` (6,742.14 ms).
- Cold false positives fell from 3/15 to 1/15. Hybrid cleared `pg16-pinned-json-default` and
  `pg16-stable-booking-default` and still blocked `concurrent-live-email-unique`. The warm sample
  included four clean traps. Redis replayed their cold verdicts, including the same one false
  positive, so the paired cold and warm clean-trap FPR were both 1/4 (25.00%).


## Approved Phase 5 plan

Phase 4B and its benchmark reconciliation received approval. Phase 5 starts from
`origin/main` at `112712a` on `feat/phase-5-ci-and-readme`.

- Add the backend, frontend, integration and frozen-corpus, and opt-in live smoke jobs in
  `.github/workflows/ci-evals.yml`. Use ephemeral Docker services for CI and retain the
  SQL sandbox network boundary.
- Mark integration cases that require a live completion provider. Run the remaining
  tests against real PostgreSQL, pgvector, Redis, and self-hosted Langfuse.
- Document the architecture, HITL behavior, verified trace failures, benchmark variance,
  and exact reproducibility commands in `README.md`. Copy measured table values directly
  from the generated report and keep the pinned dataset intact.
- Run the local checks, audit the publication, and open PR #6. Report each GitHub Actions
  job before merging and record the actual verification outcomes.


### Local Phase 5 verification

- Locked backend synchronization, Ruff lint and format checks, and mypy passed.
  Pytest reported `30 passed in 12.22s`.
- The real SQL sandbox integration suite reported `8 passed in 7.60s`. The configured
  PostgreSQL, Langfuse, checkpoint, and HTTP integration suite reported
  `8 passed, 13 warnings in 28.28s`. PostgreSQL reported zero residual audit schemas.
- The Docker dataset validator executed 28 SQL cases on PostgreSQL 16.16. It reported
  eight successful SQL clean traps, seven matched native failures, and zero residual
  schemas. The digest matched the committed manifest.
- `npm ci`, TypeScript, Vitest (`3 passed`), and the Vite production build passed.
  npm reported three development-dependency advisories and zero production-dependency
  advisories. The Phase 5 change retains the approved frontend lockfile.
- Bash syntax validation and actionlint passed. The five benchmark rows in the README
  matched the generated evaluation summary.


### GitHub Actions verification

PR #6 passed `backend-static-and-unit`, `frontend-check`, and
`integration-and-dataset`. The remote corpus check matched all 28 SQL outcomes on
PostgreSQL 16.16 and reported zero residual schemas. The sandbox suite reported eight
passes. The other integration tests reported three passes and five live-provider cases
deselected. The smoke job skipped for the pull request event.

The first main push reached the missing-credential branch. The post-job uv cache save
then failed because that branch created no cache directory. The workflow now checks
credentials before installing uv and disables caching for the live smoke setup.
