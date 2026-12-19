"""PNG/JPEG scans (for example a photographed or scanned newspaper advertisement): OCR only."""

import io

from PIL import Image, ImageOps

from app.core.config import Settings
from app.core.errors import ParseError
from app.documents.parsers.common import ParsedPage, Parser
from app.documents.parsers.ocr import ocr_image

Image.MAX_IMAGE_PIXELS = 120_000_000  # decompression-bomb guard; larger images raise
DEFAULT_DPI = 300.0


class ImageParser(Parser):
    page_count = 1

    def __init__(self, path: str, settings: Settings):
        self.settings = settings
        try:
            with Image.open(path) as im:
                im.load()
                self.img = ImageOps.exif_transpose(im).convert("RGB")
                dpi = im.info.get("dpi", (0, 0))[0]
        except (OSError, Image.DecompressionBombError, ValueError) as exc:
            raise ParseError(f"Cannot read image: {exc}") from exc
        # Many scans carry a bogus 72 dpi tag. Treat anything below 100 as unknown.
        self.dpi = float(dpi) if dpi and dpi >= 100 else DEFAULT_DPI

    def parse_page(self, index: int) -> ParsedPage:
        w, h = self.img.size
        scale = 72.0 / self.dpi
        result = ocr_image(self.img, self.dpi, self.settings.ocr_lang, self.settings.ocr_timeout_seconds)
        page = ParsedPage(
            0,
            result.text,
            "tesseract_ocr",
            width=round(w * scale, 2),
            height=round(h * scale, 2),
            is_scanned=True,
            ocr_used=True,
            ocr_confidence=result.confidence,
            lines=result.lines,
            words=result.words,
            preprocessing=result.preprocessing,
        )
        if result.confidence is not None and result.confidence < self.settings.ocr_low_confidence:
            page.warnings.append(f"Low OCR confidence ({result.confidence:.2f}); check against the image")
        if not result.text.strip():
            page.warnings.append("No text found in this image")
        view = self.img.copy()
        view.thumbnail((1700, 2400))
        buf = io.BytesIO()
        view.save(buf, "JPEG", quality=self.settings.page_image_quality)
        page.image_jpeg = buf.getvalue()
        return page
