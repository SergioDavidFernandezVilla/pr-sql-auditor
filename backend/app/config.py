"""Configuration for infrastructure and guideline seeding."""

from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env", extra="ignore"
    )

    app_db_dsn: str = ""
    embedding_dim: int = Field(default=384, ge=1, le=16_000)
