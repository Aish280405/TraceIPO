import uuid
from datetime import date

from sqlalchemy import ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.models.base import Base, CreatedAtMixin, IdMixin, JSONDict, TimestampMixin, enum_type
from app.models.cases import IPOCase
from app.models.enums import Confidentiality, DocumentType, OcrStatus


class Document(IdMixin, TimestampMixin, Base):
    __tablename__ = "documents"

    case_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ipo_cases.id"), index=True)
    doc_type: Mapped[DocumentType] = mapped_column(enum_type(DocumentType))
    title: Mapped[str] = mapped_column(String(300))
    confidentiality: Mapped[Confidentiality] = mapped_column(
        enum_type(Confidentiality), default=Confidentiality.CONFIDENTIAL
    )
    document_date: Mapped[date | None]  # date printed on the document, used for as-of filtering
    created_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))

    case: Mapped[IPOCase] = relationship(back_populates="documents")
    versions: Mapped[list["DocumentVersion"]] = relationship(
        back_populates="document", order_by="DocumentVersion.version_number"
    )


class DocumentVersion(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "document_versions"
    __table_args__ = (UniqueConstraint("document_id", "version_number"),)

    document_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("documents.id"), index=True)
    version_number: Mapped[int]
    storage_key: Mapped[str] = mapped_column(String(1024))
    filename: Mapped[str] = mapped_column(String(300))
    content_type: Mapped[str] = mapped_column(String(100))
    size_bytes: Mapped[int]
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    page_count: Mapped[int | None]
    ocr_status: Mapped[OcrStatus] = mapped_column(enum_type(OcrStatus), default=OcrStatus.PENDING)
    uploaded_by_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))

    document: Mapped[Document] = relationship(back_populates="versions")
    pages: Mapped[list["DocumentPage"]] = relationship(
        back_populates="document_version", order_by="DocumentPage.page_number"
    )


class DocumentPage(IdMixin, CreatedAtMixin, Base):
    __tablename__ = "document_pages"
    __table_args__ = (UniqueConstraint("document_version_id", "page_number"),)

    document_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("document_versions.id"), index=True)
    page_number: Mapped[int]  # 1-based
    text: Mapped[str] = mapped_column(Text, default="")
    ocr_used: Mapped[bool] = mapped_column(default=False)
    ocr_confidence: Mapped[float | None]
    width: Mapped[float | None]
    height: Mapped[float | None]
    layout: Mapped[JSONDict | None]  # word/line bounding boxes for source highlighting

    document_version: Mapped[DocumentVersion] = relationship(back_populates="pages")
