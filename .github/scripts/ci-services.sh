#!/usr/bin/env bash
set -euo pipefail

project="pr-sql-auditor-ci-$(openssl rand -hex 6)"
sandbox_network=""
compose=(docker compose --env-file .env.example --project-name "$project"
    -f docker-compose.yml -f docker/ci-langfuse.yml)

temporary_credential() {
    local name="$1" prefix="${2:-}" value
    value="${prefix}$(openssl rand -hex 32)"
    echo "::add-mask::$value"
    export "$name=$value"
}

configure_compose() {
    for name in APP_DB_PASSWORD SANDBOX_DB_PASSWORD SANDBOX_RUNNER_PASSWORD SANDBOX_RPC_TOKEN         REDIS_PASSWORD LANGFUSE_DB_PASSWORD LANGFUSE_AUTH_SECRET LANGFUSE_SALT         LANGFUSE_ENCRYPTION_KEY CLICKHOUSE_PASSWORD MINIO_ROOT_PASSWORD; do
        temporary_credential "$name"
    done
    export MINIO_ROOT_USER=auditor-ci
    temporary_credential LANGFUSE_PUBLIC_KEY pk-lf-
    temporary_credential LANGFUSE_SECRET_KEY sk-lf-
}

cleanup() {
    "${compose[@]}" down --volumes --remove-orphans
    if [[ -n "$sandbox_network" ]]; then
        docker network disconnect "$sandbox_network" "$CI_SANDBOX_CONTAINER"
        docker network rm "$sandbox_network"
    fi
}

run_integration() {
    export APP_DB_DSN=postgresql://auditor@localhost:5432/auditor
    export REDIS_URL=redis://localhost:6379/0
    export LANGFUSE_BASE_URL=http://localhost:3000
    export LANGFUSE_CAPTURE_IO=false
    export EMBEDDING_CACHE="${RUNNER_TEMP:?}/auditor-embeddings"
    export PYTHONPATH=backend

    docker exec -i "${CI_APP_DB_CONTAINER:?}" psql -X -U auditor -d auditor         -v ON_ERROR_STOP=1 < docker/postgres/enable-vector.sql

    # GitHub initially attaches service containers to a shared network. Move the sandbox
    # before executing any migration and attach its worker to the private network only.
    local old_network
    old_network=$(docker inspect --format         '{{range $name, $_ := .NetworkSettings.Networks}}{{println $name}}{{end}}'         "${CI_SANDBOX_CONTAINER:?}")
    sandbox_network="$project-sandbox"
    docker network create --internal "$sandbox_network"
    docker network connect --alias sandbox-pg "$sandbox_network" "$CI_SANDBOX_CONTAINER"
    docker network disconnect "$old_network" "$CI_SANDBOX_CONTAINER"
    temporary_credential CI_SANDBOX_RUNNER_PASSWORD
    docker exec -i "$CI_SANDBOX_CONTAINER" psql -X -U sandbox_admin -d sandbox         -v ON_ERROR_STOP=1 -v runner_password="$CI_SANDBOX_RUNNER_PASSWORD"         < docker/postgres/setup-sandbox.sql

    docker build --target test --tag "$project-test" backend
    SANDBOX_RUNNER_DSN="postgresql://sandbox_runner:${CI_SANDBOX_RUNNER_PASSWORD}@sandbox-pg:5432/sandbox"         docker run --rm --network "$sandbox_network" -e SANDBOX_RUNNER_DSN -e PYTHONPATH=/srv/backend         --mount "type=bind,source=$PWD/evals,target=/srv/backend/evals,readonly" "$project-test"         sh -ec '
            uv run --locked --no-sync python evals/validate_dataset.py --inside-sandbox
            uv run --locked --no-sync pytest -q --tb=no tests/integration/test_sql_sandbox.py -m "not live_llm"
        '

    "${compose[@]}" up -d --wait --wait-timeout 300 langfuse langfuse-worker
    uv run --project backend --locked --no-sync python -m app.db.seed_guidelines
    uv run --project backend --locked --no-sync python -c         "import asyncio; from app.health import redis_ready; assert asyncio.run(redis_ready())"
    uv run --project backend --locked --no-sync pytest -c backend/pyproject.toml -q --tb=no -rs         backend/tests/integration --ignore=backend/tests/integration/test_sql_sandbox.py -m "not live_llm"
}

run_smoke() {
    "${compose[@]}" up -d --build --wait --wait-timeout 300
    "${compose[@]}" exec -T api python -m app.db.seed_guidelines
    export AUDIT_EVAL_API_CONTAINER AUDIT_EVAL_SANDBOX_CONTAINER
    AUDIT_EVAL_API_CONTAINER=$("${compose[@]}" ps -q api)
    AUDIT_EVAL_SANDBOX_CONTAINER=$("${compose[@]}" ps -q sandbox-health)
    uv run python evals/runner.py --limit 5 --profiles baseline,cheap_tools,hybrid_cached         --warm-cache-sample 3
}

configure_compose
trap cleanup EXIT
case "${1:-}" in
    integration) run_integration ;;
    smoke) run_smoke ;;
    *) echo "Usage: ci-services.sh integration|smoke" >&2; exit 2 ;;
esac
