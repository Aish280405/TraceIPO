"""A 554-page document (the size of the Tonbo RHP) is processed page by page and never needs to be
held whole in memory or in an LLM context window. SYNTHETIC content only."""

import math
import resource
import time
import uuid

import synthetic as S

from app.ai.gateway import AIGateway

PAGES = 554
API = "/api/v1/document-versions"


def test_554_page_document(client, upload, case_ctx, db):
    data = S.make_large_pdf(PAGES, table_every=60)
    started = time.perf_counter()
    r = upload(data, "synthetic-554.pdf", "rhp")
    elapsed = time.perf_counter() - started
    assert r.status_code == 201, r.text
    v = r.json()
    assert v["processing_status"] == "parsed", v["parse_error"]
    assert v["pages_total"] == v["pages_done"] == PAGES and v["parse_warnings"] is None
    print(f"\n554-page parse: {elapsed:.1f}s, file {len(data) / 1e6:.1f} MB, peak RSS {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.0f} MiB")
    assert elapsed < 120

    pages = client.get(f"{API}/{v['id']}/pages?limit=200&offset=400", headers=case_ctx["headers"]).json()
    assert pages["total"] == PAGES and len(pages["items"]) == 154
    assert pages["items"][-1]["page_number"] == PAGES and pages["items"][-1]["printed_page_label"] == "554"

    tables = client.get(f"{API}/{v['id']}/tables?limit=200", headers=case_ctx["headers"]).json()
    assert len(tables) == math.ceil(PAGES / 60)
    assert {t["page_number"] for t in tables} == {i * 60 + 1 for i in range(len(tables))}

    # Retrieval, not full-document context: find the one page that mentions the price band.
    hits = client.get(f"{API}/{v['id']}/search?q=price band", headers=case_ctx["headers"]).json()
    assert [h["page_number"] for h in hits] == [301]
    cit = client.get(f"{API}/{v['id']}/citations?page=301&text={S.PRICE_BAND_TEXT}", headers=case_ctx["headers"]).json()
    assert len(cit["matches"]) == 1 and cit["printed_page_label"] == "301"

    # Delivered to an AI provider only in small chunks.
    gateway = AIGateway(db, max_chunk_chars=12_000)
    sizes = [sum(len(t) for _, t in c.pages) for c in gateway.iter_chunks(uuid.UUID(v["id"]))]
    assert len(sizes) > 20 and max(sizes) <= 12_000
    total_chars = sum(sizes)
    assert total_chars > 10 * max(sizes)  # the document is far larger than any one chunk
