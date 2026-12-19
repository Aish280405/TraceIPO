import pytest
from pydantic import ValidationError

from app.core.config import Settings

BASE = dict(secret_key="k" * 40, database_url="postgresql+psycopg://u:p@h/db")


def test_demo_accounts_refused_in_production():
    with pytest.raises(ValidationError, match="ENABLE_DEMO_ACCOUNTS"):
        Settings(**BASE, environment="production", enable_demo_accounts=True)


def test_demo_accounts_inactive_outside_development():
    assert not Settings(**BASE, environment="test", enable_demo_accounts=True).demo_accounts_active
    s = Settings(**BASE, environment="development", enable_demo_accounts=True, demo_account_password="x" * 12)
    assert s.demo_accounts_active


def test_demo_password_required_in_development():
    with pytest.raises(ValidationError, match="DEMO_ACCOUNT_PASSWORD"):
        Settings(**BASE, environment="development", enable_demo_accounts=True, demo_account_password="")


def test_short_or_missing_secret_rejected():
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(secret_key="", database_url=BASE["database_url"])
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(secret_key="short", database_url=BASE["database_url"])


def test_s3_requires_bucket():
    with pytest.raises(ValidationError, match="S3_BUCKET"):
        Settings(**BASE, storage_backend="s3")
