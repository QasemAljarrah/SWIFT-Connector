"""Control Center activity chart: day / week / month / custom periods."""
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from backend import activity
from backend.main import create_app
from backend.tests.test_sftp import login_test_admin, make_test_settings

NOW = datetime(2026, 11, 28, 14, 35).astimezone()


def test_day_is_24_hourly_buckets_ending_this_hour():
    win = activity.window("day", now=NOW)
    assert win["bucket"] == "hour" and len(win["starts"]) == 24
    assert win["starts"][-1] == NOW.replace(minute=0)
    assert win["until"] - win["since"] == timedelta(hours=24)


@pytest.mark.parametrize("period, days", [("week", 7), ("month", 30)])
def test_week_and_month_are_daily_and_include_today(period, days):
    win = activity.window(period, now=NOW)
    assert win["bucket"] == "day" and len(win["starts"]) == days
    assert win["starts"][-1].date() == NOW.date() and win["starts"][-1].hour == 0


def test_custom_range_uses_hours_for_short_ranges_and_days_otherwise():
    short = activity.window("custom", "2026-11-27", "2026-11-28", now=NOW)
    assert short["bucket"] == "hour" and len(short["starts"]) == 48
    long = activity.window("custom", "2026-11-01", "2026-11-28", now=NOW)
    assert long["bucket"] == "day" and len(long["starts"]) == 28


@pytest.mark.parametrize("start, end", [("2026-11-28", "2026-11-01"), ("", ""), ("2024-01-01", "2026-01-01")])
def test_custom_range_rejects_bad_input(start, end):
    with pytest.raises(activity.PeriodError):
        activity.window("custom", start, end, now=NOW)


def test_fold_puts_hours_into_days_by_result():
    win = activity.window("week", now=NOW)
    today = win["starts"][-1].timestamp()
    rows = [{"hour": today + 3600, "status": "CLEAR", "messages": 4},
            {"hour": today + 7200, "status": "HIT", "messages": 2},
            {"hour": today + 7200, "status": "RECEIVED", "messages": 1},
            {"hour": win["starts"][0].timestamp(), "status": "ERROR", "messages": 3},
            {"hour": win["since"].timestamp() - 3600, "status": "CLEAR", "messages": 99}]   # before the window
    buckets = activity.fold(rows, win)
    assert buckets[-1]["clear"] == 4 and buckets[-1]["hit"] == 2 and buckets[-1]["other"] == 1
    assert buckets[0]["error"] == 3
    assert sum(bucket["clear"] for bucket in buckets) == 4


class FakeDB:
    def __init__(self):
        self.calls = []

    def activity_by_hour(self, since, until):
        self.calls.append((since, until))
        return [{"hour": until.timestamp() - 1800 - 1800, "status": "CLEAR", "messages": 5}]


def test_activity_endpoint():
    app = create_app(make_test_settings())
    app.state.database = FakeDB()
    client = TestClient(app)
    login_test_admin(client)
    data = client.get("/api/system/activity?period=week").json()
    assert data["bucket"] == "day" and len(data["buckets"]) == 7 and data["totals"]["clear"] == 5
    assert client.get("/api/system/activity?period=custom&start=2026-11-10&end=2026-11-01").status_code == 422
    assert client.get("/api/system/activity?period=year").status_code == 422
