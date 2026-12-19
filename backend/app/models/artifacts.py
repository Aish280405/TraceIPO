import uuid
from datetime import datetime

from sqlalchemy import ForeignKey, Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, CreatedAtMixin, IdMixin, JSONDict, enum_type
from app.models.enums import ArtifactStatus, ArtifactType, JobStatus, JobType


class GeneratedArtifact(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "generated_artifacts"

    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipo_cases.id"), index=True)
    case_version: Mapped[int]
    artifact_type: Mapped[ArtifactType] = mapped_column(enum_type(ArtifactType))
    status: Mapped[ArtifactStatus] = mapped_column(enum_type(ArtifactStatus), default=ArtifactStatus.GENERATED)
    filename: Mapped[str] = mapped_column(String(300))
    storage_key: Mapped[str] = mapped_column(String(1024))
    sha256: Mapped[str] = mapped_column(String(64))
    size_bytes: Mapped[int]
    generated_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))


class ProcessingJob(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "processing_jobs"
    __table_args__ = (
        # Idempotent enqueue: at most one active job of a type per document version.
        Index(
            "uq_processing_jobs_active_version_job",
            "document_version_id",
            "job_type",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
    )

    case_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("ipo_cases.id"), index=True)
    document_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("document_versions.id"))
    job_type: Mapped[JobType] = mapped_column(enum_type(JobType))
    status: Mapped[JobStatus] = mapped_column(enum_type(JobStatus), default=JobStatus.QUEUED, index=True)
    celery_task_id: Mapped[str | None] = mapped_column(String(64), index=True)
    progress: Mapped[int] = mapped_column(default=0)
    parameters: Mapped[JSONDict | None]
    error: Mapped[str | None] = mapped_column(String(2000))
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
