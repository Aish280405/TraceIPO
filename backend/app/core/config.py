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

    # Document ingestion
    max_upload_bytes: int = 300 * 1024 * 1024
    zip_max_entries: int = 5000
    zip_max_uncompressed_bytes: int = 1024 * 1024 * 1024
    zip_max_ratio: int = 200
    max_pdf_pages: int = 3000
    spreadsheet_max_cells: int = 500_000
    csv_rows_per_page: int = 500
    docx_blocks_per_page: int = 40

    # Parsing and OCR
    ocr_dpi: int = 300
    ocr_lang: str = "eng"
    ocr_min_text_chars: int = 25  # pages with fewer text-layer characters are treated as scanned
    ocr_timeout_seconds: int = 120
    ocr_low_confidence: float = 0.6
    page_image_dpi: int = 100
    page_image_quality: int = 75
    page_commit_batch: int = 10
    processing_stale_seconds: int = 900  # a "processing" claim older than this may be taken over
    parse_max_retries: int = 3
    parse_time_limit_seconds: int = 7200

    # AI (restricted documents never reach a provider; see app/ai)
    llm_provider: Literal["none", "bedrock", "mock"] = "none"
    ai_chunk_max_chars: int = 12_000
    bedrock_region: str = ""  # the approved deployment region; required when llm_provider=bedrock
    bedrock_model_id: str = "in.anthropic.claude-sonnet-5"  # India geographic inference profile (ap-south-1/2)
    bedrock_max_output_tokens: int = 4096
    bedrock_attempts: int = 4  # per request, for throttling and transient service errors
    bedrock_timeout_seconds: int = 120
    llm_temperature: float = 0.0

    # Extraction
    extraction_prompt_version: str = "extract-v1"
    extraction_max_prompt_chars: int = 40_000  # excerpt budget per model request
    extraction_max_batches_per_group: int = 3
    extraction_fts_candidates: int = 60  # pages the keyword index may shortlist per group
    extraction_page_char_limit: int = 9_000  # one page is truncated beyond this when sent
    extraction_fuzzy_threshold: float = 0.92  # similarity needed to accept an OCR-noisy quote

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
        if self.llm_provider == "mock" and self.environment == "production":
            raise ValueError("LLM_PROVIDER=mock is not allowed in production (it fabricates nothing, but it is not real extraction).")
        if self.llm_provider == "bedrock" and not self.bedrock_region:
            raise ValueError("BEDROCK_REGION must be set (the approved deployment region) when LLM_PROVIDER=bedrock.")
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
