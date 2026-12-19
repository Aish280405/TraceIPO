import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import ForeignKey, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, CreatedAtMixin, IdMixin, JSONDict, enum_type
from app.models.cases import IPOCase
from app.models.documents import DocumentPage, DocumentVersion
from app.models.enums import CandidateStatus, ExtractorKind, FieldStatus
from app.models.users import User

VALUE = Numeric(30, 8)


class ExtractedFieldCandidate(IdMixin, CreatedAtMixin, Base):
    """A value proposed by an extractor (LLM, OCR, parser). Never used for calculation directly."""

    __tablename__ = "extracted_field_candidates"

    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipo_cases.id"), index=True)
    field_key: Mapped[str] = mapped_column(String(100), index=True)
    document_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("document_versions.id"))
    page_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("document_pages.id"))
    processing_job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("processing_jobs.id"))
    extractor: Mapped[ExtractorKind] = mapped_column(enum_type(ExtractorKind))
    raw_value: Mapped[str | None] = mapped_column(Text)
    value_numeric: Mapped[Decimal | None] = mapped_column(VALUE)
    unit: Mapped[str | None] = mapped_column(String(50))
    period: Mapped[str | None] = mapped_column(String(50))
    source_text: Mapped[str | None] = mapped_column(Text)
    source_bbox: Mapped[JSONDict | None]
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))  # derived from checks, not self-reported
    checks: Mapped[JSONDict | None]  # e.g. {"source_text_found": true, "unit_clear": true}
    status: Mapped[CandidateStatus] = mapped_column(enum_type(CandidateStatus), default=CandidateStatus.PROPOSED)

    case: Mapped[IPOCase] = relationship()
    document_version: Mapped[DocumentVersion | None] = relationship()
    page: Mapped[DocumentPage | None] = relationship()


class VerifiedFieldVersion(IdMixin, CreatedAtMixin, Base):
    """Immutable, versioned record of an accepted value. Corrections add a new version."""

    __tablename__ = "verified_field_versions"
    __table_args__ = (UniqueConstraint("case_id", "field_key", "version_number"),)

    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipo_cases.id"), index=True)
    field_key: Mapped[str] = mapped_column(String(100), index=True)
    version_number: Mapped[int]
    value_text: Mapped[str | None] = mapped_column(Text)
    value_numeric: Mapped[Decimal | None] = mapped_column(VALUE)
    unit: Mapped[str | None] = mapped_column(String(50))
    period: Mapped[str | None] = mapped_column(String(50))
    status: Mapped[FieldStatus] = mapped_column(enum_type(FieldStatus), default=FieldStatus.VERIFIED)
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("extracted_field_candidates.id"))
    source_document_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("document_versions.id"))
    source_page_number: Mapped[int | None]
    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("verified_field_versions.id"))
    reason: Mapped[str | None] = mapped_column(Text)
    verified_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))

    candidate: Mapped[ExtractedFieldCandidate | None] = relationship()
    verified_by: Mapped[User] = relationship()
    supersedes: Mapped["VerifiedFieldVersion | None"] = relationship(remote_side="VerifiedFieldVersion.id")


class CalculatedMetric(IdMixin, CreatedAtMixin, Base):
    """Output of code (Decimal arithmetic) from verified inputs, tied to a case version."""

    __tablename__ = "calculated_metrics"
    __table_args__ = (UniqueConstraint("case_id", "case_version", "metric_key"),)

    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipo_cases.id"), index=True)
    case_version: Mapped[int]
    metric_key: Mapped[str] = mapped_column(String(100), index=True)
    value: Mapped[Decimal | None] = mapped_column(VALUE)
    unit: Mapped[str | None] = mapped_column(String(50))
    formula: Mapped[str | None] = mapped_column(Text)
    inputs: Mapped[JSONDict | None]  # {field_key: verified_field_version_id}
    calculated_at: Mapped[datetime]
