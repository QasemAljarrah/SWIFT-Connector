"""Authenticated screening API: token, screening and case result requests with dynamic tags."""
import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.aml_client import AMLClient
from backend.auth_api import (DEFAULT_AUTH_API, AuthAPIError, AuthAPIGateway, apply_auth_api_update,
                              get_path, merge_auth_api, public_auth_api, render_template, unknown_tags)
from backend.config import Settings


class FakeServer:
    """Records every call and answers like a typical token-protected AML API."""

    def __init__(self, token="tok-123456789", expire_first=False):
        self.calls = []
        self.token = token
        self.tokens_issued = 0
        self.expire_first = expire_first

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = request.content.decode() if request.content else ""
        self.calls.append({"method": request.method, "url": str(request.url),
                           "headers": dict(request.headers), "body": body})
        if request.url.path == "/token":
            self.tokens_issued += 1
            return httpx.Response(200, json={"result": {"token": f"{self.token}-{self.tokens_issued}", "expiresIn": 600}})
        auth = request.headers.get("authorization", "")
        if not auth.startswith("Bearer "):
            return httpx.Response(401, json={"error": "no token"})
        if self.expire_first and auth.endswith("-1"):
            return httpx.Response(401, json={"error": "expired"})
        if request.url.path == "/screen":
            return httpx.Response(200, json={"result": {"caseId": "C-77", "status": "RECEIVED"}})
        if request.url.path == "/case":
            return httpx.Response(200, json={"caseId": request.url.params.get("CASEID"), "matches": []})
        return httpx.Response(404)


def make_config(**changes):
    config = merge_auth_api({
        "username": "svc", "password": "s3cret-pass",
        "auth_request": {"url": "http://aml.test/token", "token_path": "result.token",
                         "expires_in_path": "result.expiresIn"},
        "screening_request": {"url": "http://aml.test/screen?ref={request_id}",
                              "headers": {"Authorization": "Bearer {token}", "X-Type": "{message_type}"},
                              "body": {"name": "{name}", "minimumNameScore": "{min_score:number}",
                                       "tag": "{field_tag}", "fixed": "abc"},
                              "case_id_path": "result.caseId"},
        "case_result_request": {"enabled": True, "url": "http://aml.test/case?CASEID={case_id}",
                                "headers": {"Authorization": "Bearer {token}"}},
    })
    for key, value in changes.items():
        config[key].update(value) if isinstance(value, dict) else config.__setitem__(key, value)
    return config


def gateway_for(server):
    client = AMLClient(Settings(aml_request_timeout=1, session_secret_key="x", session_cookie_secure=False),
                       httpx.AsyncClient(transport=httpx.MockTransport(server.handler)))
    return AuthAPIGateway(client)


def test_render_template_fills_tags_and_keeps_unknown_ones():
    body = {"name": "{name}", "score": "{min_score:number}", "nested": ["Hello {name}", {"k": "{nope}"}], "n": 3}
    rendered = render_template(body, {"name": "JOHN", "min_score": "85"})
    assert rendered == {"name": "JOHN", "score": 85, "nested": ["Hello JOHN", {"k": "{nope}"}], "n": 3}


def test_get_path_reads_nested_values_and_list_indexes():
    data = {"result": {"items": [{"Token": "a"}]}}
    assert get_path(data, "result.items.0.token") == "a"
    assert get_path(json.dumps(data), "result.items.0.Token") == "a"
    assert get_path(data, "result.missing") is None


def test_three_request_flow_renders_tags_and_uses_case_result():
    server = FakeServer()
    gateway = gateway_for(server)
    item = {"value": "JOHN SMITH", "field_tag": "50K", "target": "party"}
    outcome = asyncio.run(gateway.screen(make_config(), item, minimum_score=85, message_type="MT103"))

    auth, screen, case = server.calls
    assert json.loads(auth["body"]) == {"Username": "svc", "Password": "s3cret-pass"}
    assert screen["headers"]["authorization"] == "Bearer tok-123456789-1"
    assert screen["headers"]["x-type"] == "MT103"
    assert json.loads(screen["body"]) == {"name": "JOHN SMITH", "minimumNameScore": 85, "tag": "50K", "fixed": "abc"}
    assert "{request_id}" not in screen["url"]
    assert case["method"] == "GET" and case["url"].endswith("/case?CASEID=C-77")
    assert outcome["flow"]["case_id"] == "C-77"
    assert outcome["details"]["body"] == {"caseId": "C-77", "matches": []}
    # The token never appears in what is returned for display or storage.
    assert "tok-123456789" not in json.dumps(outcome)


def test_token_is_cached_and_refreshed_after_401():
    server = FakeServer(expire_first=True)
    gateway = gateway_for(server)
    config = make_config(case_result_request={"enabled": False})
    asyncio.run(gateway.screen(config, {"value": "A"}))
    asyncio.run(gateway.screen(config, {"value": "B"}))
    paths = [call["url"].split("?")[0].rsplit("/", 1)[-1] for call in server.calls]
    # first screen gets 401 with token 1, re-authenticates once, then token 2 is reused
    assert paths == ["token", "screen", "token", "screen", "screen"]
    assert server.tokens_issued == 2


def test_missing_token_path_reports_the_fields_found():
    server = FakeServer()
    gateway = gateway_for(server)
    config = make_config(auth_request={"token_path": "data.access_token"})
    with pytest.raises(AuthAPIError) as error:
        asyncio.run(gateway.get_token(config))
    assert error.value.step == "auth"
    assert "result.token" in error.value.details["response_fields"]


def test_form_encoded_authentication():
    server = FakeServer()
    gateway = gateway_for(server)
    config = make_config(auth_request={"body_format": "form",
                                       "body": {"grant_type": "password", "username": "{username}", "password": "{password}"}})
    asyncio.run(gateway.get_token(config))
    assert server.calls[0]["body"] == "grant_type=password&username=svc&password=s3cret-pass"


def test_password_is_masked_for_the_browser_and_kept_on_save():
    saved = make_config()
    public = public_auth_api(saved)
    assert public["password"] != "s3cret-pass" and public["has_password"] is True
    updated = apply_auth_api_update(saved, {**public, "username": "other"})
    assert updated["password"] == "s3cret-pass" and updated["username"] == "other"


def test_unknown_tags_are_listed():
    config = make_config(screening_request={"body": {"name": "{nmae}"}})
    assert unknown_tags(config) == ["nmae"]


# ── API endpoints ──

def make_app(tmp_path, monkeypatch, server):
    import backend.main as main_module
    monkeypatch.setattr(main_module, "INTEGRATION_CONFIG_PATH", tmp_path / "connection_config.json")
    from backend.main import create_app
    from backend.session_manager import InMemorySessionStore
    settings = Settings(aml_request_timeout=1, session_secret_key="test-secret", session_cookie_secure=False,
                        app_users_in_memory=True, app_admin_username="app_user", app_admin_password="App@12345")
    aml = AMLClient(settings, httpx.AsyncClient(transport=httpx.MockTransport(server.handler)))
    client = TestClient(create_app(settings, aml, InMemorySessionStore()))
    csrf = client.get("/api/auth/csrf").json()["csrf_token"]
    assert client.post("/api/auth/login", headers={"X-CSRF-Token": csrf},
                       json={"username": "app_user", "password": "App@12345"}).status_code == 200
    csrf = client.get("/api/auth/csrf").json()["csrf_token"]
    return client, {"X-CSRF-Token": csrf}


def test_save_test_and_use_the_authenticated_api(tmp_path, monkeypatch):
    server = FakeServer()
    client, headers = make_app(tmp_path, monkeypatch, server)

    loaded = client.get("/api/auth-api").json()
    assert loaded["screening_api_mode"] == "alternative"
    assert any(tag["tag"] == "token" for tag in loaded["tags"])

    config = make_config()
    saved = client.post("/api/auth-api", headers=headers,
                        json={"screening_api_mode": "authenticated", "auth_api": config})
    assert saved.status_code == 200, saved.text
    assert saved.json()["auth_api"]["password"] != "s3cret-pass"
    on_disk = json.loads((tmp_path / "connection_config.json").read_text(encoding="utf-8"))
    assert on_disk["screening_api_mode"] == "authenticated"

    test = client.post("/api/auth-api/test", headers=headers,
                       json={"auth_api": saved.json()["auth_api"], "step": "case_result"}).json()
    assert test["ok"] is True
    assert [step["step"] for step in test["steps"]] == ["auth", "screening", "case_result"]
    assert "s3cret-pass" not in json.dumps(test) and "tok-123456789-" not in json.dumps(test)

    preview = client.post("/api/auth-api/preview", headers=headers,
                          json={"auth_api": saved.json()["auth_api"], "sample_value": "ACME LTD"}).json()
    assert preview["requests"]["screening_request"]["body"]["name"] == "ACME LTD"
    assert preview["requests"]["auth_request"]["body"]["Password"] == "[REDACTED]"

    server.calls.clear()
    sent = client.post("/api/aml/send-request", headers=headers, json={"body": {"name": "JANE DOE"}})
    assert sent.status_code == 200, sent.text
    assert sent.json()["auth_flow"]["case_id"] == "C-77"
    assert json.loads(next(c for c in server.calls if c["url"].startswith("http://aml.test/screen"))["body"])["name"] == "JANE DOE"

    # Saving the matcher settings from the engine tab keeps the authenticated API.
    client.post("/api/config", headers=headers, json={"alternative_screening_url": "http://m.test/match",
                                                      "alternative_screening_method": "POST",
                                                      "alternative_screening_body_template": {"name": "{name}"}})
    assert client.get("/api/auth-api").json()["screening_api_mode"] == "authenticated"


def test_authenticated_mode_requires_full_urls(tmp_path, monkeypatch):
    client, headers = make_app(tmp_path, monkeypatch, FakeServer())
    config = make_config(auth_request={"url": "aml.test/token"})
    response = client.post("/api/auth-api", headers=headers,
                           json={"screening_api_mode": "authenticated", "auth_api": config})
    assert response.status_code == 422
    assert "authentication" in response.json()["detail"]


# ── Screen a customer: the score typed on the page is the one sent ──

class MatcherServer:
    def __init__(self):
        self.bodies = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.bodies.append(json.loads(request.content or b"{}"))
        return httpx.Response(200, json={"matches": []})


def test_customer_screening_sends_the_score_and_fields_typed_on_the_page(tmp_path, monkeypatch):
    server = MatcherServer()
    client, headers = make_app(tmp_path, monkeypatch, server)
    client.post("/api/config", headers=headers, json={
        "alternative_screening_url": "http://m.test/match", "alternative_screening_method": "POST",
        "alternative_screening_body_template": {"name": "{name}", "minimumNameScore": "50", "country": ""}})

    response = client.post("/api/aml/send-request", headers=headers,
                           json={"body": {"name": "JOHN SMITH", "minimumNameScore": 92, "country": "Jordan"}})
    assert response.status_code == 200, response.text
    assert server.bodies[-1] == {"name": "JOHN SMITH", "minimumNameScore": "92", "country": "Jordan"}

    # Blank score: the global Message rules score is used, not the template's fixed 50.
    client.post("/api/aml/send-request", headers=headers, json={"body": {"name": "A", "minimumNameScore": ""}})
    assert server.bodies[-1]["minimumNameScore"] == str(client.get("/api/config").json()["default_minimum_score"])

    bad = client.post("/api/aml/send-request", headers=headers, json={"body": {"name": "A", "minimumNameScore": 150}})
    assert bad.status_code == 422


def test_customer_screening_passes_the_score_to_the_auth_api(tmp_path, monkeypatch):
    server = FakeServer()
    client, headers = make_app(tmp_path, monkeypatch, server)
    client.post("/api/auth-api", headers=headers,
                json={"screening_api_mode": "authenticated", "auth_api": make_config(case_result_request={"enabled": False})})
    response = client.post("/api/aml/send-request", headers=headers,
                           json={"body": {"name": "JANE DOE", "minimumNameScore": "77"}})
    assert response.status_code == 200, response.text
    screen = next(c for c in server.calls if c["url"].startswith("http://aml.test/screen"))
    assert json.loads(screen["body"])["minimumNameScore"] == 77


# ── Server addresses are configuration, not code ──

def test_request_paths_are_joined_to_the_configured_server_address():
    from backend.auth_api import MissingServerAddress, join_url, matcher_url
    assert join_url("http://api-host/", "/BANKBI_API.Setup/Token") == "http://api-host/BANKBI_API.Setup/Token"
    assert join_url("http://api-host", "BANKBI_API.Setup/Token") == "http://api-host/BANKBI_API.Setup/Token"
    assert join_url("http://api-host", "https://other/x") == "https://other/x"   # a full URL still works
    assert matcher_url({"alternative_base_url": "http://m:5001", "alternative_screening_url": "/match"}) == "http://m:5001/match"
    with pytest.raises(MissingServerAddress):
        join_url("", "/api/screen")


def test_auth_api_uses_one_server_address_for_all_three_requests():
    server = FakeServer()
    gateway = gateway_for(server)
    config = make_config(auth_request={"url": "/token"}, screening_request={"url": "/screen?ref={request_id}"},
                         case_result_request={"url": "/case?CASEID={case_id}"})
    config["base_url"] = "http://aml.test"
    asyncio.run(gateway.screen(config, {"value": "JOHN"}))
    assert [call["url"].split("?")[0] for call in server.calls] == [
        "http://aml.test/token", "http://aml.test/screen", "http://aml.test/case"]


def test_matcher_address_and_path_are_saved_separately(tmp_path, monkeypatch):
    server = MatcherServer()
    client, headers = make_app(tmp_path, monkeypatch, server)
    missing = client.post("/api/config", headers=headers, json={"alternative_screening_url": "/match"})
    assert missing.status_code == 422
    saved = client.post("/api/config", headers=headers, json={
        "alternative_base_url": "http://matcher.test:5001/", "alternative_screening_url": "match",
        "alternative_screening_method": "POST", "alternative_screening_body_template": {"name": "{name}"}})
    assert saved.status_code == 200, saved.text
    assert saved.json()["alternative_base_url"] == "http://matcher.test:5001"
    assert saved.json()["alternative_screening_url"] == "/match"
    client.post("/api/aml/send-request", headers=headers, json={"body": {"name": "A"}})
    assert server.bodies, "the matcher was called"
