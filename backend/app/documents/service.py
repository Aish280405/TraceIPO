import tempfile
import uuid
from datetime import UTC, date, datetime
from pathlib import Path
from typing import BinaryIO

import structlog
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.classification import is_ai_eligible, resolve_confidentiality
from app.core.config import Settings
from app.core.errors import ConflictError, DomainValidationError, DuplicateDocumentError, NotFoundError
from app.documents.dispatch import JobDispatcher
from app.documents.validation import validate_upload
from app.models import Document, DocumentPage, DocumentTable, DocumentVersion, IPOCase, ProcessingJob, User
from app.models.enums import Confidentiality, DocumentType, JobStatus, JobType, ProcessingStatus
from app.schemas.documents import DocumentOut, DocumentVersionOut, JobOut
from app.services.audit import AuditService
from app.storage.base import StorageBackend

log = structlog.get_logger(__name__)


def version_out(version: DocumentVersion, doc: Document, case: IPOCase, job: ProcessingJob | None = None) -> DocumentVersionOut:
    total = version.page_count
    pct = 100 if version.processing_status == ProcessingStatus.PARSED else (
        int(100 * version.pages_done / total) if total else 0
    )
    return DocumentVersionOut(
        id=version.id,
        document_id=doc.id,
        case_id=version.case_id,
        version_number=version.version_number,
        original_filename=version.original_filename,
        document_type=doc.doc_type,
        title=doc.title,
        source_owner=doc.source_owner,
        confidentiality=doc.confidentiality,
        ai_eligible=is_ai_eligible(doc.doc_type, doc.confidentiality),
        publication_date=version.publication_date,
        after_as_of_date=bool(version.publication_date and version.publication_date > case.as_of_date),
        retrieved_at=version.retrieved_at,
        ingested_at=version.ingested_at,
        sha256=version.sha256,
        size_bytes=version.size_bytes,
        detected_type=version.detected_type,
        processing_status=version.processing_status,
        pages_total=total,
        pages_done=version.pages_done,
        progress_pct=pct,
        parse_error=version.parse_error,
        parse_warnings=version.parse_warnings,
        parsed_at=version.parsed_at,
        job=JobOut(
            id=job.id, status=job.status.value, progress=job.progress, error=job.error,
            started_at=job.started_at, finished_at=job.finished_at,
        ) if job else None,
    )  # fmt: skip


class DocumentService:
    def __init__(
        self, db: Session, storage: StorageBackend, settings: Settings, audit: AuditService, dispatcher: JobDispatcher
    ):
        self.db, self.storage, self.settings, self.audit, self.dispatcher = db, storage, settings, audit, dispatcher

    # -- lookups -------------------------------------------------------------------------------
    def case(self, case_id: uuid.UUID) -> IPOCase:
        case = self.db.get(IPOCase, case_id)
        if case is None:
            raise NotFoundError("IPO case not found")
        return case

    def version(self, version_id: uuid.UUID) -> tuple[DocumentVersion, Document, IPOCase]:
        row = self.db.execute(
            select(DocumentVersion, Document, IPOCase)
            .join(Document, Document.id == DocumentVersion.document_id)
            .join(IPOCase, IPOCase.id == DocumentVersion.case_id)
            .where(DocumentVersion.id == version_id)
            .execution_options(populate_existing=True)  # a worker may have changed it since we loaded it
        ).first()
        if row is None:
            raise NotFoundError("Document version not found")
        return row[0], row[1], row[2]

    def latest_job(self, version_id: uuid.UUID) -> ProcessingJob | None:
        return self.db.scalar(
            select(ProcessingJob)
            .where(ProcessingJob.document_version_id == version_id, ProcessingJob.job_type == JobType.PARSING)
            .order_by(ProcessingJob.created_at.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        )

    def version_view(self, version_id: uuid.UUID) -> DocumentVersionOut:
        v, d, c = self.version(version_id)
        return version_out(v, d, c, self.latest_job(v.id))

    def document_view(self, document_id: uuid.UUID) -> DocumentOut:
        doc = self.db.get(Document, document_id)
        if doc is None:
            raise NotFoundError("Document not found")
        return self._document_out(doc, self.case(doc.case_id), include_after_as_of=True)

    def _document_out(self, doc: Document, case: IPOCase, include_after_as_of: bool) -> DocumentOut:
        versions = [
            version_out(v, doc, case, self.latest_job(v.id))
            for v in doc.versions
            if include_after_as_of or not (v.publication_date and v.publication_date > case.as_of_date)
        ]
        return DocumentOut(
            id=doc.id, case_id=doc.case_id, document_type=doc.doc_type, title=doc.title,
            source_owner=doc.source_owner, confidentiality=doc.confidentiality,
            ai_eligible=is_ai_eligible(doc.doc_type, doc.confidentiality), versions=versions,
        )  # fmt: skip

    def list_for_case(self, case_id: uuid.UUID, include_after_as_of: bool = False) -> list[DocumentOut]:
        case = self.case(case_id)
        docs = self.db.scalars(select(Document).where(Document.case_id == case_id).order_by(Document.created_at))
        out = [self._document_out(d, case, include_after_as_of) for d in docs.unique()]
        return [d for d in out if d.versions]  # a document with only hidden versions is hidden too

    # -- upload --------------------------------------------------------------------------------
    def upload(
        self,
        *,
        case_id: uuid.UUID,
        file: BinaryIO,
        filename: str | None,
        content_type: str | None,
        doc_type: DocumentType | None,
        source_owner: str | None,
        title: str | None,
        publication_date: date | None,
        retrieved_at: datetime | None,
        requested_confidentiality: Confidentiality | None,
        actor: User,
        ip: str | None = None,
        document_id: uuid.UUID | None = None,
    ) -> DocumentVersionOut:
        self.case(case_id)  # 404 if the case does not exist
        existing: Document | None = None
        if document_id:
            existing = self.db.get(Document, document_id)
            if existing is None or existing.case_id != case_id:
                raise NotFoundError("Document not found in this case")
            if doc_type and doc_type != existing.doc_type:
                raise DomainValidationError("A new version must keep the document type")
            doc_type = existing.doc_type
        if doc_type is None:
            raise DomainValidationError("doc_type is required")

        checked = validate_upload(filename, file, doc_type, self.settings)
        if existing is None:
            if not (source_owner and source_owner.strip()):
                raise DomainValidationError("source_owner is required")
            confidentiality = resolve_confidentiality(doc_type, requested_confidentiality)
        else:
            confidentiality = existing.confidentiality

        duplicate = self.db.execute(
            select(DocumentVersion.id, DocumentVersion.document_id, DocumentVersion.version_number,
                   DocumentVersion.original_filename)
            .where(DocumentVersion.case_id == case_id, DocumentVersion.sha256 == checked.sha256)
        ).first()  # fmt: skip
        if duplicate:
            self._reject_duplicate(case_id, checked.sha256, duplicate, actor, ip)

        retrieved = retrieved_at or datetime.now(UTC)
        if retrieved.tzinfo is None:
            retrieved = retrieved.replace(tzinfo=UTC)

        doc_id = existing.id if existing else uuid.uuid4()
        version_id = uuid.uuid4()
        if existing:
            number = (self.db.scalar(select(func.max(DocumentVersion.version_number)).where(
                DocumentVersion.document_id == doc_id)) or 0) + 1  # fmt: skip
        else:
            number = 1
        # The storage key is built only from server-generated ids. No client-supplied text reaches it.
        key = f"cases/{case_id}/documents/{doc_id}/v{number}/original.{checked.storage_extension}"
        self.storage.put(key, file, content_type=None, overwrite=False)  # immutable: never replaces an object

        try:
            if existing is None:
                self.db.add(Document(
                    id=doc_id, case_id=case_id, doc_type=doc_type,
                    title=(title or checked.original_filename.rsplit(".", 1)[0])[:300],
                    source_owner=source_owner.strip()[:200], confidentiality=confidentiality,
                    created_by_id=actor.id,
                ))  # fmt: skip
                self.db.flush()
            version = DocumentVersion(
                id=version_id, document_id=doc_id, case_id=case_id, version_number=number, storage_key=key,
                original_filename=checked.original_filename, content_type=(content_type or "")[:100],
                detected_type=checked.detected_type, size_bytes=checked.size_bytes, sha256=checked.sha256,
                publication_date=publication_date, retrieved_at=retrieved, uploaded_by_id=actor.id,
                processing_status=ProcessingStatus.QUEUED,
            )  # fmt: skip
            self.db.add(version)
            self.db.flush()  # the job has a foreign key to the version, with no ORM relationship to order inserts
            job = ProcessingJob(
                case_id=case_id, document_version_id=version_id, job_type=JobType.PARSING,
                status=JobStatus.QUEUED, created_by_id=actor.id,
                parameters={"detected_type": checked.detected_type},
            )  # fmt: skip
            self.db.add(job)
            self.db.flush()
            self.audit.record(
                "document.uploaded", "document_version", version_id, actor_id=actor.id, case_id=case_id, ip_address=ip,
                after={
                    "document_id": str(doc_id), "version": number, "type": doc_type.value,
                    "filename": checked.original_filename, "sha256": checked.sha256,
                    "confidentiality": confidentiality.value, "size_bytes": checked.size_bytes,
                },
            )  # fmt: skip
            self.db.commit()
        except IntegrityError as exc:
            self.db.rollback()
            self.storage.delete(key)  # nothing references the object
            log.warning("document_store_conflict", error=str(exc.orig)[:300])
            if "uq_document_versions_case_id_sha256" in str(exc.orig):
                dup = self.db.execute(
                    select(DocumentVersion.id, DocumentVersion.document_id, DocumentVersion.version_number,
                           DocumentVersion.original_filename)
                    .where(DocumentVersion.case_id == case_id, DocumentVersion.sha256 == checked.sha256)
                ).first()  # fmt: skip
                if dup:
                    self._reject_duplicate(case_id, checked.sha256, dup, actor, ip)
            raise ConflictError("Could not store the document because of a concurrent change. Try again.") from exc
        except Exception:
            self.db.rollback()
            self.storage.delete(key)
            raise

        self._dispatch(version_id, job.id, actor, case_id, force=False)
        return self.version_view(version_id)

    def _reject_duplicate(self, case_id, sha256, duplicate, actor: User, ip: str | None) -> None:
        details = {
            "document_id": str(duplicate.document_id), "document_version_id": str(duplicate.id),
            "version_number": duplicate.version_number, "original_filename": duplicate.original_filename,
            "sha256": sha256,
        }  # fmt: skip
        self.audit.record(
            "document.duplicate_rejected", "document_version", duplicate.id, actor_id=actor.id,
            case_id=case_id, ip_address=ip, after=details,
        )  # fmt: skip
        self.db.commit()
        raise DuplicateDocumentError("This exact file was already uploaded to this case", details)

    def _dispatch(self, version_id: uuid.UUID, job_id: uuid.UUID, actor: User | None, case_id: uuid.UUID, force: bool) -> None:
        """Queue after commit so the worker can see the rows. If the queue is down the version stays
        `uploaded`, the upload still succeeds, and reprocess can be called later."""
        try:
            task_id = self.dispatcher.dispatch(version_id, job_id, force)
            if task_id:
                self.db.query(ProcessingJob).filter(ProcessingJob.id == job_id).update({"celery_task_id": task_id})
                self.db.commit()
        except Exception as exc:  # noqa: BLE001
            self.db.rollback()
            log.error("enqueue_failed", version_id=str(version_id), error=str(exc))
            self.db.query(DocumentVersion).filter(DocumentVersion.id == version_id).update(
                {"processing_status": ProcessingStatus.UPLOADED, "parse_error": "Could not queue processing. Use reprocess."}
            )
            self.db.query(ProcessingJob).filter(ProcessingJob.id == job_id).update(
                {"status": JobStatus.FAILED, "error": "Could not queue the job"}
            )
            self.audit.record("document.enqueue_failed", "document_version", version_id, actor_id=actor.id if actor else None,
                              case_id=case_id, after={"error": type(exc).__name__})  # fmt: skip
            self.db.commit()

    # -- reprocess -----------------------------------------------------------------------------
    def reprocess(self, version_id: uuid.UUID, actor: User, force: bool = False) -> DocumentVersionOut:
        version, doc, case = self.version(version_id)
        if version.processing_status == ProcessingStatus.PARSED and not force:
            raise ConflictError("Document is already parsed. Use force=true to parse it again.")
        active = self.db.scalar(
            select(ProcessingJob).where(
                ProcessingJob.document_version_id == version_id,
                ProcessingJob.job_type == JobType.PARSING,
                ProcessingJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING]),
            )
        )
        if active:  # idempotent: one active job per version
            return self.version_view(version_id)
        job = ProcessingJob(
            case_id=version.case_id, document_version_id=version_id, job_type=JobType.PARSING,
            status=JobStatus.QUEUED, created_by_id=actor.id, parameters={"force": force},
        )  # fmt: skip
        self.db.add(job)
        if version.processing_status in (ProcessingStatus.FAILED, ProcessingStatus.UPLOADED):
            version.processing_status = ProcessingStatus.QUEUED
        self.audit.record("document.reprocess_requested", "document_version", version_id, actor_id=actor.id,
                          case_id=version.case_id, after={"force": force})  # fmt: skip
        try:
            self.db.commit()
        except IntegrityError:  # lost a race with another request: the other job is the active one
            self.db.rollback()
            return self.version_view(version_id)
        self._dispatch(version_id, job.id, actor, version.case_id, force)
        return self.version_view(version_id)

    # -- viewer reads --------------------------------------------------------------------------
    def page(self, version_id: uuid.UUID, number: int) -> DocumentPage:
        page = self.db.scalar(
            select(DocumentPage).where(DocumentPage.document_version_id == version_id, DocumentPage.page_number == number)
        )
        if page is None:
            raise NotFoundError("Page not found (it may not be parsed yet)")
        return page

    def table_counts(self, version_id: uuid.UUID) -> dict[int, int]:
        rows = self.db.execute(
            select(DocumentTable.page_number, func.count())
            .where(DocumentTable.document_version_id == version_id)
            .group_by(DocumentTable.page_number)
        ).all()
        return {n: c for n, c in rows}

    def download_original(self, version: DocumentVersion) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="traceipo-dl-"))
        dest = tmp / "file"
        self.storage.get_to_file(version.storage_key, dest)
        return dest
