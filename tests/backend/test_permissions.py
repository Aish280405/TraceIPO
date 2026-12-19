"""Authorization is enforced by the API, independent of the frontend."""

import pytest

from conftest import PASSWORD

CASE = {"issuer_name": "Acme Ltd", "as_of_date": "2026-10-14"}
NEW_USER = {"email": "new@test.example.com", "full_name": "New User", "password": PASSWORD, "role": "analyst"}


def test_unauthenticated_requests_rejected(client):
    for method, url in [
        ("get", "/api/v1/cases"),
        ("post", "/api/v1/cases"),
        ("get", "/api/v1/users"),
        ("post", "/api/v1/users"),
    ]:
        assert getattr(client, method)(url).status_code == 401, (method, url)


@pytest.mark.parametrize(
    ("role", "can_create_case"), [("analyst", True), ("admin", True), ("reviewer", False)]
)
def test_case_create_permission_by_role(client, make_user, login, role, can_create_case):
    r = client.post("/api/v1/cases", json=CASE, headers=login(make_user(role)))
    assert r.status_code == (201 if can_create_case else 403), r.text


@pytest.mark.parametrize("role", ["analyst", "reviewer", "admin"])
def test_every_role_can_read_cases(client, make_user, login, role):
    assert client.get("/api/v1/cases", headers=login(make_user(role))).status_code == 200


@pytest.mark.parametrize(("role", "allowed"), [("analyst", False), ("reviewer", False), ("admin", True)])
def test_user_management_is_admin_only(client, make_user, login, role, allowed):
    headers = login(make_user(role))
    assert (client.get("/api/v1/users", headers=headers).status_code == 200) is allowed
    r = client.post("/api/v1/users", json=NEW_USER, headers=headers)
    assert (r.status_code == 201) is allowed
    if not allowed:
        assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"


@pytest.mark.parametrize(("role", "allowed"), [("analyst", False), ("reviewer", True), ("admin", True)])
def test_audit_trail_visible_to_reviewer_and_admin_only(client, make_user, login, analyst, role, allowed):
    case = client.post("/api/v1/cases", json=CASE, headers=login(analyst)).json()
    r = client.get(f"/api/v1/cases/{case['id']}/audit-events", headers=login(make_user(role)))
    assert (r.status_code == 200) is allowed
    if allowed:
        assert [e["action"] for e in r.json()] == ["case.created"]


def test_admin_cannot_demote_or_deactivate_self(client, admin, login):
    headers = login(admin)
    assert client.patch(f"/api/v1/users/{admin.id}", json={"is_active": False}, headers=headers).status_code == 409
    assert client.patch(f"/api/v1/users/{admin.id}", json={"role": "analyst"}, headers=headers).status_code == 409


def test_role_change_takes_effect_on_existing_token(client, admin, analyst, login):
    analyst_headers = login(analyst)
    assert client.post("/api/v1/cases", json=CASE, headers=analyst_headers).status_code == 201
    r = client.patch(f"/api/v1/users/{analyst.id}", json={"role": "reviewer"}, headers=login(admin))
    assert r.status_code == 200 and r.json()["role"] == "reviewer"
    assert client.post("/api/v1/cases", json=CASE, headers=analyst_headers).status_code == 403


def test_create_user_validates_and_rejects_duplicates(client, admin, login):
    headers = login(admin)
    assert client.post("/api/v1/users", json={**NEW_USER, "password": "short"}, headers=headers).status_code == 422
    assert client.post("/api/v1/users", json={**NEW_USER, "role": "superuser"}, headers=headers).status_code == 422
    assert client.post("/api/v1/users", json=NEW_USER, headers=headers).status_code == 201
    assert client.post("/api/v1/users", json=NEW_USER, headers=headers).status_code == 409
