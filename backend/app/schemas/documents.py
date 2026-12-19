import uuid
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel

from app.models.enums import Confidentiality, DocumentType, ProcessingStatus


class JobOut(BaseModel):
    id: uuid.UUID
    status: str
    progress: int
    error: str | None
    started_at: datetime | None
    finished_at: datetime | None


class DocumentVersionOut(BaseModel):
    id: uuid.UUID  # document version id
    document_id: uuid.UUID
    case_id: uuid.UUID
    version_number: int
    original_filename: str
    document_type: DocumentType
    title: str
    source_owner: str
    confidentiality: Confidentiality
    ai_eligible: bool
    publication_date: date | None
    after_as_of_date: bool  # published after the case's locked as-of date
    retrieved_at: datetime
    ingested_at: datetime
    sha256: str
    size_bytes: int
    detected_type: str
    processing_status: ProcessingStatus
    pages_total: int | None
    pages_done: int
    progress_pct: int
    parse_error: str | None
    parse_warnings: list[str] | None
    parsed_at: datetime | None
    job: JobOut | None = None


class DocumentOut(BaseModel):
    id: uuid.UUID
    case_id: uuid.UUID
    document_type: DocumentType
    title: str
    source_owner: str
    confidentiality: Confidentiality
    ai_eligible: bool
    versions: list[DocumentVersionOut]


class PageSummary(BaseModel):
    page_number: int
    page_index: int
    printed_page_label: str | None
    extraction_method: str
    is_scanned: bool
    ocr_used: bool
    ocr_confidence: float | None
    char_count: int
    width: float | None
    height: float | None
    has_image: bool
    table_count: int
    warnings: list[str] | None


class PageDetail(PageSummary):
    text: str
    coord_system: str
    lines: list[dict[str, Any]]
    words: list[list[Any]] | None = None
    image_url: str | None


class PageList(BaseModel):
    items: list[PageSummary]
    total: int
    limit: int
    offset: int


class TableOut(BaseModel):
    id: uuid.UUID
    page_number: int
    table_index: int
    extraction_method: str
    label: str | None
    bbox: dict[str, float] | None
    bbox_norm: dict[str, float] | None
    n_rows: int
    n_cols: int
    rows: list[list[str]]
    cell_bboxes: list[list[list[float] | None]] | None


class CitationMatch(BaseModel):
    text: str
    bbox: list[float]
    bbox_norm: list[float]
    line_boxes: list[list[float]]


class CitationOut(BaseModel):
    document_version_id: uuid.UUID
    sha256: str
    page_number: int
    printed_page_label: str | None
    page_width: float
    page_height: float
    coord_system: str
    query: str
    matches: list[CitationMatch]


class RegionOut(BaseModel):
    page_number: int
    bbox: list[float]
    text: str


class SearchHit(BaseModel):
    page_number: int
    printed_page_label: str | None
    snippet: str
    rank: float
