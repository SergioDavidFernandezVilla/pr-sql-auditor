"""PostgreSQL probe on the internal sandbox network."""

from functools import partial

from app.health import postgres_ready
from app.main import create_app

app = create_app({"sandbox-pg": partial(postgres_ready, "SANDBOX_DB_DSN")})
