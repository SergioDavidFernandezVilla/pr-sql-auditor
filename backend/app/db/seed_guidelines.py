"""Create and seed the initial catalog with python -m app.db.seed_guidelines."""

from psycopg import Connection, sql

from app.config import Settings
from app.llm.embeddings import Embeddings, FastEmbedProvider, vector_literal

GUIDELINES = (
    (
        "PG_NOT_NULL_NO_DEFAULT",
        "postgresql",
        "Introduce NOT NULL in stages",
        "For existing or gradually populated columns, backfill values and validate a CHECK "
        "before enforcing NOT NULL on an active table.",
    ),
    (
        "PG_INDEX_NOT_CONCURRENTLY",
        "postgresql",
        "Create indexes without blocking writes",
        "Consider CREATE INDEX CONCURRENTLY for active tables. Run it outside the migration "
        "transaction and verify that the resulting index is valid.",
    ),
    (
        "PG_DESTRUCTIVE_DROP",
        "postgresql",
        "Remove objects over two deployments",
        "First remove reads and writes that use the object. Before dropping it, "
        "check dependencies and confirm that affected data can be restored from a backup.",
    ),
    (
        "PG_ALTER_TYPE_REWRITE",
        "postgresql",
        "Check whether type changes rewrite tables",
        "Determine whether the change requires a table rewrite or index rebuild. "
        "For large tables, consider adding a column and backfilling it in batches.",
    ),
    (
        "PG_FK_WITHOUT_NOT_VALID",
        "postgresql",
        "Validate foreign keys in stages",
        "On active tables with many rows, consider ADD CONSTRAINT NOT VALID "
        "and run VALIDATE CONSTRAINT separately.",
    ),
    (
        "PG_LOCK_TIMEOUT",
        "postgresql",
        "Limit lock wait time",
        "Set lock_timeout and statement_timeout for the migration. Coordinate a retry "
        "after checking the lock and transaction state.",
    ),
    (
        "PG_BATCHED_BACKFILL",
        "postgresql",
        "Backfill data in bounded batches",
        "Use small batches, stable ordering, and resumable checkpoints. Measure latency, "
        "WAL growth, and replica lag during the backfill.",
    ),
    (
        "PG_UNIQUE_PREFLIGHT",
        "postgresql",
        "Check for duplicates before enforcing uniqueness",
        "Look for duplicates using the index expression, predicate, and NULL semantics. "
        "Decide how to resolve duplicates before enforcing the constraint.",
    ),
    (
        "SQL_INJECTION",
        "backend_security",
        "Parameterize SQL",
        "Bind values through driver parameters. For dynamic identifiers, use "
        "an allowlist and the driver's safe SQL composition mechanism.",
    ),
    (
        "N_PLUS_ONE_QUERY",
        "backend_security",
        "Limit queries per request",
        "Batch reads by identifier or use a join. Verify that "
        "the query count stays bounded as the list grows.",
    ),
    (
        "CONNECTION_LEAK",
        "backend_security",
        "Close connections and transactions",
        "Acquire and release connections through context managers. Limit pool size "
        "and wait time. Verify release on errors and cancellations as well.",
    ),
    (
        "HARDCODED_SECRET",
        "backend_security",
        "Inject and rotate secrets",
        "Obtain credentials from a secret store or the environment configuration. "
        "Revoke and rotate any real credentials exposed in code or logs.",
    ),
    (
        "API_OBJECT_AUTHORIZATION",
        "backend_security",
        "Authorize access to each resource",
        "Verify the caller's specific action and resource on the server, "
        "including owner or tenant, before reading or modifying data.",
    ),
    (
        "API_PRIVILEGE_SEPARATION",
        "backend_security",
        "Separate credentials by responsibility",
        "Use distinct roles for migrations and the service. Grant the service only "
        "the operations and tables required for routine execution.",
    ),
    (
        "API_SENSITIVE_LOGGING",
        "backend_security",
        "Redact sensitive data from logs and traces",
        "Preserve correlation IDs and audit outcomes. Remove "
        "passwords, tokens, connection strings, and sensitive data from events.",
    ),
)


def seed_guidelines(dsn: str, provider: Embeddings) -> tuple[int, int]:
    dimension = provider.dimension
    if not 1 <= dimension <= 16_000:
        raise ValueError("EMBEDDING_DIM must be between 1 and 16000")
    vectors = provider.documents(
        [
            f"{code.lower().replace('_', ' ')}. {title}. {body}"
            for code, _, title, body in GUIDELINES
        ]
    )

    with Connection.connect(dsn) as conn, conn.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(298514796)")
        cursor.execute(
            sql.SQL(
                """
                CREATE TABLE IF NOT EXISTS public.guidelines (
                    code text PRIMARY KEY,
                    category text NOT NULL,
                    title text NOT NULL,
                    body text NOT NULL,
                    embedding public.vector({})
                )
                """
            ).format(sql.Literal(dimension))
        )
        cursor.execute(
            """
            SELECT atttypmod
            FROM pg_catalog.pg_attribute
            WHERE attrelid = 'public.guidelines'::regclass
                AND attname = 'embedding' AND NOT attisdropped
                AND atttypid = 'public.vector'::regtype
            """
        )
        if cursor.fetchone() != (dimension,):
            raise ValueError("Migrate guidelines.embedding to match EMBEDDING_DIM")

        cursor.execute(
            "ALTER TABLE public.guidelines ADD COLUMN IF NOT EXISTS embedding_model text"
        )
        cursor.executemany(
            """
            INSERT INTO public.guidelines (code, category, title, body, embedding, embedding_model)
            VALUES (%s, %s, %s, %s, %s::public.vector, %s)
            ON CONFLICT (code) DO UPDATE SET
                category = EXCLUDED.category,
                title = EXCLUDED.title,
                body = EXCLUDED.body,
                embedding = EXCLUDED.embedding,
                embedding_model = EXCLUDED.embedding_model
            WHERE (guidelines.category, guidelines.title, guidelines.body,
                   guidelines.embedding, guidelines.embedding_model)
                IS DISTINCT FROM (EXCLUDED.category, EXCLUDED.title, EXCLUDED.body,
                                  EXCLUDED.embedding, EXCLUDED.embedding_model)
            """,
            [
                (*rule, vector_literal(vector), provider.model)
                for rule, vector in zip(GUIDELINES, vectors, strict=True)
            ],
        )
        cursor.execute(
            "SELECT count(*), count(embedding) FROM public.guidelines WHERE code = ANY(%s)",
            ([rule[0] for rule in GUIDELINES],),
        )
        result = cursor.fetchone()
        if result is None:
            raise RuntimeError("COUNT(*) did not return a result")
        return int(result[0]), int(result[1])


if __name__ == "__main__":
    settings = Settings()
    if not settings.app_db_dsn:
        raise SystemExit("APP_DB_DSN is required")
    provider = FastEmbedProvider(
        settings.embedding_model, settings.embedding_dim, settings.embedding_cache
    )
    total, embedded = seed_guidelines(settings.app_db_dsn, provider)
    print(
        f"guidelines: COUNT(*)={total}; embedded={embedded}; embedding=vector({provider.dimension})"
    )
