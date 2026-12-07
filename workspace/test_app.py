from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

import app as service

client = TestClient(service.app)
HEADERS = {"X-API-Key": "test-key"}


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "DATABASE", tmp_path / "test.db")
    monkeypatch.setenv("SHORTENER_API_KEY", "test-key")
    service._rate_buckets.clear()


def test_create_redirect_and_analytics():
    response = client.post("/api/v1/urls", json={"url": "https://example.com"}, headers=HEADERS)
    assert response.status_code == 201
    code = response.json()["short_code"]
    response = client.get(f"/{code}", follow_redirects=False)
    assert response.status_code == 302
    assert response.headers["location"] == "https://example.com"
    assert client.get(f"/api/v1/urls/{code}/analytics").json()["clicks"] == 1


def test_ttl_and_missing(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(service.time, "time", lambda: now[0])
    assert client.get("/missing").status_code == 404
    assert client.post("/api/v1/urls", json={"url": "https://example.com", "ttl_seconds": 0}, headers=HEADERS).status_code == 422
    response = client.post("/api/v1/urls", json={"url": "https://example.com", "ttl_seconds": 1}, headers=HEADERS)
    now[0] += 1
    assert client.get("/" + response.json()["short_code"], follow_redirects=False).status_code == 410


def test_url_validation():
    for url in ("javascript:alert(1)", "https://user:pass@example.com", "https://example.com/a\nb"):
        assert client.post("/api/v1/urls", json={"url": url}, headers=HEADERS).status_code == 400
    if service.ENABLE_HARDENING:
        for url in ("http://127.0.0.1", "http://localhost", "http://192.168.1.1"):
            assert client.post("/api/v1/urls", json={"url": url}, headers=HEADERS).status_code == 400


def test_custom_aliases():
    payload = {"url": "https://example.com", "custom_alias": "launch"}
    response = client.post("/api/v1/urls", json=payload, headers=HEADERS)
    if not service.ENABLE_HARDENING:
        assert response.status_code == 400
        return
    assert response.json()["short_code"] == "launch"
    assert client.post("/api/v1/urls", json=payload, headers=HEADERS).status_code == 409
    for alias in ("health", "docs", "a/b"):
        assert client.post("/api/v1/urls", json={**payload, "custom_alias": alias}, headers=HEADERS).status_code == 400


def test_creation_emits_structured_audit_event(monkeypatch):
    messages = []
    monkeypatch.setattr(service.logger, "info", lambda message, *args: messages.append(message % args))
    response = client.post("/api/v1/urls", json={"url": "https://example.com"}, headers=HEADERS)
    assert response.status_code == 201
    import json
    assert json.loads(messages[0]) == {"event": "link_created", "code": response.json()["short_code"]}


def test_auth_and_rate_limit(monkeypatch):
    if not service.REQUIRE_API_KEY:
        pytest.skip("authentication is an ambiguous-scenario feature")
    monkeypatch.delenv("SHORTENER_API_KEY")
    assert client.post("/api/v1/urls", json={"url": "https://example.com"}, headers=HEADERS).status_code == 503
    monkeypatch.setenv("SHORTENER_API_KEY", "test-key")
    assert client.post("/api/v1/urls", json={"url": "https://example.com"}).status_code == 401
    now = [1000.0]
    monkeypatch.setattr(service.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(service, "RATE_LIMIT", 2)
    for expected in (201, 201, 429):
        assert client.post("/api/v1/urls", json={"url": "https://example.com"}, headers=HEADERS).status_code == expected
    now[0] += 61
    assert client.post("/api/v1/urls", json={"url": "https://example.com"}, headers=HEADERS).status_code == 201


def test_concurrent_clicks():
    response = client.post("/api/v1/urls", json={"url": "https://example.com"}, headers=HEADERS)
    code = response.json()["short_code"]
    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(pool.map(lambda _: client.get("/" + code, follow_redirects=False).status_code, range(20)))
    assert statuses == [302] * 20
    assert client.get(f"/api/v1/urls/{code}/analytics").json()["clicks"] == 20
