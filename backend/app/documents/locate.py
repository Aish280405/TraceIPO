"""Citation helpers: turn a phrase into page coordinates, and a rectangle back into text.

Coordinates are PDF points with a top-left origin, the same system PyMuPDF, pdfplumber and the stored
OCR boxes use, so a viewer can draw them on the page image by multiplying by (image_width / page_width).
"""

import re
from dataclasses import dataclass


def norm(token: str) -> str:
    return re.sub(r"\W", "", token.casefold())


@dataclass
class Match:
    bbox: list[float]
    line_boxes: list[list[float]]
    text: str


def _union(boxes: list[list[float]]) -> list[float]:
    return [
        round(min(b[0] for b in boxes), 2),
        round(min(b[1] for b in boxes), 2),
        round(max(b[2] for b in boxes), 2),
        round(max(b[3] for b in boxes), 2),
    ]


def locate(words: list[list], query: str, limit: int = 20) -> list[Match]:
    """Find every occurrence of `query` as consecutive words. Case and punctuation are ignored."""
    wanted = [n for n in (norm(t) for t in query.split()) if n]
    if not wanted:
        return []
    kept = [(i, norm(w[4])) for i, w in enumerate(words)]
    kept = [(i, n) for i, n in kept if n]
    toks = [n for _, n in kept]
    matches: list[Match] = []
    k = len(wanted)
    for start in range(len(toks) - k + 1):
        if toks[start : start + k] != wanted:
            continue
        hit = [words[kept[j][0]] for j in range(start, start + k)]
        by_line: dict[int, list[list[float]]] = {}
        for w in hit:
            by_line.setdefault(w[5], []).append(w[:4])
        matches.append(
            Match(
                bbox=_union([w[:4] for w in hit]),
                line_boxes=[_union(b) for b in by_line.values()],
                text=" ".join(w[4] for w in hit),
            )
        )
        if len(matches) >= limit:
            break
    return matches


def text_in_bbox(words: list[list], bbox: list[float]) -> str:
    """Words whose centre lies inside the rectangle, in reading order."""
    x0, y0, x1, y1 = bbox
    inside = [w for w in words if x0 <= (w[0] + w[2]) / 2 <= x1 and y0 <= (w[1] + w[3]) / 2 <= y1]
    inside.sort(key=lambda w: (round((w[1] + w[3]) / 2 / 4), w[0]))
    return " ".join(w[4] for w in inside)
