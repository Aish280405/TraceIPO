"""Tesseract OCR with light preprocessing. Coordinates are returned in PDF points."""

from dataclasses import dataclass, field

import pytesseract
from PIL import Image, ImageFilter, ImageOps
from pytesseract import Output

from app.core.errors import ParseError


@dataclass
class OcrResult:
    text: str
    words: list[list]
    lines: list[dict]
    confidence: float | None
    preprocessing: list[str] = field(default_factory=list)


def otsu_threshold(gray: Image.Image) -> int:
    hist = gray.histogram()
    total = sum(hist)
    sum_all = sum(i * h for i, h in enumerate(hist))
    best, best_var = 128, -1.0
    w0 = 0
    sum0 = 0.0
    for t in range(256):
        w0 += hist[t]
        if w0 == 0:
            continue
        w1 = total - w0
        if w1 == 0:
            break
        sum0 += t * hist[t]
        m0, m1 = sum0 / w0, (sum_all - sum0) / w1
        var = w0 * w1 * (m0 - m1) ** 2
        if var > best_var:
            best, best_var = t, var
    return best


def preprocess(img: Image.Image) -> tuple[Image.Image, list[str]]:
    """Grayscale, stretch contrast, remove speckle, binarise. Helps scans with grey backgrounds or noise."""
    steps = []
    gray = ImageOps.exif_transpose(img).convert("L")
    steps.append("grayscale")
    gray = ImageOps.autocontrast(gray, cutoff=1)
    steps.append("autocontrast")
    gray = gray.filter(ImageFilter.MedianFilter(3))
    steps.append("median3")
    threshold = otsu_threshold(gray)
    gray = gray.point(lambda p: 255 if p > threshold else 0)
    steps.append(f"otsu{threshold}")
    return gray, steps


def ocr_image(img: Image.Image, dpi: float, lang: str, timeout: int) -> OcrResult:
    """OCR a PIL image. `dpi` converts pixel coordinates to PDF points (px * 72 / dpi)."""
    prepared, steps = preprocess(img)
    try:
        data = pytesseract.image_to_data(prepared, lang=lang, config="--psm 3", output_type=Output.DICT, timeout=timeout)
    except pytesseract.TesseractNotFoundError as exc:
        raise ParseError("Tesseract is not installed on this worker") from exc
    except RuntimeError as exc:  # pytesseract raises RuntimeError on timeout
        raise ParseError(f"OCR failed: {exc}") from exc
    scale = 72.0 / dpi
    words: list[list] = []
    line_ids: dict[tuple, int] = {}
    confs: list[float] = []
    for i, raw in enumerate(data["text"]):
        text = raw.strip()
        conf = float(data["conf"][i])
        if not text or conf < 0:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        line_id = line_ids.setdefault(key, len(line_ids))
        x0, y0 = data["left"][i] * scale, data["top"][i] * scale
        x1, y1 = x0 + data["width"][i] * scale, y0 + data["height"][i] * scale
        words.append([round(x0, 2), round(y0, 2), round(x1, 2), round(y1, 2), text, line_id])
        confs.append(conf / 100.0)
    lines = lines_from_words(words)
    text = "\n".join(line["text"] for line in lines)
    return OcrResult(text, words, lines, sum(confs) / len(confs) if confs else None, steps)


def lines_from_words(words: list[list]) -> list[dict]:
    grouped: dict[int, list[list]] = {}
    for w in words:
        grouped.setdefault(w[5], []).append(w)
    lines = []
    for line_id, ws in grouped.items():
        ws.sort(key=lambda w: w[0])
        lines.append(
            {
                "id": line_id,
                "text": " ".join(w[4] for w in ws),
                "bbox": [
                    round(min(w[0] for w in ws), 2),
                    round(min(w[1] for w in ws), 2),
                    round(max(w[2] for w in ws), 2),
                    round(max(w[3] for w in ws), 2),
                ],
            }
        )
    lines.sort(key=lambda ln: (round(ln["bbox"][1] / 4), ln["bbox"][0]))
    return lines
