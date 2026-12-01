import pytest
from sqlalchemy import create_engine, URL, text
from backend.main import create_app
from fastapi.testclient import TestClient
import time

def test_add_risk_country_sanitization_and_success():
    app = create_app()
    client = TestClient(app)

    # 1. CSRF
    csrf_res = client.get("/api/auth/csrf")
    assert csrf_res.status_code == 200
    token = csrf_res.json()["csrf_token"]
    client.cookies.set("swift_csrf", token)

    # 2. Session
    sid = app.state.sessions.create("test-admin", "", time.time() + 3600, "http://localhost", role="admin")
    client.cookies.set(app.state.settings.session_cookie_name, sid)

    # 3. Add country with numeric code containing +962
    payload = {
        "country_name": "Test Unique Land",
        "risk_category": "Grey List",
        "iso_alpha2": "tx",
        "iso_alpha3": "txx",
        "country_code_numeric": "+962",
        "risk_level": "HIGH",
        "fatf_status": "Increased Monitoring",
        "action_required": "EDD Compliance",
        "sanctions_regime": "None",
        "source_url": "https://example.com"
    }

    res = client.post("/api/risk-countries", json=payload, headers={"X-CSRF-Token": token})
    assert res.status_code == 200, res.text
    data = res.json()
    assert data.get("added") is True
    country_id = data.get("country_id")

    # Clean up
    url = URL.create("postgresql+psycopg",
                     username=app.state.settings.pg_user,
                     password=app.state.settings.pg_password or None,
                     host=app.state.settings.pg_host,
                     port=app.state.settings.pg_port,
                     database=app.state.settings.pg_database)
    engine = create_engine(url)
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM risk_countries WHERE country_id = :id"), {"id": country_id})
