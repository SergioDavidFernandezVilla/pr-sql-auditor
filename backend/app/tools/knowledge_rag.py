"""Guideline retrieval with PostgreSQL and pgvector."""

import asyncio
from contextlib import nullcontext
from dataclasses import dataclass

from psycopg.rows import class_row
from psycopg_pool import AsyncConnectionPool

from app.llm.embeddings import Embeddings, vector_literal
from app.observability.langfuse_client import AuditTracing, TraceContext


@dataclass(frozen=True)
class GuidelineMatch:
    code: str
    category: str
    title: str
    body: str
    similarity: float | None
    score: float


class KnowledgeRag:
    def __init__(
        self, pool: AsyncConnectionPool, embeddings: Embeddings, tracing: AuditTracing | None = None
    ) -> None:
        self.pool = pool
        self.embeddings = embeddings
        self.tracing = tracing

    async def search(
        self,
        query: str,
        limit: int = 5,
        *,
        category: str | None = None,
        context: TraceContext | None = None,
    ) -> list[GuidelineMatch]:
        if not query.strip():
            raise ValueError("The query must not be empty")
        if not 1 <= limit <= 50:
            raise ValueError("limit must be between 1 and 50")
        tracing = self.tracing
        observation = (
            tracing.retrieval(
                context=context, summary={"limit": limit, "category_filter": category is not None}
            )
            if tracing and context
            else nullcontext()
        )
        with observation as retrieval:
            if tracing and context:
                with tracing.embedding(
                    "fastembed.query", context=context, model=self.embeddings.model, count=1
                ) as embedding:
                    vector = await asyncio.to_thread(self.embeddings.query, query)
                    embedding.update(output={"dimension": len(vector)})
            else:
                vector = await asyncio.to_thread(self.embeddings.query, query)
            matches = await self._search(vector, query, limit, category)
            if retrieval:
                retrieval.update(output={"match_count": len(matches)})
            return matches

    async def _search(
        self, vector: list[float], query: str, limit: int, category: str | None
    ) -> list[GuidelineMatch]:
        async with (
            self.pool.connection() as conn,
            conn.cursor(row_factory=class_row(GuidelineMatch)) as cursor,
        ):
            await cursor.execute(
                """
                WITH input AS (
                    SELECT %s::public.vector AS vec, plainto_tsquery('simple', %s) AS terms
                ), ranked AS (
                    SELECT code, category, title, body,
                           CASE WHEN embedding_model = %s THEN
                               1 - (embedding <=> input.vec) END AS similarity,
                           ts_rank_cd(to_tsvector('simple', replace(code, '_', ' ') || ' ' ||
                                                 title || ' ' || body), input.terms, 32) AS lexical
                    FROM public.guidelines CROSS JOIN input
                    WHERE (%s::text IS NULL OR category = %s)
                )
                SELECT code, category, title, body, similarity,
                       coalesce(similarity, 0) * 0.8 + lexical * 0.2 AS score
                FROM ranked
                WHERE similarity IS NOT NULL OR lexical > 0
                ORDER BY score DESC, code
                LIMIT %s
                """,
                (vector_literal(vector), query, self.embeddings.model, category, category, limit),
            )
            return await cursor.fetchall()
