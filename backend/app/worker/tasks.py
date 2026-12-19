import uuid

from celery.exceptions import SoftTimeLimitExceeded

from app.core.errors import TransientProcessingError
from app.db.session import get_sessionmaker
from app.documents import pipeline
from app.storage import get_storage
from app.worker.celery_app import celery_app, settings


@celery_app.task(name="system.ping")
def ping() -> str:
    """Round-trip check used by smoke tests. Pipeline tasks (OCR, extraction, ...) arrive in later phases."""
    return "pong"


@celery_app.task(
    bind=True,
    name="documents.process_version",
    acks_late=True,
    max_retries=settings.parse_max_retries,
    soft_time_limit=settings.parse_time_limit_seconds,
    time_limit=settings.parse_time_limit_seconds + 120,
)
def process_document_version(self, version_id: str, job_id: str | None = None, force: bool = False) -> str:
    """Parse one document version. Safe to run twice: the pipeline claims the version atomically and
    skips pages that are already stored."""
    vid = uuid.UUID(version_id)
    jid = uuid.UUID(job_id) if job_id else None
    with get_sessionmaker()() as db:
        try:
            return pipeline.run(db, get_storage(), settings, vid, jid, force)
        except TransientProcessingError as exc:
            if self.request.retries >= self.max_retries:
                pipeline.fail(db, vid, jid, f"Gave up after {self.request.retries} retries: {exc}")
                return "failed"
            raise self.retry(exc=exc, countdown=min(30 * 2**self.request.retries, 600)) from exc
        except SoftTimeLimitExceeded:
            pipeline.fail(db, vid, jid, f"Processing exceeded the {settings.parse_time_limit_seconds}s time limit")
            return "failed"


@celery_app.task(
    bind=True,
    name="extraction.execute_run",
    acks_late=True,
    max_retries=settings.parse_max_retries,
    soft_time_limit=1800,
    time_limit=1900,
)
def execute_extraction_run(self, run_id: str) -> str:
    """Run one extraction group. Model errors are handled inside the engine (recorded per request);
    only database or storage trouble is retried here."""
    from app.extraction.engine import ExtractionEngine

    rid = uuid.UUID(run_id)
    with get_sessionmaker()() as db:
        try:
            return ExtractionEngine(db, settings).execute(rid)
        except TransientProcessingError as exc:
            if self.request.retries >= self.max_retries:
                from sqlalchemy import update

                from app.models import ExtractionRun
                from app.models.enums import ExtractionRunStatus

                db.execute(update(ExtractionRun).where(ExtractionRun.id == rid).values(
                    status=ExtractionRunStatus.FAILED, error=f"Gave up after {self.request.retries} retries: {exc}"[:2000]))  # fmt: skip
                db.commit()
                return "failed"
            raise self.retry(exc=exc, countdown=min(30 * 2**self.request.retries, 600)) from exc
