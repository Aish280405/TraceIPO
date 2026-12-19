"""Restricted documents can be parsed locally but can never reach an AI provider."""

import ast
import uuid
from pathlib import Path

import pytest
import synthetic as S
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.ai.classification import RESTRICTED_DOCUMENT_TYPES, is_ai_eligible, resolve_confidentiality
from app.ai.gateway import AIGateway, AIPayload
from app.ai.types import AIDisabledError
from app.core.errors import DomainValidationError, RestrictedContentError
from app.models import AuditEvent, Document, ExtractedFieldCandidate
from app.models.enums import CandidateStatus, Confidentiality, DocumentType, ExtractorKind


class RecordingProvider:
    """Stands in for a real LLM provider and records everything it is asked to read."""

    name = "recording"

    def __init__(self):
        self.received: list[AIPayload] = []

    def complete(self, payload, instruction):
        self.received.append(payload)
        return "ok"


@pytest.fixture
def provider():
    return RecordingProvider()


# ---- classification ---------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("doc_type", "filename", "data_fn"),
    [
        ("policy", "policy.pdf", lambda: S.make_scanned_pdf(pages=1)),
        ("exposure_summary", "exposure.xlsx", S.make_xlsx),
        ("exposure_summary", "exposure.csv", S.make_csv),
        ("ipo_working_template", "working.xlsx", S.make_xlsx),
        ("ic_note_template", "note.docx", S.make_docx),
    ],
)
def test_policy_exposure_and_templates_are_always_restricted(upload, doc_type, filename, data_fn):
    r = upload(data_fn(), filename, doc_type)
    assert r.status_code == 201, r.text
    v = r.json()
    assert v["confidentiality"] == "restricted" and v["ai_eligible"] is False
    assert v["processing_status"] == "parsed"  # local parsing (including OCR) still works


def test_nobody_can_upload_a_restricted_type_as_public(upload):
    r = upload(S.make_xlsx(), "exposure.xlsx", "exposure_summary", confidentiality="public")
    assert r.status_code == 422 and "always restricted" in r.json()["error"]["message"]


def test_public_documents_default_to_public_and_may_be_tightened(upload):
    assert upload(S.make_text_pdf(("1",)), "a.pdf", "rhp").json()["ai_eligible"] is True
    tightened = upload(S.make_text_pdf(("1", "2")), "b.pdf", "rating_rationale", confidentiality="restricted").json()
    assert tightened["confidentiality"] == "restricted" and tightened["ai_eligible"] is False


def test_rules_in_one_place():
    assert {t.value for t in RESTRICTED_DOCUMENT_TYPES} == {"policy", "exposure_summary", "ipo_working_template", "ic_note_template"}
    assert not is_ai_eligible(DocumentType.POLICY, Confidentiality.PUBLIC)  # even a mislabelled record is blocked
    assert not is_ai_eligible(DocumentType.RHP, Confidentiality.RESTRICTED)
    assert is_ai_eligible(DocumentType.RHP, Confidentiality.PUBLIC)
    with pytest.raises(DomainValidationError):
        resolve_confidentiality(DocumentType.POLICY, Confidentiality.PUBLIC)


# ---- the gateway ------------------------------------------------------------------------------------
def test_gateway_never_hands_restricted_text_to_a_provider(upload, db, provider):
    """Acceptance: restricted documents cannot enter the AI processing pipeline."""
    policy = upload(S.make_scanned_pdf(pages=1), "policy.pdf", "policy").json()
    exposure = upload(S.make_csv(), "exposure.csv", "exposure_summary").json()
    gateway = AIGateway(db, provider)
    for v in (policy, exposure):
        vid = uuid.UUID(v["id"])
        with pytest.raises(RestrictedContentError):
            gateway.pages_payload(vid, [1])
        with pytest.raises(RestrictedContentError):
            list(gateway.iter_chunks(vid))
    assert provider.received == []
    blocked = list(db.scalars(select(AuditEvent).where(AuditEvent.action == "ai.request_blocked")))
    assert len(blocked) == 4 and all(e.after_value["reason"] == "restricted_document" for e in blocked)


def test_gateway_serves_public_documents(upload, db, provider):
    v = upload(S.make_text_pdf(("1", "2")), "rhp.pdf", "rhp").json()
    gateway = AIGateway(db, provider)
    payload = gateway.pages_payload(uuid.UUID(v["id"]), [1])
    assert "Price Band" in payload.text and payload.page_range == (1, 1)
    assert gateway.complete(payload, "extract the price band") == "ok"
    assert provider.received == [payload]


def test_payloads_cannot_be_forged(provider, db):
    with pytest.raises(TypeError):
        AIPayload(uuid.uuid4(), ((1, "secret policy text"),))
    with pytest.raises(TypeError):
        AIPayload(uuid.uuid4(), ((1, "secret"),), _issuer=object())
    with pytest.raises(TypeError):
        AIGateway(db, provider).complete("raw text", "summarise")  # type: ignore[arg-type]
    assert provider.received == []


def test_classification_is_rechecked_at_the_moment_of_sending(upload, db, provider):
    v = upload(S.make_text_pdf(("1",)), "rhp.pdf", "rhp").json()
    gateway = AIGateway(db, provider)
    payload = gateway.pages_payload(uuid.UUID(v["id"]), [1])  # cleared while the document was public
    doc = db.get(Document, uuid.UUID(v["document_id"]))
    doc.confidentiality = Confidentiality.RESTRICTED  # reclassified before the call goes out
    db.commit()
    with pytest.raises(RestrictedContentError):
        gateway.complete(payload, "extract")
    assert provider.received == []


def test_no_provider_configured_means_ai_is_off(upload, db):
    v = upload(S.make_text_pdf(("1",)), "rhp.pdf", "rhp").json()
    gateway = AIGateway(db)  # default settings: llm_provider=none
    with pytest.raises(AIDisabledError):
        gateway.complete(gateway.pages_payload(uuid.UUID(v["id"]), [1]), "extract")


def test_large_documents_are_delivered_in_bounded_chunks(upload, db, provider):
    v = upload(S.make_large_pdf(pages=60, table_every=1000), "big.pdf", "rhp").json()
    gateway = AIGateway(db, provider, max_chunk_chars=6000)
    chunks = list(gateway.iter_chunks(uuid.UUID(v["id"])))
    assert len(chunks) > 10
    assert all(len(c.text) < 6000 + 200 * len(c.pages) for c in chunks)  # bounded (plus page markers)
    assert all(sum(len(t) for _, t in c.pages) <= 6000 for c in chunks)
    covered = [n for c in chunks for n, _ in c.pages]
    assert covered == list(range(1, 61))  # every page exactly once, in order


# ---- database backstops -----------------------------------------------------------------------------
def test_database_refuses_a_public_policy_document(upload, db, case_ctx, analyst):
    with pytest.raises(IntegrityError, match="restricted_types"):
        db.execute(
            text(
                "INSERT INTO documents (case_id, doc_type, title, source_owner, confidentiality, created_by_id) "
                "VALUES (:c, 'policy', 't', 's', 'public', :u)"
            ),
            {"c": case_ctx["case_id"], "u": analyst.id},
        )
    db.rollback()


def test_database_refuses_llm_extraction_from_a_restricted_document(upload, db, case_ctx):
    policy = upload(S.make_scanned_pdf(pages=1), "policy.pdf", "policy").json()
    rhp = upload(S.make_text_pdf(("1",)), "rhp.pdf", "rhp").json()

    def candidate(version_id, extractor):
        return ExtractedFieldCandidate(
            case_id=uuid.UUID(case_ctx["case_id"]), field_key="price_band_upper", document_version_id=uuid.UUID(version_id),
            extractor=extractor, status=CandidateStatus.PROPOSED,
        )  # fmt: skip

    db.add(candidate(policy["id"], ExtractorKind.LLM))
    with pytest.raises(DBAPIError, match="must not be processed by an LLM"):
        db.commit()
    db.rollback()
    db.add(candidate(policy["id"], ExtractorKind.PARSER))  # deterministic local extraction is fine
    db.add(candidate(rhp["id"], ExtractorKind.LLM))  # and so is LLM extraction from a public document
    db.commit()
    assert len(list(db.scalars(select(ExtractedFieldCandidate)))) == 2


def test_enum_constraints_exist_in_the_database(db, upload):
    upload(S.make_text_pdf(("1",)), "x.pdf")  # make sure rows exist
    for sql in ("UPDATE documents SET confidentiality = 'confidential'", "UPDATE document_versions SET processing_status = 'weird'"):
        with pytest.raises(IntegrityError):
            db.execute(text(sql))
        db.rollback()


# ---- structural guard: future modules cannot bypass the gateway by accident ---------------------------
APP_ROOT = Path(__file__).resolve().parents[1] / "app"
SDKS = {"openai", "anthropic", "litellm", "cohere", "google.generativeai", "vertexai", "mistralai"}


def _imports(path: Path) -> set[str]:
    found = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            found |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            found.add(node.module)
            found |= {f"{node.module}.{a.name}" for a in node.names}
    return found


def test_only_the_gateway_imports_providers_and_only_providers_import_sdks():
    offenders = []
    for path in APP_ROOT.rglob("*.py"):
        rel = path.relative_to(APP_ROOT).as_posix()
        imports = _imports(path)
        if "app.ai.providers" in imports and rel not in ("ai/gateway.py", "ai/providers.py"):
            offenders.append(f"{rel} imports app.ai.providers")
        if "app.ai.mock_provider" in imports and rel != "ai/providers.py":
            offenders.append(f"{rel} imports the mock provider directly")
        if any(i.split(".")[0] in {s.split(".")[0] for s in SDKS} for i in imports) and rel != "ai/providers.py":
            offenders.append(f"{rel} imports an LLM SDK")
    assert offenders == []


def test_document_pipeline_never_touches_the_ai_package():
    for path in (APP_ROOT / "documents").rglob("*.py"):
        assert not any(i.startswith("app.ai.gateway") or i.startswith("app.ai.providers") for i in _imports(path)), path
