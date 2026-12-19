"""document vault and parsing

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-19
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NEW_DOC_TYPES = (
    "rhp", "anchor_letter", "price_band_ad", "exchange_snapshot", "rating_rationale",
    "policy", "exposure_summary", "ipo_working_template", "ic_note_template",
)  # fmt: skip
OLD_DOC_TYPES = (
    "rhp", "anchor_letter", "policy", "nse_data", "exposure", "price_band_ad", "rating_rationale", "other",
)  # fmt: skip
RESTRICTED = ("policy", "exposure_summary", "ipo_working_template", "ic_note_template")
JOB_TYPES_NEW = ("ocr", "parsing", "extraction", "validation", "calculation", "compliance", "generation")
JOB_TYPES_OLD = ("ocr", "extraction", "validation", "calculation", "compliance", "generation")
STATUSES = ("uploaded", "queued", "processing", "parsed", "failed")


def _in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def _replace_check(table: str, name: str, column: str, values: tuple[str, ...]) -> None:
    op.drop_constraint(name, table, type_="check")
    op.create_check_constraint(name, table, f"{column} IN ({_in(values)})")


def upgrade() -> None:
    # --- documents -----------------------------------------------------------------------------
    op.drop_constraint(op.f("ck_documents_documenttype"), "documents", type_="check")
    op.drop_constraint(op.f("ck_documents_confidentiality"), "documents", type_="check")
    op.execute("UPDATE documents SET doc_type = 'exchange_snapshot' WHERE doc_type = 'nse_data'")
    op.execute("UPDATE documents SET doc_type = 'exposure_summary' WHERE doc_type = 'exposure'")
    op.execute("UPDATE documents SET confidentiality = 'restricted' WHERE confidentiality = 'confidential'")
    op.execute(f"UPDATE documents SET confidentiality = 'restricted' WHERE doc_type IN ({_in(RESTRICTED)})")
    op.create_check_constraint(op.f("ck_documents_documenttype"), "documents", f"doc_type IN ({_in(NEW_DOC_TYPES)})")
    op.create_check_constraint(
        op.f("ck_documents_confidentiality"), "documents", "confidentiality IN ('public', 'restricted')"
    )
    op.create_check_constraint(
        op.f("ck_documents_restricted_types"),
        "documents",
        f"doc_type NOT IN ({_in(RESTRICTED)}) OR confidentiality = 'restricted'",
    )
    op.add_column("documents", sa.Column("source_owner", sa.String(length=200), nullable=False, server_default=""))
    op.alter_column("documents", "source_owner", server_default=None)

    # --- document_versions ---------------------------------------------------------------------
    op.alter_column("document_versions", "filename", new_column_name="original_filename")
    op.add_column("document_versions", sa.Column("case_id", sa.Uuid(), nullable=True))
    op.execute(
        "UPDATE document_versions v SET case_id = d.case_id FROM documents d WHERE d.id = v.document_id"
    )
    op.alter_column("document_versions", "case_id", nullable=False)
    op.add_column(
        "document_versions",
        sa.Column("detected_type", sa.String(length=20), nullable=False, server_default="pdf"),
    )
    op.alter_column("document_versions", "detected_type", server_default=None)
    op.add_column("document_versions", sa.Column("publication_date", sa.Date(), nullable=True))
    op.execute(
        "UPDATE document_versions v SET publication_date = d.document_date "
        "FROM documents d WHERE d.id = v.document_id"
    )
    op.drop_column("documents", "document_date")
    op.add_column("document_versions", sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=True))
    op.execute("UPDATE document_versions SET retrieved_at = created_at")
    op.alter_column("document_versions", "retrieved_at", nullable=False)
    op.add_column(
        "document_versions",
        sa.Column("ingested_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.add_column(
        "document_versions",
        sa.Column("processing_status", sa.String(length=32), nullable=False, server_default="uploaded"),
    )
    op.alter_column("document_versions", "processing_status", server_default=None)
    op.create_check_constraint(
        op.f("ck_document_versions_processingstatus"), "document_versions", f"processing_status IN ({_in(STATUSES)})"
    )
    op.add_column(
        "document_versions", sa.Column("pages_done", sa.Integer(), nullable=False, server_default="0")
    )
    op.alter_column("document_versions", "pages_done", server_default=None)
    op.add_column("document_versions", sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("document_versions", sa.Column("parsed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("document_versions", sa.Column("parse_error", sa.Text(), nullable=True))
    op.add_column(
        "document_versions", sa.Column("parse_warnings", postgresql.JSONB(astext_type=sa.Text()), nullable=True)
    )
    op.create_index(op.f("ix_document_versions_case_id"), "document_versions", ["case_id"])
    op.create_index(op.f("ix_document_versions_processing_status"), "document_versions", ["processing_status"])
    op.create_unique_constraint(
        op.f("uq_document_versions_case_id_sha256"), "document_versions", ["case_id", "sha256"]
    )
    op.create_foreign_key(
        op.f("fk_document_versions_case_id_ipo_cases"), "document_versions", "ipo_cases", ["case_id"], ["id"]
    )

    # --- document_pages ------------------------------------------------------------------------
    op.add_column("document_pages", sa.Column("page_index", sa.Integer(), nullable=True))
    op.execute("UPDATE document_pages SET page_index = page_number - 1")
    op.alter_column("document_pages", "page_index", nullable=False)
    op.add_column("document_pages", sa.Column("printed_page_label", sa.String(length=40), nullable=True))
    op.add_column(
        "document_pages",
        sa.Column("extraction_method", sa.String(length=40), nullable=False, server_default="legacy"),
    )
    op.alter_column("document_pages", "extraction_method", server_default=None)
    op.add_column(
        "document_pages", sa.Column("is_scanned", sa.Boolean(), nullable=False, server_default=sa.false())
    )
    op.alter_column("document_pages", "is_scanned", server_default=None)
    op.add_column("document_pages", sa.Column("char_count", sa.Integer(), nullable=False, server_default="0"))
    op.alter_column("document_pages", "char_count", server_default=None)
    op.add_column("document_pages", sa.Column("image_key", sa.String(length=1024), nullable=True))
    op.add_column("document_pages", sa.Column("warnings", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    op.add_column(
        "document_pages",
        sa.Column(
            "search_vector",
            postgresql.TSVECTOR(),
            sa.Computed("to_tsvector('english', \"text\")", persisted=True),
            nullable=True,
        ),
    )
    op.create_index(
        "ix_document_pages_search", "document_pages", ["search_vector"], unique=False, postgresql_using="gin"
    )

    # --- document_tables -----------------------------------------------------------------------
    op.create_table(
        "document_tables",
        sa.Column("document_version_id", sa.Uuid(), nullable=False),
        sa.Column("page_id", sa.Uuid(), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("table_index", sa.Integer(), nullable=False),
        sa.Column("extraction_method", sa.String(length=40), nullable=False),
        sa.Column("bbox", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("n_rows", sa.Integer(), nullable=False),
        sa.Column("n_cols", sa.Integer(), nullable=False),
        sa.Column("rows", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("cell_bboxes", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("label", sa.String(length=200), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["document_version_id"],
            ["document_versions.id"],
            name=op.f("fk_document_tables_document_version_id_document_versions"),
        ),
        sa.ForeignKeyConstraint(
            ["page_id"], ["document_pages.id"], name=op.f("fk_document_tables_page_id_document_pages")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_document_tables")),
        sa.UniqueConstraint("page_id", "table_index", name=op.f("uq_document_tables_page_id_table_index")),
    )
    op.create_index(op.f("ix_document_tables_document_version_id"), "document_tables", ["document_version_id"])
    op.create_index(op.f("ix_document_tables_page_id"), "document_tables", ["page_id"])

    # --- processing_jobs: idempotent enqueue ---------------------------------------------------
    _replace_check("processing_jobs", op.f("ck_processing_jobs_jobtype"), "job_type", JOB_TYPES_NEW)
    op.create_index(
        "uq_processing_jobs_active_version_job",
        "processing_jobs",
        ["document_version_id", "job_type"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )

    # --- database-level guards -----------------------------------------------------------------
    # 1. The uploaded file's identity can never change. Only processing state is mutable.
    op.execute(
        """
        CREATE FUNCTION document_versions_identity_immutable() RETURNS trigger AS $$
        BEGIN
            IF NEW.storage_key IS DISTINCT FROM OLD.storage_key
               OR NEW.sha256 IS DISTINCT FROM OLD.sha256
               OR NEW.size_bytes IS DISTINCT FROM OLD.size_bytes
               OR NEW.original_filename IS DISTINCT FROM OLD.original_filename
               OR NEW.version_number IS DISTINCT FROM OLD.version_number
               OR NEW.document_id IS DISTINCT FROM OLD.document_id
               OR NEW.case_id IS DISTINCT FROM OLD.case_id
               OR NEW.retrieved_at IS DISTINCT FROM OLD.retrieved_at
               OR NEW.ingested_at IS DISTINCT FROM OLD.ingested_at THEN
                RAISE EXCEPTION 'document_versions identity columns are immutable';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE TRIGGER document_versions_identity_immutable
        BEFORE UPDATE ON document_versions
        FOR EACH ROW EXECUTE FUNCTION document_versions_identity_immutable()
        """
    )
    op.execute(
        """
        CREATE FUNCTION document_versions_no_delete() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'document_versions cannot be deleted';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE TRIGGER document_versions_no_delete
        BEFORE DELETE ON document_versions
        FOR EACH ROW EXECUTE FUNCTION document_versions_no_delete()
        """
    )
    # 2. Last line of defence: an LLM-extracted candidate may never cite a restricted document.
    op.execute(
        """
        CREATE FUNCTION candidates_block_restricted_llm() RETURNS trigger AS $$
        BEGIN
            IF NEW.extractor = 'llm' AND NEW.document_version_id IS NOT NULL AND EXISTS (
                SELECT 1 FROM document_versions v JOIN documents d ON d.id = v.document_id
                WHERE v.id = NEW.document_version_id AND d.confidentiality = 'restricted'
            ) THEN
                RAISE EXCEPTION 'restricted documents must not be processed by an LLM';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE TRIGGER candidates_block_restricted_llm
        BEFORE INSERT OR UPDATE ON extracted_field_candidates
        FOR EACH ROW EXECUTE FUNCTION candidates_block_restricted_llm()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS candidates_block_restricted_llm ON extracted_field_candidates")
    op.execute("DROP FUNCTION IF EXISTS candidates_block_restricted_llm()")
    op.execute("DROP TRIGGER IF EXISTS document_versions_no_delete ON document_versions")
    op.execute("DROP FUNCTION IF EXISTS document_versions_no_delete()")
    op.execute("DROP TRIGGER IF EXISTS document_versions_identity_immutable ON document_versions")
    op.execute("DROP FUNCTION IF EXISTS document_versions_identity_immutable()")

    op.drop_index("uq_processing_jobs_active_version_job", table_name="processing_jobs")
    op.execute("DELETE FROM processing_jobs WHERE job_type = 'parsing'")
    _replace_check("processing_jobs", op.f("ck_processing_jobs_jobtype"), "job_type", JOB_TYPES_OLD)

    op.drop_index(op.f("ix_document_tables_page_id"), table_name="document_tables")
    op.drop_index(op.f("ix_document_tables_document_version_id"), table_name="document_tables")
    op.drop_table("document_tables")

    op.drop_index("ix_document_pages_search", table_name="document_pages", postgresql_using="gin")
    for col in (
        "search_vector", "warnings", "image_key", "char_count", "is_scanned",
        "extraction_method", "printed_page_label", "page_index",
    ):  # fmt: skip
        op.drop_column("document_pages", col)

    op.drop_constraint(op.f("fk_document_versions_case_id_ipo_cases"), "document_versions", type_="foreignkey")
    op.drop_constraint(op.f("uq_document_versions_case_id_sha256"), "document_versions", type_="unique")
    op.drop_index(op.f("ix_document_versions_processing_status"), table_name="document_versions")
    op.drop_index(op.f("ix_document_versions_case_id"), table_name="document_versions")
    op.drop_constraint(op.f("ck_document_versions_processingstatus"), "document_versions", type_="check")
    op.add_column("documents", sa.Column("document_date", sa.Date(), nullable=True))
    op.execute(
        "UPDATE documents d SET document_date = v.publication_date FROM document_versions v "
        "WHERE v.document_id = d.id AND v.version_number = 1"
    )
    for col in (
        "parse_warnings", "parse_error", "parsed_at", "heartbeat_at", "pages_done", "processing_status",
        "ingested_at", "retrieved_at", "publication_date", "detected_type", "case_id",
    ):  # fmt: skip
        op.drop_column("document_versions", col)
    op.alter_column("document_versions", "original_filename", new_column_name="filename")

    op.drop_column("documents", "source_owner")
    op.drop_constraint(op.f("ck_documents_restricted_types"), "documents", type_="check")
    op.drop_constraint(op.f("ck_documents_confidentiality"), "documents", type_="check")
    op.drop_constraint(op.f("ck_documents_documenttype"), "documents", type_="check")
    op.execute("UPDATE documents SET doc_type = 'nse_data' WHERE doc_type = 'exchange_snapshot'")
    op.execute("UPDATE documents SET doc_type = 'exposure' WHERE doc_type = 'exposure_summary'")
    op.execute("UPDATE documents SET doc_type = 'other' WHERE doc_type IN ('ipo_working_template', 'ic_note_template')")
    op.execute("UPDATE documents SET confidentiality = 'confidential' WHERE confidentiality = 'restricted'")
    op.create_check_constraint(op.f("ck_documents_documenttype"), "documents", f"doc_type IN ({_in(OLD_DOC_TYPES)})")
    op.create_check_constraint(
        op.f("ck_documents_confidentiality"), "documents", "confidentiality IN ('public', 'confidential')"
    )
