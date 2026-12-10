import pytest
from psycopg import AsyncConnection

from app.config import Settings
from app.db.postgres import create_app_pool
from app.llm.embeddings import FastEmbedProvider
from app.tools.knowledge_rag import KnowledgeRag

pytestmark = [pytest.mark.integration, pytest.mark.anyio]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def test_embeddings_and_hybrid_retrieval_use_pgvector() -> None:
    settings = Settings()
    provider = FastEmbedProvider(
        settings.embedding_model, settings.embedding_dim, settings.embedding_cache
    )
    async with await AsyncConnection.connect(settings.app_db_dsn) as connection:
        cursor = await connection.execute(
            """
            SELECT COUNT(*) FILTER (WHERE embedding IS NOT NULL),
                   count(*) FILTER (WHERE embedding_model = %s),
                   min(vector_dims(embedding))
            FROM guidelines
            """,
            (provider.model,),
        )
        assert await cursor.fetchone() == (15, 15, provider.dimension)
    async with create_app_pool(settings.app_db_dsn) as pool:
        matches = await KnowledgeRag(pool, provider).search(
            "Prevent SQL injection by binding parameters to a SQL query",
            category="backend_security",
            limit=3,
        )
    assert len(matches) == 3
    assert matches[0].code == "SQL_INJECTION"
    assert all(match.similarity is not None and -1 <= match.similarity <= 1 for match in matches)
    assert all(match.category == "backend_security" for match in matches)
    print(f"pgvector match={matches[0].code}, cosine_similarity={matches[0].similarity:.6f}")
