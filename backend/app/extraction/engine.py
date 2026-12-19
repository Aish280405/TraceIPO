"""Run one field group against one document version.

retrieve pages -> batch within a character budget -> ask the model through the gateway (schema-checked, with
one repair attempt) -> verify every citation against the stored pages -> normalise in code -> store NEW
candidates. Earlier candidates are never touched. Token use, latency, failures and estimated cost are
recorded per request and per run.
"""

import hashlib
import json
import uuid
from decimal import Decimal
from typing import Any

import structlog
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.sql import func

from app.ai.gateway import AIGateway, AIRequestTooLargeError
from app.ai.types import AIDisabledError, LLMProvider, ProviderError
from app.core.config import Settings
from app.core.errors import RestrictedContentError, StorageError, TransientProcessingError
from app.extraction.candidates import Draft, build_draft, missing_draft
from app.extraction.pricing import estimate_cost
from app.extraction.prompts import PROMPT_FINGERPRINT, REPAIR_NOTE, SYSTEM_PROMPT, build_instruction
from app.extraction.registry import FieldSpec, GroupSpec, Registry, get_registry
from app.extraction.retrieval import KeywordRetriever, Retriever, make_batches
from app.extraction.schemas import GroupResponse, Item, tool_spec
from app.extraction.verifier import PageText
from app.models import (
    Document,
    DocumentPage,
    DocumentVersion,
    ExtractedFieldCandidate,
    ExtractionRun,
    LlmCall,
)
from app.models.enums import (
    ExtractionRunStatus,
    ExtractorKind,
    LlmCallStatus,
    ValidationStatus,
)
from app.services.audit import AuditService

log = structlog.get_logger(__name__)
USABLE = (ValidationStatus.VERIFIED, ValidationStatus.NEEDS_REVIEW)


def config_hash(settings: Settings, provider: LLMProvider) -> str:
    """Everything outside the document and the field schema that can change an answer."""
    material = {
        "provider": provider.name,
        "model_id": provider.model_id,
        "prompt_version": settings.extraction_prompt_version,
        "prompt_fingerprint": PROMPT_FINGERPRINT,
        "temperature": settings.llm_temperature,
        "max_output_tokens": settings.bedrock_max_output_tokens,
        "max_prompt_chars": settings.extraction_max_prompt_chars,
        "page_char_limit": settings.extraction_page_char_limit,
        "max_batches": settings.extraction_max_batches_per_group,
        "fts_candidates": settings.extraction_fts_candidates,
        "fuzzy_threshold": settings.extraction_fuzzy_threshold,
        "ocr_low_confidence": settings.ocr_low_confidence,
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()


def cache_key(document_sha256: str, registry: Registry, group_key: str, cfg_hash: str) -> str:
    """Document checksum + field schema (version and group definition) + extraction configuration."""
    return hashlib.sha256(f"{document_sha256}|{registry.digest(group_key)}|{cfg_hash}".encode()).hexdigest()


def load_pages(db: Session, version_id: uuid.UUID, numbers: list[int]) -> dict[int, PageText]:
    rows = db.scalars(
        select(DocumentPage)
        .where(DocumentPage.document_version_id == version_id, DocumentPage.page_number.in_(numbers))
        .execution_options(populate_existing=True)
    )
    out: dict[int, PageText] = {}
    for p in rows:
        out[p.page_number] = PageText(
            page_number=p.page_number, page_index=p.page_index, printed_label=p.printed_page_label, text=p.text,
            words=(p.layout or {}).get("words"), width=p.width, height=p.height,
            ocr_confidence=p.ocr_confidence, is_scanned=p.is_scanned, page_id=p.id,
        )  # fmt: skip
    return out


def candidate_row(
    draft: Draft,
    run: ExtractionRun | None,
    case_id: uuid.UUID,
    version_id: uuid.UUID | None,
    *,
    extractor: ExtractorKind = ExtractorKind.LLM,
    method: str = "llm_structured",
    provider: str | None = None,
    model_id: str | None = None,
    is_mock: bool | None = None,
) -> ExtractedFieldCandidate:
    page = draft.page
    return ExtractedFieldCandidate(
        case_id=case_id, field_key=draft.field_key, item_index=draft.item_index, run_id=run.id if run else None,
        document_version_id=version_id, page_id=page.page_id if page else None,
        extractor=extractor, extraction_method=method,
        page_index=page.page_index if page else None, page_number=page.page_number if page else None,
        printed_page_label=page.printed_label if page else None,
        source_text=draft.source_text, source_bbox=draft.source_bbox,
        value_type=draft.value_type, raw_value=draft.raw_value, normalized_value=draft.normalized_value,
        value_numeric=draft.value_numeric, unit=draft.unit, stated_unit=draft.stated_unit, currency=draft.currency,
        period=draft.period, period_raw=draft.period_raw, record_values=draft.record_values,
        normalized_record=draft.normalized_record, validation_status=draft.validation_status,
        confidence=draft.confidence, checks=draft.checks, provider=provider or (run.provider if run else None),
        is_mock=run.is_mock if (run and is_mock is None) else bool(is_mock), model_id=model_id or (run.model_id if run else None),
        prompt_version=run.prompt_version if run else None, schema_version=run.schema_version if run else None,
    )  # fmt: skip


class ExtractionEngine:
    def __init__(
        self,
        db: Session,
        settings: Settings,
        provider: LLMProvider | None = None,
        registry: Registry | None = None,
        retriever: Retriever | None = None,
    ):
        self.db, self.settings = db, settings
        self.provider = provider or AIGateway(db).provider
        self.registry = registry or get_registry()
        self.retriever = retriever or KeywordRetriever()

    # -- run bookkeeping ------------------------------------------------------------------------------------
    def _claim(self, run_id: uuid.UUID) -> bool:
        got = self.db.execute(
            update(ExtractionRun)
            .where(ExtractionRun.id == run_id, ExtractionRun.status == ExtractionRunStatus.QUEUED)
            .values(status=ExtractionRunStatus.RUNNING, started_at=func.now(), error=None)
            .returning(ExtractionRun.id)
        ).first()
        self.db.commit()
        return got is not None

    def _record_call(self, run: ExtractionRun, batch: int, attempt: int, status: LlmCallStatus, pages: list[int], prompt_hash: str, **kw: Any) -> None:
        in_t, out_t = kw.pop("input_tokens", 0), kw.pop("output_tokens", 0)
        cost, _ = estimate_cost(run.model_id, in_t, out_t, run.is_mock)
        self.db.add(LlmCall(run_id=run.id, batch_index=batch, attempt=attempt, status=status, pages=pages, prompt_sha256=prompt_hash,
                            input_tokens=in_t, output_tokens=out_t, cost_usd=cost, **kw))  # fmt: skip
        run.requests += 1
        run.input_tokens += in_t
        run.output_tokens += out_t
        run.latency_ms += kw.get("latency_ms", 0)
        if status != LlmCallStatus.OK:
            run.failures += 1
        self.db.commit()  # usage is recorded even if the run later fails

    def _ask(self, run: ExtractionRun, gateway: AIGateway, group: GroupSpec, fields: list[FieldSpec], pages: list[int], batch: int) -> GroupResponse | None:
        payload = gateway.extraction_payload(run.document_version_id, pages)
        tool = tool_spec(group, fields)
        instruction = build_instruction(group, fields)
        specs = [f.model_dump(mode="json") for f in fields]
        for attempt in (1, 2):
            prompt_hash = hashlib.sha256((SYSTEM_PROMPT + instruction + payload.render()).encode()).hexdigest()
            try:
                resp = gateway.complete_structured(
                    payload, system=SYSTEM_PROMPT, instruction=instruction, tool=tool,
                    field_keys=[f.key for f in fields], field_specs=specs,
                )  # fmt: skip
            except ProviderError as exc:
                self._record_call(run, batch, attempt, LlmCallStatus.FAILED, pages, prompt_hash, error_code=exc.code, error_message=exc.message[:600])
                return None
            except AIRequestTooLargeError as exc:
                self._record_call(run, batch, attempt, LlmCallStatus.FAILED, pages, prompt_hash, error_code="request_too_large", error_message=str(exc)[:600])
                return None
            usage = {"input_tokens": resp.input_tokens, "output_tokens": resp.output_tokens, "latency_ms": resp.latency_ms}
            try:
                parsed = GroupResponse.model_validate(resp.data)
            except ValidationError as exc:
                problems = "; ".join(f"{'.'.join(str(p) for p in e['loc'])}: {e['type']}" for e in exc.errors()[:6])
                self._record_call(run, batch, attempt, LlmCallStatus.INVALID_RESPONSE, pages, prompt_hash, error_code="schema_validation",
                                  error_message=problems[:600], response_json=resp.data if isinstance(resp.data, dict) else None, **usage)  # fmt: skip
                if attempt == 1:
                    instruction = build_instruction(group, fields) + "\n\n" + REPAIR_NOTE.format(problems=problems[:300])
                    continue
                return None
            self._record_call(run, batch, attempt, LlmCallStatus.OK, pages, prompt_hash, response_json=resp.data, **usage)
            return parsed
        return None

    # -- the run --------------------------------------------------------------------------------------------
    def execute(self, run_id: uuid.UUID) -> str:
        if not self._claim(run_id):
            return "busy"
        run = self.db.get(ExtractionRun, run_id, populate_existing=True)
        assert run is not None
        try:
            return self._execute(run)
        except RestrictedContentError as exc:
            self._fail(run, f"Blocked: {exc.message}")
            return "failed"
        except AIDisabledError as exc:
            self._fail(run, str(exc))
            return "failed"
        except (OperationalError, StorageError) as exc:
            self.db.rollback()
            self.db.execute(update(ExtractionRun).where(ExtractionRun.id == run_id).values(status=ExtractionRunStatus.QUEUED, error=f"Temporary failure: {type(exc).__name__}"))
            self.db.commit()
            raise TransientProcessingError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            log.exception("extraction_error", run_id=str(run_id))
            self._fail(run, f"Unexpected error ({type(exc).__name__}). See worker logs.")
            return "failed"

    def _fail(self, run: ExtractionRun, message: str) -> None:
        self.db.rollback()
        run = self.db.get(ExtractionRun, run.id, populate_existing=True)
        run.status, run.error, run.finished_at = ExtractionRunStatus.FAILED, message[:2000], func.now()
        AuditService(self.db).record("extraction.failed", "extraction_run", run.id, case_id=run.case_id, after={"error": message[:300]})
        self.db.commit()

    def _execute(self, run: ExtractionRun) -> str:
        version = self.db.get(DocumentVersion, run.document_version_id)
        doc = self.db.get(Document, version.document_id)
        group = self.registry.group(run.group_key)
        fields = group.fields_for(doc.doc_type)
        gateway = AIGateway(self.db, self.provider)
        gateway.assert_eligible(version.id, "extraction")  # restricted documents stop here

        retrieval = self.retriever.retrieve(self.db, version.id, group, self.settings)
        batches, truncated = make_batches(retrieval.pages, self.settings.extraction_max_prompt_chars, self.settings.extraction_max_batches_per_group)
        retrieval_json = retrieval.as_json() | {"truncated": truncated or retrieval.truncated, "batches": batches}
        run.retrieval = retrieval_json
        run.pages_sent = sorted({p for b in batches for p in b})
        run.fields_requested = len(fields)
        self.db.commit()

        answers: dict[str, list[tuple[int, Item]]] = {f.key: [] for f in fields}
        notes: dict[str, str | None] = {}
        batch_ok = 0
        by_key = {f.key: f for f in fields}
        for bi, pages in enumerate(batches):
            parsed = self._ask(run, gateway, group, fields, pages, bi)
            if parsed is None:
                continue
            batch_ok += 1
            for fr in parsed.fields:
                if fr.field_key not in by_key:
                    log.warning("unknown_field_in_response", field=fr.field_key)
                    continue
                notes[fr.field_key] = fr.not_found_reason
                if fr.found:
                    answers[fr.field_key] += [(bi, it) for it in fr.items]

        if batches and batch_ok == 0:
            return self._finish(run, ExtractionRunStatus.FAILED, [], fields, "Every model request failed. See llm_calls for the reasons.")

        page_texts = load_pages(self.db, version.id, run.pages_sent or [])
        drafts = self._drafts(fields, answers, notes, page_texts, run.pages_sent or [])
        status = ExtractionRunStatus.PARTIAL if batch_ok < len(batches) else ExtractionRunStatus.SUCCEEDED
        return self._finish(run, status, drafts, fields, None, version.case_id)

    def _drafts(self, fields: list[FieldSpec], answers: dict[str, list[tuple[int, Item]]], notes: dict, pages: dict[int, PageText], searched: list[int]) -> list[Draft]:
        drafts: list[Draft] = []
        for spec in fields:
            items = answers[spec.key]
            if not items:
                drafts.append(missing_draft(spec, notes.get(spec.key) or "no answer for this field", searched))
                continue
            cap = spec.max_items if spec.multiple else 5
            seen: dict[tuple, Draft] = {}
            built: list[Draft] = []
            for _, item in items:
                d = build_draft(spec, item, len(built), pages, self.settings)
                key = (d.period or d.period_raw, d.normalized_value or d.raw_value, json_key(d.record_values))
                if key in seen:  # the same fact found again (another page or batch): corroboration, not a duplicate
                    seen[key].checks.setdefault("corroborating_pages", []).append(d.page.page_number if d.page else item.evidence.page_number)
                    continue
                seen[key] = d
                built.append(d)
                if len(built) >= cap:
                    break
            drafts += built
        return drafts

    def _finish(self, run: ExtractionRun, status: ExtractionRunStatus, drafts: list[Draft], fields: list[FieldSpec], error: str | None, case_id: uuid.UUID | None = None) -> str:
        case_id = case_id or run.case_id
        for d in drafts:
            self.db.add(candidate_row(d, run, case_id, run.document_version_id))
        usable = {d.field_key for d in drafts if d.validation_status in USABLE}
        run.fields_found = len(usable)
        run.fields_missing = len(fields) - len(usable) if status != ExtractionRunStatus.FAILED else 0
        run.candidates_created = len(drafts)
        cost, note = estimate_cost(run.model_id, run.input_tokens, run.output_tokens, run.is_mock)
        run.cost_usd, run.cost_note = (cost, note) if run.requests or run.is_mock else (Decimal(0), "no model request was needed")
        run.status, run.error, run.finished_at = status, error, func.now()
        AuditService(self.db).record(
            "extraction.completed", "extraction_run", run.id, case_id=run.case_id,
            after={"group": run.group_key, "status": status.value, "found": run.fields_found, "missing": run.fields_missing,
                   "requests": run.requests, "failures": run.failures, "provider": run.provider, "mock": run.is_mock},
        )  # fmt: skip
        self.db.commit()
        log.info("extraction_finished", run_id=str(run.id), group=run.group_key, status=status.value, found=run.fields_found, missing=run.fields_missing)
        return status.value


def json_key(v: Any) -> str:
    return json.dumps(v, sort_keys=True, default=str) if v else ""
