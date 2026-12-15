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

    # Public addresses of the two websites. Password-reset emails link to these, and ONLY to these (never to a
    # host taken from the request, which an attacker could forge). Required in production for reset emails.
    public_site_url: str | None = None
    dashboard_url: str | None = None

    # Outgoing email (password resets). Any SMTP mailbox works, e.g. the business mailbox's SMTP settings.
    smtp_host: str | None = None
    smtp_port: int = 587  # 587 = STARTTLS, 465 = implicit TLS
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None
    smtp_from: str | None = None  # e.g. "Curry Crafted <hello@currycrafted.co.uk>"

    # Stripe (hosted Checkout). Secrets live ONLY in environment variables. Without STRIPE_SECRET_KEY the shop keeps its
    # test-card demo checkout. The webhook secret ("whsec_...") belongs to the endpoint https://<api>/api/v1/stripe/webhook.
    stripe_secret_key: SecretStr | None = None
    stripe_webhook_secret: SecretStr | None = None
    stripe_api_base: str = "https://api.stripe.com"
    stripe_checkout_minutes: int = 60  # how long an unpaid Checkout page stays open before the order is released (30-1440)

    # Interactive API documentation (/api/docs). Default: on outside production, off in production.
    api_docs_enabled: bool | None = None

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

    @field_validator("public_site_url", "dashboard_url")
    @classmethod
    def _trim_url(cls, value: str | None) -> str | None:
        return value.strip().rstrip("/") if value and value.strip() else None

    @property
    def stripe_enabled(self) -> bool:
        key = self.stripe_secret_key.get_secret_value().strip() if self.stripe_secret_key else ""
        return key.startswith(("sk_", "rk_"))

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"

    @property
    def docs_on(self) -> bool:
        return self.api_docs_enabled if self.api_docs_enabled is not None else not self.is_production


@lru_cache
def get_settings() -> Settings:
    return Settings()
