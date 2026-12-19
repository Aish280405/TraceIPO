import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from pydantic import SecretStr
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import DBAPIError

from app.models import Base

from conftest import alembic_config, recreate_database

EXPECTED_TABLES = {
    "roles", "users", "ipo_cases", "documents", "document_versions", "document_pages",
    "extracted_field_candidates", "verified_field_versions", "calculated_metrics",
    "policy_versions", "policy_rules", "compliance_results", "exceptions", "review_decisions",
    "audit_events", "generated_artifacts", "processing_jobs",
}  # fmt: skip


@pytest.fixture
def scratch_db(monkeypatch):
    url = recreate_database("traceipo_migration_scratch")
    monkeypatch.setenv("DATABASE_URL", url)
    engine = create_engine(url)
    yield engine
    engine.dispose()


def test_upgrade_downgrade_roundtrip_and_no_model_drift(scratch_db):
    cfg = alembic_config()
    command.upgrade(cfg, "head")
    insp = inspect(scratch_db)
    assert EXPECTED_TABLES <= set(insp.get_table_names())

    with scratch_db.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), Base.metadata)
    assert diff == [], f"Models differ from migrations: {diff}"

    command.downgrade(cfg, "base")
    assert set(inspect(scratch_db).get_table_names()) <= {"alembic_version"}
    command.upgrade(cfg, "head")  # re-appliable


def test_roles_seeded_by_migration(db, roles_exist):
    pass


def test_all_timestamps_are_timezone_aware(scratch_db):
    command.upgrade(alembic_config(), "head")
    with scratch_db.connect() as conn:
        bad = conn.execute(
            text(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema='public' AND data_type='timestamp without time zone'"
            )
        ).all()
        uuid_pks = conn.execute(
            text(
                "SELECT table_name FROM information_schema.columns WHERE table_schema='public' "
                "AND column_name='id' AND data_type<>'uuid'"
            )
        ).all()
    assert bad == [] and uuid_pks == []


def test_audit_events_are_append_only(db, analyst):
    from app.services.audit import AuditService

    ev = AuditService(db).record("test.event", "thing", actor_id=analyst.id)
    db.commit()
    with pytest.raises(DBAPIError, match="append-only"):
        db.execute(text("UPDATE audit_events SET action='tampered' WHERE id=:i"), {"i": ev.id})
    db.rollback()
    with pytest.raises(DBAPIError, match="append-only"):
        db.execute(text("DELETE FROM audit_events"))
    db.rollback()


def test_seed_is_idempotent_and_dev_only(db, monkeypatch, tmp_path):
    from app.core.config import get_settings
    from app.models import IPOCase, PolicyRule, PolicyVersion, User
    from app.scripts import seed

    repo = tmp_path
    (repo / "policies").mkdir()
    src = next(p for p in __import__("pathlib").Path("/app/config/policies").glob("*.yaml"))
    (repo / "policies" / src.name).write_text(src.read_text())

    settings = get_settings().model_copy(
        update={"config_dir": repo, "data_dir": __import__("pathlib").Path("/app/data")}
    )
    # Not development: no demo data
    seed.seed_roles(db)
    seed.seed_policies(db, settings)
    seed.seed_policies(db, settings)  # idempotent
    assert db.query(PolicyVersion).count() == 1
    assert db.query(PolicyRule).count() == 7
    assert db.query(PolicyVersion).one().status.value == "draft"  # a person must approve
    assert db.query(User).count() == 0

    dev = settings.model_copy(
        update={
            "environment": "development",
            "enable_demo_accounts": True,
            "demo_account_password": SecretStr("demo-password-12"),
        }
    )
    assert dev.demo_accounts_active
    seed.seed_demo(db, dev)
    seed.seed_demo(db, dev)  # idempotent
    assert {u.email for u in db.query(User)} == {e for e, _, _ in seed.DEMO_USERS}
    assert db.query(IPOCase).one().issuer_name == "Tonbo Imaging India Limited"
