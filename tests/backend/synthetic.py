"""SYNTHETIC test documents. None of these is a real prospectus, letter or policy.

Every generated PDF carries the banner "SYNTHETIC TEST FIXTURE - NOT A REAL DOCUMENT". Positions are
fixed so tests can verify citation coordinates. Run `python synthetic.py OUTDIR` to write samples to disk
for manual uploads.
"""

import io
import sys
from pathlib import Path

import pymupdf as fitz

BANNER = "SYNTHETIC TEST FIXTURE - NOT A REAL DOCUMENT"
PAGE_W, PAGE_H = 595.0, 842.0

# Known text and position (PDF points, baseline of the first character) used by citation tests.
PRICE_BAND_TEXT = "Price Band: Rs 665 to Rs 700 per equity share"
PRICE_BAND_ORIGIN = (72.0, 144.0)
PRICE_BAND_FONTSIZE = 14

TABLE_ORIGIN = (72.0, 220.0)
TABLE_COL_WIDTHS, TABLE_ROW_H = [160.0, 90.0, 90.0, 90.0], 26.0
TABLE_ROWS = [
    ["Particulars", "FY2024", "FY2025", "FY2026"],
    ["Revenue from operations", "1,234.5", "1,456.7", "1,789.0"],
    ["Profit after tax", "123.4", "(45.6)", "210.9"],
    ["Total assets", "5,000.0", "5,500.0", "6,100.0"],
    ["Net worth", "2,100.0", "2,300.5", "2,650.2"],
]


def _footer(page: fitz.Page, label: str | None) -> None:
    if label:
        page.insert_text((PAGE_W / 2 - 4, 810), label, fontsize=10)


def add_text_page(doc: fitz.Document, footer: str | None, body: list[str] | None = None, price_band: bool = True) -> fitz.Page:
    page = doc.new_page(width=PAGE_W, height=PAGE_H)
    page.insert_text((72, 50), BANNER, fontsize=9)
    if price_band:
        page.insert_text(PRICE_BAND_ORIGIN, PRICE_BAND_TEXT, fontsize=PRICE_BAND_FONTSIZE)
    y = 190.0
    for line in body or ["The Issuer is a synthetic company created for software testing."]:
        page.insert_text((72, y), line, fontsize=11)
        y += 18
    _footer(page, footer)
    return page


def add_table(page: fitz.Page, rows: list[list[str]] = TABLE_ROWS) -> list[float]:
    """Draw a ruled table. Returns its bounding box [x0, y0, x1, y1]."""
    x0, y0 = TABLE_ORIGIN
    for r, row in enumerate(rows):
        x = x0
        for c, cell in enumerate(row):
            rect = fitz.Rect(x, y0 + r * TABLE_ROW_H, x + TABLE_COL_WIDTHS[c], y0 + (r + 1) * TABLE_ROW_H)
            page.draw_rect(rect, color=(0, 0, 0), width=0.8)
            page.insert_text((rect.x0 + 5, rect.y1 - 9), cell, fontsize=10)
            x += TABLE_COL_WIDTHS[c]
    return [x0, y0, x0 + sum(TABLE_COL_WIDTHS), y0 + len(rows) * TABLE_ROW_H]


def make_text_pdf(footers: tuple[str | None, ...] = ("i", "ii", "1", "2")) -> bytes:
    doc = fitz.open()
    for f in footers:
        add_text_page(doc, f)
    return doc.tobytes(deflate=True)


def make_table_pdf() -> bytes:
    doc = fitz.open()
    page = add_text_page(doc, "1", price_band=False, body=["Restated summary financial information (INR million)"])
    add_table(page)
    return doc.tobytes(deflate=True)


def _text_page_pixmap(footer: str | None, dpi: int) -> fitz.Pixmap:
    tmp = fitz.open()
    add_text_page(tmp, footer, body=["Scanned page. The Issuer is a synthetic company created for testing."])
    return tmp[0].get_pixmap(dpi=dpi, alpha=False)


def make_scanned_pdf(pages: int = 2, dpi: int = 200) -> bytes:
    """Image-only PDF: no text layer, so the parser must OCR it."""
    doc = fitz.open()
    for i in range(pages):
        pix = _text_page_pixmap(str(i + 1), dpi)
        page = doc.new_page(width=PAGE_W, height=PAGE_H)
        page.insert_image(page.rect, stream=pix.tobytes("png"))
    return doc.tobytes(deflate=True)


def make_png(dpi: int = 200) -> bytes:
    return _text_page_pixmap("1", dpi).tobytes("png")


def make_large_pdf(pages: int = 554, table_every: int = 60) -> bytes:
    """A 554-page text document (prose only, with an occasional table) for scale tests."""
    doc = fitz.open()
    for i in range(pages):
        body = [f"Section {i // 10 + 1}. Paragraph line {n} describing synthetic business operations." for n in range(30)]
        page = add_text_page(doc, str(i + 1), body=body, price_band=(i == 300))
        if i % table_every == 0:
            add_table(page)
    return doc.tobytes(deflate=True)


def make_xlsx() -> bytes:
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Capital Structure"
    ws.append([BANNER])
    ws.append(["Class", "Shares", "Face value (INR)"])
    ws.append(["Equity", 57282100, 10])
    ws.append(["Pre-issue", 49000000, 10.5])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def make_docx() -> bytes:
    import docx

    d = docx.Document()
    d.add_paragraph(BANNER)
    d.add_paragraph("Investment committee note template. Section 1: Issue details.")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "Field", "Value"
    t.cell(1, 0).text, t.cell(1, 1).text = "Issuer", "Synthetic Co"
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def make_csv() -> bytes:
    return ("Investor,Allocation (INR crore)\n" f"{BANNER},\nSynthetic Fund A,12.5\nSynthetic Fund B,30.0\n").encode()


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "synthetic-samples")
    out.mkdir(parents=True, exist_ok=True)
    for name, data in {
        "text.pdf": make_text_pdf(), "table.pdf": make_table_pdf(), "scanned.pdf": make_scanned_pdf(),
        "scan.png": make_png(), "capital.xlsx": make_xlsx(), "template.docx": make_docx(), "anchor.csv": make_csv(),
    }.items():  # fmt: skip
        (out / name).write_bytes(data)
    print(f"wrote samples to {out}")
