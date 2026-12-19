"""Human-entered structured forms for policy and exposure inputs. The model never sees these."""

import uuid

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.errors import DomainValidationError, NotFoundError
from app.extraction.candidates import Draft, _apply
from app.extraction.engine import candidate_row, load_pages
from app.extraction.normalize import normalize_period, normalize_value
from app.extraction.registry import Registry
from app.extraction.verifier import Check, confidence, value_in_quote, verify_citation
from app.models import DocumentVersion, ExtractedFieldCandidate, IPOCase, User
from app.models.enums import ExtractorKind, ValidationStatus
from app.services.audit import AuditService


def enter(
    db: Session,
    registry: Registry,
    settings: Settings,
    audit: AuditService,
    *,
    case_id: uuid.UUID,
    field_key: str,
    raw_value: str,
    unit: str | None,
    period: str | None,
    source_version_id: uuid.UUID | None,
    source_page: int | None,
    evidence_quote: str | None,
    source_description: str | None,
    actor: User,
) -> ExtractedFieldCandidate:
    if db.get(IPOCase, case_id) is None:
        raise NotFoundError("IPO case not found")
    try:
        group, spec = registry.field(field_key)
    except KeyError as exc:
        raise NotFoundError(f"Unknown field '{field_key}'") from exc
    if group.mode == "llm":
        raise DomainValidationError(f"'{field_key}' is read from public documents by extraction; it is not entered by hand")
    if spec.type == "record":
        raise DomainValidationError("Row fields cannot be entered on this form")
    if not (source_version_id and source_page) and not (source_description and len(source_description.strip()) >= 5):
        raise DomainValidationError("Give the source: a document version and page, or a description of where the figure comes from")

    checks: list[Check] = []
    warnings: list[str] = []
    draft = Draft(field_key, 0, ValidationStatus.NEEDS_REVIEW, spec.type, raw_value=raw_value.strip(), stated_unit=unit, period_raw=period)
    n = normalize_value(spec, raw_value.strip(), unit, evidence_quote or "", unit or "")
    if n.hard_failure:
        raise DomainValidationError(f"'{raw_value}' is not a valid {spec.type} value for {field_key} ({', '.join(n.issues)})")
    _apply(draft, n)
    checks.append(Check("value_parses", True, "", 0.2))
    if spec.type == "money" and spec.canonical_unit == "inr_crore":
        clear = n.numeric is not None
        checks.append(Check("unit_stated", clear, "", 0.1))
        if not clear:
            raise DomainValidationError("State the unit for this amount (for example '₹ crore' or '₹ million')")
    if period:
        draft.period = normalize_period(period)

    if source_version_id and source_page:
        version = db.get(DocumentVersion, source_version_id)
        if version is None or version.case_id != case_id:
            raise NotFoundError("Source document version not found in this case")
        pages = load_pages(db, source_version_id, [source_page])
        if source_page not in pages:
            raise NotFoundError("Source page not found (is the document parsed?)")
        draft.page = pages[source_page]
        if evidence_quote:
            cite = verify_citation(evidence_quote, source_page, pages, settings.extraction_fuzzy_threshold)
            draft.source_text = evidence_quote.strip()
            checks.append(Check("citation_found", cite.found, cite.reason, 0.4))
            checks.append(Check("value_in_evidence", value_in_quote(raw_value, evidence_quote), "", 0.3))
            if cite.found and cite.page_number == source_page:
                draft.source_bbox = {"coord_system": "pdf_points_top_left", "page_width": draft.page.width, "page_height": draft.page.height,
                                     "bbox": cite.bbox, "line_boxes": cite.line_boxes}  # fmt: skip
            else:
                warnings.append("The quote could not be found on the stated page")
        else:
            warnings.append("No evidence quote was given for the stated page")
    else:
        draft.source_text = f"Source stated by the person entering it: {source_description.strip()}"
        warnings.append("Figure entered from a source outside the vault; a second person must confirm it")

    draft.checks = {"checks": [c.as_dict() for c in checks], "warnings": warnings, "entered_by": str(actor.id), "entered_via": "form"}
    draft.confidence = confidence(checks) if checks else None  # type: ignore[assignment]
    row = candidate_row(draft, None, case_id, source_version_id, extractor=ExtractorKind.MANUAL, method="manual_form", provider="manual", model_id=None, is_mock=False)
    db.add(row)
    db.flush()
    audit.record("extraction.manual_input", "extracted_field_candidate", row.id, actor_id=actor.id, case_id=case_id,
                 after={"field": field_key, "raw": raw_value, "source": source_description or f"{source_version_id} p{source_page}"})  # fmt: skip
    db.commit()
    return row

