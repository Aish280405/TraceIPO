"""Document processing pipeline: one stored file in, pages, tables, text, boxes and page images out.

Properties
* Page by page. Only one page is parsed at a time, so a 554-page RHP never sits in memory.
* Idempotent. Re-running skips pages already stored (unique on version + page number). A finished
  version is a no-op unless `force` is set. Active-job uniqueness is enforced by a partial unique index.
* Resumable. Progress is committed every `page_commit_batch` pages with a heartbeat. After a crash, a
  retry continues from the last committed batch. A claim whose heartbeat is stale can be taken over.
* Failure reporting. Permanent problems (corrupt or encrypted file) mark the version `failed` with a
  readable message. Temporary problems (storage, database) raise TransientProcessingError for Celery to
  retry. Failures on single pages are recorded on the page and do not stop the document.
* Restricted documents are parsed here by local deterministic code only. Nothing in this module
  talks to an AI provider.
"""

import tempfile
import uuid
from pathlib import Path
from typing import Any

import structlog
from sqlalchemy import and_, delete, func, or_, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import NotFoundError, ParseError, StorageError, TransientProcessingError
from app.documents.parsers import ParsedPage, open_parser
from app.models import DocumentPage, DocumentTable, DocumentVersion, ProcessingJob
from app.models.enums import JobStatus, OcrStatus, ProcessingStatus
from app.services.audit import AuditService
from app.storage.base import StorageBackend

log = structlog.get_logger(__name__)
MAX_WARNINGS = 50


def _claim(db: Session, version_id: uuid.UUID, settings: Settings, force: bool) -> bool:
    """Atomically take ownership. Fails if another worker holds a fresh claim."""
    stale = func.now() - func.make_interval(0, 0, 0, 0, 0, 0, settings.processing_stale_seconds)
    claimable = [ProcessingStatus.UPLOADED, ProcessingStatus.QUEUED, ProcessingStatus.FAILED]
    if force:
        claimable.append(ProcessingStatus.PARSED)
    result = db.execute(
        update(DocumentVersion)
        .where(
            DocumentVersion.id == version_id,
            or_(
                DocumentVersion.processing_status.in_(claimable),
                and_(DocumentVersion.processing_status == ProcessingStatus.PROCESSING, DocumentVersion.heartbeat_at < stale),
            ),
        )
        .values(processing_status=ProcessingStatus.PROCESSING, heartbeat_at=func.now(), parse_error=None)
        .returning(DocumentVersion.id)
    )
    claimed = result.first() is not None
    db.commit()
    return claimed


def _set_job(db: Session, job_id: uuid.UUID | None, **values: Any) -> None:
    if job_id:
        db.execute(update(ProcessingJob).where(ProcessingJob.id == job_id).values(**values))


def _progress(db: Session, version_id: uuid.UUID, job_id: uuid.UUID | None, done: int, total: int) -> None:
    db.execute(
        update(DocumentVersion)
        .where(DocumentVersion.id == version_id)
        .values(pages_done=done, heartbeat_at=func.now())
    )
    _set_job(db, job_id, progress=int(100 * done / max(total, 1)))
    db.commit()
    db.expunge_all()


def fail(db: Session, version_id: uuid.UUID, job_id: uuid.UUID | None, message: str) -> None:
    """Record a permanent failure so users and operators can see why."""
    db.rollback()
    case_id = db.scalar(select(DocumentVersion.case_id).where(DocumentVersion.id == version_id))
    db.execute(
        update(DocumentVersion)
        .where(DocumentVersion.id == version_id)
        .values(processing_status=ProcessingStatus.FAILED, parse_error=message[:2000], heartbeat_at=None)
    )
    _set_job(db, job_id, status=JobStatus.FAILED, error=message[:2000], finished_at=func.now())
    AuditService(db).record(
        "document.processing_failed", "document_version", version_id, case_id=case_id, after={"error": message[:500]}
    )
    db.commit()
    log.warning("document_processing_failed", version_id=str(version_id), error=message)


def _release(db: Session, version_id: uuid.UUID, message: str) -> None:
    """Give the claim back after a temporary failure so a retry can pick the work up."""
    db.rollback()
    db.execute(
        update(DocumentVersion)
        .where(DocumentVersion.id == version_id)
        .values(processing_status=ProcessingStatus.QUEUED, parse_error=f"Temporary failure, will retry: {message}"[:2000])
    )
    db.commit()


def _page_prefix(storage_key: str) -> str:
    return storage_key.rsplit("/", 1)[0] + "/pages"


def _purge_output(db: Session, storage: StorageBackend, version_id: uuid.UUID) -> None:
    keys = list(db.scalars(select(DocumentPage.image_key).where(DocumentPage.document_version_id == version_id)))
    db.execute(delete(DocumentTable).where(DocumentTable.document_version_id == version_id))
    db.execute(delete(DocumentPage).where(DocumentPage.document_version_id == version_id))
    db.commit()
    for key in keys:
        if key:
            storage.delete(key)


def _failed_page(index: int, exc: Exception) -> ParsedPage:
    return ParsedPage(index, "", "failed", warnings=[f"Page could not be parsed ({type(exc).__name__}: {exc})"[:300]])


def _store_page(db: Session, storage: StorageBackend, version: dict[str, Any], parsed: ParsedPage) -> None:
    image_key = None
    if parsed.image_jpeg:
        image_key = f"{_page_prefix(version['storage_key'])}/{parsed.page_index + 1:04d}.jpg"
        storage.put(image_key, parsed.image_jpeg, "image/jpeg")
    page = DocumentPage(
        document_version_id=version["id"],
        page_index=parsed.page_index,
        page_number=parsed.page_index + 1,
        printed_page_label=parsed.printed_label,
        text=parsed.text.replace("\x00", ""),
        extraction_method=parsed.method,
        is_scanned=parsed.is_scanned,
        ocr_used=parsed.ocr_used,
        ocr_confidence=parsed.ocr_confidence,
        char_count=len(parsed.text),
        width=parsed.width,
        height=parsed.height,
        image_key=image_key,
        layout=parsed.layout,
        warnings=parsed.warnings or None,
    )
    db.add(page)
    db.flush()
    for i, t in enumerate(parsed.tables):
        db.add(
            DocumentTable(
                document_version_id=version["id"],
                page_id=page.id,
                page_number=page.page_number,
                table_index=i,
                extraction_method=t.method,
                bbox=t.bbox,
                n_rows=len(t.rows),
                n_cols=max((len(r) for r in t.rows), default=0),
                rows=t.rows,
                cell_bboxes=t.cell_bboxes,
                label=t.label,
            )
        )


def run(
    db: Session,
    storage: StorageBackend,
    settings: Settings,
    version_id: uuid.UUID,
    job_id: uuid.UUID | None = None,
    force: bool = False,
) -> str:
    """Process one document version. Returns "parsed", "noop", "busy" or "failed".

    Raises TransientProcessingError for temporary failures (the caller may retry)."""
    row = db.execute(
        select(
            DocumentVersion.id,
            DocumentVersion.case_id,
            DocumentVersion.storage_key,
            DocumentVersion.detected_type,
            DocumentVersion.processing_status,
        ).where(DocumentVersion.id == version_id)
    ).first()
    if row is None:
        raise NotFoundError("Document version not found")
    version = row._asdict()
    if version["processing_status"] == ProcessingStatus.PARSED and not force:
        _set_job(db, job_id, status=JobStatus.SUCCEEDED, progress=100, finished_at=func.now())
        db.commit()
        return "noop"
    if not _claim(db, version_id, settings, force):
        log.info("document_busy", version_id=str(version_id))
        return "busy"
    _set_job(db, job_id, status=JobStatus.RUNNING, started_at=func.coalesce(ProcessingJob.started_at, func.now()), error=None)
    db.commit()
    try:
        _process(db, storage, settings, version, job_id, force)
        return "parsed"
    except ParseError as exc:
        fail(db, version_id, job_id, str(exc))
        return "failed"
    except (StorageError, OperationalError, TransientProcessingError, OSError) as exc:
        _release(db, version_id, f"{type(exc).__name__}: {exc}")
        raise TransientProcessingError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        log.exception("document_processing_error", version_id=str(version_id))
        fail(db, version_id, job_id, f"Unexpected error ({type(exc).__name__}). See worker logs.")
        return "failed"


def _process(
    db: Session, storage: StorageBackend, settings: Settings, version: dict[str, Any], job_id: uuid.UUID | None, force: bool
) -> None:
    vid = version["id"]
    if force:
        _purge_output(db, storage, vid)
    with tempfile.TemporaryDirectory(prefix="traceipo-parse-") as tmp:
        source = Path(tmp) / f"source.{version['detected_type']}"
        storage.get_to_file(version["storage_key"], source)
        with open_parser(version["detected_type"], str(source), settings) as parser:
            total = parser.page_count
            if total == 0:
                raise ParseError("The document has no pages")
            if total > settings.max_pdf_pages:
                raise ParseError(f"Document has {total} pages; the limit is {settings.max_pdf_pages}")
            db.execute(update(DocumentVersion).where(DocumentVersion.id == vid).values(page_count=total))
            db.commit()

            stored = set(db.scalars(select(DocumentPage.page_index).where(DocumentPage.document_version_id == vid)))
            done = len(stored)
            since_commit = 0
            for index in range(total):
                if index in stored:
                    continue
                try:
                    parsed = parser.parse_page(index)
                except (StorageError, OperationalError, MemoryError):
                    raise
                except Exception as exc:  # noqa: BLE001  one bad page must not sink the document
                    log.warning("page_parse_failed", version_id=str(vid), page=index + 1, error=str(exc))
                    parsed = _failed_page(index, exc)
                _store_page(db, storage, version, parsed)
                done += 1
                since_commit += 1
                if since_commit >= settings.page_commit_batch:
                    _progress(db, vid, job_id, done, total)
                    since_commit = 0
            db.commit()
    _finish(db, version, job_id, total)


def _finish(db: Session, version: dict[str, Any], job_id: uuid.UUID | None, total: int) -> None:
    vid = version["id"]
    pages = db.execute(
        select(
            DocumentPage.page_number,
            DocumentPage.extraction_method,
            DocumentPage.ocr_used,
            DocumentPage.is_scanned,
            DocumentPage.warnings,
        ).where(DocumentPage.document_version_id == vid)
    ).all()
    failed = [p for p in pages if p.extraction_method == "failed"]
    if len(pages) < total or len(failed) == len(pages):
        fail(db, vid, job_id, "No page could be parsed" if failed else "Parsing ended before all pages were stored")
        return
    warnings: list[str] = []
    for p in sorted(pages, key=lambda p: p.page_number):
        for w in p.warnings or []:
            warnings.append(f"Page {p.page_number}: {w}")
    scanned = sum(1 for p in pages if p.is_scanned)
    if scanned:
        warnings.insert(0, f"{scanned} of {len(pages)} pages were scanned and read with OCR")
    ocr_used = any(p.ocr_used for p in pages)
    db.execute(
        update(DocumentVersion)
        .where(DocumentVersion.id == vid)
        .values(
            processing_status=ProcessingStatus.PARSED,
            pages_done=len(pages),
            page_count=total,
            ocr_status=OcrStatus.COMPLETED if ocr_used else OcrStatus.NOT_REQUIRED,
            parse_warnings=warnings[:MAX_WARNINGS] or None,
            parse_error=None,
            parsed_at=func.now(),
            heartbeat_at=None,
        )
    )
    _set_job(db, job_id, status=JobStatus.SUCCEEDED, progress=100, finished_at=func.now(), error=None)
    AuditService(db).record(
        "document.parsed",
        "document_version",
        vid,
        case_id=version["case_id"],
        after={"pages": len(pages), "scanned_pages": scanned, "failed_pages": len(failed)},
    )
    db.commit()
    log.info("document_parsed", version_id=str(vid), pages=len(pages), scanned=scanned, failed=len(failed))
