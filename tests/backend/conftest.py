"""Test harness: a throwaway PostgreSQL database built by running the real Alembic migrations."""

import os
import tempfile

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
