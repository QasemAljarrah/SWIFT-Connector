import time
from unittest.mock import MagicMock, patch
import pytest
from fastapi.testclient import TestClient
from backend.main import create_app
from backend.database import DatabaseStore


@patch("backend.database.inspect")
def test_database_bic_lookup_resolves_full_code_from_directory(mock_inspect):
    inspector = MagicMock()
    inspector.has_table.return_value = True
    mock_inspect.return_value = inspector
    engine = MagicMock()
    connection = MagicMock()
    engine.connect.return_value.__enter__.return_value = connection
    connection.execute.return_value.mappings.return_value.first.return_value = {
        "bic_id": 1, "full_bic": "DEUTDEFFXXX", "bic8": "DEUTDEFF", "branch_code": "XXX",
        "iso_country": "DE", "institution_name": "Deutsche Bank AG", "city": "Frankfurt",
        "country_name": "Germany",
    }
    database = object.__new__(DatabaseStore)
    database.engine = engine
    database.schema = "public"

    result = database.lookup_bic("deutdeffxxx")

    assert result["institution_name"] == "Deutsche Bank AG"
    assert result["country_name"] == "Germany"
    params = connection.execute.call_args.args[1]
    assert params == {"bic": "DEUTDEFFXXX", "bic8": "DEUTDEFF", "bic_length": 11}


def test_bic_directory_page_and_api():
    app = create_app()
    client = TestClient(app)

    # 1. Signed out: the page redirects to sign-in and the API refuses access
    page_res = client.get("/bic-directory", follow_redirects=False)
    assert page_res.status_code == 303
    assert page_res.headers["location"].startswith("/login")
    assert client.get("/api/bic-directory").status_code == 401

    # 2. Create authenticated session
    sid = app.state.sessions.create("test-admin", "", time.time() + 3600, "http://localhost", role="admin")
    client.cookies.set(app.state.settings.session_cookie_name, sid)
    page_res = client.get("/bic-directory")
    assert page_res.status_code == 200
    assert "SWIFT BIC Directory" in page_res.text

    # 4. Authenticated API list
    res = client.get("/api/bic-directory?limit=10&offset=0")
    assert res.status_code == 200, res.text
    data = res.json()
    assert "items" in data
    assert "total" in data
    assert "kpis" in data
    assert "top_countries" in data
    assert data["kpis"]["total"] > 0
    assert len(data["items"]) <= 10

    # 5. Check head office filter
    res_head = client.get("/api/bic-directory?branch_type=head&limit=5")
    assert res_head.status_code == 200
    head_items = res_head.json()["items"]
    for item in head_items:
        assert item["branch_code"] == "XXX"

    # 6. Check detail route
    if data["items"]:
        first_id = data["items"][0]["bic_id"]
        detail_res = client.get(f"/api/bic-directory/{first_id}")
        assert detail_res.status_code == 200
        detail_data = detail_res.json()
        assert detail_data["bic_id"] == first_id
        assert "institution_name" in detail_data
        assert "full_bic" in detail_data

    # 7. Non-existent BIC returns 404
    missing_res = client.get("/api/bic-directory/999999999")
    assert missing_res.status_code == 404
