import pytest
import synthetic as S
from sqlalchemy import select

from app.models import DocumentVersion
from app.models.enums import OcrStatus

API = "/api/v1/document-versions"


def _get(client, ctx, path):
    r = client.get(f"{API}/{path}", headers=ctx["headers"])
    assert r.status_code == 200, (path, r.text)
    return r.json()


def test_scanned_pdf_is_detected_and_ocrd(client, upload, case_ctx, db):
    """Acceptance: upload and OCR a scanned PDF."""
    v = upload(S.make_scanned_pdf(pages=2), "scan.pdf", "rating_rationale").json()
    assert v["processing_status"] == "parsed", v
    pages = _get(client, case_ctx, f"{v['id']}/pages")["items"]
    assert len(pages) == 2
    for p in pages:
        assert p["is_scanned"] and p["ocr_used"] and p["extraction_method"] == "tesseract_ocr"
        assert p["ocr_confidence"] > 0.8
        assert p["warnings"] is None
    detail = _get(client, case_ctx, f"{v['id']}/pages/1")
    assert "Price Band: Rs 665 to Rs 700 per equity share" in detail["text"]
    assert any("OCR" in w for w in v["parse_warnings"])  # "2 of 2 pages were scanned and read with OCR"
    assert db.get(DocumentVersion, v["id"]).ocr_status == OcrStatus.COMPLETED
    words = _get(client, case_ctx, f"{v['id']}/pages/1?include_words=true")["words"]
    assert words and all(len(w) == 6 for w in words)


def test_ocr_preprocessing_is_recorded_and_text_pages_skip_ocr(client, upload, case_ctx, db):
    from app.models import DocumentPage

    scan = upload(S.make_scanned_pdf(pages=1), "scan.pdf", "rating_rationale").json()
    text = upload(S.make_text_pdf(("1",)), "text.pdf", "rhp").json()
    scan_page = db.scalar(select(DocumentPage).where(DocumentPage.document_version_id == scan["id"]))
    text_page = db.scalar(select(DocumentPage).where(DocumentPage.document_version_id == text["id"]))
    steps = scan_page.layout["ocr_preprocessing"]
    assert steps[:3] == ["grayscale", "autocontrast", "median3"] and steps[3].startswith("otsu")
    assert text_page.ocr_used is False and text_page.ocr_confidence is None
    assert db.get(DocumentVersion, text["id"]).ocr_status == OcrStatus.NOT_REQUIRED


def test_png_scan_is_ocrd(client, upload, case_ctx):
    v = upload(S.make_png(), "ad.png", "price_band_ad", publication_date="2026-10-12").json()
    assert v["processing_status"] == "parsed" and v["detected_type"] == "png"
    page = _get(client, case_ctx, f"{v['id']}/pages/1")
    assert page["is_scanned"] and "Price Band: Rs 665" in page["text"]
    assert page["width"] and page["height"] and page["image_url"]


def test_financial_table_extracted_with_pdfplumber(client, upload, case_ctx):
    """Acceptance: extract a financial table with rows, columns and a bounding box."""
    v = upload(S.make_table_pdf(), "financials.pdf", "rhp").json()
    assert v["processing_status"] == "parsed"
    tables = _get(client, case_ctx, f"{v['id']}/tables")
    assert len(tables) == 1
    t = tables[0]
    assert t["extraction_method"] == "pdfplumber_lines" and t["page_number"] == 1
    assert (t["n_rows"], t["n_cols"]) == (5, 4)
    assert t["rows"] == S.TABLE_ROWS  # values, signs and thousands separators preserved as text
    x0, y0, x1, y1 = S.TABLE_ORIGIN[0], S.TABLE_ORIGIN[1], 72 + sum(S.TABLE_COL_WIDTHS), 220 + 5 * S.TABLE_ROW_H
    assert t["bbox"] == pytest.approx({"x0": x0, "y0": y0, "x1": x1, "y1": y1}, abs=1.5)
    assert 0 < t["bbox_norm"]["x0"] < t["bbox_norm"]["x1"] < 1
    assert len(t["cell_bboxes"]) == 5 and len(t["cell_bboxes"][0]) == 4  # a box for every cell
    first_cell = t["cell_bboxes"][1][0]
    assert first_cell[0] == pytest.approx(x0, abs=1.5) and first_cell[1] == pytest.approx(y0 + S.TABLE_ROW_H, abs=1.5)
    # Same data, per page.
    assert _get(client, case_ctx, f"{v['id']}/pages/1/tables")[0]["rows"] == S.TABLE_ROWS
    assert _get(client, case_ctx, f"{v['id']}/pages")["items"][0]["table_count"] == 1


def test_pages_without_tables_have_none(client, upload, case_ctx):
    v = upload(S.make_text_pdf(("1", "2")), "plain.pdf").json()
    assert _get(client, case_ctx, f"{v['id']}/tables") == []


def test_xlsx_csv_docx_are_parsed_with_tables(client, upload, case_ctx):
    x = upload(S.make_xlsx(), "capital.xlsx", "anchor_letter").json()
    assert x["processing_status"] == "parsed" and x["pages_total"] == 1
    t = _get(client, case_ctx, f"{x['id']}/tables")[0]
    assert t["label"] == "Capital Structure" and t["rows"][2] == ["Equity", "57282100", "10"]
    assert t["rows"][3] == ["Pre-issue", "49000000", "10.5"]
    assert _get(client, case_ctx, f"{x['id']}/pages")["items"][0]["printed_page_label"] == "Capital Structure"

    c = upload(S.make_csv(), "anchor.csv", "exposure_summary").json()
    assert c["processing_status"] == "parsed" and c["confidentiality"] == "restricted"
    assert _get(client, case_ctx, f"{c['id']}/tables")[0]["rows"][-1] == ["Synthetic Fund B", "30.0"]

    d = upload(S.make_docx(), "ic.docx", "ic_note_template").json()
    assert d["processing_status"] == "parsed"
    assert _get(client, case_ctx, f"{d['id']}/tables")[0]["rows"] == [["Field", "Value"], ["Issuer", "Synthetic Co"]]
    assert "Investment committee note template" in _get(client, case_ctx, f"{d['id']}/pages/1")["text"]


def test_page_image_endpoint(client, upload, case_ctx):
    v = upload(S.make_text_pdf(("1",))).json()
    r = client.get(f"{API}/{v['id']}/pages/1/image", headers=case_ctx["headers"])
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert r.content[:3] == b"\xff\xd8\xff"
    import io

    from PIL import Image

    w, h = Image.open(io.BytesIO(r.content)).size
    assert w / h == pytest.approx(S.PAGE_W / S.PAGE_H, rel=0.01)  # same aspect ratio as the page
    xl = upload(S.make_xlsx(), "c.xlsx", "anchor_letter").json()
    assert client.get(f"{API}/{xl['id']}/pages/1/image", headers=case_ctx["headers"]).status_code == 404


# ---- citation coordinates ---------------------------------------------------------------------------
def _expected_price_band_box():
    x, baseline = S.PRICE_BAND_ORIGIN
    size = S.PRICE_BAND_FONTSIZE
    return x, baseline - size, baseline  # left, approx top, baseline


@pytest.mark.parametrize("scanned", [False, True])
def test_citation_coordinates_land_on_the_cited_text(client, upload, case_ctx, scanned):
    """Acceptance: page-level citation coordinates are correct (text layer and OCR)."""
    data = S.make_scanned_pdf(pages=1) if scanned else S.make_text_pdf(("1",))
    v = upload(data, "cite.pdf").json()
    cit = _get(client, case_ctx, f"{v['id']}/citations?page=1&text={S.PRICE_BAND_TEXT}")
    assert cit["page_number"] == 1 and cit["coord_system"] == "pdf_points_top_left"
    assert cit["page_width"] == pytest.approx(S.PAGE_W) and cit["page_height"] == pytest.approx(S.PAGE_H)
    assert cit["sha256"] == v["sha256"]
    assert len(cit["matches"]) == 1
    m = cit["matches"][0]
    x0, y0, x1, y1 = m["bbox"]
    left, top, baseline = _expected_price_band_box()
    tol = 8 if scanned else 3
    assert x0 == pytest.approx(left, abs=tol)
    assert y0 == pytest.approx(top, abs=tol + 3) and baseline - 4 <= y1 <= baseline + tol + 6
    assert 250 < x1 - x0 < 330  # roughly the width of the cited sentence at 14pt
    assert m["bbox_norm"] == pytest.approx([x0 / S.PAGE_W, y0 / S.PAGE_H, x1 / S.PAGE_W, y1 / S.PAGE_H], abs=1e-4)
    assert len(m["line_boxes"]) == 1
    # Round trip: the text inside the returned box is the cited text.
    region = _get(client, case_ctx, f"{v['id']}/pages/1/region?bbox={x0 - 1},{y0 - 1},{x1 + 1},{y1 + 1}")
    assert region["text"].replace("  ", " ") == S.PRICE_BAND_TEXT


def test_citation_uses_pdf_page_number_and_reports_printed_label(client, upload, case_ctx):
    v = upload(S.make_text_pdf(("i", "ii", "1", "2")), "labels.pdf").json()
    cit = _get(client, case_ctx, f"{v['id']}/citations?page=3&text=Price Band")
    assert cit["page_number"] == 3 and cit["printed_page_label"] == "1"  # PDF page 3 is printed page 1
    assert len(cit["matches"]) == 1


def test_citation_matching_ignores_case_and_punctuation_and_misses_cleanly(client, upload, case_ctx):
    v = upload(S.make_text_pdf(("1",))).json()
    hit = _get(client, case_ctx, f"{v['id']}/citations?page=1&text=price band rs 665 to rs 700")
    assert len(hit["matches"]) == 1
    assert _get(client, case_ctx, f"{v['id']}/citations?page=1&text=nonexistent phrase here")["matches"] == []
    assert client.get(f"{API}/{v['id']}/citations?page=99&text=x", headers=case_ctx["headers"]).status_code == 404


def test_citation_not_available_without_coordinates(client, upload, case_ctx):
    v = upload(S.make_xlsx(), "c.xlsx", "anchor_letter").json()
    r = client.get(f"{API}/{v['id']}/citations?page=1&text=Equity", headers=case_ctx["headers"])
    assert r.status_code == 422 and "table cell" in r.json()["error"]["message"]


def test_region_rejects_bad_bbox(client, upload, case_ctx):
    v = upload(S.make_text_pdf(("1",))).json()
    r = client.get(f"{API}/{v['id']}/pages/1/region?bbox=1,2,3", headers=case_ctx["headers"])
    assert r.status_code == 422


def test_full_text_search_within_a_document(client, upload, case_ctx):
    v = upload(S.make_text_pdf(("1", "2", "3"))).json()
    hits = _get(client, case_ctx, f"{v['id']}/search?q=equity share")
    assert [h["page_number"] for h in hits] == [1, 2, 3]
    assert "<b>" in hits[0]["snippet"]
    assert _get(client, case_ctx, f"{v['id']}/search?q=zebra") == []


def test_rotated_page_coordinates_match_the_rendered_page(client, upload, case_ctx):
    import pymupdf

    doc = pymupdf.open()
    S.add_text_page(doc, "1")
    doc[0].set_rotation(90)  # displayed landscape; text runs top to bottom
    v = upload(doc.tobytes(deflate=True), "rotated.pdf").json()
    cit = _get(client, case_ctx, f"{v['id']}/citations?page=1&text={S.PRICE_BAND_TEXT}")
    assert (cit["page_width"], cit["page_height"]) == (S.PAGE_H, S.PAGE_W)  # width and height swap
    x0, y0, x1, y1 = cit["matches"][0]["bbox"]
    # The unrotated origin (72, 144) appears at (842 - 144, 72) after a 90 degree clockwise rotation.
    assert x0 == pytest.approx(S.PAGE_H - S.PRICE_BAND_ORIGIN[1] - 4, abs=6) and y0 == pytest.approx(72, abs=3)
    assert y1 - y0 > 250 and x1 - x0 < 25
