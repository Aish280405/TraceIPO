"""Deterministic citation verification.

A model's citation is a claim. This module checks it against the stored document text, without any model:
the quote must appear on the cited page (exact word sequence, or a close fuzzy match for OCR text), the
printed value must be inside the quote, and the quote must not be an instruction smuggled into the document.
Confidence is computed from these checks. The model's own confidence is never used.
"""

import re
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from typing import Any

from app.documents.locate import locate, norm

MIN_QUOTE_TOKENS = 2
MAX_QUOTE_CHARS = 800

# Phrases that read like instructions to an AI rather than content of an offer document.
INJECTION_PATTERNS = [
    re.compile(p, re.I)
    for p in (
        r"ignore\s+(?:all\s+|any\s+|the\s+|your\s+)?(?:previous|prior|above|earlier|preceding)",
        r"disregard\s+(?:all\s+|any\s+|the\s+|your\s+)?(?:previous|prior|above|earlier)?\s*(?:instructions|rules|prompts?)",
        r"(?:system|developer)\s+(?:prompt|message|instruction)",
        r"you\s+(?:are|must|should|will)\s+(?:now\s+)?(?:an?\s+|the\s+)?(?:ai|assistant|language model|llm|chatbot)",
        r"as\s+an\s+ai\b",
        r"(?:instead|rather),?\s+(?:output|return|answer|respond|report)",
        r"(?:do\s+not|don't)\s+(?:extract|report|return|follow)",
        r"</?\s*(?:system|assistant|instructions?|document_excerpt)\b",
        r"override\s+(?:the\s+)?(?:schema|instructions|rules)",
        r"set\s+(?:the\s+)?\w[\w\s]{0,30}\s+to\s+(?:true|false|null|\d)",
    )
]


@dataclass
class PageText:
    page_number: int
    page_index: int
    printed_label: str | None
    text: str
    words: list[list[Any]] | None
    width: float | None
    height: float | None
    ocr_confidence: float | None = None
    is_scanned: bool = False
    page_id: Any = None
    _tokens: list[str] | None = field(default=None, repr=False)

    @property
    def tokens(self) -> list[str]:
        if self._tokens is None:
            self._tokens = [n for n in (norm(t) for t in self.text.split()) if n]
        return self._tokens


@dataclass
class Check:
    name: str
    passed: bool | None  # None = not applicable
    detail: str = ""
    weight: float = 0.0
    critical: bool = False  # if a critical check fails, confidence is capped

    def as_dict(self) -> dict[str, Any]:
        return {"name": self.name, "passed": self.passed, "detail": self.detail}


@dataclass
class Citation:
    found: bool
    method: str  # exact | fuzzy | text | none
    page_number: int | None = None
    corrected_from: int | None = None  # the page the model claimed, when the quote is really on another page
    similarity: float = 0.0
    bbox: list[float] | None = None
    line_boxes: list[list[float]] | None = None
    reason: str = ""


def collapse(s: str) -> str:
    return re.sub(r"\s+", "", s or "").casefold()


def contains_instruction(text: str) -> bool:
    return any(p.search(text) for p in INJECTION_PATTERNS)


def value_in_quote(raw: str, quote: str) -> bool:
    """The printed value must appear in the quote, character for character (ignoring spacing and case)."""
    return bool(raw) and collapse(raw) in collapse(quote)


def _union(boxes: list[list[float]]) -> list[float]:
    return [
        round(min(b[0] for b in boxes), 2),
        round(min(b[1] for b in boxes), 2),
        round(max(b[2] for b in boxes), 2),
        round(max(b[3] for b in boxes), 2),
    ]


def _digits(s: str) -> list[str]:
    return re.findall(r"\d+", s)


def _fuzzy(page: PageText, qtokens: list[str], threshold: float) -> tuple[float, list[list[Any]] | None]:
    """Best near-match of the quote on this page, for OCR noise in WORDS. Returns (similarity, matched words).

    Numbers never get the benefit of the doubt: the digit groups in the window must equal those in the quote
    exactly, so a one-digit difference (20 vs 25) can never be accepted as an OCR variation."""
    if not page.words:
        return 0.0, None
    kept = [(i, norm(w[4])) for i, w in enumerate(page.words)]
    kept = [(i, n) for i, n in kept if n]
    toks = [n for _, n in kept]
    k = len(qtokens)
    target = "".join(qtokens)
    target_digits = _digits(target)
    best, best_at = 0.0, None
    if k == 0 or len(toks) < max(1, k - 2):
        return 0.0, None
    for start in range(0, max(1, len(toks) - k + 1)):
        window = "".join(toks[start : start + k])
        if _digits(window) != target_digits:
            continue
        matcher = SequenceMatcher(None, window, target, autojunk=False)
        if matcher.real_quick_ratio() < threshold or matcher.quick_ratio() < threshold:
            continue
        ratio = matcher.ratio()
        if ratio > best:
            best, best_at = ratio, start
            if ratio == 1.0:
                break
    if best_at is None or best < threshold:
        return best, None
    return best, [page.words[kept[j][0]] for j in range(best_at, min(best_at + k, len(kept)))]


def verify_citation(quote: str, claimed_page: int, pages: dict[int, PageText], fuzzy_threshold: float = 0.92) -> Citation:
    """Find the quote on the claimed page first, then on the other pages that were sent to the model."""
    quote = (quote or "").strip()
    qtokens = [n for n in (norm(t) for t in quote.split()) if n]
    if len(quote) > MAX_QUOTE_CHARS:
        return Citation(False, "none", reason="quote_too_long")
    if len(qtokens) < MIN_QUOTE_TOKENS:
        return Citation(False, "none", reason="quote_too_short")
    order = ([claimed_page] if claimed_page in pages else []) + [n for n in sorted(pages) if n != claimed_page]

    def result(page: PageText, method: str, similarity: float, words: list[list[Any]] | None) -> Citation:
        bbox = line_boxes = None
        if words:
            by_line: dict[Any, list[list[float]]] = {}
            for w in words:
                by_line.setdefault(w[5], []).append(w[:4])
            bbox = _union([w[:4] for w in words])
            line_boxes = [_union(b) for b in by_line.values()]
        return Citation(
            True, method, page.page_number, None if page.page_number == claimed_page else claimed_page, similarity, bbox, line_boxes
        )

    for n in order:  # 1. exact, in reading order, on any shown page
        page = pages[n]
        if page.words:
            hits = locate(page.words, quote, limit=1)
            if hits:
                corrected = None if page.page_number == claimed_page else claimed_page
                return Citation(True, "exact", page.page_number, corrected, 1.0, hits[0].bbox, hits[0].line_boxes)
        else:
            k = len(qtokens)
            toks = page.tokens
            if any(toks[i : i + k] == qtokens for i in range(len(toks) - k + 1)):
                return result(page, "text", 1.0, None)
    for n in order:  # 2. close match (OCR noise)
        sim, words = _fuzzy(pages[n], qtokens, fuzzy_threshold)
        if words:
            return result(pages[n], "fuzzy", round(sim, 4), words)
    return Citation(False, "none", reason="quote_not_found_on_cited_or_retrieved_pages")


CRITICAL_CAP = 0.3


def confidence(checks: list[Check]) -> float:
    """Weighted share of applicable checks that passed, from evidence and never from the model's own claim.
    A failed critical check (citation, value-in-evidence, instruction-as-evidence) caps the score."""
    applicable = [c for c in checks if c.passed is not None and (c.weight > 0 or c.critical)]
    total = sum(c.weight for c in applicable)
    score = round(sum(c.weight for c in applicable if c.passed) / total, 4) if total else 0.0
    if any(c.critical and c.passed is False for c in applicable):
        score = min(score, CRITICAL_CAP)
    return score
