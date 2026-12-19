"""Test harness: a throwaway PostgreSQL database built by running the real Alembic migrations."""

import os
import tempfile
import uuid

# Must run before any `app` import: settings are read once.
_server_url = os.environ["DATABASE_URL"]  # provided by docker compose (points at the dev database)
TEST_DB_NAME = "traceipo_test"
TEST_DB_URL = _server_url.rsplit("/", 1)[0] + "/" + TEST_DB_NAME
os.environ.update(
    DATABASE_URL=TEST_DB_URL,
    ENVIRONMENT="test",
    ENABLE_DEMO_ACCOUNTS="false",
    LOCAL_STORAGE_PATH=tempfile.mkdtemp(prefix="traceipo-test-storage-"),
    LOG_JSON="false",
    LOG_LEVEL="WARNING",
    # dummy credentials so moto never touches a real AWS account
    AWS_ACCESS_KEY_ID="testing",
    AWS_SECRET_ACCESS_KEY="testing",
    AWS_DEFAULT_REGION="ap-south-1",
)

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

from app.db.session import get_engine, get_sessionmaker  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Role  # noqa: E402
from app.services.audit import AuditService  # noqa: E402
from app.services.users import UserService  # noqa: E402

PASSWORD = "correct-horse-battery"


def recreate_database(name: str) -> str:
    """Drop and create `name` on the same server; return its URL."""
    admin = create_engine(_server_url, isolation_level="AUTOCOMMIT")
    with admin.connect() as conn:
        conn.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        conn.execute(text(f'CREATE DATABASE "{name}"'))
    admin.dispose()
    return _server_url.rsplit("/", 1)[0] + "/" + name


def alembic_config() -> Config:
    return Config("alembic.ini")


@pytest.fixture(scope="session", autouse=True)
def _database():
    recreate_database(TEST_DB_NAME)
    command.upgrade(alembic_config(), "head")
    yield
    get_engine().dispose()


@pytest.fixture(autouse=True)
def _clean_tables():
    yield
    engine = get_engine()
    with engine.begin() as conn:
        tables = conn.execute(
            text(
                "SELECT tablename FROM pg_tables WHERE schemaname='public' "
                "AND tablename NOT IN ('roles','alembic_version')"
            )
        ).scalars()
        names = ", ".join(f'"{t}"' for t in tables)
        conn.execute(text(f"TRUNCATE {names} RESTART IDENTITY CASCADE"))


@pytest.fixture
def db():
    with get_sessionmaker()() as session:
        yield session


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


@pytest.fixture
def make_user(db):
    counter = {"n": 0}

    def _make(role: str, email: str | None = None):
        counter["n"] += 1
        return UserService(db, AuditService(db)).create(
            email or f"{role}{counter['n']}@test.example.com", f"Test {role.title()}", PASSWORD, role
        )

    return _make


@pytest.fixture
def login(client):
    def _login(user):
        r = client.post("/api/v1/auth/login", data={"username": user.email, "password": PASSWORD})
        assert r.status_code == 200, r.text
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    return _login


@pytest.fixture
def analyst(make_user):
    return make_user("analyst")


@pytest.fixture
def reviewer(make_user):
    return make_user("reviewer")


@pytest.fixture
def admin(make_user):
    return make_user("admin")


@pytest.fixture
def roles_exist(db):
    assert {r.name for r in db.query(Role)} == {"analyst", "reviewer", "admin"}


# ---- document helpers -------------------------------------------------------------------------
class RecordingDispatcher:
    """Queues nothing; remembers what would have been queued. Tests then run the pipeline themselves."""

    def __init__(self):
        self.calls = []

    def dispatch(self, version_id, job_id, force=False):
        self.calls.append((version_id, job_id, force))

    def dispatch_extraction(self, run_id):
        self.calls.append(("extraction", run_id))


@pytest.fixture(autouse=True)
def inline_jobs():
    """By default, uploads are parsed immediately in-process instead of through Celery."""
    from app.api.deps import get_dispatcher
    from app.documents.dispatch import InlineDispatcher

    app.dependency_overrides[get_dispatcher] = lambda: InlineDispatcher()
    yield
    app.dependency_overrides.pop(get_dispatcher, None)


@pytest.fixture
def manual_jobs():
    """Replace inline processing with a dispatcher that only records the request."""
    from app.api.deps import get_dispatcher

    d = RecordingDispatcher()
    app.dependency_overrides[get_dispatcher] = lambda: d
    return d


@pytest.fixture
def run_pipeline():
    from app.core.config import get_settings
    from app.documents import pipeline
    from app.storage import get_storage

    def _run(version_id, job_id=None, force=False, **overrides):
        settings = get_settings().model_copy(update=overrides) if overrides else get_settings()
        with get_sessionmaker()() as session:
            return pipeline.run(session, get_storage(), settings, uuid.UUID(str(version_id)), job_id, force)

    return _run


@pytest.fixture
def case_ctx(client, analyst, login):
    """An IPO case (as-of 14-Oct-2026) and the analyst's auth headers."""
    headers = login(analyst)
    r = client.post("/api/v1/cases", json={"issuer_name": "Synthetic Co", "as_of_date": "2026-10-14"}, headers=headers)
    assert r.status_code == 201, r.text
    return {"case_id": r.json()["id"], "headers": headers}


@pytest.fixture
def upload(client, case_ctx):
    def _upload(data, filename="doc.pdf", doc_type="rhp", source_owner="Synthetic Issuer", headers=None, case_id=None, **form):
        return client.post(
            f"/api/v1/cases/{case_id or case_ctx['case_id']}/documents",
            headers=case_ctx["headers"] if headers is None else headers,
            files={"file": (filename, data, "application/octet-stream")},
            data={"doc_type": doc_type, "source_owner": source_owner, **form},
        )

    return _upload


# ---- extraction helpers -------------------------------------------------------------------------
@pytest.fixture
def mock_llm():
    """The built-in MOCK provider (rule-based, not a real model). Records every request it receives."""
    from app.ai.mock_provider import MockProvider
    from app.ai.providers import set_provider_override

    provider = MockProvider()
    set_provider_override(provider)
    yield provider
    set_provider_override(None)


@pytest.fixture
def scripted_llm():
    """Install a mock provider whose answers the test scripts, to check the verifier against wrong answers."""
    from app.ai.mock_provider import MockProvider
    from app.ai.providers import set_provider_override

    def _install(handler):
        provider = MockProvider(handler)
        set_provider_override(provider)
        return provider

    yield _install
    set_provider_override(None)


@pytest.fixture
def extract(client, case_ctx):
    def _extract(version_id, groups=None, refresh=False, headers=None):
        return client.post(
            f"/api/v1/document-versions/{version_id}/extractions",
            headers=case_ctx["headers"] if headers is None else headers,
            json={"groups": groups, "refresh": refresh},
        )

    return _extract


@pytest.fixture
def candidates(client, case_ctx):
    def _candidates(**params):
        r = client.get(f"/api/v1/cases/{case_ctx['case_id']}/extraction-candidates", headers=case_ctx["headers"], params={"limit": 500, **params})
        assert r.status_code == 200, r.text
        return r.json()["items"]

    return _candidates
