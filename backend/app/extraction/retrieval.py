"""Hybrid retrieval: pick the few pages of a large document that can answer a field group.

1. Keyword shortlist: PostgreSQL full-text search over every page (no page text is loaded for this step).
2. Re-rank the shortlist (text loaded for at most `extraction_fts_candidates` pages) using
   - headings: short upper-case lines that match the group's heading patterns,
   - keyword frequency,
   - table structure: tables whose header row matches the group's table hints,
   - a penalty for contents/index pages, which mention every heading but contain no facts.
3. Add the following page when a table runs over.
4. Keep the best pages within a character budget, split into batches.

Semantic (embedding) retrieval is an extension point (`Retriever`); it is not implemented in this phase.
"""

import re
import uuid
from dataclasses import dataclass, field
from functools import reduce
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.extraction.registry import GroupSpec
from app.models import DocumentPage, DocumentTable

SMALL_DOCUMENT_PAGES = 4  # an advertisement or a short letter: send every page
MIN_SCORE = 2.0


@dataclass
class RetrievedPage:
    page_number: int
    score: float
    reasons: list[str] = field(default_factory=list)
    chars: int = 0


@dataclass
class Retrieval:
    pages: list[RetrievedPage]
    considered: int
    total_pages: int
    truncated: bool = False
    method: str = "fts+headings+tables"

    def as_json(self) -> dict:
        return {
            "method": self.method,
            "considered": self.considered,
            "total_pages": self.total_pages,
            "truncated": self.truncated,
            "pages": [{"page": p.page_number, "score": round(p.score, 2), "reasons": p.reasons} for p in self.pages],
        }


class Retriever(Protocol):
    """Extension point for semantic retrieval (embeddings). The keyword retriever below is the default."""

    def retrieve(self, db: Session, version_id: uuid.UUID, group: GroupSpec, settings: Settings) -> Retrieval: ...


_TOC_LINE = re.compile(r"(\.{3,}|…{2,}|\s\d{1,4}\s*$)")
_NUMERIC = re.compile(r"^[\(\-]?[₹$]?\d[\d,]*(\.\d+)?%?\)?$")


def _is_contents_page(lines: list[str]) -> bool:
    body = [ln for ln in lines if ln.strip()]
    if len(body) < 8:
        return False
    return sum(1 for ln in body if _TOC_LINE.search(ln) and len(ln.split()) <= 14) / len(body) > 0.4


def _heading_hits(lines: list[str], headings: list[str]) -> list[str]:
    hits = []
    for ln in lines:
        s = ln.strip()
        if not s or len(s.split()) > 14 or _TOC_LINE.search(s):
            continue
        letters = [c for c in s if c.isalpha()]
        if not letters or sum(c.isupper() for c in letters) / len(letters) < 0.6:
            continue
        for h in headings:
            if h.lower() in s.lower() and h not in hits:
                hits.append(h)
    return hits


def score_page(text: str, table_headers: list[str], group: GroupSpec, fts_norm: float) -> RetrievedPage | None:
    spec = group.retrieval
    lines = text.splitlines()
    page = RetrievedPage(0, 0.0)
    page.score += 4.0 * fts_norm
    page.reasons.append(f"keyword_index={fts_norm:.2f}")
    heads = _heading_hits(lines, spec.headings)
    if heads:
        page.score += min(4.0 * len(heads), 8.0)
        page.reasons.append("heading:" + ",".join(heads[:3]))
    lower = text.lower()
    freq = sum(min(lower.count(k.lower()), 4) for k in spec.keywords)
    if freq:
        page.score += min(freq * 0.4, 4.0)
        page.reasons.append(f"keyword_hits={freq}")
    for header in table_headers:
        hl = header.lower()
        matched = [t for t in spec.table_hints if t.lower() in hl]
        if matched:
            page.score += 3.0
            page.reasons.append("table_header:" + ",".join(matched[:2]))
            break
    if spec.table_hints:
        tokens = text.split()
        if tokens and sum(1 for t in tokens if _NUMERIC.match(t)) / len(tokens) > 0.25:
            page.score += 1.0
            page.reasons.append("numeric_dense")
    if _is_contents_page(lines):
        page.score *= 0.1
        page.reasons.append("contents_page")
    page.chars = len(text)
    return page


class KeywordRetriever:
    def retrieve(self, db: Session, version_id: uuid.UUID, group: GroupSpec, settings: Settings) -> Retrieval:
        total = db.scalar(select(func.count()).select_from(DocumentPage).where(DocumentPage.document_version_id == version_id)) or 0
        if total == 0:
            return Retrieval([], 0, 0)
        limit = settings.extraction_page_char_limit
        if total <= SMALL_DOCUMENT_PAGES:
            rows = db.execute(
                select(DocumentPage.page_number, func.length(DocumentPage.text))
                .where(DocumentPage.document_version_id == version_id)
                .order_by(DocumentPage.page_number)
            ).all()
            return Retrieval([RetrievedPage(n, 10.0, ["small_document"], min(c, limit)) for n, c in rows], total, total, method="all_pages")

        phrases = [p for p in group.retrieval.keywords + group.retrieval.headings if p.strip()]
        query = reduce(lambda a, b: a.op("||")(b), [func.phraseto_tsquery("english", p) for p in phrases])
        rank = func.ts_rank_cd(DocumentPage.search_vector, query)
        shortlist = db.execute(
            select(DocumentPage.page_number, DocumentPage.text, rank.label("rank"))
            .where(DocumentPage.document_version_id == version_id, DocumentPage.search_vector.op("@@")(query))
            .order_by(rank.desc(), DocumentPage.page_number)
            .limit(settings.extraction_fts_candidates)
        ).all()
        if not shortlist and not group.retrieval.always_pages:
            return Retrieval([], 0, total)
        numbers = [r.page_number for r in shortlist]
        headers: dict[int, list[str]] = {}
        for page_number, first_row in db.execute(
            select(DocumentTable.page_number, DocumentTable.rows[0]).where(
                DocumentTable.document_version_id == version_id, DocumentTable.page_number.in_(numbers)
            )
        ):
            headers.setdefault(page_number, []).append(" ".join(str(c) for c in (first_row or [])))
        top = max((float(r.rank) for r in shortlist), default=1.0) or 1.0
        scored: list[RetrievedPage] = []
        for r in shortlist:
            p = score_page(r.text, headers.get(r.page_number, []), group, float(r.rank) / top)
            if p is not None:
                p.page_number = r.page_number
                p.chars = min(len(r.text), limit)
                scored.append(p)
        scored.sort(key=lambda p: (-p.score, p.page_number))
        chosen = [p for p in scored if p.score >= MIN_SCORE][: group.retrieval.max_pages]
        chosen_numbers = {p.page_number for p in chosen}
        # A table can continue onto the next page: bring that page along.
        with_tables = {n for n in chosen_numbers if n in headers}
        if with_tables:
            follow = [n + 1 for n in with_tables if n + 1 not in chosen_numbers]
            rows = db.execute(
                select(DocumentPage.page_number, func.length(DocumentPage.text))
                .join(DocumentTable, DocumentTable.page_id == DocumentPage.id)
                .where(DocumentPage.document_version_id == version_id, DocumentPage.page_number.in_(follow))
            ).all()
            for n, c in rows:
                chosen.append(RetrievedPage(n, MIN_SCORE, ["table_continuation"], min(c, limit)))
        have = {p.page_number for p in chosen}
        extra = [n for n in group.retrieval.always_pages if n not in have and n <= total]
        if extra:
            for n, c in db.execute(
                select(DocumentPage.page_number, func.length(DocumentPage.text)).where(
                    DocumentPage.document_version_id == version_id, DocumentPage.page_number.in_(extra)
                )
            ):
                chosen.append(RetrievedPage(n, 9.0, ["always_include"], min(c, limit)))
        return Retrieval(sorted(chosen, key=lambda p: p.page_number), len(shortlist), total)


def make_batches(pages: list[RetrievedPage], budget_chars: int, max_batches: int) -> tuple[list[list[int]], bool]:
    """Group pages into batches of at most `budget_chars` of page text. If the total exceeds what
    `max_batches` can carry, the lowest-scoring pages are dropped (and `truncated` is True)."""
    ranked = sorted(pages, key=lambda p: (-p.score, p.page_number))
    kept: list[RetrievedPage] = []
    used = 0
    for p in ranked:
        if used + p.chars > budget_chars * max_batches and kept:
            continue
        kept.append(p)
        used += p.chars
    truncated = len(kept) < len(pages)
    batches: list[list[int]] = []
    current: list[int] = []
    size = 0
    for p in sorted(kept, key=lambda p: p.page_number):
        if current and size + p.chars > budget_chars:
            batches.append(current)
            current, size = [], 0
        current.append(p.page_number)
        size += p.chars
    if current:
        batches.append(current)
    return batches[:max_batches], truncated or len(batches) > max_batches
