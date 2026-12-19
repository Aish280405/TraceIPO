import uuid

from sqlalchemy import select

from app.models import AuditEvent

PAYLOAD = {
    "issuer_name": "Tonbo Imaging India Limited",
    "as_of_date": "2026-10-14",
    "issue_open_date": "2026-10-15",
    "issue_close_date": "2026-10-19",
}


def test_create_and_retrieve_case(client, analyst, login):
    h = login(analyst)
    r = client.post("/api/v1/cases", json=PAYLOAD, headers=h)
    assert r.status_code == 201, r.text
    case = r.json()
    assert uuid.UUID(case["id"])
    assert case["status"] == "draft" and case["issue_type"] == "mainboard" and case["exchange"] == "NSE"
    assert case["reference"].startswith("IPO-2026-")
    assert case["created_by_id"] == str(analyst.id) and case["as_of_locked"] is False
    assert case["created_at"].endswith("Z") or "+" in case["created_at"]  # timezone-aware

    got = client.get(f"/api/v1/cases/{case['id']}", headers=h)
    assert got.status_code == 200 and got.json() == case


def test_create_writes_audit_event(client, db, analyst, login):
    case = client.post("/api/v1/cases", json=PAYLOAD, headers=login(analyst)).json()
    events = list(db.scalars(select(AuditEvent).where(AuditEvent.case_id == uuid.UUID(case["id"]))))
    assert len(events) == 1
    e = events[0]
    assert e.action == "case.created" and e.actor_id == analyst.id
    assert e.after_value["issuer_name"] == PAYLOAD["issuer_name"]


def test_get_unknown_case_is_404(client, analyst, login):
    r = client.get(f"/api/v1/cases/{uuid.uuid4()}", headers=login(analyst))
    assert r.status_code == 404 and r.json()["error"]["code"] == "not_found"
    assert client.get("/api/v1/cases/not-a-uuid", headers=login(analyst)).status_code == 422


def test_validation(client, analyst, login):
    h = login(analyst)
    assert client.post("/api/v1/cases", json={"issuer_name": "X"}, headers=h).status_code == 422
    bad = {**PAYLOAD, "issue_close_date": "2026-10-01"}
    r = client.post("/api/v1/cases", json=bad, headers=h)
    assert r.status_code == 422 and r.json()["error"]["code"] == "validation_error"


def test_duplicate_reference_conflicts(client, analyst, login):
    h = login(analyst)
    body = {**PAYLOAD, "reference": "IPO-2026-DUP"}
    assert client.post("/api/v1/cases", json=body, headers=h).status_code == 201
    assert client.post("/api/v1/cases", json=body, headers=h).status_code == 409


def test_list_filter_search_and_pagination(client, analyst, login):
    h = login(analyst)
    for name in ["Alpha Ltd", "Beta Ltd", "Gamma 100% Ltd"]:
        client.post("/api/v1/cases", json={**PAYLOAD, "issuer_name": name}, headers=h)
    page = client.get("/api/v1/cases?limit=2", headers=h).json()
    assert page["total"] == 3 and len(page["items"]) == 2 and page["limit"] == 2
    assert [c["issuer_name"] for c in client.get("/api/v1/cases?q=beta", headers=h).json()["items"]] == ["Beta Ltd"]
    # LIKE wildcards in user input are escaped
    assert client.get("/api/v1/cases?q=%25", headers=h).json()["total"] == 1
    assert client.get("/api/v1/cases?status=approved", headers=h).json()["total"] == 0
    assert client.get("/api/v1/cases?limit=1000", headers=h).status_code == 422


def test_update_rules(client, make_user, login, analyst):
    h = login(analyst)
    case = client.post("/api/v1/cases", json=PAYLOAD, headers=h).json()
    r = client.patch(f"/api/v1/cases/{case['id']}", json={"notes": "checked"}, headers=h)
    assert r.status_code == 200 and r.json()["notes"] == "checked"
    other = login(make_user("analyst"))
    assert client.patch(f"/api/v1/cases/{case['id']}", json={"notes": "x"}, headers=other).status_code == 403
    admin_headers = login(make_user("admin"))
    assert client.patch(f"/api/v1/cases/{case['id']}", json={"notes": "x"}, headers=admin_headers).status_code == 200
    bad = client.patch(f"/api/v1/cases/{case['id']}", json={"issue_close_date": "2026-01-01"}, headers=h)
    assert bad.status_code == 409
