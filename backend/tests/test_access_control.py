"""Sign-in, roles and per-user permissions."""
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app
from backend.permissions import ALL_PERMISSIONS, ADMIN, requirement_for
from backend.session_manager import InMemorySessionStore
from backend.user_store import MemoryUserStore


class NullDatabase:
    def close(self):
        pass

    def connection_status(self):
        return {"connected": False, "error": "test"}

    def list_risk_countries(self, **kwargs):
        return []

    def delete_risk_country(self, country_id):
        return None

    def list_bic_directory(self, **kwargs):
        return {"items": [], "total": 0, "kpis": {}, "top_countries": []}


def make_client():
    settings = Settings(aml_request_timeout=1, session_secret_key="test-secret", session_cookie_secure=False,
                        app_users_in_memory=True, app_admin_username="admin", app_admin_password="Admin@123")
    app = create_app(settings, sessions=InMemorySessionStore("s"), database=NullDatabase(),
                     users=MemoryUserStore(settings))
    return app, TestClient(app)


def csrf(client):
    return client.get("/api/auth/csrf").json()["csrf_token"]


def sign_in(client, username, password):
    token = csrf(client)
    response = client.post("/api/auth/login", headers={"X-CSRF-Token": token},
                           json={"username": username, "password": password})
    return response, token


def test_pages_redirect_to_login_and_apis_return_401_when_signed_out():
    _, client = make_client()
    page = client.get("/case-result", follow_redirects=False)
    assert page.status_code == 303
    assert page.headers["location"] == "/login?next=%2Fcase-result"
    assert client.get("/api/mt-messages").status_code == 401
    assert client.get("/api/users").status_code == 401
    assert client.get("/login").status_code == 200
    assert client.get("/static/css/auth.css").status_code == 200


def test_admin_has_every_permission_and_lands_on_control_center():
    _, client = make_client()
    response, _ = sign_in(client, "admin", "Admin@123")
    assert response.status_code == 200
    assert response.json()["landing_page"] == "/configuration"
    me = client.get("/api/me").json()
    assert me["is_admin"] and set(me["permissions"]) == set(ALL_PERMISSIONS)
    assert client.get("/users").status_code == 200
    assert client.get("/", follow_redirects=False).headers["location"] == "/configuration"


def test_standard_user_only_reaches_granted_pages():
    _, client = make_client()
    _, token = sign_in(client, "admin", "Admin@123")
    created = client.post("/api/users", headers={"X-CSRF-Token": token}, json={
        "username": "analyst1", "password": "Passw0rd!", "display_name": "Ana Lyst",
        "role": "user", "permissions": ["bic.view", "reports.view"]})
    assert created.status_code == 200, created.text
    assert created.json()["user"]["permissions"] == ["bic.view", "reports.view", "format.mt", "format.mx"]   # no format chosen: both

    user_client = TestClient(client.app)
    response, _ = sign_in(user_client, "analyst1", "Passw0rd!")
    assert response.json()["landing_page"] == "/bic-directory"
    assert user_client.get("/bic-directory").status_code == 200
    assert user_client.get("/api/bic-directory").status_code == 200
    assert user_client.get("/api/users").status_code == 403
    assert user_client.get("/api/mt-messages").status_code == 403
    denied = user_client.get("/case-result", follow_redirects=False)
    assert denied.status_code == 303 and denied.headers["location"] == "/?denied=%2Fcase-result"
    assert user_client.get("/", follow_redirects=False).headers["location"] == "/bic-directory"
    assert user_client.get("/users", follow_redirects=False).status_code == 303


def test_permission_changes_apply_to_existing_sessions():
    app, client = make_client()
    _, token = sign_in(client, "admin", "Admin@123")
    user = client.post("/api/users", headers={"X-CSRF-Token": token}, json={
        "username": "ops", "password": "Passw0rd!", "permissions": ["bic.view"]}).json()["user"]
    user_client = TestClient(app)
    sign_in(user_client, "ops", "Passw0rd!")
    assert user_client.get("/api/risk-countries").status_code == 403

    patched = client.patch(f"/api/users/{user['user_id']}", headers={"X-CSRF-Token": token},
                           json={"permissions": ["risk.manage"]})
    assert patched.status_code == 200
    # risk.manage implies risk.view
    assert patched.json()["user"]["permissions"] == ["risk.view", "risk.manage", "format.mt", "format.mx"]
    assert user_client.get("/api/risk-countries").status_code == 200
    assert user_client.get("/api/bic-directory").status_code == 403

    client.patch(f"/api/users/{user['user_id']}", headers={"X-CSRF-Token": token}, json={"is_active": False})
    assert user_client.get("/api/me").status_code == 401
    response, _ = sign_in(TestClient(app), "ops", "Passw0rd!")
    assert response.status_code == 401


def test_user_without_permissions_is_sent_to_no_access_page():
    app, client = make_client()
    _, token = sign_in(client, "admin", "Admin@123")
    client.post("/api/users", headers={"X-CSRF-Token": token}, json={
        "username": "idle", "password": "Passw0rd!", "permissions": []})
    user_client = TestClient(app)
    response, _ = sign_in(user_client, "idle", "Passw0rd!")
    assert response.status_code == 200 and response.json()["landing_page"] is None
    assert user_client.get("/", follow_redirects=False).headers["location"] == "/login?reason=no-access"


def test_promoting_to_admin_grants_everything_and_last_admin_is_protected():
    app, client = make_client()
    _, token = sign_in(client, "admin", "Admin@123")
    me = client.get("/api/me").json()
    user = client.post("/api/users", headers={"X-CSRF-Token": token}, json={
        "username": "boss", "password": "Passw0rd!", "permissions": []}).json()["user"]
    promoted = client.patch(f"/api/users/{user['user_id']}", headers={"X-CSRF-Token": token},
                            json={"role": "admin"}).json()["user"]
    assert promoted["role"] == "admin" and set(promoted["permissions"]) == set(ALL_PERMISSIONS)
    own = client.patch(f"/api/users/{me['user_id']}", headers={"X-CSRF-Token": token}, json={"role": "user"})
    assert own.status_code == 400


def test_change_own_password_signs_out():
    app, client = make_client()
    _, token = sign_in(client, "admin", "Admin@123")
    client.post("/api/users", headers={"X-CSRF-Token": token}, json={
        "username": "pwuser", "password": "Passw0rd!", "permissions": ["bic.view"]})
    user_client = TestClient(app)
    _, utoken = sign_in(user_client, "pwuser", "Passw0rd!")
    bad = user_client.post("/api/users/me/password", headers={"X-CSRF-Token": utoken},
                           json={"current_password": "wrong", "new_password": "NewPassw0rd"})
    assert bad.status_code == 400
    ok = user_client.post("/api/users/me/password", headers={"X-CSRF-Token": utoken},
                          json={"current_password": "Passw0rd!", "new_password": "NewPassw0rd"})
    assert ok.status_code == 200
    assert user_client.get("/api/me").status_code == 401
    assert sign_in(TestClient(app), "pwuser", "NewPassw0rd")[0].status_code == 200


def test_every_route_has_an_explicit_access_rule():
    app, _ = make_client()
    admin_only_by_design = {"/users", "/api/permissions", "/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc",
                            "/api/auth-api", "/api/auth-api/test", "/api/auth-api/preview"}
    for route in app.routes:
        path = getattr(route, "path", "")
        if path == "/static" or path in admin_only_by_design or path.startswith("/api/users"):
            continue
        for method in (getattr(route, "methods", None) or {"GET"}) - {"HEAD"}:
            sample = path.replace("{", "").replace("}", "")
            assert requirement_for(method, sample) != ADMIN, f"{method} {path} has no access rule"


def test_configuration_report_is_only_for_technical_users():
    app, client = make_client()
    _, token = sign_in(client, "admin", "Admin@123")
    assert "configuration" in {r["id"] for r in client.get("/api/reports").json()["reports"]}
    client.post("/api/users", headers={"X-CSRF-Token": token}, json={
        "username": "compliance1", "password": "Passw0rd!", "permissions": ["reports.view"]})
    user = TestClient(app)
    sign_in(user, "compliance1", "Passw0rd!")
    ids = {r["id"] for r in user.get("/api/reports").json()["reports"]}
    assert "configuration" not in ids and {"activity", "duplicates"} <= ids
    assert user.get("/api/reports/configuration").status_code == 403


# ── Inactivity timeout ────────────────────────────────────────────────────────
import dataclasses
import json
import time as _time


def make_idle_client(idle_seconds=300):
    app, client = make_client()
    app.state.settings  # noqa: B018 - created by make_client
    settings = dataclasses.replace(app.state.settings, session_idle_timeout_seconds=idle_seconds,
                                   session_idle_warning_seconds=60)
    app2 = create_app(settings, sessions=InMemorySessionStore("s"), database=NullDatabase(),
                      users=MemoryUserStore(settings))
    return app2, TestClient(app2)


def age_sessions(app, seconds):
    for session in app.state.sessions._sessions.values():
        session.last_activity -= seconds


def test_idle_session_is_signed_out_with_reason():
    app, client = make_idle_client(300)
    sign_in(client, "admin", "Admin@123")
    me = client.get("/api/me").json()
    assert me["idle_timeout_seconds"] == 300 and me["idle_warning_seconds"] == 60
    age_sessions(app, 301)
    response = client.get("/api/me")
    assert response.status_code == 401 and response.json()["reason"] == "idle"
    # the session is gone for good, even if activity resumes
    assert client.get("/api/me").status_code == 401
    page = client.get("/case-result", follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"].startswith("/login?next=")


def test_idle_page_request_redirects_with_idle_reason():
    app, client = make_idle_client(300)
    sign_in(client, "admin", "Admin@123")
    age_sessions(app, 400)
    page = client.get("/case-result", follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"].endswith("&reason=idle")


def test_activity_and_ping_keep_the_session_alive():
    app, client = make_idle_client(300)
    sign_in(client, "admin", "Admin@123")
    for _ in range(3):
        age_sessions(app, 250)            # almost idle…
        assert client.get("/api/auth/ping").status_code == 200   # …activity resets the timer
    assert client.get("/api/me").status_code == 200


def test_idle_timeout_config_parsing(tmp_path):
    from backend.config import Settings
    def load(session):
        path = tmp_path / "cfg.json"
        path.write_text(json.dumps({"session": session}), encoding="utf-8")
        return Settings.from_env(path)
    s = load({"idle_timeout_minutes": 10, "idle_warning_seconds": 90})
    assert (s.session_idle_timeout_seconds, s.session_idle_warning_seconds) == (600, 90)
    assert load({}).session_idle_timeout_seconds == 900              # default 15 minutes
    assert load({"idle_timeout_minutes": 0}).session_idle_timeout_seconds == 0   # disabled
    assert load({"idle_timeout_minutes": 0.5}).session_idle_timeout_seconds == 120  # minimum 2 minutes
    assert load({"idle_timeout_minutes": "bad"}).session_idle_timeout_seconds == 900
    assert load({"idle_timeout_minutes": 3, "idle_warning_seconds": 600}).session_idle_warning_seconds == 90


def test_only_admins_can_choose_the_screening_api_method():
    _, client = make_client()
    _, token = sign_in(client, "admin", "Admin@123")
    assert client.get("/api/auth-api").status_code == 200
    created = client.post("/api/users", headers={"X-CSRF-Token": token}, json={
        "username": "config1", "password": "Passw0rd!", "display_name": "Config User",
        "role": "user", "permissions": ["settings.manage", "screening.run"]})
    assert created.status_code == 200, created.text

    user_client = TestClient(client.app)
    _, user_token = sign_in(user_client, "config1", "Passw0rd!")
    headers = {"X-CSRF-Token": user_token}
    # Even with Control Center access, a standard user cannot read or change the API method.
    assert user_client.get("/api/auth-api").status_code == 403
    assert user_client.post("/api/auth-api", headers=headers,
                            json={"screening_api_mode": "authenticated", "auth_api": {}}).status_code == 403
    assert user_client.post("/api/auth-api/test", headers=headers, json={"auth_api": {}}).status_code == 403
    # The screening pages' configuration no longer carries the Auth API settings.
    config = user_client.get("/api/config").json()
    assert "auth_api" not in config and config["screening_api_mode"] in {"alternative", "authenticated"}


def test_deleting_a_risk_country_needs_edit_rights():
    app, client = make_client()
    _, token = sign_in(client, "admin", "Admin@123")
    client.post("/api/users", headers={"X-CSRF-Token": token}, json={
        "username": "viewer2", "password": "Passw0rd!", "permissions": ["risk.view"]})
    viewer = TestClient(app)
    _, viewer_token = sign_in(viewer, "viewer2", "Passw0rd!")
    assert viewer.delete("/api/risk-countries/1", headers={"X-CSRF-Token": viewer_token}).status_code == 403
    # an administrator passes the permission check (no database in this test: 503, not 403)
    assert client.delete("/api/risk-countries/1", headers={"X-CSRF-Token": token}).status_code in (404, 503)


def test_case_result_filters_are_listed_and_bad_values_are_refused():
    _, client = make_client()
    sign_in(client, "admin", "Admin@123")
    catalog = client.get("/api/screening-results/filters")
    assert catalog.status_code == 200
    assert {"matched_name", "sender_bic", "receiver_bic"} <= {field["id"] for field in catalog.json()["fields"]}
    bad = client.get("/api/screening-results?score_min=150")
    assert bad.status_code == 422 and "0 to 100" in bad.json()["detail"]
    prefs = client.put("/api/me/preferences/case-filters", headers={"X-CSRF-Token": client.get("/api/auth/csrf").json()["csrf_token"]},
                       json={"fields": ["watchlist", "nonsense"], "custom": True})
    from backend.case_filters import DEFAULT_FIELDS
    assert prefs.status_code == 200 and prefs.json()["value"]["fields"] == [*DEFAULT_FIELDS, "watchlist"]


def test_case_list_needs_case_rights_and_checks_its_sort():
    app, client = make_client()
    _, token = sign_in(client, "admin", "Admin@123")
    assert client.get("/api/cases?sort=bogus").status_code == 422
    client.post("/api/users", headers={"X-CSRF-Token": token}, json={
        "username": "bicuser", "password": "Passw0rd!", "permissions": ["bic.view"]})
    other = TestClient(app)
    sign_in(other, "bicuser", "Passw0rd!")
    assert other.get("/api/cases").status_code == 403


def test_message_formats_limit_screening_and_cases():
    from backend.permissions import clean_permissions, message_family, message_formats
    assert message_formats("user", ["cases.view", "format.mt"]) == {"MT"}
    assert message_formats("user", ["cases.view"]) == {"MT", "MX"}          # none chosen (older accounts): both
    assert message_formats("admin", []) == {"MT", "MX"}
    assert "format.mx" not in clean_permissions(["format.mt"])
    assert message_family("pacs.008.001.08") == "MX" and message_family("MT103") == "MT"

    app, client = make_client()
    _, token = sign_in(client, "admin", "Admin@123")
    client.post("/api/users", headers={"X-CSRF-Token": token}, json={
        "username": "mtonly", "password": "Passw0rd!", "permissions": ["screening.run", "cases.view", "format.mt"]})
    user = TestClient(app)
    _, user_token = sign_in(user, "mtonly", "Passw0rd!")
    mx = "<Document xmlns='urn:iso:std:iso:20022:tech:xsd:pacs.008.001.08'><FIToFICstmrCdtTrf/></Document>"
    refused = user.post("/api/messages/preview", headers={"X-CSRF-Token": user_token}, json={"raw_message": mx})
    assert refused.status_code == 403 and "only work with MT" in refused.json()["detail"]
    assert user.get("/api/cases?message_family=MX").status_code == 403
    catalog = user.get("/api/screening-results/filters").json()
    assert catalog["formats"] == ["MT"] and all(field["id"] != "message_family" for field in catalog["fields"])


def test_administrators_can_be_limited_to_one_message_format():
    from backend.permissions import ALL_PERMISSIONS, effective_permissions, message_formats
    assert effective_permissions("admin", None) == list(ALL_PERMISSIONS)                # default: everything
    mx_admin = effective_permissions("admin", ["format.mx"])
    assert "format.mt" not in mx_admin and "settings.manage" in mx_admin and "cases.decide" in mx_admin
    assert message_formats("admin", ["format.mx"]) == {"MX"}

    app, client = make_client()
    _, token = sign_in(client, "admin", "Admin@123")
    created = client.post("/api/users", headers={"X-CSRF-Token": token}, json={
        "username": "mxadmin", "password": "Passw0rd!", "role": "admin", "permissions": ["format.mx"]})
    assert created.status_code in (200, 201), created.text
    assert "format.mt" not in created.json()["user"]["permissions"]
    other = TestClient(app)
    _, other_token = sign_in(other, "mxadmin", "Passw0rd!")
    mt = "{1:F01BANKDEFFAXXX0000000000}{2:I103BANKJOAXXXXXN}{4:\n:20:REF1\n:59:/1\nJOHN\n-}"
    refused = other.post("/api/messages/preview", headers={"X-CSRF-Token": other_token}, json={"raw_message": mt})
    assert refused.status_code == 403 and "only work with MX" in refused.json()["detail"]
    assert other.get("/api/users").status_code == 200                                  # still an administrator


def test_access_areas_and_presets_cover_every_permission():
    from backend.permissions import ACCESS_AREAS, ALL_PERMISSIONS, FORMAT_PERMISSIONS, PERMISSION_PRESETS, clean_permissions
    in_areas = {p for area in ACCESS_AREAS for _, _, perms in area["levels"] for p in perms}
    assert in_areas == set(ALL_PERMISSIONS) - set(FORMAT_PERMISSIONS.values())      # every permission has a place
    for area in ACCESS_AREAS:
        assert area["levels"][0][2] == []                                          # each area starts at "No access"
        sets = [set(perms) for _, _, perms in area["levels"]]
        assert all(a <= b for a, b in zip(sets, sets[1:]))                         # levels only add rights
    for preset in PERMISSION_PRESETS:
        assert clean_permissions(preset["permissions"]) == [p for p in ALL_PERMISSIONS if p in preset["permissions"]]
    _, client = make_client()
    sign_in(client, "admin", "Admin@123")
    catalog = client.get("/api/permissions").json()
    assert catalog["areas"] and catalog["presets"] and catalog["requires"]["cases.decide"] == "cases.view"
