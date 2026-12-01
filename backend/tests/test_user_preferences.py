"""Per-user Control Center view settings."""
from fastapi.testclient import TestClient

from backend.main import create_app
from backend.tests.test_sftp import login_test_admin, make_test_settings
from backend.user_preferences import UserPreferences, clean_control_center


def test_clean_control_center_keeps_only_known_values():
    clean = clean_control_center({"hidden": ["activity", "nope", "recent", "activity"], "refresh_seconds": 7, "extra": 1})
    assert clean == {"hidden": ["activity", "recent"], "refresh_seconds": 60, "activity_period": "day", "activity_view": "chart"}
    assert clean_control_center("junk") == {"hidden": [], "refresh_seconds": 60, "activity_period": "day", "activity_view": "chart"}
    assert clean_control_center({"activity_period": "month"})["activity_period"] == "month"
    assert clean_control_center({"activity_period": "custom"})["activity_period"] == "day"
    assert clean_control_center({"activity_view": "simple"})["activity_view"] == "simple"
    assert clean_control_center({"activity_view": "pie"})["activity_view"] == "chart"
    assert clean_control_center({"refresh_seconds": "300"})["refresh_seconds"] == 300


def test_preferences_are_kept_per_user(tmp_path):
    store = UserPreferences(tmp_path / "prefs.json")
    store.set("Alice", "control-center", {"hidden": ["facts"], "refresh_seconds": 30})
    assert store.get("alice", "control-center")["hidden"] == ["facts"]
    assert store.get("alice", "control-center")["refresh_seconds"] == 30
    assert store.get("bob", "control-center")["hidden"] == []


def test_preferences_api_round_trip(tmp_path):
    app = create_app(make_test_settings())
    app.state.user_preferences = UserPreferences(tmp_path / "prefs.json")
    client = TestClient(app)
    csrf = login_test_admin(client)

    assert client.get("/api/me/preferences/control-center").json()["value"]["hidden"] == []
    saved = client.put("/api/me/preferences/control-center", headers={"X-CSRF-Token": csrf},
                       json={"hidden": ["today", "recent"], "refresh_seconds": 300})
    assert saved.status_code == 200 and saved.json()["value"]["hidden"] == ["today", "recent"]
    assert client.get("/api/me/preferences/control-center").json()["value"]["refresh_seconds"] == 300
    assert client.get("/api/me/preferences/other").status_code == 404
    # CSRF is required to change preferences
    assert client.put("/api/me/preferences/control-center", json={"hidden": []}).status_code in (400, 403)


def test_preferences_need_sign_in(tmp_path):
    app = create_app(make_test_settings())
    client = TestClient(app)
    assert client.get("/api/me/preferences/control-center").status_code in (401, 403)
