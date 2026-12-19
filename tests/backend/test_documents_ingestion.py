import hashlib
import uuid
from datetime import UTC, datetime

import pytest
import synthetic as S
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from app.core.errors import ObjectExistsError
from app.models import AuditEvent, DocumentVersion
from app.storage import get_storage


def test_upload_and_parse_text_pdf(client, upload, case_ctx):
    """Acceptance: upload and parse a text-based PDF, capturing the full metadata record."""
    data = S.make_text_pdf()
    r = upload(data, "rhp-synthetic.pdf", publication_date="2026-10-12", retrieved_at="2026-10-13T09:30:00+05:30")
    assert r.status_code == 201, r.text
    v = r.json()
    assert uuid.UUID(v["id"]) and uuid.UUID(v["document_id"])  # document id
    assert v["case_id"] == case_ctx["case_id"]  # IPO case id
    assert v["original_filename"] == "rhp-synthetic.pdf"
    assert v["document_type"] == "rhp"
    assert v["source_owner"] == "Synthetic Issuer"
    assert v["publication_date"] == "2026-10-12"
    assert datetime.fromisoformat(v["retrieved_at"]) == datetime(2026, 10, 13, 4, 0, tzinfo=UTC)  # same instant
    assert v["ingested_at"]
    assert v["confidentiality"] == "public" and v["ai_eligible"] is True
    assert v["sha256"] == hashlib.sha256(data).hexdigest()
    assert v["size_bytes"] == len(data) and v["detected_type"] == "pdf"
    assert v["version_number"] == 1
    assert v["processing_status"] == "parsed" and v["progress_pct"] == 100
    assert v["pages_total"] == v["pages_done"] == 4
    assert v["job"]["status"] == "succeeded"

    pages = client.get(f"/api/v1/document-versions/{v['id']}/pages", headers=case_ctx["headers"]).json()
    assert pages["total"] == 4
    first = pages["items"][0]
    assert first["page_number"] == 1 and first["page_index"] == 0
    assert [p["printed_page_label"] for p in pages["items"]] == ["i", "ii", "1", "2"]  # printed differs from PDF index
    assert first["extraction_method"] == "pymupdf_text" and first["is_scanned"] is False and first["has_image"]

    page = client.get(f"/api/v1/document-versions/{v['id']}/pages/1", headers=case_ctx["headers"]).json()
    assert S.PRICE_BAND_TEXT in page["text"]
    assert page["lines"] and all(len(ln["bbox"]) == 4 for ln in page["lines"])


def test_original_is_stored_immutably(client, upload, case_ctx, db):
    data = S.make_text_pdf()
    v = upload(data).json()
    row = db.get(DocumentVersion, uuid.UUID(v["id"]))
    storage = get_storage()
    assert row.storage_key == f"cases/{case_ctx['case_id']}/documents/{v['document_id']}/v1/original.pdf"
    assert storage.get(row.storage_key) == data
    with pytest.raises(ObjectExistsError):
        storage.put(row.storage_key, b"tampered", overwrite=False)
    assert storage.get(row.storage_key) == data
    download = client.get(f"/api/v1/document-versions/{v['id']}/file", headers=case_ctx["headers"])
    assert download.status_code == 200 and download.content == data
    # The database also refuses to change or remove the file's identity.
    for sql in ("UPDATE document_versions SET sha256 = repeat('0', 64)", "UPDATE document_versions SET storage_key = 'x'",
                "DELETE FROM document_versions"):  # fmt: skip
        with pytest.raises(DBAPIError, match="immutable|cannot be deleted"):
            db.execute(text(sql))
        db.rollback()


def test_duplicate_detected_by_checksum(client, upload, case_ctx, db):
    """Acceptance: the same bytes are rejected even under another name or document type."""
    data = S.make_text_pdf()
    first = upload(data, "a.pdf").json()
    again = upload(data, "renamed-copy.pdf", doc_type="rating_rationale")
    assert again.status_code == 409
    err = again.json()["error"]
    assert err["code"] == "duplicate_document"
    assert err["details"]["document_version_id"] == first["id"]
    assert err["details"]["sha256"] == first["sha256"]
    docs = client.get(f"/api/v1/cases/{case_ctx['case_id']}/documents", headers=case_ctx["headers"]).json()
    assert len(docs) == 1 and len(docs[0]["versions"]) == 1
    assert "document.duplicate_rejected" in {e.action for e in db.scalars(select(AuditEvent))}


def test_same_file_may_be_uploaded_to_a_different_case(client, upload, case_ctx):
    data = S.make_text_pdf()
    assert upload(data).status_code == 201
    other = client.post("/api/v1/cases", json={"issuer_name": "Other Co", "as_of_date": "2026-10-14"}, headers=case_ctx["headers"]).json()
    assert upload(data, case_id=other["id"]).status_code == 201


def test_new_version_of_a_document(client, upload, case_ctx):
    original = S.make_text_pdf()  # PyMuPDF writes a random file ID, so identical content needs identical bytes
    v1 = upload(original).json()
    url = f"/api/v1/documents/{v1['document_id']}/versions"
    files = {"file": ("rhp-v2.pdf", S.make_text_pdf(("1", "2", "3")), "application/pdf")}
    r2 = client.post(url, headers=case_ctx["headers"], files=files, data={"publication_date": "2026-10-13"})
    assert r2.status_code == 201, r2.text
    v2 = r2.json()
    assert v2["version_number"] == 2 and v2["document_id"] == v1["document_id"] and v2["pages_total"] == 3
    assert v2["document_type"] == "rhp" and v2["source_owner"] == "Synthetic Issuer"
    doc = client.get(f"/api/v1/documents/{v1['document_id']}", headers=case_ctx["headers"]).json()
    assert [v["version_number"] for v in doc["versions"]] == [1, 2]
    # Identical bytes to version 1 are a duplicate.
    again = client.post(url, headers=case_ctx["headers"], files={"file": ("x.pdf", original, "application/pdf")})
    assert again.status_code == 409


def test_documents_published_after_the_as_of_date_are_hidden_by_default(client, upload, case_ctx):
    upload(S.make_text_pdf(("1",)), publication_date="2026-10-12")
    late = upload(S.make_text_pdf(("1", "2")), publication_date="2026-10-28").json()
    assert late["after_as_of_date"] is True
    url = f"/api/v1/cases/{case_ctx['case_id']}/documents"
    assert len(client.get(url, headers=case_ctx["headers"]).json()) == 1
    assert len(client.get(url + "?include_after_as_of=true", headers=case_ctx["headers"]).json()) == 2


def test_permissions(client, upload, case_ctx, make_user, login):
    data = S.make_text_pdf()
    assert upload(data, headers={}).status_code == 401
    reviewer = login(make_user("reviewer"))
    assert upload(data, headers=reviewer).status_code == 403  # reviewers cannot upload
    v = upload(data).json()
    for path in ("", "/pages", "/pages/1", "/tables", "/search?q=price", "/citations?page=1&text=price"):
        r = client.get(f"/api/v1/document-versions/{v['id']}{path}", headers=reviewer)
        assert r.status_code == 200, (path, r.text)  # reviewers can read everything
        assert client.get(f"/api/v1/document-versions/{v['id']}{path}").status_code == 401
    assert client.get(f"/api/v1/document-versions/{uuid.uuid4()}", headers=reviewer).status_code == 404
    assert client.get(f"/api/v1/document-versions/{v['id']}/pages/99", headers=reviewer).status_code == 404


def test_upload_to_unknown_case_and_missing_fields(client, upload, case_ctx):
    assert upload(S.make_text_pdf(), case_id=str(uuid.uuid4())).status_code == 404
    r = client.post(
        f"/api/v1/cases/{case_ctx['case_id']}/documents",
        headers=case_ctx["headers"],
        files={"file": ("a.pdf", S.make_text_pdf(), "application/pdf")},
        data={"doc_type": "rhp"},
    )
    assert r.status_code == 422  # source_owner is required
    assert upload(S.make_text_pdf(), doc_type="not_a_type").status_code == 422
