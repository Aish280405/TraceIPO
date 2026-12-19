def test_live(client):
    r = client.get("/health/live")
    assert r.status_code == 200 and r.json() == {"status": "ok"}


def test_ready_checks_database_redis_storage(client):
    r = client.get("/health/ready")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ready"
    assert body["checks"] == {"database": "ok", "redis": "ok", "storage:local": "ok"}


def test_ready_reports_unavailable_when_storage_fails(client, monkeypatch):
    from app.core.errors import StorageError
    from app.storage import get_storage

    def boom():
        raise StorageError("down")

    monkeypatch.setattr(get_storage(), "check", boom)
    r = client.get("/health/ready")
    assert r.status_code == 503
    assert r.json()["status"] == "unavailable"


def test_openapi_and_swagger_available(client):
    assert client.get("/docs").status_code == 200
    spec = client.get("/openapi.json").json()
    assert "/api/v1/cases" in spec["paths"] and "/api/v1/auth/login" in spec["paths"]


def test_request_id_header_and_error_shape(client):
    r = client.get("/api/v1/cases", headers={"X-Request-ID": "abc123"})
    assert r.status_code == 401
    assert r.headers["x-request-id"] == "abc123"
    err = r.json()["error"]
    assert err["code"] == "unauthorized" and err["request_id"] == "abc123"


def test_unknown_route_uses_standard_error_shape(client):
    r = client.get("/nope")
    assert r.status_code == 404 and r.json()["error"]["code"] == "http_404"
