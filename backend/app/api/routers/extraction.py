import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status

from app.ai.gateway import describe_provider
from app.api.deps import ExtractionServiceDep, SettingsDep, require_permission
from app.core.permissions import Permission
from app.extraction.registry import get_registry
from app.models import ExtractedFieldCandidate, ExtractionRun, User
from app.models.enums import ExtractorKind, ValidationStatus
from app.schemas.extraction import (
    CandidateList,
    CandidateOut,
    CaseFields,
    DeterministicRequest,
    LlmCallOut,
    ManualInput,
    ProviderStatus,
    RegistryField,
    RegistryGroup,
    RegistryOut,
    RunOut,
    RunRequest,
    UsageOut,
)

router = APIRouter(tags=["extraction"])
Reader = Depends(require_permission(Permission.EXTRACTION_READ))
Runner = Depends(require_permission(Permission.EXTRACTION_RUN))
Enterer = Depends(require_permission(Permission.INPUT_ENTER))
API = "/api/v1"


def run_out(run: ExtractionRun, calls=None) -> RunOut:
    mode = "deterministic" if run.provider == "parser" else "mock" if run.is_mock else "llm"
    out = RunOut.model_validate({**{c.key: getattr(run, c.key) for c in ExtractionRun.__table__.columns}, "mode": mode, "from_cache": run.cached_from_run_id is not None})
    if calls is not None:
        out.calls = [LlmCallOut.model_validate(c, from_attributes=True) for c in calls]
    return out


def candidate_out(c: ExtractedFieldCandidate, document_id: uuid.UUID | None) -> CandidateOut:
    mode = {ExtractorKind.PARSER: "deterministic", ExtractorKind.MANUAL: "manual"}.get(c.extractor, "mock" if c.is_mock else "llm")
    vid = c.document_version_id
    has_page = bool(vid and c.page_number)
    data = {k.key: getattr(c, k.key) for k in ExtractedFieldCandidate.__table__.columns}
    return CandidateOut.model_validate({
        **data, "mode": mode, "document_id": document_id, "evidence": c.source_text, "bbox": c.source_bbox,
        "confidence_evidence": c.checks, "status": c.status.value,
        "page_image_url": f"{API}/document-versions/{vid}/pages/{c.page_number}/image" if has_page else None,
        "citation_url": f"{API}/document-versions/{vid}/pages/{c.page_number}" if has_page else None,
    })  # fmt: skip


@router.get("/extraction/registry", response_model=RegistryOut, summary="Configured field groups and fields")
def registry(_: User = Reader):
    reg = get_registry()
    return RegistryOut(
        schema_version=reg.schema_version,
        groups=[
            RegistryGroup(
                key=g.key, title=g.title, mode=g.mode, document_types=[d.value for d in g.document_types],
                fields=[RegistryField(key=f.key, label=f.label or f.key, type=f.type, canonical_unit=f.canonical_unit, period=f.period,
                                      multiple=f.multiple, description=f.description, document_types=[d.value for d in f.document_types or []])
                        for f in g.fields],
            )
            for g in reg.groups
        ],
    )  # fmt: skip


@router.get("/extraction/provider", response_model=ProviderStatus, summary="Which model provider extraction uses (real, mock or none)")
def provider_status(settings: SettingsDep, _: User = Reader):
    p = describe_provider(settings)
    notes = {
        "none": "AI extraction is off.",
        "mock": "MOCK provider: rule-based test double, not real extraction. Results are labelled mock.",
        "bedrock": "AWS Bedrock. Only public document excerpts are sent.",
    }
    return ProviderStatus(
        provider=p.name, is_mock=p.is_mock, model_id=p.model_id,  # type: ignore[arg-type]
        region=settings.bedrock_region or None if p.name == "bedrock" else None,
        prompt_version=settings.extraction_prompt_version, schema_version=get_registry().schema_version, note=notes[p.name],
    )  # fmt: skip


@router.post(
    "/document-versions/{version_id}/extractions",
    response_model=list[RunOut],
    status_code=status.HTTP_202_ACCEPTED,
    summary="Extract field groups from a parsed public document",
    description=(
        "Queues one run per field group. Only public documents are accepted: restricted documents return 403. "
        "An identical earlier run (same file checksum, field schema and configuration) is answered from cache with no model call."
    ),
)
def request_extraction(version_id: uuid.UUID, body: RunRequest, svc: ExtractionServiceDep, actor: User = Runner):
    return [run_out(r) for r in svc.request(version_id, body.groups, body.refresh, actor)]


@router.post(
    "/document-versions/{version_id}/deterministic-extraction",
    response_model=RunOut,
    status_code=status.HTTP_201_CREATED,
    summary="Read restricted inputs (exposure files) with deterministic parsing. No model is used.",
)
def deterministic_extraction(version_id: uuid.UUID, body: DeterministicRequest, svc: ExtractionServiceDep, actor: User = Runner):
    return run_out(svc.run_deterministic(version_id, body.group, actor))


@router.get("/document-versions/{version_id}/extractions", response_model=list[RunOut], summary="Extraction runs for a document")
def runs_for_version(version_id: uuid.UUID, svc: ExtractionServiceDep, _: User = Reader):
    return [run_out(r) for r in svc.runs_for_version(version_id)]


@router.get("/extraction-runs/{run_id}", response_model=RunOut, summary="One run with its model requests, tokens, latency and cost")
def get_run(run_id: uuid.UUID, svc: ExtractionServiceDep, _: User = Reader):
    return run_out(svc.run(run_id), svc.calls(run_id))


@router.get("/cases/{case_id}/extraction-candidates", response_model=CandidateList, summary="Extraction candidates with evidence")
def list_candidates(
    case_id: uuid.UUID,
    svc: ExtractionServiceDep,
    field_key: str | None = None,
    document_version_id: uuid.UUID | None = None,
    run_id: uuid.UUID | None = None,
    validation_status: ValidationStatus | None = None,
    latest_only: Annotated[bool, Query(description="Only candidates from the latest finished run of each document and group")] = True,
    include_mock: bool = True,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    _: User = Reader,
):
    rows, total = svc.candidates(case_id, field_key=field_key, version_id=document_version_id, run_id=run_id, status=validation_status,
                                 latest_only=latest_only, include_mock=include_mock, limit=limit, offset=offset)  # fmt: skip
    return CandidateList(items=[candidate_out(c, d) for c, d in rows], total=total, limit=limit, offset=offset)


@router.get("/extraction-candidates/{candidate_id}", response_model=CandidateOut, summary="One candidate and its evidence")
def get_candidate(candidate_id: uuid.UUID, svc: ExtractionServiceDep, _: User = Reader):
    c, d = svc.candidate(candidate_id)
    return candidate_out(c, d)


@router.get("/cases/{case_id}/extraction-fields", response_model=CaseFields, summary="Usable candidates by field and period, with conflicts")
def case_fields(case_id: uuid.UUID, svc: ExtractionServiceDep, include_mock: bool = True, _: User = Reader):
    return svc.case_fields(case_id, include_mock)


@router.get("/cases/{case_id}/extraction-usage", response_model=list[UsageOut], summary="Tokens, latency, failures and estimated cost")
def usage(case_id: uuid.UUID, svc: ExtractionServiceDep, _: User = Reader):
    return svc.usage(case_id)


@router.post(
    "/cases/{case_id}/manual-inputs",
    response_model=CandidateOut,
    status_code=status.HTTP_201_CREATED,
    summary="Enter a policy or exposure input on a structured form (never read by a model)",
)
def manual_input(case_id: uuid.UUID, body: ManualInput, svc: ExtractionServiceDep, actor: User = Enterer):
    c = svc.manual_input(
        case_id, actor, field_key=body.field_key, raw_value=body.raw_value, unit=body.unit, period=body.period,
        source_version_id=body.source_document_version_id, source_page=body.source_page, evidence_quote=body.evidence_quote,
        source_description=body.source_description,
    )  # fmt: skip
    return candidate_out(c, None)
