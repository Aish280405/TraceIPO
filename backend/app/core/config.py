"""Application configuration, read from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

MIN_SECRET_LENGTH = 32


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=False)

    app_name: str = "TraceIPO"
    app_version: str = "0.1.0"
    environment: Literal["development", "test", "production"] = "development"
    log_level: str = "INFO"
    log_json: bool = True

    # Security
    secret_key: SecretStr = SecretStr("")
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = Field(default=60, ge=1, le=1440)
    cors_origins: list[str] = ["http://localhost:5173"]

    # Infrastructure
    database_url: str = ""
    redis_url: str = "redis://redis:6379/0"

    # Storage
    storage_backend: Literal["local", "s3"] = "local"
    local_storage_path: Path = Path("/var/lib/traceipo/storage")
    s3_bucket: str = ""
    s3_region: str = "ap-south-1"
    s3_endpoint_url: str | None = None
    s3_prefix: str = ""

    # Read-only reference files (policy YAML, seed fixtures)
    config_dir: Path = Path("/app/config")
    data_dir: Path = Path("/app/data")

    # Development-only demo accounts
    enable_demo_accounts: bool = False
    demo_account_password: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def _validate(self) -> "Settings":
        if len(self.secret_key.get_secret_value()) < MIN_SECRET_LENGTH:
            raise ValueError(
                f"SECRET_KEY must be set and at least {MIN_SECRET_LENGTH} characters. "
                "Run scripts/bootstrap.sh to generate one."
            )
        if not self.database_url:
            raise ValueError("DATABASE_URL must be set.")
        if self.environment == "production" and self.enable_demo_accounts:
            raise ValueError("ENABLE_DEMO_ACCOUNTS must be false in production.")
        if self.storage_backend == "s3" and not self.s3_bucket:
            raise ValueError("S3_BUCKET is required when STORAGE_BACKEND=s3.")
        if self.enable_demo_accounts and self.environment == "development":
            if len(self.demo_account_password.get_secret_value()) < 12:
                raise ValueError("DEMO_ACCOUNT_PASSWORD must be at least 12 characters.")
        return self

    @property
    def demo_accounts_active(self) -> bool:
        """Demo accounts are only ever active in the development environment."""
        return self.environment == "development" and self.enable_demo_accounts


@lru_cache
def get_settings() -> Settings:
    return Settings()
