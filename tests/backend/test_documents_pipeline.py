"""Processing reliability: idempotency, resume, concurrency, retries and failure reporting."""

import uuid

import pymupdf
import pytest
import synthetic as S
from sqlalchemy import func, select, text

from app.core.errors import StorageError, TransientProcessingError
from app.documents.parsers.pdf import PdfParser
from app.models import AuditEvent, DocumentPage, DocumentTable, DocumentVersion, ProcessingJob
from app.models.enums import JobStatus

API = "/api/v1/document-versions"


def _pages(db, vid):
    return db.scalar(select(func.count()).select_from(DocumentPage).where(DocumentPage.document_version_id == vid))


def test_rerun_is_a_noop_and_force_rebuilds_without_duplicates(client, upload, db, run_pipeline):
    v = upload(S.make_table_pdf(), "t.pdf").json()
    vid = uuid.UUID(v["id"])
    assert run_pipeline(vid) == "noop"
    assert _pages(db, vid) == 1
    assert db.scalar(select(func.count()).select_from(DocumentTable)) == 1
    assert run_pipeline(vid, force=True) == "parsed"
    assert _pages(db, vid) == 1 and db.scalar(select(func.count()).select_from(DocumentTable)) == 1
    assert db.get(DocumentVersion, vid).processing_status.value == "parsed"


def test_resumes_after_a_transient_failure_without_redoing_or_duplicating_pages(
    client, upload, manual_jobs, db, run_pipeline, monkeypatch
):
    v = upload(S.make_text_pdf(tuple(str(i) for i in range(1, 13))), "twelve.pdf").json()
    vid = uuid.UUID(v["id"])
    assert v["processing_status"] == "queued" and len(manual_jobs.calls) == 1

    real = PdfParser.parse_page
    parsed = []

    def flaky(self, index):
        if index == 6 and not parsed.count("recovered"):
            raise StorageError("object store hiccup")
        parsed.append(index)
        return real(self, index)

    monkeypatch.setattr(PdfParser, "parse_page", flaky)
    with pytest.raises(TransientProcessingError):
        run_pipeline(vid, page_commit_batch=4)
    db.expire_all()
    row = db.get(DocumentVersion, vid)
    assert row.processing_status.value == "queued"  # released, so a retry can claim it
    assert "will retry" in row.parse_error
    assert _pages(db, vid) == 4  # one committed batch of four; the uncommitted pages were rolled back
    assert row.pages_done == 4

    parsed.clear()
    parsed.append("recovered")
    assert run_pipeline(vid, page_commit_batch=4) == "parsed"
    assert sorted(i for i in parsed if isinstance(i, int)) == list(range(4, 12))  # pages 0-3 were not redone
    db.expire_all()
    row = db.get(DocumentVersion, vid)
    assert _pages(db, vid) == 12 and row.pages_done == 12 and row.processing_status.value == "parsed"
    assert row.parse_error is None
    numbers = list(db.scalars(select(DocumentPage.page_number).where(DocumentPage.document_version_id == vid).order_by(DocumentPage.page_number)))
    assert numbers == list(range(1, 13))


def test_progress_is_visible_while_processing(client, upload, manual_jobs, db, run_pipeline, monkeypatch):
    v = upload(S.make_text_pdf(tuple(str(i) for i in range(10))), "ten.pdf").json()
    vid = uuid.UUID(v["id"])
    seen = {}
    real = PdfParser.parse_page

    def spy(self, index):
        if index == 9:  # two batches of four have been committed by now
            from app.db.session import get_sessionmaker

            with get_sessionmaker()() as other:
                row = other.get(DocumentVersion, vid)
                seen.update(done=row.pages_done, status=row.processing_status.value, total=row.page_count)
        return real(self, index)

    monkeypatch.setattr(PdfParser, "parse_page", spy)
    run_pipeline(vid, page_commit_batch=4)
    assert seen == {"done": 8, "status": "processing", "total": 10}


def test_one_bad_page_does_not_sink_the_document(client, upload, case_ctx, monkeypatch):
    real = PdfParser.parse_page

    def sometimes_bad(self, index):
        if index == 1:
            raise ValueError("corrupt content stream")
        return real(self, index)

    monkeypatch.setattr(PdfParser, "parse_page", sometimes_bad)
    v = upload(S.make_text_pdf(("1", "2", "3")), "partly-bad.pdf").json()
    assert v["processing_status"] == "parsed"
    assert any(w.startswith("Page 2:") and "could not be parsed" in w for w in v["parse_warnings"])
    page = client.get(f"{API}/{v['id']}/pages/2", headers=case_ctx["headers"]).json()
    assert page["extraction_method"] == "failed" and page["text"] == ""


def test_corrupt_pdf_is_reported_as_failed(client, upload, case_ctx, db):
    v = upload(b"%PDF-1.7\nthis is not really a pdf\n%%EOF\n", "broken.pdf").json()
    assert v["processing_status"] == "failed", v
    assert v["parse_error"]
    assert v["job"]["status"] == "failed" and v["job"]["error"] == v["parse_error"]
    event = db.scalar(select(AuditEvent).where(AuditEvent.action == "document.processing_failed"))
    assert event and event.entity_id == v["id"]
    assert client.get(f"{API}/{v['id']}/pages", headers=case_ctx["headers"]).json()["total"] == 0


def test_encrypted_pdf_is_reported_clearly(client, upload):
    doc = pymupdf.open()
    S.add_text_page(doc, "1")
    locked = doc.tobytes(encryption=pymupdf.PDF_ENCRYPT_AES_256, user_pw="secret", owner_pw="owner")
    v = upload(locked, "locked.pdf").json()
    assert v["processing_status"] == "failed" and "password-protected" in v["parse_error"]


def test_a_fresh_claim_blocks_other_workers_but_a_stale_one_is_taken_over(client, upload, manual_jobs, db, run_pipeline):
    v = upload(S.make_text_pdf(("1", "2")), "claim.pdf").json()
    vid = uuid.UUID(v["id"])
    db.execute(text("UPDATE document_versions SET processing_status='processing', heartbeat_at=now() WHERE id=:i"), {"i": vid})
    db.commit()
    assert run_pipeline(vid) == "busy"
    assert _pages(db, vid) == 0
    db.execute(text("UPDATE document_versions SET heartbeat_at=now() - interval '2 hours' WHERE id=:i"), {"i": vid})
    db.commit()  # the worker that held it died
    assert run_pipeline(vid) == "parsed" and _pages(db, vid) == 2


def test_enqueue_is_idempotent_and_reprocess_resumes(client, upload, case_ctx, manual_jobs, db, run_pipeline):
    v = upload(S.make_text_pdf(("1",)), "q.pdf").json()
    assert v["processing_status"] == "queued"
    first_job = v["job"]["id"]
    for _ in range(3):  # repeated reprocess requests while a job is active do not stack up jobs
        r = client.post(f"{API}/{v['id']}/reprocess", headers=case_ctx["headers"])
        assert r.status_code == 202 and r.json()["job"]["id"] == first_job
    jobs = list(db.scalars(select(ProcessingJob).where(ProcessingJob.document_version_id == v["id"])))
    active = [j for j in jobs if j.status in (JobStatus.QUEUED, JobStatus.RUNNING)]
    assert len(active) == 1 and str(active[0].id) == first_job
    assert len(manual_jobs.calls) == 1
    # The database itself refuses a second active job of the same type.
    from sqlalchemy.exc import IntegrityError

    db.add(ProcessingJob(case_id=jobs[0].case_id, document_version_id=jobs[0].document_version_id, job_type=jobs[0].job_type, status=JobStatus.QUEUED))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()

    run_pipeline(v["id"], uuid.UUID(first_job))
    done = client.post(f"{API}/{v['id']}/reprocess", headers=case_ctx["headers"])
    assert done.status_code == 409  # already parsed; force is required
    forced = client.post(f"{API}/{v['id']}/reprocess?force=true", headers=case_ctx["headers"])
    assert forced.status_code == 202 and manual_jobs.calls[-1][2] is True


def test_queue_outage_does_not_lose_the_upload(client, upload, case_ctx, db):
    from app.api.deps import get_dispatcher
    from app.main import app

    class Broken:
        def dispatch(self, *a, **k):
            raise ConnectionError("redis is down")

    app.dependency_overrides[get_dispatcher] = lambda: Broken()
    r = upload(S.make_text_pdf(("1",)), "outage.pdf")
    assert r.status_code == 201
    v = r.json()
    assert v["processing_status"] == "uploaded" and "reprocess" in v["parse_error"]
    assert "document.enqueue_failed" in {e.action for e in db.scalars(select(AuditEvent))}
    from app.documents.dispatch import InlineDispatcher

    app.dependency_overrides[get_dispatcher] = lambda: InlineDispatcher()
    again = client.post(f"{API}/{v['id']}/reprocess", headers=case_ctx["headers"])
    assert again.status_code == 202 and again.json()["processing_status"] == "parsed"


def test_celery_task_runs_the_pipeline_and_gives_up_after_retries(client, upload, manual_jobs, db, monkeypatch):
    from app.documents import pipeline
    from app.worker.tasks import process_document_version

    v = upload(S.make_text_pdf(("1", "2")), "celery.pdf").json()
    job_id = v["job"]["id"]
    result = process_document_version.apply(args=[v["id"], job_id, False])
    assert result.get() == "parsed"
    db.expire_all()
    assert db.get(DocumentVersion, v["id"]).processing_status.value == "parsed"

    # Retries exhausted: the failure is recorded instead of looping forever.
    v2 = upload(S.make_text_pdf(("a", "b", "c")), "celery2.pdf").json()
    monkeypatch.setattr(pipeline, "run", lambda *a, **k: (_ for _ in ()).throw(TransientProcessingError("storage down")))
    exhausted = process_document_version.apply(args=[v2["id"], v2["job"]["id"], False], retries=process_document_version.max_retries)
    assert exhausted.get() == "failed"
    db.expire_all()
    row = db.get(DocumentVersion, v2["id"])
    assert row.processing_status.value == "failed" and "Gave up after" in row.parse_error
