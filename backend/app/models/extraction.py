import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import ForeignKey, Index, Numeric, String, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin, JSONDict, JSONList, enum_type
from app.models.enums import ExtractionRunStatus, LlmCallStatus


class ExtractionRun(IdMixin, CreatedAtMixin, Base):
    """One extraction of one field group from one document version."""

    __tablename__ = "extraction_runs"
    __table_args__ = (
        Index(
            "uq_extraction_runs_active",
            "document_version_id",
            "group_key",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
        Index("ix_extraction_runs_cache_key", "cache_key"),
    )

    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipo_cases.id"), index=True)
    document_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("document_versions.id"), index=True)
    group_key: Mapped[str] = mapped_column(String(60))
    status: Mapped[ExtractionRunStatus] = mapped_column(enum_type(ExtractionRunStatus), default=ExtractionRunStatus.QUEUED)
    requested_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    # What produced it
    provider: Mapped[str] = mapped_column(String(30))
    is_mock: Mapped[bool] = mapped_column(default=False)
    model_id: Mapped[str] = mapped_column(String(120))
    prompt_version: Mapped[str] = mapped_column(String(40))
    schema_version: Mapped[str] = mapped_column(String(40))
    config_hash: Mapped[str] = mapped_column(String(64))
    cache_key: Mapped[str] = mapped_column(String(64))
    cached_from_run_id: Mapped[uuid.UUID | None]
    # What it did
    pages_sent: Mapped[JSONList | None]
    retrieval: Mapped[JSONDict | None]  # scores and reasons per page, for audit
    requests: Mapped[int] = mapped_column(default=0)
    failures: Mapped[int] = mapped_column(default=0)
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    latency_ms: Mapped[int] = mapped_column(default=0)  # sum of model request latencies
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    cost_note: Mapped[str | None] = mapped_column(String(200))
    fields_requested: Mapped[int] = mapped_column(default=0)
    fields_found: Mapped[int] = mapped_column(default=0)
    fields_missing: Mapped[int] = mapped_column(default=0)
    candidates_created: Mapped[int] = mapped_column(default=0)
    error: Mapped[str | None] = mapped_column(Text)
    celery_task_id: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class LlmCall(IdMixin, CreatedAtMixin, Base):
    """One model request, successful or not. Prompts are stored as a hash only."""

    __tablename__ = "llm_calls"

    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("extraction_runs.id"), index=True)
    batch_index: Mapped[int]
    attempt: Mapped[int]  # 1 = first try, 2 = repair after an invalid response
    status: Mapped[LlmCallStatus] = mapped_column(enum_type(LlmCallStatus))
    error_code: Mapped[str | None] = mapped_column(String(60))
    error_message: Mapped[str | None] = mapped_column(String(600))
    input_tokens: Mapped[int] = mapped_column(default=0)
    output_tokens: Mapped[int] = mapped_column(default=0)
    latency_ms: Mapped[int] = mapped_column(default=0)
    cost_usd: Mapped[Decimal | None] = mapped_column(Numeric(12, 6))
    prompt_sha256: Mapped[str] = mapped_column(String(64))
    pages: Mapped[JSONList | None]
    response_json: Mapped[JSONDict | None]  # the model's structured answer (public document content only)
