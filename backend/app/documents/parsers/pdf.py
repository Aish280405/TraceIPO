"""PDF parsing: PyMuPDF for text, words and bounding boxes; pdfplumber for tables; Tesseract for scans."""

import re

import pdfplumber
import pymupdf as fitz  # PyMuPDF
from PIL import Image

from app.core.config import Settings
from app.core.errors import ParseError
from app.documents.parsers.common import ParsedPage, ParsedTable, Parser
from app.documents.parsers.ocr import lines_from_words, ocr_image

_NUMERIC = re.compile(r"^[\(\-–]?[₹$]?\d[\d,]*(\.\d+)?%?\)?$")
_LABEL = re.compile(r"^(?:page\s+)?(\d{1,4}|[ivxlcdm]{1,8})(?:\s+of\s+\d+)?$", re.I)
LINES_SETTINGS = {"vertical_strategy": "lines", "horizontal_strategy": "lines"}
TEXT_SETTINGS = {
    "vertical_strategy": "text",
    "horizontal_strategy": "text",
    "min_words_vertical": 3,
    "min_words_horizontal": 3,
}


def detect_printed_label(lines: list[dict], page_height: float) -> str | None:
    """Find a printed page number: a lone number or roman numeral near the bottom (then top) edge."""
    if not lines or not page_height:
        return None
    bottom = [ln for ln in lines if ln["bbox"][3] > page_height * 0.88]
    top = [ln for ln in lines if ln["bbox"][1] < page_height * 0.08]
    for group, key in ((bottom, lambda ln: -ln["bbox"][3]), (top, lambda ln: ln["bbox"][1])):
        for ln in sorted(group, key=key):
            m = _LABEL.match(ln["text"].strip())
            if m:
                return m.group(1)
    return None


def numeric_dense(lines: list[dict]) -> bool:
    """Heuristic gate so the slower table extractor only runs on pages that look like tables."""
    hits = sum(1 for ln in lines if sum(1 for t in ln["text"].split() if _NUMERIC.match(t)) >= 2)
    return hits >= 4


def _clean(cell: object) -> str:
    return re.sub(r"\s+", " ", str(cell)).strip() if cell is not None else ""


class PdfParser(Parser):
    def __init__(self, path: str, settings: Settings):
        self.settings = settings
        self.path = path
        try:
            self.doc = fitz.open(path)
        except Exception as exc:
            raise ParseError(f"Cannot open PDF: {exc}") from exc
        if self.doc.needs_pass or self.doc.is_encrypted:
            self.doc.close()
            raise ParseError("The PDF is password-protected")
        self.page_count = self.doc.page_count
        self._plumber: pdfplumber.PDF | None = None

    def close(self) -> None:
        if self._plumber is not None:
            self._plumber.close()
        self.doc.close()

    # -- text and layout -----------------------------------------------------------------------
    def _text_layer(self, page: fitz.Page) -> tuple[str, list[list], list[dict]]:
        rot = page.rotation_matrix
        raw = page.get_text("words", sort=True)
        line_ids: dict[tuple, int] = {}
        words: list[list] = []
        for x0, y0, x1, y1, text, block, line, _ in raw:
            r = fitz.Rect(x0, y0, x1, y1) * rot
            r.normalize()
            line_id = line_ids.setdefault((block, line), len(line_ids))
            words.append([round(r.x0, 2), round(r.y0, 2), round(r.x1, 2), round(r.y1, 2), text, line_id])
        lines = lines_from_words(words)
        return "\n".join(ln["text"] for ln in lines), words, lines

    def _tables(self, page: fitz.Page, index: int, lines: list[dict]) -> list[ParsedTable]:
        dense = numeric_dense(lines)
        if not dense:
            try:
                if len(page.get_drawings()) < 6:
                    return []
            except Exception:  # noqa: BLE001
                return []
        if self._plumber is None:
            self._plumber = pdfplumber.open(self.path)
        plumber_page = self._plumber.pages[index]
        try:
            found = plumber_page.find_tables(LINES_SETTINGS)
            method = "pdfplumber_lines"
            if not found and dense:
                found = plumber_page.find_tables(TEXT_SETTINGS)
                method = "pdfplumber_text"
            tables = []
            for t in found:
                rows = [[_clean(c) for c in row] for row in t.extract()]
                if len(rows) < 2 or max((len(r) for r in rows), default=0) < 2:
                    continue
                x0, top, x1, bottom = t.bbox
                cells = [[[round(v, 2) for v in c] if c else None for c in row.cells] for row in t.rows]
                tables.append(
                    ParsedTable(
                        rows=rows,
                        method=method,
                        bbox={"x0": round(x0, 2), "y0": round(top, 2), "x1": round(x1, 2), "y1": round(bottom, 2)},
                        cell_bboxes=cells,
                    )
                )
            return tables
        finally:
            plumber_page.flush_cache()

    def _render_jpeg(self, page: fitz.Page) -> bytes:
        pix = page.get_pixmap(dpi=self.settings.page_image_dpi, alpha=False)
        return pix.tobytes("jpeg", jpg_quality=self.settings.page_image_quality)

    def _ocr(self, page: fitz.Page) -> tuple[str, list[list], list[dict], float | None, list[str]]:
        s = self.settings
        pix = page.get_pixmap(dpi=s.ocr_dpi, alpha=False)
        img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
        result = ocr_image(img, s.ocr_dpi, s.ocr_lang, s.ocr_timeout_seconds)
        return result.text, result.words, result.lines, result.confidence, result.preprocessing

    # -- one page ------------------------------------------------------------------------------
    def parse_page(self, index: int) -> ParsedPage:
        page = self.doc[index]
        rect = page.rect
        text, words, lines = self._text_layer(page)
        out = ParsedPage(index, text, "pymupdf_text", width=round(rect.width, 2), height=round(rect.height, 2))

        if len(re.sub(r"\s", "", text)) < self.settings.ocr_min_text_chars:
            out.is_scanned = True
            ocr_text, ocr_words, ocr_lines, conf, steps = self._ocr(page)
            out.ocr_used = True
            out.ocr_confidence = conf
            out.preprocessing = steps
            if len(ocr_text) > len(text):
                text, words, lines = ocr_text, ocr_words, ocr_lines
                out.method = "tesseract_ocr"
            else:
                out.method = "pymupdf_text+tesseract_ocr"
            if conf is not None and conf < self.settings.ocr_low_confidence:
                out.warnings.append(f"Low OCR confidence ({conf:.2f}); check this page against the image")
            if not text.strip():
                out.warnings.append("No text found on this page (blank or unreadable)")
        out.text, out.words, out.lines = text, words, lines
        out.printed_label = detect_printed_label(lines, out.height or 0)
        if not out.is_scanned:
            out.tables = self._tables(page, index, lines)
        out.image_jpeg = self._render_jpeg(page)
        return out
