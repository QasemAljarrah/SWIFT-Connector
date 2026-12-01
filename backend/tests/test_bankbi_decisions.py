"""Held messages are released / blocked from FINAL_STATUS in BankBI (PIO_AML_CUSTOMERS)."""
import json

import pytest
from fastapi.testclient import TestClient

from backend import bankbi_decisions as bd
from backend import oracle_export as ox
from backend.main import create_app
from backend.sftp_service import SFTPHistoryTracker
from backend.tests.test_sftp import isolate_sftp_runtime_files, login_test_admin, make_test_settings  # noqa: F401
# isolate_sftp_runtime_files (autouse): the SFTP history and config go to tmp_path, never to data/.


def test_decision_settings_defaults_and_validation():
    config = ox.clean_config({})
    assert ox.decision_sql(config) == ("SELECT FINAL_STATUS FROM BI_DWH.PIO_AML_CUSTOMERS "
                                       "WHERE CUS_NUM = :CUS_NUM ORDER BY DAY_DATE DESC, SEQ DESC")
    assert (config["decision_block_status"], config["decision_release_status"]) == ("4", "2")
    # The default typed back is stored as "" so it keeps following the table name.
    assert ox.clean_config({"decision_sql": ox.decision_sql(config) + ";"})["decision_sql"] == ""
    custom = ox.clean_config({"decision_sql": "SELECT FINAL_STATUS FROM X.T WHERE CUS_NUM = :CUS_NUM AND SEQ = :SEQ"})
    assert ox.decision_sql(custom).endswith(":SEQ")
    with pytest.raises(ox.ExportError, match="SELECT"):
        ox.clean_config({"decision_sql": "DELETE FROM T WHERE CUS_NUM = :CUS_NUM"})
    with pytest.raises(ox.ExportError, match=":CUS_NUM"):
        ox.clean_config({"decision_sql": "SELECT FINAL_STATUS FROM T"})
    with pytest.raises(ox.ExportError, match="unknown"):
        ox.clean_config({"decision_sql": "SELECT FINAL_STATUS FROM T WHERE CUS_NUM = :CUS_NUM AND X = :OTHER"})
    with pytest.raises(ox.ExportError, match="different"):
        ox.clean_config({"decision_block_status": "2"})


class FakeCursor:
    def __init__(self, rows): self.rows, self.calls = rows, []
    def execute(self, sql, binds): self.calls.append((sql, binds))
    def fetchone(self): return self.rows.pop(0)


class FakeConnection:
    def __init__(self, cursor): self._cursor = cursor
    def __enter__(self): return self
    def __exit__(self, *exc): return False
    def cursor(self): return self._cursor


def test_read_final_statuses_binds_only_what_the_query_uses(monkeypatch):
    cursor = FakeCursor([(4,), (2.0,), None])
    monkeypatch.setattr(ox, "_connect", lambda config: FakeConnection(cursor))
    keys = [{"CUS_NUM": "A-MT103", "SEQ": 1, "DAY_DATE": None}, {"CUS_NUM": "B-MT103"}, {"CUS_NUM": "C-MT103"}]
    assert ox.read_final_statuses(ox.clean_config({}), keys) == ["4", "2", None]
    assert cursor.calls[0][1] == {"CUS_NUM": "A-MT103"}


def make_checker(tmp_path, lookups, statuses, routed, config=None):
    settings = ox.ExportSettings(tmp_path / "oracle_export.json")
    settings.path.write_text(json.dumps(config if config is not None else {"dsn": "db:1521/BI", "username": "bi", "password": "pw"}),
                             encoding="utf-8")
    exporter = ox.OracleExporter(settings, lambda: None)
    tracker = SFTPHistoryTracker(tmp_path / "history.json")

    def router(record_id, action, decided_by, extra):
        routed.append((record_id, action, decided_by, extra["bankbi_final_status"]))
        return tracker.update_record(record_id, {**extra, "review_state": "DECIDED", "review_action": action.upper(),
                                                 "decided_by": decided_by})
    checker = bd.BankBIDecisions(exporter, lambda: type("Store", (), {"record_event": lambda *a: None})(),
                                 tracker=tracker, reader=lambda config, keys: [statuses[k["CUS_NUM"]] for k in keys],
                                 router=router)
    checker.lookup = lambda message_id, config: lookups[message_id]
    return checker, tracker


def test_final_status_4_blocks_2_releases_others_stay_on_hold(tmp_path):
    lookups = {
        1: {"source": bd.SOURCE_BANKBI, "key": {"CUS_NUM": "R1-MT103", "SEQ": 1, "DAY_DATE": None}},
        2: {"source": bd.SOURCE_BANKBI, "key": {"CUS_NUM": "R2-MT103", "SEQ": 1, "DAY_DATE": None}},
        3: {"source": bd.SOURCE_BANKBI, "key": {"CUS_NUM": "R3-MT103", "SEQ": 1, "DAY_DATE": None}},
        4: {"source": bd.SOURCE_BANKBI, "state": bd.WAITING_SEND},
        5: {"source": bd.SOURCE_MANUAL},
    }
    routed = []
    checker, tracker = make_checker(tmp_path, lookups, {"R1-MT103": "4", "R2-MT103": "2", "R3-MT103": "5"}, routed)
    for message_id in (1, 2, 3, 4, 5):
        tracker.add_record({"filename": f"m{message_id}.txt", "message_id": message_id, "review_state": "PENDING"})
    ids = {r["message_id"]: r["id"] for r in tracker.records}

    summary = checker.run_once()
    assert sorted(routed) == sorted([(ids[1], "block", "BankBI", "4"), (ids[2], "release", "BankBI", "2")])
    assert (summary["blocked"], summary["released"], summary["waiting"]) == (1, 1, 2)
    state = {r["message_id"]: r for r in tracker.records}
    assert state[3]["review_state"] == "PENDING" and state[3]["bankbi_state"] == bd.UNDER_REVIEW
    assert state[3]["bankbi_final_status"] == "5"
    assert state[4]["bankbi_state"] == bd.WAITING_SEND
    assert state[5]["decision_source"] == bd.SOURCE_MANUAL and state[5]["review_state"] == "PENDING"
    assert sorted(r["message_id"] for r in tracker.decided_reviews()) == [1, 2]


def test_nothing_is_read_without_a_connection_or_when_switched_off(tmp_path):
    routed = []
    checker, tracker = make_checker(tmp_path, {}, {}, routed, config={})
    tracker.add_record({"filename": "m.txt", "message_id": 1, "review_state": "PENDING"})
    assert "not set up" in checker.run_once()["skipped"]
    checker, _ = make_checker(tmp_path, {}, {}, routed, config={"decision_enabled": False, "dsn": "d",
                                                                  "username": "u", "password": "p"})
    assert "switched off" in checker.run_once()["skipped"] and routed == []


def test_oracle_failure_keeps_messages_on_hold(tmp_path):
    lookups = {1: {"source": bd.SOURCE_BANKBI, "key": {"CUS_NUM": "R1-MT103", "SEQ": 1, "DAY_DATE": None}}}
    routed = []
    checker, tracker = make_checker(tmp_path, lookups, {}, routed)
    checker._read = lambda config, keys: (_ for _ in ()).throw(RuntimeError("ORA-12541: TNS:no listener"))
    tracker.add_record({"filename": "m.txt", "message_id": 1, "review_state": "PENDING"})
    summary = checker.run_once()
    assert routed == [] and "ORA-12541" in summary["errors"][0]
    assert tracker.records[0]["bankbi_state"] == bd.CHECK_FAILED and tracker.records[0]["review_state"] == "PENDING"


def test_manual_decision_is_refused_for_messages_decided_in_bankbi(monkeypatch, tmp_path):
    import backend.main as main_module
    from backend.sftp_service import history_tracker
    app = create_app(make_test_settings())
    app.state.oracle_export.settings = ox.ExportSettings(tmp_path / "ox.json")     # never data/oracle_export.json
    client = TestClient(app)
    csrf = login_test_admin(client)
    history_tracker.add_record({"filename": "hit.txt", "message_id": 11, "review_state": "PENDING"})
    hit_id = history_tracker.records[0]["id"]
    history_tracker.add_record({"filename": "dup.txt", "message_id": 12, "review_state": "PENDING"})
    dup_id = history_tracker.records[0]["id"]
    sources = {11: bd.SOURCE_BANKBI, 12: bd.SOURCE_MANUAL}
    monkeypatch.setattr(app.state.bankbi_decisions, "lookup", lambda mid, config: {"source": sources[mid]})
    monkeypatch.setattr(app.state.database, "record_event", lambda *a: None, raising=False)
    routed = []
    monkeypatch.setattr(main_module, "route_held_record",
                        lambda rid, action, by, extra: routed.append((rid, action, by)) or {"id": rid, "dest_path": "/x"})
    headers = {"X-CSRF-Token": csrf}

    refused = client.post(f"/api/sftp/review/{hit_id}", json={"action": "release"}, headers=headers)
    assert refused.status_code == 409 and "BankBI" in refused.json()["detail"]
    allowed = client.post(f"/api/sftp/review/{dup_id}", json={"action": "block"}, headers=headers)
    assert allowed.status_code == 200 and routed == [(dup_id, "block", "admin")]

    queue = client.get("/api/sftp/review-queue").json()
    assert {"records", "decided", "bankbi"} <= set(queue) and queue["bankbi"]["block_status"] == "4"
