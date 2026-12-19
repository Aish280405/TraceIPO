"""Import every model so Base.metadata is complete (needed by Alembic)."""

from app.models.artifacts import GeneratedArtifact, ProcessingJob
from app.models.audit import AuditEvent
from app.models.base import Base
from app.models.cases import IPOCase
from app.models.documents import Document, DocumentPage, DocumentTable, DocumentVersion
from app.models.extraction import ExtractionRun, LlmCall
from app.models.fields import CalculatedMetric, ExtractedFieldCandidate, VerifiedFieldVersion
from app.models.policy import ComplianceResult, PolicyRule, PolicyVersion
from app.models.review import ExceptionRecord, ReviewDecision
from app.models.users import Role, User

__all__ = [
    "AuditEvent",
    "Base",
    "CalculatedMetric",
    "ComplianceResult",
    "Document",
    "DocumentPage",
    "DocumentTable",
    "DocumentVersion",
    "ExceptionRecord",
    "ExtractedFieldCandidate",
    "ExtractionRun",
    "GeneratedArtifact",
    "IPOCase",
    "LlmCall",
    "PolicyRule",
    "PolicyVersion",
    "ProcessingJob",
    "ReviewDecision",
    "Role",
    "User",
    "VerifiedFieldVersion",
]
