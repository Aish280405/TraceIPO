from datetime import UTC, datetime, timedelta

import jwt
from sqlalchemy import select

from app.core.config import get_settings
from app.models import AuditEvent, User

from conftest import PASSWORD


def test_login_success_returns_token_and_user(client, analyst):
    r = client.post("/api/v1/auth/login", data={"username": analyst.email, "password": PASSWORD})
    assert r.status_code == 200
    body = r.json()
    assert body["token_type"] == "bearer" and body["expires_in"] > 0
    assert body["user"]["role"] == "analyst"
    assert "case:create" in body["user"]["permissions"]
    assert "hashed_password" not in r.text


def test_login_is_case_insensitive_on_email(client, analyst):
    r = client.post("/api/v1/auth/login", data={"username": analyst.email.upper(), "password": PASSWORD})
    assert r.status_code == 200


def test_login_wrong_password_and_unknown_user_look_identical(client, analyst):
    a = client.post("/api/v1/auth/login", data={"username": analyst.email, "password": "wrong-password-1"})
    b = client.post("/api/v1/auth/login", data={"username": "nobody@test.example.com", "password": "wrong-password-1"})
    assert a.status_code == b.status_code == 401
    assert a.json()["error"]["message"] == b.json()["error"]["message"]


def test_login_events_are_audited(client, db, analyst):
    client.post("/api/v1/auth/login", data={"username": analyst.email, "password": "bad-password-123"})
    client.post("/api/v1/auth/login", data={"username": analyst.email, "password": PASSWORD})
    actions = {e.action for e in db.scalars(select(AuditEvent))}
    assert {"auth.login_failed", "auth.login"} <= actions


def test_me_requires_token(client):
    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/auth/me", headers={"Authorization": "Bearer garbage"}).status_code == 401


def test_me_returns_current_user(client, reviewer, login):
    r = client.get("/api/v1/auth/me", headers=login(reviewer))
    assert r.status_code == 200 and r.json()["email"] == reviewer.email
    assert "review:decide" in r.json()["permissions"]


def test_expired_token_rejected(client, analyst):
    s = get_settings()
    past = datetime.now(UTC) - timedelta(minutes=5)
    token = jwt.encode(
        {"sub": str(analyst.id), "iat": past, "exp": past + timedelta(minutes=1), "type": "access"},
        s.secret_key.get_secret_value(),
        algorithm=s.jwt_algorithm,
    )
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_token_signed_with_other_key_rejected(client, analyst):
    token = jwt.encode(
        {"sub": str(analyst.id), "exp": datetime.now(UTC) + timedelta(minutes=5), "type": "access"},
        "x" * 40,
        algorithm="HS256",
    )
    assert client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_deactivated_user_loses_access_immediately(client, db, analyst, login):
    headers = login(analyst)
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 200
    db.get(User, analyst.id).is_active = False
    db.commit()
    assert client.get("/api/v1/auth/me", headers=headers).status_code == 401
    r = client.post("/api/v1/auth/login", data={"username": analyst.email, "password": PASSWORD})
    assert r.status_code == 401


def test_refresh_issues_new_token(client, analyst, login):
    r = client.post("/api/v1/auth/refresh", headers=login(analyst))
    assert r.status_code == 200 and r.json()["access_token"]
