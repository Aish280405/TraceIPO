import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import ForeignKey, Numeric, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, CreatedAtMixin, IdMixin, JSONDict, enum_type
from app.models.cases import IPOCase
from app.models.documents import DocumentPage, DocumentVersion
from app.models.enums import CandidateStatus, ExtractorKind, FieldStatus, ValidationStatus
from app.models.users import User

VALUE = Numeric(30, 8)


class ExtractedFieldCandidate(IdMixin, CreatedAtMixin, Base):
    """A value proposed by an extractor (LLM, deterministic parser, or a person filling a form).

    Append-only: a trigger rejects changes to the evidence and values, so a new run adds new rows and
    earlier candidates stay as they were. Candidates are never used in calculations directly; a person
    verifies them into `verified_field_versions`."""

    __tablename__ = "extracted_field_candidates"

    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipo_cases.id"), index=True)
    field_key: Mapped[str] = mapped_column(String(100), index=True)
    item_index: Mapped[int] = mapped_column(default=0)  # position among several items for one field
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("extraction_runs.id"), index=True)
    document_version_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("document_versions.id"), index=True)
    page_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("document_pages.id"))
    processing_job_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("processing_jobs.id"))
    extractor: Mapped[ExtractorKind] = mapped_column(enum_type(ExtractorKind))
    extraction_method: Mapped[str | None] = mapped_column(String(60))  # llm_structured, deterministic_table, manual_form
    # Source position
    page_index: Mapped[int | None]  # 0-based index in the file
    page_number: Mapped[int | None]  # 1-based
    printed_page_label: Mapped[str | None] = mapped_column(String(40))
    source_text: Mapped[str | None] = mapped_column(Text)  # the exact evidence excerpt
    source_bbox: Mapped[JSONDict | None]  # {"coord_system", "page_width", "page_height", "bbox", "line_boxes"}
    # Values
    value_type: Mapped[str | None] = mapped_column(String(20))
    raw_value: Mapped[str | None] = mapped_column(Text)  # exactly as printed
    normalized_value: Mapped[str | None] = mapped_column(Text)  # ISO date, canonical text, or decimal as text
    value_numeric: Mapped[Decimal | None] = mapped_column(VALUE)  # normalized number in `unit`
    unit: Mapped[str | None] = mapped_column(String(50))  # canonical unit of value_numeric
    stated_unit: Mapped[str | None] = mapped_column(String(100))  # unit as printed, e.g. "₹ in million"
    currency: Mapped[str | None] = mapped_column(String(10))
    period: Mapped[str | None] = mapped_column(String(50))  # normalized, e.g. FY2025
    period_raw: Mapped[str | None] = mapped_column(String(100))
    record_values: Mapped[JSONDict | None]  # for row-type fields: sub-field -> raw text
    normalized_record: Mapped[JSONDict | None]  # sub-field -> {"value", "unit", "status"}
    # Evidence of reliability (derived from checks, never self-reported by the model)
    validation_status: Mapped[ValidationStatus | None] = mapped_column(enum_type(ValidationStatus), index=True)
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    checks: Mapped[JSONDict | None]  # {"checks": [{name, passed, detail}], "warnings": [...], ...}
    # Provenance
    provider: Mapped[str | None] = mapped_column(String(30))  # bedrock | mock | parser | manual
    is_mock: Mapped[bool] = mapped_column(default=False)
    model_id: Mapped[str | None] = mapped_column(String(120))
    prompt_version: Mapped[str | None] = mapped_column(String(40))
    schema_version: Mapped[str | None] = mapped_column(String(40))
    from_cache: Mapped[bool] = mapped_column(default=False)
    cached_from_run_id: Mapped[uuid.UUID | None]
    # Workflow state (the only column reviewers change)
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
