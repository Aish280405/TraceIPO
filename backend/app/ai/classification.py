"""Confidentiality rules. The one place that decides what may leave the building.

Restricted documents (the bank's policy and exposure files, and its internal templates) may be parsed
by local deterministic code but must never be sent to an AI provider. The same list is enforced by a
CHECK constraint on `documents` and a trigger on `extracted_field_candidates`, so application bugs
cannot quietly bypass it.
"""

from app.core.errors import DomainValidationError
from app.models.documents import RESTRICTED_TYPE_VALUES
from app.models.enums import Confidentiality, DocumentType

RESTRICTED_DOCUMENT_TYPES: frozenset[DocumentType] = frozenset(DocumentType(v) for v in RESTRICTED_TYPE_VALUES)


def resolve_confidentiality(doc_type: DocumentType, requested: Confidentiality | None) -> Confidentiality:
    """Classify a new document. Restricted types are always restricted. Anything may be tightened
    to restricted by the uploader. Nothing is ever relaxed."""
    if doc_type in RESTRICTED_DOCUMENT_TYPES:
        if requested not in (None, Confidentiality.RESTRICTED):
            raise DomainValidationError(f"'{doc_type.value}' documents are always restricted and cannot be public")
        return Confidentiality.RESTRICTED
    return requested or Confidentiality.PUBLIC


def is_ai_eligible(doc_type: DocumentType, confidentiality: Confidentiality) -> bool:
    return confidentiality == Confidentiality.PUBLIC and doc_type not in RESTRICTED_DOCUMENT_TYPES
