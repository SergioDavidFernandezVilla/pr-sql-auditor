# PR & SQL Migration Auditor

[![CI and evaluations](https://github.com/SergioDavidFernandezVilla/pr-sql-auditor/actions/workflows/ci-evals.yml/badge.svg?branch=main)](https://github.com/SergioDavidFernandezVilla/pr-sql-auditor/actions/workflows/ci-evals.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB)
![LangGraph](https://img.shields.io/badge/Orchestration-LangGraph-1C3C3C)
![PostgreSQL 16 + pgvector](https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-4169E1)

Audit pull request diffs and PostgreSQL migrations with real sandbox execution, contextual model review, and an explicit human decision.
The repository includes a checkpointed review interface, per-step observability, and reproducible evaluation against 50 frozen cases.

## Why This Exists

- **SQL risks can be invented or missed.** Models can flag safe DDL and miss failures PostgreSQL would report immediately. The auditor parses diffs, applies static rules, and checks actual SQLSTATEs and locks in an isolated PostgreSQL instance.
- **Cost and latency are difficult to explain without usage records.** LiteLLM records the effective model and reported usage. Langfuse ties each generation and retrieval span to its graph run.
- **A patch proposal needs human authorization.** The graph saves a checkpoint and presents the findings and proposed patch. A reviewer approves, edits, or rejects the proposal before the run resumes.

Deterministic tools own extraction and verification. The model reasons about contextual evidence, retrieved guidelines, and proposed remediations.

## Architecture & HITL Workflow

```mermaid
flowchart LR
    UI["React review UI"] -->|Submit diff or review decision| API["FastAPI"]
    API --> Graph["LangGraph"]
    Graph --> Parse["diff_parser and static_rules"]
    Parse -->|SQL findings| Sandbox["sql_sandbox on isolated sandbox-pg"]
    Sandbox --> Retrieve["FastEmbed and pgvector retrieval"]
    Parse -->|Code evidence| Retrieve
    Retrieve <-->|Guideline cache| Redis["Redis"]
    Retrieve --> Router["LiteLLM router and structured review"]
    Router --> Gate["Human review via interrupt()"]
    Graph <-->|AsyncPostgresSaver| Checkpoint["PostgreSQL checkpoints"]
    Gate -->|Resume same thread| Graph
    Graph -->|Status events| Redis
    Redis --> API
    API -->|SSE status and audit results| UI
    Graph -.-> Trace["Langfuse audit trace"]
    Sandbox -.-> Trace
    Retrieve -.-> Trace
    Router -.-> Trace
```

Langfuse nests the sandbox and retrieval observations under the audit, the FastEmbed span under retrieval, and the generation under the router span. The audit correlates them through `thread_id`, `run_id`, and `config_profile`. FastAPI reaches the sandbox service over a shared Unix socket. The sandbox occupies an internal Docker network separate from the primary database.

## Evaluation Benchmarks (50 Frozen Cases)

The [frozen corpus](evals/dataset.jsonl) contains 20 `sql_migration`, 15 `code_diff`, and 15 `clean_trap` cases. Its [SHA-256 manifest](evals/dataset.sha256) pins `e1f0558ae7986301667ea5ab57f02475d9b1fb24400630f211bcdd4e233975c7`. The CLI verifies the digest before launching the benchmark.

The tables below reproduce the [generated evaluation summary](evals/results/summary.md). It links the metrics to the per-case JSON, effective models, sampling rules, and recovery provenance. The retained baseline and cheap-tools observations and the resumed hybrid observations share the frozen inputs and concurrency of two.

### Cold benchmark

| Run | Cases | Errors | Precision | Recall | F1 | Block accuracy | Clean FPR | Tool accuracy | SQL outcome accuracy | p50 ms | p95 ms | Tokens | USD / 100 PRs | Cache hits |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| baseline cold | 50 | 0 | 79.41% | 100.00% | 88.52% | 94.00% | 6.67% | N/A | N/A | 10381.01 | 59245.41 | 83536 | $0.457959 | 0.00% |
| cheap_tools cold | 50 | 0 | 81.82% | 100.00% | 90.00% | 94.00% | 20.00% | 100.00% | 100.00% | 2369.66 | 6727.65 | 86927 | $0.094576 | 0.00% |
| hybrid_cached cold | 50 | 0 | 90.00% | 100.00% | 94.74% | 98.00% | 6.67% | 100.00% | 100.00% | 2455.85 | 20805.42 | 98975 | $0.109267 | 0.00% |

### Warm cache benchmark

| Run | Cases | Errors | Precision | Recall | F1 | Block accuracy | Clean FPR | Tool accuracy | SQL outcome accuracy | p50 ms | p95 ms | Tokens | USD / 100 PRs | Cache hits |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| hybrid_cached warm | 10 | 0 | 85.71% | 100.00% | 92.31% | 90.00% | 25.00% | N/A | 100.00% | 3.69 | 4.77 | 0 | $0.000000 | 100.00% |

| Cases | Cache hit rate | Cold p95 ms | Warm p95 ms | p95 reduction | Cold USD / 100 PRs | Warm USD / 100 PRs | Savings per 100 PRs |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10 | 100.00% | 14730.40 | 4.77 | 99.97% | $0.107345 | $0.000000 | $0.107345 |

The paired comparison uses the same ten cold and warm hybrid cases. USD per 100 PRs scales observed model spend and covers model calls recorded in the benchmark.

### Benchmark Interpretation & Variance

Both `cheap_tools` and `hybrid_cached` made 50 calls to `deepseek-flash` with 56,252 input tokens per profile and zero escalations to `deepseek-v4-pro`. They used the same initial prompt construction and retrieval limit of five. The observed cold differences in F1 (90.00% versus 94.74%) and p95 latency (6.7 s versus 20.8 s) reflect stochastic generation variance across the Flash samples. All 12,048 additional hybrid tokens were output tokens. Four cases accounted for 11,129 of that net increase. `pg16-pinned-json-default`, `pg16-constant-state-default`, `concurrent-live-email-unique`, and `receipts-parse-timestamp`. The slowest observed cold Redis lookup took 5 ms. One benchmark provides an observation of this variance. Repeated runs would quantify its spread.

The 25.00% warm clean-trap false-positive rate represents **one of four** clean traps in the paired sample. The false positive, `concurrent-live-email-unique`, was already present in the cold hybrid decisions for those same four cases and was replayed by Redis. The paired cold and warm false-positive rates are both 25.00%.

## Failure Analysis from Langfuse Traces

| Case | Verified observation | Cause and trade-off |
| --- | --- | --- |
| `warehouse-missing-relation` | Baseline generated `PG_LOCK_TIMEOUT` and allowed the change. Both tool profiles saw PostgreSQL return `42P01` and recommended blocking. [Baseline case records](evals/results/baseline_cold.json) | The diff alone lacked verified schema state. Native SQLSTATE evidence makes the missing relation actionable and prevents a speculative lock warning from driving the decision. |
| `concurrent-live-email-unique` | The sandbox built the partial unique index successfully. Cheap-tools reported `PG_UNIQUE_PREFLIGHT` and blocked, and cold hybrid also blocked. [Cheap-tools case records](evals/results/cheap_tools_cold.json) | The historical duplicate was outside the index predicate. A uniqueness warning needs evidence tied to the predicate and deployment data. The warm cache replays the underlying verdict, including this false positive. |
| `pg16-pinned-json-default` | The cheap-tools trace showed a successful dry run and a Flash generation that reported `PG_LOCK_TIMEOUT` and blocked. Baseline and hybrid classified it as clean. [Hybrid case records](evals/results/hybrid_cached_cold.json) | A folded JSONB constant uses PostgreSQL 16's metadata fast path. A brief exclusive lock and a lock timeout are distinct events. The rule and diagnostic should reflect both the operation and the observed SQL outcome. |

Use each raw case's `trace_id` to locate the matching Langfuse audit. The [verification record](docs/task-current.md) captures the trace reconciliation and benchmark recovery.

## Key Engineering Decisions & Known Trade-offs

- **SQL isolation.** An isolated `sandbox-pg` and a restricted runner role scope objects to a private audit schema. Transactional segments apply two-second lock and five-second statement timeouts and roll back. Supported `CONCURRENTLY` operations run in autocommit, with explicit cleanup of the private schema. A concurrent index deliberately wrapped in a transaction is checked with its real PostgreSQL error in the evaluation corpus.
- **Review idempotency.** Checkpoints preserve the review state. The verified graph resumed with zero re-executions of pre-review work, and the duplicate-decision HTTP test returned 409. Advisory locking coordinates competing decisions for the same thread.
- **Trace privacy.** `LANGFUSE_CAPTURE_IO=false` by default. Traces record correlation IDs, summaries, model names, token usage, and cost. Optional generation capture is bounded and redacted.
- **Local retrieval.** FastEmbed runs `BAAI/bge-small-en-v1.5` locally and stores 384-dimensional vectors in pgvector. First use downloads the model. The guideline seed is idempotent for the configured dimension.
- **Measurement improvements.** Repeat cold experiments to quantify the observed variance and evaluate an output-token cap against the long generation tail. Version cache keys by prompt and rules so changed review logic invalidates prior verdicts. Test stronger escalation triggers for positive risk claims on successful clean SQL outcomes.

## Review API and verification map

| Route | Purpose |
| --- | --- |
| `POST /api/runs` | Submit a diff and receive an accepted run |
| `GET /api/runs` | List recent runs |
| `GET /api/runs/{thread_id}` | Inspect the run state and review result |
| `POST /api/runs/{thread_id}/decision` | Submit the human review decision |
| `GET /api/runs/{thread_id}/events` | Read server-sent run events |

After submitting a run in the UI, keep its thread ID and inspect the latest
state before retrying any decision. FastAPI OpenAPI describes the request
schemas for the current version. [Architecture](docs/architecture.md) explains
the state transitions and SQL isolation. The [verification record](docs/task-current.md)
links the evidence for prior runs. Use the frozen dataset commands below to
verify cases without relabeling them.

Keep the migration sandbox separate from the application database. Review
the normal CI job first when verifying a documentation or application change.
The live smoke job needs authorized provider credentials and may consume quota.

## Quickstart & Reproducibility

Use Docker with Compose v2, Python 3.12 through uv, and Node.js 24. Run the following from the repository root in Bash.

### Docker services and backend

Copy [the empty configuration template](.env.example) into a new local configuration when setting up the project for the first time.

```bash
cp -n .env.example .env
```

Configure the required Compose credentials in the local file and start the services. The following commands use the default ports.

```bash
docker compose --env-file .env config --quiet
docker compose --env-file .env up -d --build --wait
curl --fail http://localhost:8000/health
```

Create a project in [the local Langfuse UI](http://localhost:3000) and configure `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY`. For live reviews, configure the provider key and distinct `LLM_FAST_MODEL` and `LLM_STRONG_MODEL` values. The verified benchmark used `deepseek/deepseek-flash` and `deepseek/deepseek-v4-pro`.

Apply the updated configuration, seed guidelines, and synchronize the local backend tools.

```bash
docker compose --env-file .env up -d --wait
docker compose --env-file .env exec -T api python -m app.db.seed_guidelines
uv sync --project backend --locked
```

The backend runs in the `api` service. FastAPI exposes its OpenAPI UI at [localhost:8000/docs](http://localhost:8000/docs).

### Review UI

```bash
cd web
npm ci
npm run dev
```

Open [localhost:5173](http://localhost:5173) and submit a unified Git diff. Vite proxies API requests to the Docker-hosted backend.

### Dataset and evaluation

From the repository root, verify the pin and exercise the real isolated PostgreSQL corpus.

```bash
(cd evals && sha256sum -c dataset.sha256)
uv run python evals/validate_dataset.py
```

Start the Docker services and seed guidelines first for live evaluation. Run the bounded smoke before the full benchmark. Keep a copy of the smoke results if both result sets are needed. Each successful command writes its JSON and Markdown to `evals/results/`.

```bash
uv run python evals/runner.py --limit 5 --profiles baseline,cheap_tools,hybrid_cached --warm-cache-sample 3
uv run python evals/runner.py --limit 50 --profiles baseline,cheap_tools,hybrid_cached --warm-cache-sample 10
```

The [GitHub Actions workflow](.github/workflows/ci-evals.yml) runs backend, frontend, and non-provider integration checks on pull requests to `main`. Pushes to `main` and manual dispatches also enable the live smoke job. Set the repository Actions secret `DEEPSEEK_API_KEY` to run that smoke. The job records a clean skip when the secret is absent. A live run publishes its generated summary and uploads the generated results as an artifact.
