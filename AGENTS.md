# AGENTS.md — PR & SQL Migration Auditor

## 1. System objectives

Build an agent that audits pull requests and PostgreSQL migrations with the following components.

- Stateful orchestration and human-in-the-loop (HITL) review in **LangGraph** (Python 3.12+).
- Multi-model routing and cost accounting in **LiteLLM**.
- Observability and per-step tracing in self-hosted **Langfuse**.
- Checkpoint persistence and rule memory in **PostgreSQL 16 + pgvector**.
- Caching, rate limiting, and SSE streaming in **Redis 7**.
- A **FastAPI** API and a minimal **React + TypeScript** HITL review interface.
- A reproducible suite of **50 real evaluation cases** and GitHub Actions CI.

## 2. Mandatory working rules

0. **Protect secrets.** Never read `.env`, sensitive data, or data that could harm the user.
1. **Plan before coding.** Modify files only after the current phase is documented and approved in `docs/task-current.md`.
2. **Complete one phase at a time.** Implement only the active phase. Run the verification commands, report the actual logs, and wait for human confirmation before starting the next phase.
3. **Verify against real results.**
   - Always use a real Docker-hosted PostgreSQL sandbox for `sql_dry_run` integration tests and evaluations. Mocking PostgreSQL for these checks is prohibited.
   - Never change cases in `evals/dataset.jsonl` to inflate F1 or artificially reduce false positives.
   - Never report invented or estimated metrics. Generate every metrics table from `evals/results/*.json`.
4. **Keep deterministic work separate from the LLM.**
   - Parse diffs, extract SQL statements, perform basic syntax detection, and run `EXPLAIN` and dry runs in deterministic code.
   - Use the LLM only to classify contextual risks, consult rules retrieved from pgvector, and draft structured Pydantic patches or diagnostics.
5. **Isolate SQL execution.** Test migrations in a transaction with `SET LOCAL lock_timeout = '2s'`, `SET LOCAL statement_timeout = '5s'`, and mandatory `ROLLBACK`, or use an ephemeral database per run. The sandbox must have no network access to the primary database.
6. **Propagate tracing context.** Every LiteLLM call and graph execution must propagate `thread_id`, `run_id`, and `config_profile` to Langfuse.
7. **Repository Language Policy:** ALL repository artifacts (`AGENTS.md`, `README.md`, `docs/*`, code comments, docstrings, commit messages, `evals/dataset.jsonl` notes, and `web/` UI strings) MUST be written strictly in clear, professional English.
