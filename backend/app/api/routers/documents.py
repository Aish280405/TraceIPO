import uuid
from datetime import date, datetime
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, Request, UploadFile, status
from fastapi.responses import FileResponse, Response
from sqlalchemy import func, select

from app.api.deps import DbSession, DocumentServiceDep, StorageDep, client_ip, require_permission
from app.core.errors import DomainValidationError, NotFoundError
from app.core.permissions import Permission
from app.documents.locate import locate, text_in_bbox
from app.models import DocumentPage, DocumentTable, User
from app.models.enums import Confidentiality, DocumentType
from app.schemas.documents import (
    CitationMatch,
    CitationOut,
    DocumentOut,
    DocumentVersionOut,
    PageDetail,
    PageList,
    PageSummary,
    RegionOut,
    SearchHit,
    TableOut,
)

router = APIRouter(tags=["documents"])
Reader = Depends(require_permission(Permission.DOCUMENT_READ))
Uploader = Depends(require_permission(Permission.DOCUMENT_UPLOAD))

COORD_SYSTEM = "pdf_points_top_left"


# -- upload and metadata ---------------------------------------------------------------------------
@router.post(
    "/cases/{case_id}/documents",
    response_model=DocumentVersionOut,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a document to a case",
    description=(
        "Validates size, extension and file signature, stores the original immutably, then queues parsing. "
        "Policy and exposure documents are always classified `restricted`. "
        "An identical file already in the case returns 409 `duplicate_document`."
    ),
)
def upload_document(
    request: Request,
    case_id: uuid.UUID,
    docs: DocumentServiceDep,
    file: Annotated[UploadFile, File(description="PDF, XLSX, DOCX, CSV, PNG or JPEG")],
    doc_type: Annotated[DocumentType, Form()],
    source_owner: Annotated[str, Form(max_length=200, description="Who issued or supplied the document")],
    title: Annotated[str | None, Form(max_length=300)] = None,
    publication_date: Annotated[date | None, Form(description="Date printed on the document")] = None,
    retrieved_at: Annotated[datetime | None, Form(description="When the file was obtained; defaults to now")] = None,
    confidentiality: Annotated[Confidentiality | None, Form()] = None,
    actor: User = Uploader,
):
    return docs.upload(
        case_id=case_id, file=file.file, filename=file.filename, content_type=file.content_type, doc_type=doc_type,
        source_owner=source_owner, title=title, publication_date=publication_date, retrieved_at=retrieved_at,
        requested_confidentiality=confidentiality, actor=actor, ip=client_ip(request),
    )  # fmt: skip


@router.post(
    "/documents/{document_id}/versions",
    response_model=DocumentVersionOut,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a new version of an existing document",
)
def upload_version(
    request: Request,
    document_id: uuid.UUID,
    docs: DocumentServiceDep,
    db: DbSession,
    file: Annotated[UploadFile, File()],
    publication_date: Annotated[date | None, Form()] = None,
    retrieved_at: Annotated[datetime | None, Form()] = None,
    actor: User = Uploader,
):
    from app.models import Document

    doc = db.get(Document, document_id)
    if doc is None:
        raise NotFoundError("Document not found")
    return docs.upload(
        case_id=doc.case_id, file=file.file, filename=file.filename, content_type=file.content_type, doc_type=None,
        source_owner=None, title=None, publication_date=publication_date, retrieved_at=retrieved_at,
        requested_confidentiality=None, actor=actor, ip=client_ip(request), document_id=document_id,
    )  # fmt: skip


@router.get("/cases/{case_id}/documents", response_model=list[DocumentOut], summary="List a case's documents")
def list_case_documents(
    case_id: uuid.UUID,
    docs: DocumentServiceDep,
    include_after_as_of: Annotated[bool, Query(description="Include documents published after the as-of date")] = False,
    _: User = Reader,
):
    return docs.list_for_case(case_id, include_after_as_of)


@router.get("/documents/{document_id}", response_model=DocumentOut, summary="Document with all versions")
def get_document(document_id: uuid.UUID, docs: DocumentServiceDep, _: User = Reader):
    return docs.document_view(document_id)


@router.get("/document-versions/{version_id}", response_model=DocumentVersionOut, summary="Version metadata and progress")
def get_version(version_id: uuid.UUID, docs: DocumentServiceDep, _: User = Reader):
    return docs.version_view(version_id)


@router.post(
    "/document-versions/{version_id}/reprocess",
    response_model=DocumentVersionOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Retry parsing (resumes) or force a full re-parse",
)
def reprocess(
    version_id: uuid.UUID,
    docs: DocumentServiceDep,
    force: Annotated[bool, Query(description="Discard parsed pages and parse again")] = False,
    actor: User = Uploader,
):
    return docs.reprocess(version_id, actor, force)


@router.get("/document-versions/{version_id}/file", summary="Download the original file")
def download_original(version_id: uuid.UUID, docs: DocumentServiceDep, background: BackgroundTasks, _: User = Reader):
    version, _doc, _case = docs.version(version_id)
    path = docs.download_original(version)
    background.add_task(lambda p=path: (p.unlink(missing_ok=True), p.parent.rmdir()))
    return FileResponse(path, filename=version.original_filename, media_type="application/octet-stream")


# -- pages -----------------------------------------------------------------------------------------
def _summary(p: DocumentPage, tables: int) -> PageSummary:
    return PageSummary(
        page_number=p.page_number, page_index=p.page_index, printed_page_label=p.printed_page_label,
        extraction_method=p.extraction_method, is_scanned=p.is_scanned, ocr_used=p.ocr_used,
        ocr_confidence=p.ocr_confidence, char_count=p.char_count, width=p.width, height=p.height,
        has_image=bool(p.image_key), table_count=tables, warnings=p.warnings,
    )  # fmt: skip


@router.get("/document-versions/{version_id}/pages", response_model=PageList, summary="List parsed pages")
def list_pages(
    version_id: uuid.UUID,
    docs: DocumentServiceDep,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    _: User = Reader,
):
    docs.version(version_id)
    total = db.scalar(select(func.count()).select_from(DocumentPage).where(DocumentPage.document_version_id == version_id))
    pages = db.scalars(
        select(DocumentPage)
        .where(DocumentPage.document_version_id == version_id)
        .order_by(DocumentPage.page_number)
        .limit(limit)
        .offset(offset)
        .execution_options(populate_existing=True)
    ).all()
    counts = docs.table_counts(version_id)
    return PageList(items=[_summary(p, counts.get(p.page_number, 0)) for p in pages], total=total or 0, limit=limit, offset=offset)


@router.get("/document-versions/{version_id}/pages/{page_number}", response_model=PageDetail, summary="Page text and line boxes")
def get_page(
    version_id: uuid.UUID,
    page_number: int,
    docs: DocumentServiceDep,
    include_words: Annotated[bool, Query(description="Include word-level boxes")] = False,
    _: User = Reader,
):
    docs.version(version_id)
    p = docs.page(version_id, page_number)
    layout = p.layout or {}
    return PageDetail(
        **_summary(p, docs.table_counts(version_id).get(p.page_number, 0)).model_dump(),
        text=p.text, coord_system=layout.get("coord_system", COORD_SYSTEM), lines=layout.get("lines", []),
        words=layout.get("words", []) if include_words else None,
        image_url=f"/api/v1/document-versions/{version_id}/pages/{page_number}/image" if p.image_key else None,
    )  # fmt: skip


@router.get(
    "/document-versions/{version_id}/pages/{page_number}/image",
    responses={200: {"content": {"image/jpeg": {}}}},
    summary="Rendered page image (JPEG)",
)
def page_image(version_id: uuid.UUID, page_number: int, docs: DocumentServiceDep, storage: StorageDep, _: User = Reader):
    docs.version(version_id)
    p = docs.page(version_id, page_number)
    if not p.image_key:
        raise NotFoundError("This page has no image")
    return Response(storage.get(p.image_key), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


def _table_out(t: DocumentTable, page: DocumentPage | None) -> TableOut:
    norm = None
    if t.bbox and page and page.width and page.height:
        norm = {"x0": t.bbox["x0"] / page.width, "y0": t.bbox["y0"] / page.height,
                "x1": t.bbox["x1"] / page.width, "y1": t.bbox["y1"] / page.height}  # fmt: skip
    return TableOut(
        id=t.id, page_number=t.page_number, table_index=t.table_index, extraction_method=t.extraction_method,
        label=t.label, bbox=t.bbox, bbox_norm=norm, n_rows=t.n_rows, n_cols=t.n_cols, rows=t.rows,
        cell_bboxes=t.cell_bboxes,
    )  # fmt: skip


@router.get("/document-versions/{version_id}/pages/{page_number}/tables", response_model=list[TableOut], summary="Tables on a page")
def page_tables(version_id: uuid.UUID, page_number: int, docs: DocumentServiceDep, db: DbSession, _: User = Reader):
    docs.version(version_id)
    page = docs.page(version_id, page_number)
    rows = db.scalars(select(DocumentTable).where(DocumentTable.page_id == page.id).order_by(DocumentTable.table_index))
    return [_table_out(t, page) for t in rows]


@router.get("/document-versions/{version_id}/tables", response_model=list[TableOut], summary="All tables in a document")
def all_tables(
    version_id: uuid.UUID,
    docs: DocumentServiceDep,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    _: User = Reader,
):
    docs.version(version_id)
    stmt = (
        select(DocumentTable, DocumentPage)
        .join(DocumentPage, DocumentPage.id == DocumentTable.page_id)
        .where(DocumentTable.document_version_id == version_id)
        .order_by(DocumentTable.page_number, DocumentTable.table_index)
        .limit(limit)
        .offset(offset)
    )
    return [_table_out(t, p) for t, p in db.execute(stmt).all()]


# -- citations -------------------------------------------------------------------------------------
@router.get(
    "/document-versions/{version_id}/citations",
    response_model=CitationOut,
    summary="Locate a phrase on a page and return citation coordinates",
    description=(
        "Coordinates are PDF points from the top-left of the page. `bbox_norm` is the same box as fractions "
        "of page width and height, for drawing on the page image at any size."
    ),
)
def citation(
    version_id: uuid.UUID,
    docs: DocumentServiceDep,
    page: Annotated[int, Query(ge=1)],
    text: Annotated[str, Query(min_length=1, max_length=500)],
    _: User = Reader,
):
    version, _doc, _case = docs.version(version_id)
    p = docs.page(version_id, page)
    words = (p.layout or {}).get("words")
    if not words or not p.width or not p.height:
        raise DomainValidationError("This page has no coordinates (spreadsheets, CSV and DOCX are cited by table cell)")
    w, h = p.width, p.height
    matches = [
        CitationMatch(
            text=m.text, bbox=m.bbox, line_boxes=m.line_boxes,
            bbox_norm=[round(m.bbox[0] / w, 5), round(m.bbox[1] / h, 5), round(m.bbox[2] / w, 5), round(m.bbox[3] / h, 5)],
        )
        for m in locate(words, text)
    ]  # fmt: skip
    return CitationOut(
        document_version_id=version_id, sha256=version.sha256, page_number=page, printed_page_label=p.printed_page_label,
        page_width=w, page_height=h, coord_system=COORD_SYSTEM, query=text, matches=matches,
    )  # fmt: skip


@router.get(
    "/document-versions/{version_id}/pages/{page_number}/region",
    response_model=RegionOut,
    summary="Text inside a rectangle (to verify a citation box)",
)
def region_text(
    version_id: uuid.UUID,
    page_number: int,
    docs: DocumentServiceDep,
    bbox: Annotated[str, Query(description="x0,y0,x1,y1 in PDF points")],
    _: User = Reader,
):
    docs.version(version_id)
    p = docs.page(version_id, page_number)
    try:
        box = [float(v) for v in bbox.split(",")]
        if len(box) != 4:
            raise ValueError
    except ValueError as exc:
        raise DomainValidationError("bbox must be four numbers: x0,y0,x1,y1") from exc
    return RegionOut(page_number=page_number, bbox=box, text=text_in_bbox((p.layout or {}).get("words", []), box))


@router.get(
    "/document-versions/{version_id}/search",
    response_model=list[SearchHit],
    summary="Full-text search within a document",
    description="Lets extraction fetch only the relevant pages of a 500+ page document instead of the whole text.",
)
def search_pages(
    version_id: uuid.UUID,
    docs: DocumentServiceDep,
    db: DbSession,
    q: Annotated[str, Query(min_length=2, max_length=200)],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
    _: User = Reader,
):
    docs.version(version_id)
    query = func.websearch_to_tsquery("english", q)
    rank = func.ts_rank(DocumentPage.search_vector, query)
    stmt = (
        select(
            DocumentPage.page_number,
            DocumentPage.printed_page_label,
            func.ts_headline("english", DocumentPage.text, query, "MaxWords=30, MinWords=10, MaxFragments=1"),
            rank,
        )
        .where(DocumentPage.document_version_id == version_id, DocumentPage.search_vector.op("@@")(query))
        .order_by(rank.desc(), DocumentPage.page_number)
        .limit(limit)
    )
    return [SearchHit(page_number=n, printed_page_label=lbl, snippet=snip, rank=float(r)) for n, lbl, snip, r in db.execute(stmt)]
