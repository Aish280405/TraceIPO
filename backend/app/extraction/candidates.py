"""Turn one model item into a candidate: verify the citation, normalise the value, compute confidence.

Nothing in here trusts the model. A candidate is `verified` only if the quote is on the cited page, the printed
value is inside the quote, the value parses, and the unit and period (where the field needs them) are stated.
"""

import re
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from app.core.config import Settings
from app.documents.parsers.common import COORD_SYSTEM
from app.extraction.normalize import Normalized, is_placeholder, normalize_period, normalize_value
from app.extraction.registry import FieldSpec
from app.extraction.schemas import Item
from app.extraction.verifier import (
    Check,
    Citation,
    PageText,
    confidence,
    contains_instruction,
    value_in_quote,
    verify_citation,
)
from app.models.enums import ValidationStatus

W_CITATION, W_EXACT, W_PAGE, W_VALUE, W_PARSE, W_UNIT, W_PERIOD, W_OCR, W_BBOX = 0.30, 0.05, 0.05, 0.25, 0.15, 0.10, 0.10, 0.05, 0.05
_YEAR = re.compile(r"(?:19|20)\d{2}")
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")


@dataclass
class Draft:
    """Everything needed to insert one ExtractedFieldCandidate."""

    field_key: str
    item_index: int
    validation_status: ValidationStatus
    value_type: str
    raw_value: str | None = None
    normalized_value: str | None = None
    value_numeric: Decimal | None = None
    unit: str | None = None
    stated_unit: str | None = None
    currency: str | None = None
    period: str | None = None
    period_raw: str | None = None
    record_values: dict[str, Any] | None = None
    normalized_record: dict[str, Any] | None = None
    source_text: str | None = None
    page: PageText | None = None
    source_bbox: dict[str, Any] | None = None
    confidence: Decimal | None = None
    checks: dict[str, Any] = field(default_factory=dict)


def _period_supported(period_raw: str, page_text: str) -> bool:
    """The period words the model reported (years, month names) must appear on the cited page."""
    lower = page_text.lower()
    years = _YEAR.findall(period_raw)
    months = [m for m in _MONTHS if m in period_raw.lower()]
    return bool(years or months) and all(y in lower for y in years) and all(m in lower for m in months)


def missing_draft(spec: FieldSpec, reason: str | None, pages_searched: list[int]) -> Draft:
    return Draft(
        spec.key, 0, ValidationStatus.MISSING, spec.type,
        checks={"checks": [], "warnings": [], "pages_searched": pages_searched, "model_note": (reason or "")[:300]},
    )  # fmt: skip


def build_draft(spec: FieldSpec, item: Item, index: int, pages: dict[int, PageText], settings: Settings) -> Draft:
    quote = item.evidence.quote.strip()
    claimed = item.evidence.page_number
    checks: list[Check] = []
    warnings: list[str] = []
    draft = Draft(spec.key, index, ValidationStatus.NEEDS_REVIEW, spec.type, stated_unit=item.unit, period_raw=item.period, source_text=quote)

    is_record = spec.type == "record"
    raw = item.raw_value.strip() if item.raw_value else None
    if not is_record and (raw is None or is_placeholder(raw)):
        # The page prints a placeholder (for example [●]) or the model gave no value: that is a missing value.
        draft.validation_status, draft.raw_value = ValidationStatus.MISSING, raw
        draft.checks = {"checks": [], "warnings": ["The document prints no value (placeholder or blank)"], "pages_searched": sorted(pages)}
        return draft
    draft.raw_value = raw

    # 1. The citation, checked against the stored page text.
    cite: Citation = verify_citation(quote, claimed, pages, settings.extraction_fuzzy_threshold)
    page = pages.get(cite.page_number) if cite.found and cite.page_number else None
    checks.append(Check("citation_found", cite.found, cite.reason or f"{cite.method} match on page {cite.page_number}", W_CITATION, critical=True))
    if cite.found:
        checks.append(Check("exact_quote", cite.method in ("exact", "text"), f"{cite.method}, similarity {cite.similarity}", W_EXACT))
        checks.append(Check("cited_page_correct", cite.corrected_from is None, f"model cited page {claimed}" if cite.corrected_from else "", W_PAGE))
        if cite.method == "fuzzy":
            warnings.append("Quote matched only approximately (OCR noise?); check the page image")
        if cite.corrected_from is not None:
            warnings.append(f"The model cited page {claimed} but the quote is on page {cite.page_number}")
    draft.page = page
    if page is not None:
        draft.source_bbox = {
            "coord_system": COORD_SYSTEM, "page_width": page.width, "page_height": page.height,
            "bbox": cite.bbox, "line_boxes": cite.line_boxes,
        }  # fmt: skip
        if page.words:
            checks.append(Check("bbox_located", cite.bbox is not None, "", W_BBOX))
        if page.is_scanned and page.ocr_confidence is not None:
            checks.append(Check("ocr_quality", page.ocr_confidence >= settings.ocr_low_confidence, f"mean OCR confidence {page.ocr_confidence:.2f}", W_OCR))
            if page.ocr_confidence < settings.ocr_low_confidence:
                warnings.append(f"Low OCR confidence on the cited page ({page.ocr_confidence:.2f})")

    # 2. Instruction-like text in the evidence is never accepted as evidence.
    injected = contains_instruction(quote)
    checks.append(Check("evidence_is_not_an_instruction", not injected, "the quote reads like an instruction to an AI" if injected else "", 0.0, critical=True))
    page_has_instruction = bool(page and contains_instruction(page.text))
    if page_has_instruction and not injected:
        warnings.append("The cited page contains instruction-like text; read it before relying on this value")

    # 3. The value, normalised by code.
    evidence_text = quote
    page_text = page.text if page else ""
    if is_record:
        norm = _record(spec, item, quote, page_text, checks, warnings, draft)
        in_quote = norm
    else:
        n: Normalized = normalize_value(spec, raw, item.unit, evidence_text, page_text)
        in_quote = value_in_quote(raw or "", quote)
        checks.append(Check("value_in_evidence", in_quote, "" if in_quote else f"'{raw}' is not in the quote", W_VALUE, critical=True))
        _apply(draft, n)
        checks.append(Check("value_parses", not n.hard_failure, ",".join(n.issues), W_PARSE))
        if spec.type == "money" and spec.canonical_unit == "inr_crore":
            clear = n.numeric is not None and "unit_unverified" not in n.issues
            checks.append(Check("unit_stated_on_page", clear, ",".join(i for i in n.issues if i.startswith("unit")), W_UNIT))
            if not clear:
                warnings.append("The unit is not stated on the cited page, so the value was not converted")
        elif spec.type == "money":
            checks.append(Check("currency_stated", "currency_not_stated" not in n.issues, "", W_UNIT))
            if "currency_not_stated" in n.issues:
                warnings.append("The currency is not stated next to the value")
        if "unclassified" in n.issues:
            warnings.append("The text could not be classified")

    # 4. The period.
    if spec.period != "none":
        _period(spec, item, page_text, checks, warnings, draft)

    draft.checks = {
        "checks": [c.as_dict() for c in checks],
        "warnings": warnings,
        "citation": {"method": cite.method, "claimed_page": claimed, "found_page": cite.page_number, "similarity": cite.similarity},
        "page_contains_instruction_like_text": page_has_instruction,
    }
    draft.confidence = Decimal(str(confidence(checks)))

    # 5. Status.
    failed_hard = draft.checks and any(c.name == "value_parses" and c.passed is False for c in checks)
    if not cite.found or not in_quote or injected:
        draft.validation_status = ValidationStatus.UNSUPPORTED
        _discard_normalised(draft)  # the raw text stays for audit; nothing downstream can use an unsupported value
    elif failed_hard:
        draft.validation_status = ValidationStatus.INVALID
    elif warnings or any(c.passed is False for c in checks):
        draft.validation_status = ValidationStatus.NEEDS_REVIEW
    else:
        draft.validation_status = ValidationStatus.VERIFIED
    return draft


def _discard_normalised(draft: Draft) -> None:
    draft.normalized_value = draft.value_numeric = draft.unit = draft.currency = None
    draft.normalized_record = None


def _apply(draft: Draft, n: Normalized) -> None:
    draft.normalized_value, draft.value_numeric, draft.unit, draft.currency = n.normalized_value, n.numeric, n.unit, n.currency


def _period(spec: FieldSpec, item: Item, page_text: str, checks: list[Check], warnings: list[str], draft: Draft) -> None:
    raw = (item.period or "").strip()
    if not raw:
        if spec.period == "required":
            checks.append(Check("period_stated", False, "no period given", W_PERIOD))
            warnings.append("No period was reported for a figure that needs one")
        return
    norm = normalize_period(raw)
    supported = _period_supported(raw, page_text)
    draft.period = norm
    ok = norm is not None and supported
    checks.append(Check("period_stated", ok, f"{raw!r} -> {norm}" + ("" if supported else " (not found on the cited page)"), W_PERIOD))
    if not ok:
        warnings.append(f"Period '{raw}' could not be confirmed on the cited page")


def _record(spec: FieldSpec, item: Item, quote: str, page_text: str, checks: list[Check], warnings: list[str], draft: Draft) -> bool:
    """A table row: every cell value must be inside the row quote and normalise cleanly."""
    values = {k: (v.strip() if isinstance(v, str) else v) for k, v in (item.record or {}).items()}
    draft.record_values = values
    draft.raw_value = "; ".join(f"{k}={v}" for k, v in values.items() if v)[:1000] or None
    out: dict[str, Any] = {}
    all_in = bool(values)
    problems = 0
    for rf in spec.record_fields:
        raw = values.get(rf.key)
        if raw is None or is_placeholder(raw):
            continue
        inside = value_in_quote(raw, quote)
        n = normalize_value(rf, raw, item.unit, quote, page_text)
        status = "ok"
        if not inside:
            status, all_in = "not_in_evidence", False
        elif n.hard_failure:
            status = "parse_failed"
        elif n.issues:
            status = ",".join(n.issues)
        problems += status != "ok"
        out[rf.key] = {"raw": raw, "value": n.normalized_value, "unit": n.unit, "status": status}
    draft.normalized_record = out
    first_ok = bool(out) and all(v["status"] != "not_in_evidence" for v in out.values())
    checks.append(Check("row_values_in_evidence", all_in and first_ok, "", W_VALUE, critical=True))
    checks.append(Check("row_values_parse", problems == 0, f"{problems} cell(s) need review" if problems else "", W_PARSE))
    if problems:
        warnings.append(f"{problems} cell(s) in this row did not validate cleanly")
    return all_in and first_ok
