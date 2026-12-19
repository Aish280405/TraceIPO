"""The only way document text reaches an AI provider.

Design
* `AIPayload` can only be created by `AIGateway` (constructor needs a private token), so provider code
  cannot be handed text that did not pass the check.
* The gateway re-reads the document's classification from the database on every call. It does not trust
  objects, caller arguments or cached flags.
* A blocked attempt raises `RestrictedContentError` and is written to the audit log.
* Text is delivered in bounded chunks of a few pages (`iter_chunks`). Nothing here ever builds a whole
  document in memory, so a 554-page RHP never meets an LLM context window as one blob.
* Every request is size-capped here (`max_request_chars`), so no caller can send a whole document in one request.
* Document text is untrusted. `AIPayload.render()` wraps each page in a delimited block and neutralises angle
  brackets, so text inside a page cannot close the block or pose as a system message.
* Only this module may import `app.ai.providers`, and only providers may import LLM SDKs. A test scans the
  source tree for violations.
"""

import re
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import structlog
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.ai.classification import is_ai_eligible
from app.ai.providers import build_provider
from app.ai.types import LLMProvider, StructuredRequest, StructuredResponse, ToolSpec
from app.core.config import get_settings
from app.core.errors import NotFoundError, RestrictedContentError
from app.models import Document, DocumentPage, DocumentTable, DocumentVersion
from app.services.audit import AuditService

log = structlog.get_logger(__name__)
_ISSUER = object()


class AIRequestTooLargeError(ValueError):
    """The excerpts exceed the per-request cap. Retrieval should have sent fewer pages."""


_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def sanitize_excerpt(text: str) -> str:
    """Make untrusted page text safe to embed in a delimited prompt block."""
    return _CONTROL.sub("", text).replace("<", "‹").replace(">", "›")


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

    def render(self) -> str:
        """The excerpts as the model sees them: one delimited, sanitised block per page."""
        return "\n".join(
            f'<document_excerpt page="{n}">\n{sanitize_excerpt(t)}\n</document_excerpt>' for n, t in self.pages
        )

    @property
    def page_range(self) -> tuple[int, int]:
        return self.pages[0][0], self.pages[-1][0]


class AIGateway:
    def __init__(self, db: Session, provider: LLMProvider | None = None, max_chunk_chars: int | None = None):
        settings = get_settings()
        self.db = db
        self.provider = provider or build_provider(settings)
        self.max_chunk_chars = max_chunk_chars or settings.ai_chunk_max_chars
        self.page_char_limit = settings.extraction_page_char_limit
        self.max_request_chars = int(settings.extraction_max_prompt_chars * 1.25) + 2000
        self.max_output_tokens = settings.bedrock_max_output_tokens
        self.temperature = settings.llm_temperature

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

    def assert_eligible(self, version_id: uuid.UUID, purpose: str) -> DocumentVersion:
        """Public form of the check: raises RestrictedContentError (and audits the attempt) for restricted documents."""
        return self._assert_eligible(version_id, purpose)

    # -- payloads ------------------------------------------------------------------------------
    def pages_payload(self, version_id: uuid.UUID, page_numbers: list[int], purpose: str = "extraction") -> AIPayload:
        self._assert_eligible(version_id, purpose)
        rows = self.db.execute(
            select(DocumentPage.page_number, DocumentPage.text)
            .where(DocumentPage.document_version_id == version_id, DocumentPage.page_number.in_(page_numbers))
            .order_by(DocumentPage.page_number)
        ).all()
        return AIPayload(version_id, tuple((n, t) for n, t in rows), _issuer=_ISSUER)

    def extraction_payload(self, version_id: uuid.UUID, page_numbers: list[int]) -> AIPayload:
        """Pages for field extraction: page text (capped) plus its tables rendered one row per line."""
        self._assert_eligible(version_id, "extraction")
        pages = self.db.execute(
            select(DocumentPage.id, DocumentPage.page_number, DocumentPage.text)
            .where(DocumentPage.document_version_id == version_id, DocumentPage.page_number.in_(page_numbers))
            .order_by(DocumentPage.page_number)
        ).all()
        tables: dict[uuid.UUID, list[list[list[str]]]] = {}
        for t in self.db.execute(
            select(DocumentTable.page_id, DocumentTable.rows)
            .where(DocumentTable.document_version_id == version_id, DocumentTable.page_number.in_(page_numbers))
            .order_by(DocumentTable.page_number, DocumentTable.table_index)
        ):
            tables.setdefault(t.page_id, []).append(t.rows)
        out = []
        for page_id, number, body in pages:
            text = body[: self.page_char_limit]
            for rows in tables.get(page_id, []):
                rendered = "\n".join(" | ".join(c for c in r) for r in rows[:60])
                text += "\n[table]\n" + rendered[:6000]
            out.append((number, text))
        return AIPayload(version_id, tuple(out), _issuer=_ISSUER)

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

    def complete_structured(
        self,
        payload: AIPayload,
        *,
        system: str,
        instruction: str,
        tool: ToolSpec,
        field_keys: list[str],
        field_specs: list[dict[str, Any]] | None = None,
    ) -> StructuredResponse:
        """Ask the provider for a schema-shaped answer about the given excerpts."""
        if not isinstance(payload, AIPayload):
            raise TypeError("complete_structured() needs an AIPayload from this gateway")
        self._assert_eligible(payload.document_version_id, "complete_structured")  # re-check at the moment of sending
        excerpts = payload.render()
        if len(excerpts) > self.max_request_chars:
            raise AIRequestTooLargeError(f"{len(excerpts)} characters exceeds the {self.max_request_chars} cap per request")
        request = StructuredRequest(
            system=system,
            instruction=instruction,
            excerpts=excerpts,
            tool=tool,
            max_tokens=self.max_output_tokens,
            temperature=self.temperature,
            payload=payload,
            field_keys=field_keys,
            field_specs=field_specs or [],
        )
        return self.provider.complete_structured(request)


def describe_provider(settings) -> LLMProvider:
    """The provider the current settings select, for status reporting. Other modules never build providers."""
    return build_provider(settings)
