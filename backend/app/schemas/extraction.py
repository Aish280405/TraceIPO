import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.models.enums import ExtractionRunStatus, LlmCallStatus, ValidationStatus


class RunRequest(BaseModel):
    groups: list[str] | None = Field(default=None, description="Field groups to extract; omit for every group that applies")
    refresh: bool = Field(default=False, description="Ignore the cache and ask the model again")


class DeterministicRequest(BaseModel):
    group: str = "exposure_inputs"


class ManualInput(BaseModel):
    field_key: str
    raw_value: str = Field(min_length=1, max_length=500)
    unit: str | None = Field(default=None, max_length=100, description="For example '₹ crore'")
    period: str | None = Field(default=None, max_length=100)
    source_document_version_id: uuid.UUID | None = None
    source_page: int | None = Field(default=None, ge=1)
    evidence_quote: str | None = Field(default=None, max_length=800)
    source_description: str | None = Field(default=None, max_length=300)


class LlmCallOut(BaseModel):
    id: uuid.UUID
    batch_index: int
    attempt: int
    status: LlmCallStatus
    error_code: str | None
    error_message: str | None
    input_tokens: int
    output_tokens: int
    latency_ms: int
    cost_usd: Decimal | None
    pages: list[int] | None
    created_at: datetime


class RunOut(BaseModel):
    id: uuid.UUID
    case_id: uuid.UUID
    document_version_id: uuid.UUID
    group_key: str
    status: ExtractionRunStatus
    mode: Literal["mock", "llm", "deterministic"]
    provider: str
    is_mock: bool
    model_id: str
    prompt_version: str
    schema_version: str
    cache_key: str
    from_cache: bool
    cached_from_run_id: uuid.UUID | None
    pages_sent: list[int] | None
    retrieval: dict[str, Any] | None
    requests: int
    failures: int
    input_tokens: int
    output_tokens: int
    latency_ms: int
    cost_usd: Decimal | None
    cost_note: str | None
    fields_requested: int
    fields_found: int
    fields_missing: int
    candidates_created: int
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    calls: list[LlmCallOut] | None = None


class CandidateOut(BaseModel):
    id: uuid.UUID
    case_id: uuid.UUID
    run_id: uuid.UUID | None
    field_key: str
    item_index: int
    mode: Literal["mock", "llm", "deterministic", "manual"]
    extraction_method: str | None
    # Traceability
    document_id: uuid.UUID | None
    document_version_id: uuid.UUID | None
    page_index: int | None
    page_number: int | None
    printed_page_label: str | None
    evidence: str | None
    bbox: dict[str, Any] | None
    page_image_url: str | None
    citation_url: str | None
    # Values
    value_type: str | None
    raw_value: str | None
    normalized_value: str | None
    value_numeric: Decimal | None
    unit: str | None
    stated_unit: str | None
    currency: str | None
    period: str | None
    period_raw: str | None
    record_values: dict[str, Any] | None
    normalized_record: dict[str, Any] | None
    # Reliability
    validation_status: ValidationStatus | None
    confidence: Decimal | None
    confidence_evidence: dict[str, Any] | None
    # Provenance
    provider: str | None
    is_mock: bool
    model_id: str | None
    prompt_version: str | None
    schema_version: str | None
    from_cache: bool
    status: str
    created_at: datetime


class CandidateList(BaseModel):
    items: list[CandidateOut]
    total: int
    limit: int
    offset: int


class FieldSummary(BaseModel):
    field_key: str
    period: str | None
    conflict: bool
    candidates: list[uuid.UUID]


class CaseFields(BaseModel):
    fields: list[FieldSummary]
    unresolved: list[str]


class UsageOut(BaseModel):
    provider: str
    model_id: str
    is_mock: bool
    runs: int
    cached_runs: int
    requests: int
    failures: int
    input_tokens: int
    output_tokens: int
    latency_ms: int
    estimated_cost_usd: Decimal | None
    runs_without_price: int


class RegistryField(BaseModel):
    key: str
    label: str
    type: str
    canonical_unit: str
    period: str
    multiple: bool
    description: str
    document_types: list[str]


class RegistryGroup(BaseModel):
    key: str
    title: str
    mode: Literal["llm", "deterministic", "form"]
    document_types: list[str]
    fields: list[RegistryField]


class RegistryOut(BaseModel):
    schema_version: str
    groups: list[RegistryGroup]



class ProviderStatus(BaseModel):
    provider: Literal["none", "bedrock", "mock"]
    is_mock: bool
    model_id: str
    region: str | None
    prompt_version: str
    schema_version: str
    note: str
