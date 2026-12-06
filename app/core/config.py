"""Application settings, read from environment variables (and the backend .env file in development)."""

from functools import lru_cache
from typing import Annotated

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: str = "production"
    database_url: str = "postgresql+asyncpg://postgres:postgres@localhost:5432/currycraft"
    db_pool_size: int = 10
    db_max_overflow: int = 10

    # Browser origins allowed to send state-changing requests (comma separated), besides same-origin requests.
    allowed_origins: Annotated[list[str], NoDecode] = Field(default_factory=list)
    # Set to "none" only if the storefront must run inside a third-party iframe (https only).
    cookie_samesite: str = "lax"

    cloudinary_url: SecretStr | None = None
    cloudinary_folder: str = "curry-crafted"
    media_max_bytes: int = 10 * 1024 * 1024

    seed_superadmin_email: str | None = None
    seed_superadmin_password: SecretStr | None = None
    seed_superadmin_name: str = "Super Admin"
    seed_demo_data: bool = True
    seed_demo_customer_password: SecretStr | None = None

    # Shared secret the two Next.js servers send on their server-side calls (header X-Internal-Key).
    # Those calls render pages for many visitors at once, so they are exempt from per-client rate limits.
    internal_api_key: SecretStr | None = None

    log_level: str = "INFO"

    @field_validator("allowed_origins", mode="before")
    @classmethod
    def _split_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return [o.strip().rstrip("/") for o in value.split(",") if o.strip()]
        return value

    @field_validator("database_url")
    @classmethod
    def _async_driver(cls, value: str) -> str:
        # Coolify and most hosts hand out postgres:// or postgresql:// URLs; the app needs the asyncpg driver.
        for prefix in ("postgres://", "postgresql://"):
            if value.startswith(prefix):
                return "postgresql+asyncpg://" + value[len(prefix) :]
        return value

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
