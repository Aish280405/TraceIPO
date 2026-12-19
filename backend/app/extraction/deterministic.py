"""Restricted inputs (exposure files) read by local, deterministic code. No model is involved.

Rows are matched by label patterns from the registry. Zero matching rows leaves the field missing. Several
rows with different values are all stored and flagged for review. Nothing is guessed. Each value goes through
the same citation check and normalisation as a model answer, so the evidence trail has one shape.
"""

import re
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.extraction.candidates import Draft, build_draft, missing_draft
from app.extraction.engine import load_pages
from app.extraction.normalize import find_date_text, parse_number
from app.extraction.registry import FieldSpec, GroupSpec
from app.extraction.schemas import Evidence, Item
from app.models import DocumentTable
from app.models.enums import ValidationStatus

_UNIT_CAPTION = re.compile(r"(?:(?:₹|rs\.?|inr)\s*)?\(?\s*in\s+(?:₹\s*)?(crore|cr|million|lakh|lac|billion)s?\s*\)?|\(\s*(?:₹|rs\.?)\s*(crore|cr|million|lakh)s?\s*\)", re.I)


def _label(cells: list[str]) -> str:
    return next((c for c in cells if c.strip()), "")


def _value_cell(spec: FieldSpec, cells: list[str]) -> str | None:
    if spec.type == "date":
        return find_date_text(" ".join(cells))
    for c in reversed(cells[1:] if len(cells) > 1 else cells):
        if c.strip() and parse_number(c) is not None:
            return c.strip()
    return None


def extract(db: Session, version_id: uuid.UUID, group: GroupSpec, doc_type, settings: Settings) -> list[Draft]:
    tables = list(
        db.scalars(select(DocumentTable).where(DocumentTable.document_version_id == version_id).order_by(DocumentTable.page_number, DocumentTable.table_index))
    )
    pages = load_pages(db, version_id, sorted({t.page_number for t in tables}) or [0])
    drafts: list[Draft] = []
    for spec in group.fields_for(doc_type):
        patterns = [re.compile(p, re.I) for p in spec.label_patterns]
        found: list[Draft] = []
        for t in tables:
            page_text = pages[t.page_number].text if t.page_number in pages else ""
            caption = _UNIT_CAPTION.search(page_text)
            unit = caption.group(0).strip(" ()") if caption else None
            for row in t.rows:
                cells = [str(c) for c in row]
                if not any(p.search(_label(cells)) for p in patterns):
                    continue
                raw = _value_cell(spec, cells)
                if raw is None:
                    continue
                quote = " ".join(c for c in cells if c.strip())
                item = Item(raw_value=raw, unit=unit, evidence=Evidence(page_number=t.page_number, quote=quote))
                found.append(build_draft(spec, item, len(found), pages, settings))
        if not found:
            drafts.append(missing_draft(spec, "no row matched the label patterns", sorted(pages)))
            continue
        distinct = {(d.normalized_value or d.raw_value) for d in found}
        if len(distinct) > 1:  # ambiguous: show every match to the reviewer, decide nothing
            for d in found:
                d.checks.setdefault("warnings", []).append(f"{len(found)} rows match this label with different values")
                if d.validation_status == ValidationStatus.VERIFIED:
                    d.validation_status = ValidationStatus.NEEDS_REVIEW
            drafts += found
        else:
            first = found[0]
            first.checks["corroborating_pages"] = [d.page.page_number for d in found[1:] if d.page]
            drafts.append(first)
    return drafts


def describe(draft: Draft) -> dict[str, Any]:
    return {"field": draft.field_key, "status": draft.validation_status.value, "raw": draft.raw_value}
