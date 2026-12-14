from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables or .env."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    groq_api_key: str = ""
    admin_api_key: str = ""
    database_url: str = "sqlite:///./gateway.db"

    groq_base_url: str = "https://api.groq.com/openai/v1"
    default_model: str = "openai/gpt-oss-120b"
    fallback_model: str = "openai/gpt-oss-20b"

    upstream_timeout_seconds: float = 15.0
    max_retries: int = 1
    max_tokens_cap: int = 2048

    @property
    def normalized_database_url(self) -> str:
        """Normalize postgres:// or postgresql:// URLs to use psycopg v3."""
        url = self.database_url.strip()
        if url.startswith("postgres://"):
            return "postgresql+psycopg://" + url[len("postgres://") :]
        if url.startswith("postgresql://"):
            return "postgresql+psycopg://" + url[len("postgresql://") :]
        return url


@lru_cache
def get_settings() -> Settings:
    return Settings()
