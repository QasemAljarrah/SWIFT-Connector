import time
import json
import tempfile
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app
from backend.session_manager import InMemorySessionStore
from backend.aml_client import AMLClient, AMLClientError
from backend.mt_config_store import load_mt_config, save_mt_config
from backend.user_store import MemoryUserStore


@pytest.fixture(autouse=True)
def isolated_mt_settings(monkeypatch, tmp_path):
    """Keep tests independent of the real config/mt_configuration.json file."""
    import backend.main as main_module
    from backend.mt_config_store import DEFAULT_MT_CONFIG
    from backend.schemas import MTConfigurationUpdate
    monkeypatch.setattr(main_module, "load_mt_config", lambda path: MTConfigurationUpdate.model_validate(DEFAULT_MT_CONFIG).model_dump())
    monkeypatch.setattr(main_module, "save_mt_config_file", lambda path, config: None)
    config_path = tmp_path / "integration_config.json"
    # The matcher address is configuration, not code: tests set one explicitly.
    config_path.write_text(json.dumps({"alternative_screening_url": "http://192.168.30.13:5001/match",
                                       "alternative_screening_method": "POST"}), encoding="utf-8")
    monkeypatch.setattr(main_module, "INTEGRATION_CONFIG_PATH", config_path)


def make_settings(**overrides):
    """Settings that keep every user in memory, so tests need no database."""
    values = dict(aml_request_timeout=1, session_secret_key="test-secret",
                  session_cookie_secure=False, app_users_in_memory=True,
                  app_admin_username="app_user", app_admin_password="App@12345")
    values.update(overrides)
    return Settings(**values)


class MockAML:
    def __init__(self, outcome="success"):
        self.outcome = outcome
        self.auth_calls = 0
        self.used_token = None
        self.last_request = None
        self.requests = []
        self.unauthenticated_requests = []
    async def authenticate(self, url, method, body, token_response_path, request_id="-"):
        from backend.aml_client import AMLClientError, AuthResult
        self.auth_calls += 1
        if self.outcome == "timeout": raise AMLClientError("AML authentication timed out")
        if body.get("Username") != "test_user" or body.get("Password") != "test_password": raise AMLClientError("Invalid credentials", 401)
        return AuthResult("mock-bearer-token", 120)
    async def request_with_token(self, url, method, body, access_token, request_id="-"):
        from backend.aml_client import AMLClientError
        self.used_token = access_token
        self.last_request = (url, method, body)
        self.requests.append(self.last_request)
        if self.outcome == "expired": raise AMLClientError("expired", 401)
        return 200, {"summary":{"response_type":"json", "fields":["status"]}, "headers":{"content-type":"application/json"}, "body":{"status":"ok"}}
    async def request_without_token(self, url, method, body, request_id="-"):
        self.unauthenticated_requests.append((url, method, body))
        return 200, {"summary":{"response_type":"json", "fields":["status"]}, "headers":{"content-type":"application/json"}, "body":{"status":"ok"}}
    async def close(self): pass


def setup(outcome="success", sessions=None):
    settings = make_settings()
    aml = MockAML(outcome)
    users = MemoryUserStore(settings)
    client = TestClient(create_app(settings, aml, sessions or InMemorySessionStore(), users=users))
    csrf = client.get("/api/auth/csrf").json()["csrf_token"]
    configure(client, csrf)
    return client, aml, csrf


def configure(client, csrf, username="test_user", password="test_password", api_mode="primary"):
    # Integration credentials and upstream targets are admin-only settings.
    if not client.get("/api/auth/status").json().get("authenticated"):
        signed_in = client.post("/api/auth/login", headers={"X-CSRF-Token": csrf},
                                json={"username": "app_user", "password": "App@12345"})
        assert signed_in.status_code == 200
    return client.post("/api/config", headers={"X-CSRF-Token":csrf}, json={
        "base_url":"http://aml.test", "auth_path":"/token", "auth_method":"POST",
        "username_field":"Username", "password_field":"Password", "username":username,
        "password":password, "token_response_path":"result.token",
        "screening_path":"/screen", "screening_method":"POST",
        "case_result_path":"/GetScreeningResult?CASEID={case_id}", "case_result_method":"GET",
        "screening_api_mode":api_mode
    })


def sign_in(client):
    """Sign in as the bootstrap administrator; every API now requires a session."""
    csrf = client.get("/api/auth/csrf").json()["csrf_token"]
    response = client.post("/api/auth/login", headers={"X-CSRF-Token": csrf},
                           json={"username": "app_user", "password": "App@12345"})
    assert response.status_code == 200
    return csrf


def login(client, csrf):
    """Sign in as the bootstrap application administrator."""
    signed_in = client.post("/api/auth/login", headers={"X-CSRF-Token":csrf},
                            json={"username":"app_user", "password":"App@12345"})
    assert signed_in.status_code == 200
    return signed_in


def test_authenticated_api_request_uses_session_token():
    client, aml, csrf = setup()
    login(client, csrf)
    response = client.post("/api/aml/send-request", headers={"X-CSRF-Token":csrf}, json={"body":{"name":"qasem solimani"}})
    assert response.status_code == 200
    assert response.json()["status_code"] == 200
    assert response.json()["body"] == {"status":"ok"}
    assert aml.used_token is None
    assert aml.unauthenticated_requests[0][0] == "http://192.168.30.13:5001/match"


def test_matcher_connection_check_uses_configured_url_without_upstream_auth():
    client, aml, csrf = setup()
    response = client.post("/api/aml/test-connection", headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200
    assert response.json()["connected"] is True
    assert len(aml.unauthenticated_requests) == 1
    url, method, body = aml.unauthenticated_requests[0]
    assert url == "http://192.168.30.13:5001/match"
    assert method == "POST" and body["name"] == "CONNECTIVITY TEST"
    assert aml.requests == []


def test_matcher_connection_check_and_config_load_without_connector_login():
    aml = MockAML()
    app = create_app(make_settings(), aml, InMemorySessionStore(), MockDatabase())
    client = TestClient(app)
    csrf = sign_in(client)
    config = client.get("/api/config")
    assert config.status_code == 200
    assert config.json()["alternative_screening_url"] == "http://192.168.30.13:5001/match"
    response = client.post("/api/aml/test-connection", headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200
    assert response.json()["connected"] is True
    assert aml.requests == []
    assert aml.unauthenticated_requests[0][2]["name"] == "CONNECTIVITY TEST"


def test_screening_page_configuration_is_available_without_connector_login():
    client = TestClient(create_app(make_settings(), MockAML(), InMemorySessionStore(), MockDatabase()))
    sign_in(client)
    response = client.get("/api/mt-config")
    assert response.status_code == 200
    assert "message_types" in response.json()
    csrf = client.get("/api/auth/csrf").json()["csrf_token"]
    bic_response = client.post("/api/mt-bic-detect", headers={"X-CSRF-Token": csrf},
                               json={"raw_message": "{1:F01BANKBEBBAXXX0000000000}{2:O103"})
    assert bic_response.status_code == 200


def test_matcher_connection_settings_can_be_saved_without_login():
    client = TestClient(create_app(make_settings(), MockAML(), InMemorySessionStore(), MockDatabase()))
    csrf = sign_in(client)
    response = client.post("/api/config", headers={"X-CSRF-Token": csrf}, json={
        "alternative_screening_url": "http://192.168.30.13:5001/match",
        "alternative_screening_method": "POST",
        "alternative_screening_body_template": {"name": "{name}"},
    })
    assert response.status_code == 200
    assert response.json()["alternative_screening_url"] == "http://192.168.30.13:5001/match"


def test_customer_screening_uses_matcher_without_connector_login():
    aml = MockAML()
    client = TestClient(create_app(make_settings(), aml, InMemorySessionStore(), MockDatabase()))
    csrf = sign_in(client)
    response = client.post("/api/aml/send-request", headers={"X-CSRF-Token": csrf},
                           json={"body": {"name": "TEST CUSTOMER"}})
    assert response.status_code == 200
    assert response.json()["success"] is True
    assert aml.requests == []
    assert aml.unauthenticated_requests[0][2]["name"] == "TEST CUSTOMER"


def test_missing_session():
    client, _, csrf = setup()
    client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
    response = client.post("/api/aml/send-request", headers={"X-CSRF-Token":csrf}, json={"body":{}})
    assert response.status_code == 401


def test_database_history_routes_work_without_connector_login_and_show_masked_connection():
    settings = make_settings()
    database = MockDatabase()
    client = TestClient(create_app(settings, MockAML(), InMemorySessionStore(), database))
    csrf = client.get("/api/auth/csrf").json()["csrf_token"]
    configure(client, csrf)
    status = client.get("/api/database/status")
    assert status.status_code == 200
    assert status.json()["connected"] is True
    assert "swift_app:***@localhost:5432/swift_screening" in status.json()["connection_string"]
    assert "test-secret" not in status.text
    records = client.get("/api/mt-messages?limit=20&offset=0")
    assert records.status_code == 200
    assert records.json() == {"items": [], "total": 0, "limit": 20, "offset": 0}
    assert client.get("/api/mt-messages/1").status_code == 404


def test_logout_invalidates_session():
    client, _, csrf = setup()
    login(client, csrf)
    assert client.post("/api/auth/logout", headers={"X-CSRF-Token":csrf}).json()["logged_out"]
    assert not client.get("/api/auth/status").json()["authenticated"]


def test_csrf_is_required():
    client, _, _ = setup()
    assert client.post("/api/auth/logout").status_code == 403


def test_session_store_rejects_expired_session():
    sessions = InMemorySessionStore("test-secret")
    sid = sessions.create("test_user", "secret-token", time.time() - 1)
    assert sessions.get(sid) is None


def test_mt_settings_are_saved_and_restored_from_json(tmp_path):
    path = tmp_path / "mt_configuration.json"
    selected = {"types": {"MT103": {"enabled": True, "fields": ["50a:name", "59a:name"]},
                          "MT700": {"enabled": True, "fields": ["50:name", "59:name", "45A:full"]}}}
    save_mt_config(path, selected)
    loaded = load_mt_config(path)
    assert loaded["minimum_score"] == 85
    assert {mt: {"enabled": v["enabled"], "fields": v["fields"]} for mt, v in loaded["types"].items()} == selected["types"]


def test_legacy_flat_mt_settings_are_migrated_per_type(tmp_path):
    path = tmp_path / "mt_configuration.json"
    path.write_text(json.dumps({"message_types": ["MT103", "MT202"],
                                "selected_fields": ["ordering_customer_name", "beneficiary_institution_name"]}))
    config = load_mt_config(path)
    assert config["types"]["MT103"]["fields"] == ["50a:name"]
    assert config["types"]["MT202"]["fields"] == ["58a:name"]


def test_mt_catalog_covers_all_categories_with_type_specific_fields():
    from backend.mt_catalog import message_catalog
    catalog = message_catalog()
    assert {entry["category"] for entry in catalog.values()} >= set(range(1, 10))
    assert {"MT103", "MT202COV", "MT300", "MT400", "MT540", "MT600", "MT700", "MT760", "MT800", "MT940", "MT199", "MT799"} <= set(catalog)
    mt700_tags = [field["tag"] for field in catalog["MT700"]["fields"]]
    assert "45A" in mt700_tags and "50" in mt700_tags
    assert "45A" not in [field["tag"] for field in catalog["MT103"]["fields"]]


def test_mt_config_rejects_fields_not_belonging_to_the_message_type():
    client, _, csrf = setup()
    login(client, csrf)
    response = client.post("/api/mt-config", headers={"X-CSRF-Token": csrf},
                           json={"types": {"MT103": {"enabled": True, "fields": ["45A:full"]}}})
    assert response.status_code == 422


def test_mt_config_is_saved_to_database_store():
    class SettingsDB(MockDatabase):
        def __init__(self):
            super().__init__()
            self.saved = None
        def load_mt_settings(self):
            return self.saved
        def save_mt_settings(self, config):
            self.saved = config
            return {"message_types": len(config["types"]), "fields": 0}
    db = SettingsDB()
    settings = make_settings()
    client = TestClient(create_app(settings, MockAML(), InMemorySessionStore(), db))
    client.app.state.mt_config_path = Path(tempfile.mkdtemp()) / "mt.json"
    csrf = client.get("/api/auth/csrf").json()["csrf_token"]
    login(client, csrf)
    payload = {"types": {"MT760": {"enabled": True, "fields": ["59a:name", "77U:full"],
                                     "detect_bic": True, "detect_country": True},
                         "MT940": {"enabled": False, "fields": ["86:full"]}}}
    saved = client.post("/api/mt-config", headers={"X-CSRF-Token": csrf}, json=payload)
    assert saved.status_code == 200
    assert saved.json()["storage"] == "database"
    assert saved.json()["message_types"] == ["MT760"]
    assert db.saved["types"]["MT760"]["fields"] == ["59a:name", "77U:full"]
    assert db.saved["types"]["MT760"]["detect_bic"] is True
    assert db.saved["types"]["MT760"]["detect_country"] is True
    assert db.saved["minimum_score"] == 85
    loaded = client.get("/api/mt-config").json()
    assert loaded["storage"] == "database" and loaded["types"]["MT940"]["enabled"] is False
    assert loaded["types"]["MT760"]["detect_bic"] is True
    assert loaded["types"]["MT760"]["detect_country"] is True
    assert client.get("/api/mt-catalog").status_code == 200


class MockDatabase:
    def __init__(self):
        self.started = []
        self.finished = []
        self.records = {}
        self.batches = []

    def start_screening(self, raw_message, parsed_fields, message_type):
        message_id = len(self.started) + 1
        self.started.append((raw_message, parsed_fields, message_type))
        return {"message_id": message_id, "message_hash": f"hash-{message_id}", "duplicate_message": False}

    def finish_screening(self, message_id, message_hash, response_status, response,
                         screening_fields, parsed_fields, error_description=None, request_body=None, screening_profile=None,
                         duplicate_check=None):
        result = {"message_id": message_id, "result_id": len(self.finished) + 1,
                  "screening_reference": f"reference-{len(self.finished) + 1}",
                  "screening_status": "ERROR" if error_description else "CLEAR", "screening_profile": screening_profile,
                  "total_detections": 0}
        self.finished.append((message_id, response_status, error_description))
        self.records[message_id] = {"message": {"message_id": message_id}, "screening_results": [result]}
        return result

    def get_message(self, message_id):
        return self.records.get(message_id)

    def connection_status(self):
        return {"connected": True, "connection_string": "postgresql+psycopg://swift_app:***@localhost:5432/swift_screening",
                "host": "localhost", "port": 5432, "database": "swift_screening", "user": "swift_app", "schema": "public"}

    def list_messages(self, limit=50, offset=0):
        return {"items": [], "total": 0, "limit": limit, "offset": offset}

    def finish_batch(self, message_id, status, request_count):
        self.batches.append((message_id, status, request_count))

    def close(self):
        pass


def test_mt_screening_persists_original_message_and_retrieves_result():
    settings = make_settings()
    aml = MockAML()
    database = MockDatabase()
    client = TestClient(create_app(settings, aml, InMemorySessionStore(), database))
    csrf = client.get("/api/auth/csrf").json()["csrf_token"]
    configure(client, csrf)
    login(client, csrf)
    raw_message = "{2:I103BANKBEBBXXXXN}\r\n:20:REF123\r\n:50K:/12345\r\nJOHN DOE\r\n-}"
    payload = {
        "raw_message": raw_message,
        "message_type": "MT103",
        "parsed_fields": [
            {"sequence": 1, "tag": "20", "option": None, "original_value": "REF123\r\n"},
            {"sequence": 2, "tag": "50", "option": "K", "original_value": "/12345\r\nJOHN DOE\r\n"},
        ],
        "screening_fields": [{"field_tag": "50K", "option": "K", "target": "name", "value": "JOHN DOE"}],
    }
    response = client.post("/api/aml/screen-mt", headers={"X-CSRF-Token": csrf}, json=payload)
    assert response.status_code == 200
    assert response.json()["persistence"]["screening_status"] == "CLEAR"
    assert database.started[0][0] == raw_message
    assert database.started[0][1][1]["option"] == "K"
    stored = client.get("/api/mt-messages/1")
    assert stored.status_code == 200
    assert stored.json()["screening_results"][0]["result_id"] == 1


def test_mt_bic_detect_endpoint_reports_found_missing_and_8_or_11_character_codes():
    class BicDatabase(MockDatabase):
        def lookup_bic(self, bic):
            if bic in {"DEUTDEFF", "DEUTDEFFXXX"}:
                return {"full_bic": "DEUTDEFFXXX", "bic8": "DEUTDEFF", "institution_name": "Deutsche Bank AG",
                        "country_name": "Germany", "iso_country": "DE", "city": "Frankfurt"}
            return None

    client = TestClient(create_app(make_settings(), MockAML(), InMemorySessionStore(), BicDatabase()))
    sid = client.app.state.sessions.create("test-admin", "", time.time() + 3600, "http://localhost")
    client.cookies.set(client.app.state.settings.session_cookie_name, sid)
    csrf = client.get("/api/auth/csrf").json()["csrf_token"]
    def detect(raw):
        return client.post("/api/mt-bic-detect", headers={"X-CSRF-Token": csrf}, json={"raw_message": raw})

    eleven = detect("{2:I103DEUTDEFFXXXN}")
    assert eleven.status_code == 200, eleven.text
    eleven_item = eleven.json()["items"][0]
    assert eleven_item["bic_code"] == "DEUTDEFFXXX" and eleven_item["found"] is True
    assert eleven_item["match_type"] == "exact"

    eight = detect("{2:I103DEUTDEFFN}")
    assert eight.status_code == 200, eight.text
    eight_item = eight.json()["items"][0]
    assert eight_item["bic_code"] == "DEUTDEFF" and eight_item["found"] is True
    assert eight_item["match_type"] == "bic8" and eight_item["full_bic"] == "DEUTDEFFXXX"

    missing = detect("{1:F01AAAAZZ00XXXX0000000000}{2:O103BANKDEFFXXXXN}")
    assert missing.status_code == 200, missing.text
    missing_item = missing.json()["items"][0]
    assert missing_item["bic_code"] == "AAAAZZ00XXX"
    assert missing_item["lookup_status"] == "not_found"


@pytest.mark.asyncio
async def test_alternative_api_request_omits_bearer_by_default():
    async def handler(request):
        assert request.url == "http://192.168.30.13:5001/match"
        assert "Authorization" not in request.headers
        assert json.loads(request.content)["name"] == "MT CUSTOMER"
        return httpx.Response(200, json={"status":"CLEAR"})
    aml = AMLClient(make_settings(), httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    status, details = await aml.request_without_token("http://192.168.30.13:5001/match", "POST", {"name":"MT CUSTOMER"})
    assert status == 200
    assert details["body"] == {"status":"CLEAR"}
    await aml.close()


def test_alternative_request_keeps_numeric_score_type():
    from backend.mt_screening import build_alternative_mt_aml_request
    body = build_alternative_mt_aml_request("JANE", {"name": "{name}", "minimumNameScore": 50}, 77)
    assert body == {"name": "JANE", "minimumNameScore": 77}
    body = build_alternative_mt_aml_request("JANE", None, 60)
    assert body["minimumNameScore"] == "60"


def test_minimum_score_must_be_between_0_and_100():
    client, _, csrf = setup()
    login(client, csrf)
    bad = client.post("/api/mt-config", headers={"X-CSRF-Token": csrf},
                      json={"minimum_score": 150, "types": {"MT103": {"enabled": True, "fields": ["50a:name"]}}})
    assert bad.status_code == 422


def test_screening_results_routes_search_and_detail():
    class ResultsDB(MockDatabase):
        def search_results(self, query="", status="", limit=25, offset=0, duplicates_only=False):
            self.last_search = (query, status, limit, offset)
            return {"items": [{"result_id": 7, "screening_status": "HIT"}], "total": 1, "totals": {"HIT": 1}, "limit": limit, "offset": offset}
        def get_result(self, result_id):
            return None if result_id != 7 else {"result": {"result_id": 7}, "message": None, "detections": [], "history": []}
    db = ResultsDB()
    client = TestClient(create_app(make_settings(), MockAML(), InMemorySessionStore(), db))
    csrf = client.get("/api/auth/csrf").json()["csrf_token"]
    configure(client, csrf)
    client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})
    login(client, csrf)
    found = client.get("/api/screening-results?q=CASE-1&status=HIT&limit=10")
    assert found.status_code == 200 and found.json()["totals"] == {"HIT": 1}
    assert db.last_search == ("CASE-1", "HIT", 10, 0)
    assert client.get("/api/screening-results?status=BOGUS").status_code == 422
    assert client.get("/api/screening-results/7").json()["result"]["result_id"] == 7
    assert client.get("/api/screening-results/8").status_code == 404
