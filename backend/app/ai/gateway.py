"""The only way document text reaches an AI provider.

Design
* `AIPayload` can only be created by `AIGateway` (constructor needs a private token), so provider code
  cannot be handed text that did not pass the check.
* The gateway re-reads the document's classification from the database on every call. It does not trust
  objects, caller arguments or cached flags.
* A blocked attempt raises `RestrictedContentError` and is written to the audit log.
* Text is delivered in bounded chunks of a few pages (`iter_chunks`). Nothing here ever builds a whole
  document in memory, so a 554-page RHP never meets an LLM context window as one blob.
* Only this module may import `app.ai.providers`, and only providers may import LLM SDKs. A test scans the
  source tree for violations.
"""

import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.classification import is_ai_eligible
from app.ai.providers import LLMProvider, build_provider
from app.core.config import get_settings
from app.core.errors import NotFoundError, RestrictedContentError
from app.models import Document, DocumentPage, DocumentVersion
from app.services.audit import AuditService

log = structlog.get_logger(__name__)
_ISSUER = object()


@dataclass(frozen=True)
class AIPayload:
    """Page text cleared for an AI provider. Create only through `AIGateway`."""

    document_version_id: uuid.UUID
    pages: tuple[tuple[int, str], ...]  # (page_number, text)
    _issuer: Any = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        if self._issuer is not _ISSUER:
            raise TypeError("AIPayload can only be created by AIGateway")

    @property
    def text(self) -> str:
        return "\n\n".join(f"[page {n}]\n{t}" for n, t in self.pages)

    @property
    def page_range(self) -> tuple[int, int]:
        return self.pages[0][0], self.pages[-1][0]


class AIGateway:
    def __init__(self, db: Session, provider: LLMProvider | None = None, max_chunk_chars: int | None = None):
        settings = get_settings()
        self.db = db
        self.provider = provider or build_provider(settings.llm_provider)
        self.max_chunk_chars = max_chunk_chars or settings.ai_chunk_max_chars

    # -- eligibility ---------------------------------------------------------------------------
    def _assert_eligible(self, version_id: uuid.UUID, purpose: str) -> DocumentVersion:
        row = self.db.execute(
            select(DocumentVersion, Document)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(DocumentVersion.id == version_id)
        ).first()
        if row is None:
            raise NotFoundError("Document version not found")
        version, doc = row
        if not is_ai_eligible(doc.doc_type, doc.confidentiality):
            AuditService(self.db).record(
                "ai.request_blocked",
                "document_version",
                version.id,
                case_id=version.case_id,
                after={"reason": "restricted_document", "doc_type": doc.doc_type.value, "purpose": purpose},
            )
            self.db.commit()
            log.warning("ai_request_blocked", document_version_id=str(version.id), purpose=purpose)
            raise RestrictedContentError("This document is restricted and cannot be sent to an AI provider")
        return version

    # -- payloads ------------------------------------------------------------------------------
    def pages_payload(self, version_id: uuid.UUID, page_numbers: list[int], purpose: str = "extraction") -> AIPayload:
        self._assert_eligible(version_id, purpose)
        rows = self.db.execute(
            select(DocumentPage.page_number, DocumentPage.text)
            .where(DocumentPage.document_version_id == version_id, DocumentPage.page_number.in_(page_numbers))
            .order_by(DocumentPage.page_number)
        ).all()
        return AIPayload(version_id, tuple((n, t) for n, t in rows), _issuer=_ISSUER)

    def iter_chunks(self, version_id: uuid.UUID, purpose: str = "extraction") -> Iterator[AIPayload]:
        """Yield payloads of whole pages, each at most `max_chunk_chars` of text (a single oversized page
        is truncated). Pages are fetched in small batches, never the whole document."""
        self._assert_eligible(version_id, purpose)
        buffer: list[tuple[int, str]] = []
        size = 0
        last = 0
        while True:
            batch = self.db.execute(
                select(DocumentPage.page_number, DocumentPage.text)
                .where(DocumentPage.document_version_id == version_id, DocumentPage.page_number > last)
                .order_by(DocumentPage.page_number)
                .limit(25)
            ).all()
            if not batch:
                break
            for number, text in batch:
                last = number
                text = text[: self.max_chunk_chars]
                if buffer and size + len(text) > self.max_chunk_chars:
                    yield AIPayload(version_id, tuple(buffer), _issuer=_ISSUER)
                    buffer, size = [], 0
                buffer.append((number, text))
                size += len(text)
        if buffer:
            yield AIPayload(version_id, tuple(buffer), _issuer=_ISSUER)

    # -- provider call -------------------------------------------------------------------------
    def complete(self, payload: AIPayload, instruction: str) -> str:
        if not isinstance(payload, AIPayload):
            raise TypeError("complete() needs an AIPayload from this gateway")
        self._assert_eligible(payload.document_version_id, "complete")  # re-check at the moment of sending
        return self.provider.complete(payload, instruction)
