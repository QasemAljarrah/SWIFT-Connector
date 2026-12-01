from copy import deepcopy
from datetime import date
import json
from types import SimpleNamespace

import pytest

import backend.reports as reports


SFTP = {"enabled": True, "host": "sftp.bank.local", "port": 22, "username": "svc", "password": "S3cret!pw",
        "private_key": "None", "auth_mode": "password", "strict_host_key": False, "file_pattern": "*.txt",
        "input_dir": "/in", "swift_to_core_dir": "/s2c", "clean_to_swift_dir": "/cs", "clean_to_core_dir": "/cc",
        "blocked_dir": "/b", "error_dir": "/e", "archive_dir": "", "delete_after_processing": True,
        "auto_poll": True, "poll_interval_seconds": 5, "swift_root_dir": "/swift"}


class FakeDB:
    def connection_status(self):
        return {"connected": True, "host": "localhost", "port": 5432, "database": "swift", "user": "app", "schema": "public"}

    def list_risk_countries(self):
        return {"totals": {"Black List": 3, "Grey List": 20}}

    def list_bic_directory(self, limit=1):
        return {"kpis": {"total": 1200}}

    def report_activity(self, date_from, date_to):
        self.period = (date_from, date_to)
        return {"totals": [{"status": "HIT", "results": 4, "messages": 2}, {"status": "CLEAR", "results": 6, "messages": 5},
                           {"status": "ERROR", "results": 1, "messages": 1}],
                "messages": 6,
                "by_type": [{"message_type": "MT103", "messages": 6, "results": 11, "hits": 4, "errors": 1, "top_score": 97.0}],
                "by_day": [{"day": "2026-11-20", "results": 11, "hits": 4, "clear": 6, "errors": 1}],
                "top_entities": [{"matched_entity": "JOHN DOE", "watchlist": "OFAC", "detections": 3, "top_score": 97.0}],
                "errors": [{"reason": "HTTP 500", "results": 1}],
                "duplicates": [{"message_id": 9, "result_id": 30, "screened_at": "2026-11-20T10:00:00+03:00",
                                "message_type": "MT103", "message_reference": "REF1", "sender_bic": "AAAA", "receiver_bic": "BBBB",
                                "uetr": None, "screening_status": "CLEAR",
                                "duplicate_check": {"is_duplicate": True, "risk_level": "HIGH", "headline": "Same transaction seen before",
                                                    "match_levels": ["TRN_REFERENCE"], "matched_message_ids": [4]}}]}


@pytest.fixture
def state(monkeypatch):
    monkeypatch.setattr(reports, "load_sftp_config", lambda: deepcopy(SFTP))
    monkeypatch.setattr(reports, "load_duplicate_rules", lambda: {**reports.DUPLICATE_DEFAULTS, "uetr_enabled": False})
    return SimpleNamespace(
        database=FakeDB(), sftp_poller=SimpleNamespace(is_running=False),
        integration_config={"alternative_screening_url": "http://matcher:5001/match", "alternative_screening_method": "POST",
                            "alternative_screening_body_template": {"name": "{name}", "format": "xml"},
                            "password": "legacy-secret", "username": "admin"},
        mt_config={"minimum_score": 85, "types": {
            "MT103": {"enabled": True, "fields": ["50a:name"], "detect_bic": True, "detect_country": False, "minimum_score": None},
            "MT202": {"enabled": False, "fields": [], "detect_bic": False, "detect_country": False, "minimum_score": None}}},
    )


def test_configuration_report_lists_settings_and_findings_without_secrets(state):
    report = reports.build_report("configuration", state, generated_by="Analyst")
    blob = json.dumps(report)
    assert "S3cret!pw" not in blob and "legacy-secret" not in blob
    assert report["generated_by"] == "Analyst" and report["period"] is None
    titles = [section["title"] for section in report["sections"]]
    assert {"Database", "AML matcher", "Message screening rules", "SFTP connection", "Duplicate payment checks"} <= set(titles)
    rules = next(section for section in report["sections"] if section["id"] == "rules")
    assert [row[0] for row in rules["rows"]] == ["MT103"]
    texts = " ".join(item["text"] for item in report["findings"])
    assert "host-key" in texts and "no archive folder" in texts and "Same UETR" in texts
    sftp = next(section for section in report["sections"] if section["id"] == "sftp")
    stored = {item["label"]: item["value"] for item in sftp["items"]}
    assert stored["Password stored"] == "Yes" and stored["Private key stored"] == "No"   # "None" string is not a key


def test_activity_report_summarises_period(state):
    report = reports.build_report("activity", state, date(2026, 11, 21), date(2026, 11, 1))
    assert state.database.period == (date(2026, 11, 1), date(2026, 11, 21))   # reversed range is corrected
    summary = {tile["label"]: tile["value"] for tile in report["summary"]}
    assert summary["Messages screened"] == 6 and summary["Screening requests"] == 11 and summary["Possible duplicates"] == 1
    assert any(item["level"] == "risk" for item in report["findings"])


def test_duplicates_report_lists_flagged_messages(state):
    report = reports.build_report("duplicates", state, date(2026, 11, 1), date(2026, 11, 21))
    flagged = report["sections"][0]
    assert flagged["rows"][0][1] == "#9" and "Same sender reference" in flagged["rows"][0][6]
    assert flagged["rows"][0][7] == "#4"


def test_unknown_report_is_rejected(state):
    with pytest.raises(KeyError):
        reports.build_report("nope", state)
