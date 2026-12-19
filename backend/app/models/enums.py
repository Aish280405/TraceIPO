from enum import StrEnum


class CaseStatus(StrEnum):
    DRAFT = "draft"
    IN_REVIEW = "in_review"
    APPROVED = "approved"
    REJECTED = "rejected"


class IssueType(StrEnum):
    MAINBOARD = "mainboard"
    SME = "sme"


class DocumentType(StrEnum):
    RHP = "rhp"
    ANCHOR_LETTER = "anchor_letter"
    PRICE_BAND_AD = "price_band_ad"
    EXCHANGE_SNAPSHOT = "exchange_snapshot"  # NSE / BSE
    RATING_RATIONALE = "rating_rationale"
    POLICY = "policy"
    EXPOSURE_SUMMARY = "exposure_summary"
    IPO_WORKING_TEMPLATE = "ipo_working_template"
    IC_NOTE_TEMPLATE = "ic_note_template"


class Confidentiality(StrEnum):
    PUBLIC = "public"  # public offer-document material; may be sent to an AI provider
    RESTRICTED = "restricted"  # parsed by local deterministic code only; never sent to an AI provider


class ProcessingStatus(StrEnum):
    UPLOADED = "uploaded"  # stored, not yet queued (for example, the queue was unavailable)
    QUEUED = "queued"
    PROCESSING = "processing"
    PARSED = "parsed"
    FAILED = "failed"


class OcrStatus(StrEnum):
    PENDING = "pending"
    NOT_REQUIRED = "not_required"
    COMPLETED = "completed"
    FAILED = "failed"


class ExtractorKind(StrEnum):
    LLM = "llm"
    OCR = "ocr"
    PARSER = "parser"
    MANUAL = "manual"


class CandidateStatus(StrEnum):
    PROPOSED = "proposed"
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    CONFLICT = "conflict"


class FieldStatus(StrEnum):
    VERIFIED = "verified"
    WARNING = "warning"
    CONFLICT = "conflict"


class PolicyStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    RETIRED = "retired"


class ComplianceStatus(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    CONDITIONAL = "conditional"
    MANUAL_REVIEW = "manual_review"
    BINDING = "binding"
    MONITOR = "monitor"


class ExceptionType(StrEnum):
    CONFLICT = "conflict"
    WARNING = "warning"
    STALE = "stale"
    UNITS = "units"


class ExceptionStatus(StrEnum):
    OPEN = "open"
    RESOLVED = "resolved"
    DISMISSED = "dismissed"


class DecisionType(StrEnum):
    RESOLVE_CONFLICT = "resolve_conflict"
    APPROVE_CORRECTION = "approve_correction"
    REJECT_CORRECTION = "reject_correction"
    APPROVE_OUTPUT = "approve_output"
    REJECT_OUTPUT = "reject_output"


class ArtifactType(StrEnum):
    IPO_WORKING_XLSX = "ipo_working_xlsx"
    IC_NOTE_DOCX = "ic_note_docx"
    EXCEPTION_REPORT_XLSX = "exception_report_xlsx"
    AUDIT_LOG_CSV = "audit_log_csv"


class ArtifactStatus(StrEnum):
    GENERATED = "generated"
    APPROVED = "approved"
    SUPERSEDED = "superseded"


class JobType(StrEnum):
    OCR = "ocr"
    PARSING = "parsing"
    EXTRACTION = "extraction"
    VALIDATION = "validation"
    CALCULATION = "calculation"
    COMPLIANCE = "compliance"
    GENERATION = "generation"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ValidationStatus(StrEnum):
    """Outcome of deterministic checks on an extraction candidate."""

    VERIFIED = "verified"  # evidence found on the cited page, value inside the evidence, type/unit/period fine
    NEEDS_REVIEW = "needs_review"  # usable but something is unclear (fuzzy citation, unit or period unverified)
    UNSUPPORTED = "unsupported"  # the evidence or the value could not be found in the document
    INVALID = "invalid"  # the value does not parse or is out of range
    MISSING = "missing"  # nothing in the document supports this field


class ExtractionRunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"  # some model requests failed; the other fields were still extracted
    FAILED = "failed"
    CACHED = "cached"  # answered from an earlier identical run; no model call


class LlmCallStatus(StrEnum):
    OK = "ok"
    FAILED = "failed"  # provider error after retries
    INVALID_RESPONSE = "invalid_response"  # the model answered but not in the required schema
