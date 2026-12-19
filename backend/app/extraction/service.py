import uuid
from datetime import UTC, datetime
from decimal import Decimal

import structlog
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ai.gateway import AIGateway
from app.core.config import Settings
from app.core.errors import ConflictError, DomainValidationError, NotFoundError
from app.documents.dispatch import JobDispatcher
from app.extraction import deterministic, inputs
from app.extraction.engine import USABLE, cache_key, candidate_row, config_hash
from app.extraction.registry import Registry, get_registry
from app.models import (
    Document,
    DocumentPage,
    DocumentVersion,
    ExtractedFieldCandidate,
    ExtractionRun,
    LlmCall,
    User,
)
from app.models.enums import CandidateStatus, ExtractionRunStatus, ExtractorKind, ProcessingStatus, ValidationStatus
from app.services.audit import AuditService

log = structlog.get_logger(__name__)
FINISHED_OK = (ExtractionRunStatus.SUCCEEDED, ExtractionRunStatus.PARTIAL, ExtractionRunStatus.CACHED)
_COPY_SKIP = {"id", "created_at", "run_id", "case_id", "document_version_id", "page_id", "from_cache", "cached_from_run_id"}


class ExtractionService:
    def __init__(self, db: Session, settings: Settings, audit: AuditService, dispatcher: JobDispatcher, registry: Registry | None = None):
        self.db, self.settings, self.audit, self.dispatcher = db, settings, audit, dispatcher
        self.registry = registry or get_registry()

    def _version(self, version_id: uuid.UUID) -> tuple[DocumentVersion, Document]:
        row = self.db.execute(
            select(DocumentVersion, Document)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(DocumentVersion.id == version_id)
            .execution_options(populate_existing=True)
        ).first()
        if row is None:
            raise NotFoundError("Document version not found")
        return row[0], row[1]

    # -- requesting model extraction ---------------------------------------------------------------------------
    def request(self, version_id: uuid.UUID, groups: list[str] | None, refresh: bool, actor: User) -> list[ExtractionRun]:
        version, doc = self._version(version_id)
        gateway = AIGateway(self.db)
        gateway.assert_eligible(version.id, "extraction_request")  # restricted documents: 403 and an audit event
        provider = gateway.provider
        if provider.name == "none":
            raise ConflictError("AI extraction is not configured on this server (LLM_PROVIDER=none)")
        if version.processing_status != ProcessingStatus.PARSED:
            raise ConflictError("The document must be fully parsed before extraction")

        if groups:
            chosen = []
            for key in groups:
                try:
                    g = self.registry.group(key)
                except KeyError as exc:
                    raise NotFoundError(f"Unknown field group '{key}'") from exc
                if g.mode != "llm":
                    raise DomainValidationError(f"'{key}' is read by {'deterministic parsing' if g.mode == 'deterministic' else 'a person on a form'}, never by a model")
                if doc.doc_type not in g.document_types:
                    raise DomainValidationError(f"'{key}' does not apply to a '{doc.doc_type.value}' document")
                chosen.append(g)
        else:
            chosen = [g for g in self.registry.groups if g.mode == "llm" and doc.doc_type in g.document_types]
        if not chosen:
            raise DomainValidationError(f"No extraction groups apply to a '{doc.doc_type.value}' document")

        cfg = config_hash(self.settings, provider)
        runs: list[ExtractionRun] = []
        to_dispatch: list[ExtractionRun] = []
        for g in chosen:
            key = cache_key(version.sha256, self.registry, g.key, cfg)
            active = self.db.scalar(
                select(ExtractionRun).where(
                    ExtractionRun.document_version_id == version.id, ExtractionRun.group_key == g.key,
                    ExtractionRun.status.in_([ExtractionRunStatus.QUEUED, ExtractionRunStatus.RUNNING]),
                )
            )
            if active:  # idempotent: one active run per document version and group
                runs.append(active)
                continue
            run = ExtractionRun(
                case_id=version.case_id, document_version_id=version.id, group_key=g.key, requested_by_id=actor.id,
                provider=provider.name, is_mock=provider.is_mock, model_id=provider.model_id,
                prompt_version=self.settings.extraction_prompt_version, schema_version=self.registry.schema_version,
                config_hash=cfg, cache_key=key, status=ExtractionRunStatus.QUEUED,
            )  # fmt: skip
            source = None if refresh else self._cached(key)
            self.db.add(run)
            try:
                self.db.flush()
            except IntegrityError:
                self.db.rollback()
                raise ConflictError("An extraction for this document and group is already running") from None
            if source is not None:
                self._copy(source, run, version)
            else:
                to_dispatch.append(run)
            runs.append(run)
        self.audit.record(
            "extraction.requested", "document_version", version.id, actor_id=actor.id, case_id=version.case_id,
            after={"groups": [g.key for g in chosen], "refresh": refresh, "provider": provider.name, "mock": provider.is_mock,
                   "cached": [r.group_key for r in runs if r.status == ExtractionRunStatus.CACHED]},
        )  # fmt: skip
        self.db.commit()
        for run in to_dispatch:
            try:
                self.dispatcher.dispatch_extraction(run.id)
            except Exception as exc:  # noqa: BLE001
                log.error("extraction_enqueue_failed", run_id=str(run.id), error=str(exc))
                self.db.rollback()
                r = self.db.get(ExtractionRun, run.id)
                r.status, r.error = ExtractionRunStatus.FAILED, "Could not queue the extraction"
                self.db.commit()
        for run in runs:
            self.db.refresh(run)
        return runs

    def _cached(self, key: str) -> ExtractionRun | None:
        return self.db.scalar(
            select(ExtractionRun)
            .where(ExtractionRun.cache_key == key, ExtractionRun.status.in_([ExtractionRunStatus.SUCCEEDED, ExtractionRunStatus.CACHED]))
            .order_by(ExtractionRun.created_at.desc())
            .limit(1)
        )

    def _copy(self, source: ExtractionRun, target: ExtractionRun, version: DocumentVersion) -> None:
        """Answer from an earlier identical run: copy its candidates as NEW rows (nothing is overwritten) and
        make no model call. Page ids are re-pointed at this document version's pages."""
        page_ids = dict(self.db.execute(select(DocumentPage.page_number, DocumentPage.id).where(DocumentPage.document_version_id == version.id)).all())
        columns = [c.key for c in ExtractedFieldCandidate.__table__.columns if c.key not in _COPY_SKIP]
        for old in self.db.scalars(select(ExtractedFieldCandidate).where(ExtractedFieldCandidate.run_id == source.id)):
            values = {k: getattr(old, k) for k in columns}
            values["status"] = CandidateStatus.PROPOSED
            self.db.add(ExtractedFieldCandidate(
                **values, case_id=version.case_id, run_id=target.id, document_version_id=version.id,
                page_id=page_ids.get(old.page_number) if old.page_number else None, from_cache=True, cached_from_run_id=source.id,
            ))  # fmt: skip
        target.status = ExtractionRunStatus.CACHED
        target.cached_from_run_id = source.id
        for col in ("fields_requested", "fields_found", "fields_missing", "candidates_created", "pages_sent", "retrieval"):
            setattr(target, col, getattr(source, col))
        target.cost_usd, target.cost_note = Decimal(0), "answered from cache: no model request"
        target.started_at = target.finished_at = datetime.now(UTC)

    # -- deterministic extraction (restricted documents) -------------------------------------------------------
    def run_deterministic(self, version_id: uuid.UUID, group_key: str, actor: User) -> ExtractionRun:
        version, doc = self._version(version_id)
        try:
            group = self.registry.group(group_key)
        except KeyError as exc:
            raise NotFoundError(f"Unknown field group '{group_key}'") from exc
        if group.mode != "deterministic":
            raise DomainValidationError(f"'{group_key}' is not a deterministic group")
        if doc.doc_type not in group.document_types:
            raise DomainValidationError(f"'{group_key}' does not apply to a '{doc.doc_type.value}' document")
        if version.processing_status != ProcessingStatus.PARSED:
            raise ConflictError("The document must be fully parsed before extraction")
        run = ExtractionRun(
            case_id=version.case_id, document_version_id=version.id, group_key=group_key, requested_by_id=actor.id,
            provider="parser", is_mock=False, model_id="deterministic-table-v1", prompt_version="n/a",
            schema_version=self.registry.schema_version, config_hash=self.registry.digest(group_key),
            cache_key=self.registry.digest(group_key), status=ExtractionRunStatus.RUNNING, started_at=datetime.now(UTC),
        )  # fmt: skip
        self.db.add(run)
        self.db.flush()
        drafts = deterministic.extract(self.db, version.id, group, doc.doc_type, self.settings)
        for d in drafts:
            self.db.add(candidate_row(d, run, version.case_id, version.id, extractor=ExtractorKind.PARSER, method="deterministic_table",
                                      provider="parser", model_id="deterministic-table-v1", is_mock=False))  # fmt: skip
        fields = group.fields_for(doc.doc_type)
        usable = {d.field_key for d in drafts if d.validation_status in USABLE}
        run.status = ExtractionRunStatus.SUCCEEDED
        run.fields_requested, run.fields_found = len(fields), len(usable)
        run.fields_missing, run.candidates_created = len(fields) - len(usable), len(drafts)
        run.cost_usd, run.cost_note, run.finished_at = Decimal(0), "deterministic parsing: no model", datetime.now(UTC)
        self.audit.record("extraction.deterministic", "document_version", version.id, actor_id=actor.id, case_id=version.case_id,
                          after={"group": group_key, "found": run.fields_found, "missing": run.fields_missing})  # fmt: skip
        self.db.commit()
        return run

    def manual_input(self, case_id: uuid.UUID, actor: User, **kw) -> ExtractedFieldCandidate:
        return inputs.enter(self.db, self.registry, self.settings, self.audit, case_id=case_id, actor=actor, **kw)

    # -- reads ---------------------------------------------------------------------------------------------------
    def runs_for_version(self, version_id: uuid.UUID) -> list[ExtractionRun]:
        self._version(version_id)
        return list(self.db.scalars(select(ExtractionRun).where(ExtractionRun.document_version_id == version_id)
                                    .order_by(ExtractionRun.created_at.desc()).execution_options(populate_existing=True)))  # fmt: skip

    def run(self, run_id: uuid.UUID) -> ExtractionRun:
        run = self.db.get(ExtractionRun, run_id, populate_existing=True)
        if run is None:
            raise NotFoundError("Extraction run not found")
        return run

    def calls(self, run_id: uuid.UUID) -> list[LlmCall]:
        return list(self.db.scalars(select(LlmCall).where(LlmCall.run_id == run_id).order_by(LlmCall.batch_index, LlmCall.attempt)))

    def _latest_run_ids(self, case_id: uuid.UUID) -> list[uuid.UUID]:
        rows = self.db.execute(
            select(ExtractionRun.id)
            .where(ExtractionRun.case_id == case_id, ExtractionRun.status.in_(FINISHED_OK))
            .distinct(ExtractionRun.document_version_id, ExtractionRun.group_key)
            .order_by(ExtractionRun.document_version_id, ExtractionRun.group_key, ExtractionRun.created_at.desc())
        ).all()
        return [r[0] for r in rows]

    def candidates(
        self, case_id: uuid.UUID, *, field_key: str | None = None, version_id: uuid.UUID | None = None,
        run_id: uuid.UUID | None = None, status: ValidationStatus | None = None, latest_only: bool = True,
        include_mock: bool = True, limit: int = 100, offset: int = 0,
    ) -> tuple[list[tuple[ExtractedFieldCandidate, uuid.UUID | None]], int]:  # fmt: skip
        stmt = (
            select(ExtractedFieldCandidate, DocumentVersion.document_id)
            .outerjoin(DocumentVersion, DocumentVersion.id == ExtractedFieldCandidate.document_version_id)
            .where(ExtractedFieldCandidate.case_id == case_id)
        )
        if field_key:
            stmt = stmt.where(ExtractedFieldCandidate.field_key == field_key)
        if version_id:
            stmt = stmt.where(ExtractedFieldCandidate.document_version_id == version_id)
        if run_id:
            stmt = stmt.where(ExtractedFieldCandidate.run_id == run_id)
        elif latest_only:
            latest = self._latest_run_ids(case_id)
            stmt = stmt.where(ExtractedFieldCandidate.run_id.in_(latest) | ExtractedFieldCandidate.run_id.is_(None))
        if status:
            stmt = stmt.where(ExtractedFieldCandidate.validation_status == status)
        if not include_mock:
            stmt = stmt.where(ExtractedFieldCandidate.is_mock.is_(False))
        total = self.db.scalar(select(func.count()).select_from(stmt.subquery())) or 0
        rows = self.db.execute(stmt.order_by(ExtractedFieldCandidate.field_key, ExtractedFieldCandidate.item_index, ExtractedFieldCandidate.created_at).limit(limit).offset(offset)).all()
        return [(c, d) for c, d in rows], total

    def candidate(self, candidate_id: uuid.UUID) -> tuple[ExtractedFieldCandidate, uuid.UUID | None]:
        row = self.db.execute(
            select(ExtractedFieldCandidate, DocumentVersion.document_id)
            .outerjoin(DocumentVersion, DocumentVersion.id == ExtractedFieldCandidate.document_version_id)
            .where(ExtractedFieldCandidate.id == candidate_id)
        ).first()
        if row is None:
            raise NotFoundError("Candidate not found")
        return row[0], row[1]

    def case_fields(self, case_id: uuid.UUID, include_mock: bool = True) -> dict:
        rows, _ = self.candidates(case_id, latest_only=True, include_mock=include_mock, limit=5000)
        grouped: dict[tuple[str, str | None], list] = {}
        only_missing: dict[str, bool] = {}
        for c, _doc in rows:
            if c.validation_status in USABLE:
                grouped.setdefault((c.field_key, c.period or c.period_raw), []).append(c)
                only_missing[c.field_key] = False
            else:
                only_missing.setdefault(c.field_key, True)
        fields = []
        for (key, period), cands in sorted(grouped.items(), key=lambda kv: (kv[0][0], kv[0][1] or "")):
            try:
                multiple = self.registry.field(key)[1].multiple
            except KeyError:
                multiple = False
            distinct = {c.normalized_value or c.raw_value for c in cands}
            fields.append({"field_key": key, "period": period, "conflict": (not multiple) and len(distinct) > 1,
                           "candidates": [c.id for c in cands]})  # fmt: skip
        return {"fields": fields, "unresolved": sorted(k for k, v in only_missing.items() if v)}

    def usage(self, case_id: uuid.UUID) -> list[dict]:
        rows = self.db.execute(
            select(
                ExtractionRun.provider, ExtractionRun.model_id, ExtractionRun.is_mock, func.count(), func.sum(ExtractionRun.requests),
                func.sum(ExtractionRun.failures), func.sum(ExtractionRun.input_tokens), func.sum(ExtractionRun.output_tokens),
                func.sum(ExtractionRun.latency_ms), func.sum(ExtractionRun.cost_usd),
                func.count().filter(ExtractionRun.status == ExtractionRunStatus.CACHED),
                func.count().filter(ExtractionRun.cost_usd.is_(None) & (ExtractionRun.requests > 0)),
            ).where(ExtractionRun.case_id == case_id).group_by(ExtractionRun.provider, ExtractionRun.model_id, ExtractionRun.is_mock)
        ).all()
        return [
            {"provider": p, "model_id": m, "is_mock": mock, "runs": n, "cached_runs": cached, "requests": r or 0, "failures": f or 0,
             "input_tokens": i or 0, "output_tokens": o or 0, "latency_ms": lat or 0, "estimated_cost_usd": cost,
             "runs_without_price": unknown}
            for p, m, mock, n, r, f, i, o, lat, cost, cached, unknown in rows
        ]  # fmt: skip
