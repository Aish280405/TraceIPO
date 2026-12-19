from dataclasses import dataclass, field
from typing import Any

COORD_SYSTEM = "pdf_points_top_left"  # 1 point = 1/72 inch; origin at the top-left of the page


@dataclass
class ParsedTable:
    rows: list[list[str]]
    method: str
    bbox: dict[str, float] | None = None
    cell_bboxes: list[list[list[float] | None]] | None = None
    label: str | None = None


@dataclass
class ParsedPage:
    page_index: int
    text: str
    method: str  # pymupdf_text | tesseract_ocr | pymupdf_text+tesseract_ocr | openpyxl | csv | docx | failed
    width: float | None = None
    height: float | None = None
    printed_label: str | None = None
    is_scanned: bool = False
    ocr_used: bool = False
    ocr_confidence: float | None = None
    lines: list[dict[str, Any]] = field(default_factory=list)  # {"id", "text", "bbox": [x0,y0,x1,y1]}
    words: list[list[Any]] = field(default_factory=list)  # [x0, y0, x1, y1, text, line_id]
    tables: list[ParsedTable] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    image_jpeg: bytes | None = None
    preprocessing: list[str] = field(default_factory=list)

    @property
    def layout(self) -> dict[str, Any] | None:
        if not self.words:
            return None
        out: dict[str, Any] = {"coord_system": COORD_SYSTEM, "lines": self.lines, "words": self.words}
        if self.preprocessing:
            out["ocr_preprocessing"] = self.preprocessing
        return out


class Parser:
    """A format parser. `parse_page` is called once per page and must not keep earlier pages in memory."""

    page_count: int

    def parse_page(self, index: int) -> ParsedPage:
        raise NotImplementedError

    def close(self) -> None:  # noqa: B027
        pass

    def __enter__(self) -> "Parser":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
