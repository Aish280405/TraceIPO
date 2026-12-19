"""How processing jobs reach a worker. Behind an interface so tests can run jobs inline."""

import uuid
from typing import Protocol


class JobDispatcher(Protocol):
    def dispatch(self, version_id: uuid.UUID, job_id: uuid.UUID, force: bool = False) -> str | None: ...

    def dispatch_extraction(self, run_id: uuid.UUID) -> str | None: ...


class CeleryDispatcher:
    def dispatch(self, version_id: uuid.UUID, job_id: uuid.UUID, force: bool = False) -> str | None:
        from app.worker.tasks import process_document_version

        result = process_document_version.apply_async(
            args=[str(version_id), str(job_id), force], task_id=str(job_id)
        )
        return result.id


    def dispatch_extraction(self, run_id: uuid.UUID) -> str | None:
        from app.worker.tasks import execute_extraction_run

        return execute_extraction_run.apply_async(args=[str(run_id)], task_id=str(run_id)).id


class InlineDispatcher:
    """Runs the pipeline in the calling process. For tests and local debugging only."""

    def dispatch(self, version_id: uuid.UUID, job_id: uuid.UUID, force: bool = False) -> str | None:
        from app.core.config import get_settings
        from app.db.session import get_sessionmaker
        from app.documents import pipeline
        from app.storage import get_storage

        with get_sessionmaker()() as db:
            pipeline.run(db, get_storage(), get_settings(), version_id, job_id, force)
        return None

    def dispatch_extraction(self, run_id: uuid.UUID) -> str | None:
        from app.core.config import get_settings
        from app.db.session import get_sessionmaker
        from app.extraction.engine import ExtractionEngine

        with get_sessionmaker()() as db:
            ExtractionEngine(db, get_settings()).execute(run_id)
        return None
