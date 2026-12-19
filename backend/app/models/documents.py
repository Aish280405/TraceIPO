import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import CheckConstraint, Computed, ForeignKey, Index, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import TSVECTOR
from sqlalchemy.orm import Mapped, deferred, mapped_column, relationship

from app.models.base import Base, CreatedAtMixin, IdMixin, JSONDict, JSONList, TimestampMixin, enum_type
from app.models.cases import IPOCase
from app.models.enums import Confidentiality, DocumentType, OcrStatus, ProcessingStatus

# Types that must be stored as restricted. Mirrors app.ai.classification and is enforced by a CHECK
# constraint, so a bug in application code cannot create a public policy or exposure document.
RESTRICTED_TYPE_VALUES = ("policy", "exposure_summary", "ipo_working_template", "ic_note_template")
_restricted_list = ", ".join(f"'{v}'" for v in RESTRICTED_TYPE_VALUES)


class Document(IdMixin, TimestampMixin, Base):
    """A logical document in a case. Each upload of it is a DocumentVersion."""

    __tablename__ = "documents"
    __table_args__ = (
        CheckConstraint(
            f"doc_type NOT IN ({_restricted_list}) OR confidentiality = 'restricted'", name="restricted_types"
        ),
    )

    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipo_cases.id"), index=True)
    doc_type: Mapped[DocumentType] = mapped_column(enum_type(DocumentType))
    title: Mapped[str] = mapped_column(String(300))
    source_owner: Mapped[str] = mapped_column(String(200))  # who issued or supplied it (issuer, NSE, bank risk...)
    confidentiality: Mapped[Confidentiality] = mapped_column(enum_type(Confidentiality))
    created_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))

    case: Mapped[IPOCase] = relationship(back_populates="documents")
    versions: Mapped[list["DocumentVersion"]] = relationship(
        back_populates="document", order_by="DocumentVersion.version_number"
    )


class DocumentVersion(IdMixin, CreatedAtMixin, Base):
    """One immutable uploaded file. Identity fields are protected by a database trigger."""

    __tablename__ = "document_versions"
    __table_args__ = (
        UniqueConstraint("document_id", "version_number"),
        UniqueConstraint("case_id", "sha256"),  # duplicate detection, atomic under concurrency
    )

    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id"), index=True)
    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipo_cases.id"), index=True)
    version_number: Mapped[int]
    storage_key: Mapped[str] = mapped_column(String(1024))
    original_filename: Mapped[str] = mapped_column(String(300))
    content_type: Mapped[str] = mapped_column(String(100))  # as declared by the client; not trusted
    detected_type: Mapped[str] = mapped_column(String(20))  # from file signature: pdf, png, jpeg, xlsx, docx, csv
    size_bytes: Mapped[int]
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    publication_date: Mapped[date | None]  # date printed on the document
    retrieved_at: Mapped[datetime]  # when the file was obtained from its source
    ingested_at: Mapped[datetime] = mapped_column(server_default=func.now())
    uploaded_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))

    # Processing state (the only mutable part)
    processing_status: Mapped[ProcessingStatus] = mapped_column(
        enum_type(ProcessingStatus), default=ProcessingStatus.UPLOADED, index=True
    )
    ocr_status: Mapped[OcrStatus] = mapped_column(enum_type(OcrStatus), default=OcrStatus.PENDING)
    page_count: Mapped[int | None]
    pages_done: Mapped[int] = mapped_column(default=0)
    heartbeat_at: Mapped[datetime | None]
    parsed_at: Mapped[datetime | None]
    parse_error: Mapped[str | None] = mapped_column(Text)
    parse_warnings: Mapped[JSONList | None]

    document: Mapped[Document] = relationship(back_populates="versions")
    pages: Mapped[list["DocumentPage"]] = relationship(
        back_populates="document_version", order_by="DocumentPage.page_number"
    )


class DocumentPage(IdMixin, CreatedAtMixin, Base):
    """One PDF page, image, spreadsheet sheet, or chunk of a DOCX/CSV file."""

    __tablename__ = "document_pages"
    __table_args__ = (
        UniqueConstraint("document_version_id", "page_number"),
        Index("ix_document_pages_search", "search_vector", postgresql_using="gin"),
    )

    document_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("document_versions.id"), index=True)
    page_index: Mapped[int]  # original 0-based index in the file
    page_number: Mapped[int]  # 1-based, page_index + 1
    printed_page_label: Mapped[str | None] = mapped_column(String(40))  # as printed on the page, if detected
    text: Mapped[str] = mapped_column(Text, default="")
    extraction_method: Mapped[str] = mapped_column(String(40))  # pymupdf_text, tesseract_ocr, openpyxl, docx, csv, failed
    is_scanned: Mapped[bool] = mapped_column(default=False)
    ocr_used: Mapped[bool] = mapped_column(default=False)
    ocr_confidence: Mapped[float | None]  # 0..1, mean word confidence
    char_count: Mapped[int] = mapped_column(default=0)
    width: Mapped[float | None]  # PDF points
    height: Mapped[float | None]
    image_key: Mapped[str | None] = mapped_column(String(1024))  # storage key of the rendered page image
    layout: Mapped[JSONDict | None]  # {"coord_system", "lines": [...], "words": [[x0,y0,x1,y1,text,line_id]]}
    warnings: Mapped[JSONList | None]
    search_vector: Mapped[Any] = deferred(
        mapped_column(TSVECTOR, Computed("to_tsvector('english', \"text\")", persisted=True))
    )

    document_version: Mapped[DocumentVersion] = relationship(back_populates="pages")
    tables: Mapped[list["DocumentTable"]] = relationship(
        back_populates="page", order_by="DocumentTable.table_index"
    )


class DocumentTable(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "document_tables"
    __table_args__ = (UniqueConstraint("page_id", "table_index"),)

    document_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("document_versions.id"), index=True)
    page_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("document_pages.id"), index=True)
    page_number: Mapped[int]
    table_index: Mapped[int]  # position on the page
    extraction_method: Mapped[str] = mapped_column(String(40))  # pdfplumber_lines, pdfplumber_text, openpyxl, docx, csv
    bbox: Mapped[JSONDict | None]  # {"x0","y0","x1","y1"} in PDF points, top-left origin
    n_rows: Mapped[int]
    n_cols: Mapped[int]
    rows: Mapped[JSONList]  # list of rows, each a list of cell strings
    cell_bboxes: Mapped[JSONList | None]  # same shape as rows, each [x0,y0,x1,y1] or null
    label: Mapped[str | None] = mapped_column(String(200))  # sheet name, etc.

    page: Mapped[DocumentPage] = relationship(back_populates="tables")
