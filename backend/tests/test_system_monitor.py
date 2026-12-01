"""The Control Center monitor endpoint: hourly activity, today's totals and the review queue."""
import time
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.main import create_app
from backend.sftp_service import history_tracker
from backend.tests.test_sftp import login_test_admin, make_test_settings


def test_monitor_counts_activity_by_outcome():
    now = time.time()
    # "Recent" records must fall in the current hour even when the test runs at hh:00-hh:02.
    into_hour = now % 3600
    records = [
        {"timestamp": now - min(60, into_hour / 3), "status": "CLEAN", "filename": "a.txt", "message_type": "MT103", "detections_count": 0},
        {"timestamp": now - min(120, into_hour / 2), "status": "ON_HOLD", "review_state": "PENDING", "filename": "b.txt", "detections_count": 2},
        {"timestamp": now - 3 * 3600, "status": "BLOCKED", "review_state": "REJECTED", "filename": "c.txt", "detections_count": 1},
        {"timestamp": now - 30 * 3600, "status": "ERROR", "filename": "old.txt"},
    ]
    app = create_app(make_test_settings())
    client = TestClient(app)
    login_test_admin(client)
    with patch.object(history_tracker, "records", records):
        data = client.get("/api/system/monitor").json()

    assert len(data["hours"]) == 24
    last_hour = data["hours"][-1]
    assert last_hour["released"] == 1 and last_hour["hold"] == 1
    assert sum(hour["rejected"] for hour in data["hours"]) == 1
    assert sum(hour["error"] for hour in data["hours"]) == 0          # 30 h old: outside the window
    assert data["review"]["waiting"] == 1 and data["review"]["oldest"] == records[1]["timestamp"]
    assert [item["outcome"] for item in data["recent"]] == ["released", "hold", "rejected", "error"]
    assert data["server"]["uptime_seconds"] >= 0


def test_monitor_requires_settings_permission():
    app = create_app(make_test_settings())
    client = TestClient(app)
    assert client.get("/api/system/monitor").status_code in (401, 403)
