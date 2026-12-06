"""Session and sign-in security: configurable inactivity sign-out, throttling, generic errors, headers."""
import pytest
from fastapi.testclient import TestClient

from backend.security_settings import SecuritySettings, SecuritySettingsError
from backend.tests.test_access_control import age_sessions, csrf, make_client, sign_in
from backend.user_store import PBKDF2_ITERATIONS, hash_password, needs_rehash, password_problem, verify_password


def test_default_is_30_minutes_and_values_are_checked(tmp_path):
    settings = SecuritySettings(None, 1800, 60, 3600)
    assert settings.values()["idle_timeout_minutes"] == 30 and settings.idle_seconds == 1800
    for bad, message in [({"idle_timeout_minutes": 2, "idle_warning_seconds": 60, "session_max_hours": 8}, "between 5 and 240"),
                         ({"idle_timeout_minutes": 30, "idle_warning_seconds": 60, "session_max_hours": 0}, "between 1 and 24"),
                         ({"idle_timeout_minutes": "x", "idle_warning_seconds": 60, "session_max_hours": 8}, "whole number"),
                         ({"idle_timeout_minutes": 5, "idle_warning_seconds": 200, "session_max_hours": 8}, "at most half")]:
        with pytest.raises(SecuritySettingsError, match=message):
            settings.save(bad, "admin", "now")
    path = tmp_path / "security.json"
    SecuritySettings(path, 1800, 60, 3600).save({"idle_timeout_minutes": 45, "idle_warning_seconds": 90,
                                                 "session_max_hours": 4}, "admin", "2026-12-02")
    reloaded = SecuritySettings(path, 1800, 60, 3600)
    assert (reloaded.idle_seconds, reloaded.warning_seconds, reloaded.session_seconds) == (2700, 90, 14400)
    path.write_text("{ broken", encoding="utf-8")
    assert SecuritySettings(path, 1800, 60, 3600).idle_seconds == 1800        # a damaged file keeps the defaults


def test_admin_changes_the_timeout_and_it_applies_at_once():
    app, client = make_client()
    sign_in(client, "admin", "Admin@123")
    assert client.get("/api/security-settings").json()["idle_timeout_minutes"] == 30
    saved = client.put("/api/security-settings", headers={"X-CSRF-Token": csrf(client)},
                       json={"idle_timeout_minutes": 10, "idle_warning_seconds": 60, "session_max_hours": 8})
    assert saved.status_code == 200 and saved.json()["updated_by"] == "admin"
    assert client.get("/api/me").json()["idle_timeout_seconds"] == 600
    age_sessions(app, 601)
    assert client.get("/api/me").json()["reason"] == "idle"
    bad = TestClient(app)
    sign_in(bad, "admin", "Admin@123")
    assert bad.put("/api/security-settings", headers={"X-CSRF-Token": csrf(bad)},
                   json={"idle_timeout_minutes": 0, "idle_warning_seconds": 60, "session_max_hours": 8}).status_code == 422


def test_only_administrators_see_or_change_security_settings():
    app, client = make_client()
    sign_in(client, "admin", "Admin@123")
    client.post("/api/users", headers={"X-CSRF-Token": csrf(client)},
                json={"username": "officer", "password": "Passw0rd!", "permissions": ["cases.view"]})
    officer = TestClient(app)
    sign_in(officer, "officer", "Passw0rd!")
    assert officer.get("/api/security-settings").status_code == 403
    assert officer.put("/api/security-settings", headers={"X-CSRF-Token": csrf(officer)},
                       json={"idle_timeout_minutes": 240, "idle_warning_seconds": 60, "session_max_hours": 24}).status_code == 403


def test_automatic_refreshes_do_not_keep_an_idle_session_alive():
    app, client = make_client()
    sign_in(client, "admin", "Admin@123")
    for _ in range(2):
        age_sessions(app, 700)
        assert client.get("/api/system/overview").status_code == 200   # background refresh: does not reset the timer
    age_sessions(app, 700)                                               # 2,100 s without real activity
    assert client.get("/api/system/overview").json().get("reason") == "idle"


def test_sign_in_errors_do_not_reveal_accounts_and_addresses_are_throttled():
    app, client = make_client()
    unknown = client.post("/api/auth/login", headers={"X-CSRF-Token": csrf(client)},
                          json={"username": "nobody", "password": "Wrong123"})
    wrong = client.post("/api/auth/login", headers={"X-CSRF-Token": csrf(client)},
                        json={"username": "admin", "password": "Wrong123"})
    assert unknown.status_code == wrong.status_code == 401 and unknown.json() == wrong.json()
    for _ in range(25):
        last = client.post("/api/auth/login", headers={"X-CSRF-Token": csrf(client)},
                           json={"username": f"user{_}", "password": "Wrong123"})
    assert last.status_code == 429 and "Too many failed sign-ins" in last.json()["detail"]


def test_password_reset_signs_the_user_out_everywhere_and_sign_in_gets_a_new_session():
    app, client = make_client()
    sign_in(client, "admin", "Admin@123")
    created = client.post("/api/users", headers={"X-CSRF-Token": csrf(client)},
                          json={"username": "lina", "password": "Passw0rd!", "permissions": ["cases.view"]}).json()["user"]
    lina = TestClient(app)
    sign_in(lina, "lina", "Passw0rd!")
    first = lina.cookies.get("swift_session")
    sign_in(lina, "lina", "Passw0rd!")
    assert lina.cookies.get("swift_session") != first and app.state.sessions.get(first) is None   # old one is gone
    client.patch(f"/api/users/{created['user_id']}", headers={"X-CSRF-Token": csrf(client)},
                 json={"password": "NewPassw0rd"})
    assert lina.get("/api/me").status_code == 401


def test_security_headers_on_every_response():
    _, client = make_client()
    page = client.get("/login")
    for name in ("Content-Security-Policy", "X-Frame-Options", "X-Content-Type-Options", "Referrer-Policy"):
        assert name in page.headers
    assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    assert "no-store" in page.headers["Cache-Control"]


@pytest.mark.parametrize("password, ok", [
    ("Passw0rd!", True), ("Admin@123", True), ("password1", False), ("PASSWORD1", False), ("Password", False),
    ("Pa1", False),
])
def test_password_rule(password, ok):
    assert (password_problem(password) is None) is ok


def test_old_hashes_are_upgraded():
    old = hash_password("Passw0rd!", iterations=240_000)
    assert needs_rehash(old) and verify_password("Passw0rd!", old)
    assert not needs_rehash(hash_password("Passw0rd!")) and PBKDF2_ITERATIONS >= 600_000


def test_one_session_per_user_newest_wins_and_the_old_browser_is_told_why():
    app, office = make_client()
    sign_in(office, "admin", "Admin@123")
    assert office.get("/api/me").status_code == 200
    laptop = TestClient(app)
    sign_in(laptop, "admin", "Admin@123")                 # the same user signs in somewhere else
    assert laptop.get("/api/me").status_code == 200
    replaced = office.get("/api/me")
    assert replaced.status_code == 401 and replaced.json()["reason"] == "replaced"
    page = office.get("/case-result", follow_redirects=False)
    assert page.status_code == 303 and page.headers["location"].endswith("&reason=replaced")
    sessions = laptop.get("/api/users/sessions").json()["sessions"]
    assert len([s for s in sessions if s["user_id"] is not None]) == 1   # exactly one session left
    events = [e["event_type"] for e in laptop.get("/api/users/events").json()["events"]]
    assert "SESSION_REPLACED" in events


def test_administrator_can_sign_a_user_out():
    app, admin = make_client()
    sign_in(admin, "admin", "Admin@123")
    user = admin.post("/api/users", headers={"X-CSRF-Token": csrf(admin)},
                      json={"username": "omar", "password": "Passw0rd!", "permissions": ["cases.view"]}).json()["user"]
    omar = TestClient(app)
    sign_in(omar, "omar", "Passw0rd!")
    assert any(s["user_id"] == user["user_id"] for s in admin.get("/api/users/sessions").json()["sessions"])
    assert admin.post(f"/api/users/{user['user_id']}/sign-out", headers={"X-CSRF-Token": csrf(admin)}).json()["ended"] == 1
    assert omar.get("/api/me").json()["reason"] == "admin"
    me = admin.get("/api/me").json()["user_id"]
    assert admin.post(f"/api/users/{me}/sign-out", headers={"X-CSRF-Token": csrf(admin)}).status_code == 400
    assert omar.get("/api/users/sessions").status_code == 401        # signed out; and not an admin anyway
