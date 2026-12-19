"""A 554-page RHP is never sent to the model in one request, and retrieval still finds the right pages."""

import time
from decimal import Decimal

import synthetic_rhp as R
from sqlalchemy import func, select

from app.core.config import get_settings
from app.models import DocumentPage


def test_554_page_rhp_is_extracted_from_a_handful_of_pages(client, case_ctx, upload, mock_llm, extract, candidates, db):
    v = upload(R.make_large_rhp(554), "synthetic-rhp-554.pdf", "rhp").json()
    assert v["processing_status"] == "parsed" and v["pages_total"] == 554

    started = time.perf_counter()
    runs = extract(v["id"]).json()
    elapsed = time.perf_counter() - started
    assert all(r["status"] == "succeeded" for r in runs), [(r["group_key"], r["status"], r["error"]) for r in runs]

    settings = get_settings()
    cap = int(settings.extraction_max_prompt_chars * 1.25) + 2000
    doc_chars = db.scalar(select(func.sum(func.length(DocumentPage.text))).where(DocumentPage.document_version_id == v["id"]))
    sent_chars = sum(len(r.excerpts) for r in mock_llm.requests)
    sent_pages = {n for r in mock_llm.requests for n, _ in r.payload.pages}
    biggest_request = max(len(r.excerpts) for r in mock_llm.requests)
    pages_per_request = max(len(r.payload.pages) for r in mock_llm.requests)
    print(f"\n554-page extraction: {elapsed:.1f}s, {len(mock_llm.requests)} requests, {len(sent_pages)} distinct pages sent, "
          f"{sent_chars:,} of {doc_chars:,} characters ({100 * sent_chars / doc_chars:.1f}%), largest request {biggest_request:,} chars")  # fmt: skip

    assert biggest_request <= cap and pages_per_request <= 20
    assert len(sent_pages) < 60 < 554  # a few dozen pages out of 554, across every field group
    assert sent_chars < 0.25 * doc_chars  # all seven groups together read under a quarter of the document
    assert 2 not in sent_pages  # the contents page names every heading but holds no facts, so it is never sent

    # The facts sitting deep in the document were still found, at their true pages.
    rows = {}
    for c in candidates():
        if c["validation_status"] in ("verified", "needs_review"):
            rows.setdefault(c["field_key"], []).append(c)
    assert {c["page_number"] for c in rows["pat"]} == {301}  # financials were placed at index 300
    assert Decimal(next(c for c in rows["pat"] if c["period"] == "FY2026")["value_numeric"]) == Decimal("31.04")
    assert rows["total_issue_amount"][0]["page_number"] == 121 and rows["lead_managers"][0]["page_number"] == 13
    assert rows["company_name"][0]["page_number"] == 1
    assert [c["page_number"] for c in rows["peer_row"]] == [201, 201, 201]

    retrievals = {r["group_key"]: r["retrieval"] for r in runs}
    fin = retrievals["financials_restated"]
    assert fin["total_pages"] == 554 and fin["considered"] <= settings.extraction_fts_candidates
    top = max(fin["pages"], key=lambda p: p["score"])
    assert top["page"] == 301 and any(r.startswith("heading:") for r in top["reasons"])
