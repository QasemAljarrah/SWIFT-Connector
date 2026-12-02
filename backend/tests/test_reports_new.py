"""Case decisions and high-risk country exposure reports (built from stand-in database data)."""
from datetime import date
from types import SimpleNamespace

from backend import reports


class FakeDatabase:
    def report_decisions(self, date_from, date_to):
        return {"decisions": [
            {"event_at": "2026-11-29T22:30:51+03:00", "event_type": "BANKBI_RELEASED", "actor": "SYSTEM", "message_id": 1,
             "message_reference": "REF1", "message_type": "MT103", "sender_bic": "AAAAJOAX", "receiver_bic": "BBBBDEFF",
             "screened_at": "2026-11-29T15:21:17+03:00"},
            {"event_at": "2026-11-29T23:00:00+03:00", "event_type": "MANUAL_BLOCKED", "actor": "lina", "message_id": 2,
             "message_reference": None, "message_type": "pacs.008", "sender_bic": None, "receiver_bic": None, "screened_at": None}]}

    def report_country_exposure(self, date_from, date_to):
        return {"totals": {"detections": 3, "messages": 2, "countries": 1, "held": 1},
                "by_country": [{"iso_alpha2": "IR", "country_name": "IRAN", "risk_category": "Black List", "risk_level": "CRITICAL",
                                "detections": 3, "messages": 2, "held": 1, "confidence": 88}],
                "by_category": [{"risk_category": "Black List", "detections": 3, "messages": 2}],
                "by_action": [{"action": "HOLD", "detections": 1}, {"action": "FLAG", "detections": 2}]}


STATE = SimpleNamespace(database=FakeDatabase())


def test_decisions_report_counts_outcomes_and_who_decided(monkeypatch):
    monkeypatch.setattr(reports.history_tracker, "pending_reviews", lambda: [])
    report = reports.build_report("decisions", STATE, date(2026, 11, 1), date(2026, 11, 30), "tester")
    summary = {tile["label"]: tile["value"] for tile in report["summary"]}
    assert summary["Decisions"] == 2 and summary["Released"] == 1 and summary["Blocked"] == 1
    assert summary["Decided by hand"] == 1 and summary["Waiting now"] == 0
    rows = report["sections"][0]["rows"]
    assert rows[0][4:7] == ["Released", "BankBI", "SYSTEM"] and rows[0][7] == "7.2 h"
    assert rows[1][1] == "#2" and rows[1][4:7] == ["Blocked", "Manual", "lina"]


def test_country_exposure_report():
    report = reports.build_report("countries", STATE, date(2026, 11, 1), date(2026, 11, 30), "tester")
    assert [tile["value"] for tile in report["summary"]] == [3, 2, 1, 1]
    assert report["sections"][0]["rows"][0][:2] == ["IRAN", "IR"]
    assert ["Held for review", 1] in report["sections"][2]["rows"]
    assert any("IRAN" in finding["text"] for finding in report["findings"])
