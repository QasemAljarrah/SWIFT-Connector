"""Oracle export: settings, row building and the API."""
import pytest
from fastapi.testclient import TestClient

from backend import oracle_export as ox
from backend.main import create_app
from backend.tests.test_sftp import login_test_admin, make_test_settings


def sample_detail():
    evidence = lambda i, score: {"ID": str(i), "SDNENTRY_ID": "1895", "LIST_ID": "1", "TYPE": "a.k.a.",
                                 "SCORE": str(score), "CUS_NUM": "None"}
    return {
        "result": {"result_id": 7, "screening_status": "HIT"},
        "message": {"message_reference": "QMJ-2", "message_type": "MT103"},
        "detections": [
            {"original_value": "QASEM SOLEIMANI", "match_score": 80, "match_type": "a.k.a.", "watchlist_id": "1",
             "matching_evidence": evidence(2775, 80)},
            {"original_value": "QASEM  SOLEIMANI", "match_score": 93, "match_type": "a.k.a.", "watchlist_id": "1",
             "matching_evidence": evidence(2776, 93)},
            {"original_value": "OTHER NAME", "match_score": 90.6, "match_type": "a.k.a.", "watchlist_id": "1",
             "matching_evidence": evidence(2777, 90)},
        ],
    }


def test_build_rows_matches_the_sample_insert():
    customers, watchlist = ox.build_rows(sample_detail(), ox.DEFAULT_VALUES)
    assert len(customers) == 1                       # one customer row per message
    first = customers[0]
    assert first == {"COUNTRY_CODE": 400, "INST_CODE": 1, "CUS_NUM": "QMJ-2-MT103", "AML_SCENARIO_CODE": 3000063,
                     "SEQ": 1, "CUS_NAME": "QASEM SOLEIMANI", "INITIAL_STATUS": 5, "CIF": "QMJ-2", "BRA_CODE": 1}
    assert [w["ID"] for w in watchlist] == [2775, 2776, 2777]
    assert [w["SEQ"] for w in watchlist] == [1, 1, 1]
    assert [w["CUS_NAME"] for w in watchlist] == ["QASEM SOLEIMANI", "QASEM SOLEIMANI", "OTHER NAME"]
    row = watchlist[0]
    assert (row["SDNENTRY_ID"], row["LIST_ID"], row["FILTER_METHOD"], row["SCORE"], row["REL_TYPE"],
            row["REL_CUS_NUM"], row["MINIMUM_SCORE"], row["LINE_VALUE"], row["TAG_NO"], row["REQ_ID"]) == \
        (1895, 1, 3, 80, "a.k.a.", "QMJ-2-MT103", 0, "0", 0, 0)
    assert watchlist[2]["SCORE"] == 91


def test_build_rows_needs_reference_and_api_id():
    detail = sample_detail()
    detail["message"]["message_reference"] = ""
    with pytest.raises(ox.ExportError, match="reference"):
        ox.build_rows(detail, {})
    detail = sample_detail()
    detail["detections"][0]["matching_evidence"]["ID"] = "None"
    with pytest.raises(ox.ExportError, match="no ID"):
        ox.build_rows(detail, {})


def test_insert_sql_and_preview():
    sql = ox.insert_sql("BI_DWH.PIO_AML_CUSTOMERS", ox.CUSTOMER_COLUMNS)
    flat = " ".join(sql.split())
    assert flat.startswith("INSERT INTO BI_DWH.PIO_AML_CUSTOMERS (DAY_DATE, COUNTRY_CODE")
    assert "VALUES (TRUNC(SYSDATE), :COUNTRY_CODE" in flat and flat.endswith(":AML_SCENARIO_CODE, SYSDATE)")
    customers, watchlist = ox.build_rows(sample_detail(), {})
    preview = ox.preview_sql(ox.DEFAULT_CONFIG, customers, watchlist)
    assert preview.count("INSERT INTO BI_DWH.PIO_AML_CUSTOMERS\n") == 1
    assert preview.count("INSERT INTO BI_DWH.PIO_AML_CUSTOMERS_WATCHLIST") == 3
    assert "(2775, TRUNC(SYSDATE), 400, 1, 'QMJ-2-MT103', 1895, 1, 3, 80, 1, 'a.k.a.', 'QMJ-2-MT103', 3000063, 'QASEM SOLEIMANI', 0, '0', 0, 0)" in preview
    assert preview.endswith("-- Run after the insert" + chr(10) + ox.DEFAULT_AFTER_INSERT + chr(10) * 2 + "COMMIT;")
    assert "FILL_PIO_WATCH_SDN_AKA_HIS" not in ox.preview_sql({**ox.DEFAULT_CONFIG, "after_insert_enabled": False}, customers, watchlist)


def test_clean_config_validation():
    with pytest.raises(ox.ExportError, match="connection string"):
        ox.clean_config({"enabled": True})
    with pytest.raises(ox.ExportError, match="not a valid Oracle name"):
        ox.clean_config({"schema": "BI_DWH; DROP"})
    with pytest.raises(ox.ExportError, match="INST_CODE"):
        ox.clean_config({"values": {"inst_code": "abc"}})
    stored = ox.clean_config({"dsn": "h:1521/s", "username": "u", "password": "secret"})
    kept = ox.clean_config({"password": ox.MASK, "enabled": True}, stored)
    assert kept["password"] == "secret" and kept["send_from"]          # start date filled on first switch-on
    assert ox.public_config(kept)["password"] == ox.MASK


class FakeVar:
    def getvalue(self): return 0


class FakeCursor:
    def __init__(self, calls, fail_block=False): self.calls, self.fail_block = calls, fail_block
    def executemany(self, sql, rows): self.calls.append((sql, rows))
    def var(self, kind): return FakeVar()
    def execute(self, sql, **binds):
        if self.fail_block:
            raise RuntimeError("ORA-06550: line 1, column 7:" + chr(10) + "PLS-00201: identifier 'FILL_PIO_WATCH_SDN_AKA_HIS' must be declared")
        self.calls.append((sql, binds))


class FakeConnection:
    def __init__(self, fail_block=False):
        self.calls, self.committed, self.rolled_back, self.fail_block = [], False, False, fail_block
    def __enter__(self): return self
    def __exit__(self, *exc): return False
    def cursor(self): return FakeCursor(self.calls, self.fail_block)
    def commit(self): self.committed = True
    def rollback(self): self.rolled_back = True


def test_insert_rows_binds_values_in_one_transaction(monkeypatch):
    connection = FakeConnection()
    monkeypatch.setattr(ox, "_connect", lambda config: connection)
    customers, watchlist = ox.build_rows(sample_detail(), {})
    assert ox.insert_rows(ox.DEFAULT_CONFIG, customers, watchlist) is None
    assert connection.committed and len(connection.calls) == 3
    assert connection.calls[2] == (ox.DEFAULT_AFTER_INSERT, {})            # procedure runs after the inserts
    sql, rows = connection.calls[1]
    assert "PIO_AML_CUSTOMERS_WATCHLIST" in sql and len(rows) == 3
    assert "DAY_DATE" not in rows[0] and rows[0]["ID"] == 2775


def test_api_settings_round_trip(tmp_path):
    app = create_app(make_test_settings())
    app.state.oracle_export.settings = ox.ExportSettings(tmp_path / "ox.json")
    client = TestClient(app)
    assert client.get("/api/oracle-export").status_code in (401, 403)
    csrf = login_test_admin(client)
    data = client.get("/api/oracle-export").json()
    assert data["config"]["schema"] == "BI_DWH" and data["config"]["values"]["aml_scenario_code"] == 3000063
    saved = client.post("/api/oracle-export/config", headers={"X-CSRF-Token": csrf},
                        json={"dsn": "db:1521/ORCL", "username": "bi", "password": "pw",
                              "values": {"country_code": "400", "line_value": "0"}})
    assert saved.status_code == 200 and saved.json()["config"]["password"] == ox.MASK
    assert "pw" not in client.get("/api/oracle-export").text
    bad = client.post("/api/oracle-export/config", headers={"X-CSRF-Token": csrf}, json={"values": {"tag_no": "x"}})
    assert bad.status_code == 422
    assert client.post("/api/oracle-export/config", json={}).status_code in (400, 403)


def test_after_insert_status_and_failure(monkeypatch):
    customers, watchlist = ox.build_rows(sample_detail(), {})
    with_status = {**ox.DEFAULT_CONFIG, "after_insert_sql":
                   "DECLARE P_STATUS NUMBER; BEGIN FILL_PIO_WATCH_SDN_AKA_HIS(400, 1, P_STATUS); :status := P_STATUS; END;"}
    connection = FakeConnection()
    monkeypatch.setattr(ox, "_connect", lambda config: connection)
    assert ox.insert_rows(with_status, customers, watchlist) == 0
    assert "status" in connection.calls[2][1]

    failing = FakeConnection(fail_block=True)
    monkeypatch.setattr(ox, "_connect", lambda config: failing)
    with pytest.raises(ox.AfterInsertError, match="PLS-00201"):
        ox.insert_rows(ox.DEFAULT_CONFIG, customers, watchlist)
    assert failing.rolled_back and not failing.committed


def test_after_insert_settings():
    assert ox.DEFAULT_CONFIG["after_insert_enabled"] and "FILL_PIO_WATCH_SDN_AKA_HIS(400, 1, P_STATUS)" in ox.DEFAULT_AFTER_INSERT
    with pytest.raises(ox.ExportError, match="after the insert"):
        ox.clean_config({"after_insert_sql": ""})
    off = ox.clean_config({"after_insert_enabled": False, "after_insert_sql": ""})
    assert ox.statements(off)["after_insert"] == ""
    statements = ox.statements(ox.DEFAULT_CONFIG)
    assert statements["customers"].startswith("INSERT INTO BI_DWH.PIO_AML_CUSTOMERS" + chr(10))
    assert statements["after_insert"] == ox.DEFAULT_AFTER_INSERT


def test_screened_field_rows():
    detail = sample_detail()
    detail["result"]["screened_at"] = "2026-11-21T10:15:00+03:00"
    detail["result"]["screening_details"] = {"screened_fields": [{"tag": "50K", "value": "QASEM SOLEIMANI"}]}
    rows = ox.build_field_rows(detail, {"aml_rule_code": "R1"})
    assert rows == [{"COUNTRY_CODE": 400, "INST_CODE": 1, "TRA_DATE": ox.date(2026, 11, 21), "CUS_NUM": "QMJ-2-MT103",
                     "AML_RULE_CODE": "R1", "AML_SCENARIO_CODE": "3000063",
                     "PARAMETER_CODE": "Ordering customer (50K)", "PARAMETER_VALUE": "QASEM SOLEIMANI"}]
    customers, watchlist = ox.build_rows(detail, {})
    preview = ox.preview_sql(ox.DEFAULT_CONFIG, customers, watchlist, rows)
    assert ("INSERT INTO BI_DWH.PIO_AML_CUST_NO_TRA_DET" in preview and
            "(TRUNC(SYSDATE), 400, 1, TO_DATE('21/11/2026','DD/MM/YYYY'), 'QMJ-2-MT103', 'R1', '3000063', 'Ordering customer (50K)', 'QASEM SOLEIMANI')" in preview)
    assert "CUST_NO_TRA_DET" not in ox.preview_sql({**ox.DEFAULT_CONFIG, "fields_enabled": False}, customers, watchlist, rows)


def test_screened_field_fallback_for_older_results():
    detail = sample_detail()
    detail["result"]["screening_details"] = {"request_body": {"name": "qasem  soleimani"}}
    detail["message"]["raw_message"] = ":20:QMJ-2\n:50K:/123\nQASEM SOLEIMANI\nAMMAN\n:59:/456\nOTHER\n-}"
    assert [(r["PARAMETER_CODE"], r["PARAMETER_VALUE"]) for r in ox.build_field_rows(detail, {})] == [("Ordering customer (50K)", "qasem soleimani")]


def test_fields_table_is_inserted(monkeypatch):
    connection = FakeConnection()
    monkeypatch.setattr(ox, "_connect", lambda config: connection)
    detail = sample_detail()
    detail["result"]["screening_details"] = {"screened_fields": [{"tag": "59", "value": "X"}]}
    customers, watchlist = ox.build_rows(detail, {})
    ox.insert_rows(ox.DEFAULT_CONFIG, customers, watchlist, ox.build_field_rows(detail, {}))
    sql, rows = connection.calls[2]
    assert "PIO_AML_CUST_NO_TRA_DET" in sql and rows[0]["PARAMETER_CODE"] == "Beneficiary customer (59)" and "DAY_DATE" not in rows[0]
    assert connection.calls[3][0] == ox.DEFAULT_AFTER_INSERT and connection.committed


def test_edited_statement_is_validated_and_used(monkeypatch):
    custom = ("INSERT INTO BI_DWH.PIO_AML_CUSTOMERS (DAY_DATE, CUS_NUM, CUS_NAME, NOTE) "
              "VALUES (TRUNC(SYSDATE), :cus_num, UPPER(:CUS_NAME), 'set at 10:30');")
    config = ox.clean_config({"customers_sql": custom})
    assert config["customers_sql"] == custom[:-1]                       # trailing ';' removed
    assert ox.statements(config)["custom"]["customers"] is True
    # unchanged default is stored as "" so it keeps following the table names
    assert ox.clean_config({"customers_sql": ox.default_statement(ox.DEFAULT_CONFIG, "customers")})["customers_sql"] == ""
    with pytest.raises(ox.ExportError, match="unknown value"):
        ox.clean_config({"watchlist_sql": "INSERT INTO T (A) VALUES (:WHO)"})
    with pytest.raises(ox.ExportError, match="INSERT"):
        ox.clean_config({"fields_sql": "DELETE FROM T"})
    with pytest.raises(ox.ExportError, match="one statement"):
        ox.clean_config({"fields_sql": "INSERT INTO T (A) VALUES (1); DROP TABLE T"})

    connection = FakeConnection()
    monkeypatch.setattr(ox, "_connect", lambda c: connection)
    customers, watchlist = ox.build_rows(sample_detail(), {})
    ox.insert_rows(config, customers, watchlist)
    sql, rows = connection.calls[0]
    assert sql == custom[:-1] and rows[0] == {"CUS_NUM": "QMJ-2-MT103", "CUS_NAME": "QASEM SOLEIMANI"}
    preview = ox.preview_sql(config, customers, watchlist)
    assert "VALUES (TRUNC(SYSDATE), 'QMJ-2-MT103', UPPER('QASEM SOLEIMANI'), 'set at 10:30');" in preview


def test_one_message_many_fields():
    """Every screened field is its own result: together they make one customer row."""
    a, b = sample_detail(), sample_detail()
    b["detections"] = [dict(b["detections"][1], original_value="OTHER BANK", match_score=50),   # ID 2776 again
                       {"original_value": "OTHER BANK", "match_score": 99, "watchlist_id": "1",
                        "matching_evidence": {"ID": "5000", "SDNENTRY_ID": "7", "LIST_ID": "1", "TYPE": "strong"}}]
    customers, watchlist = ox.build_rows([a, b], {}, seq_start=3)
    assert len(customers) == 1 and customers[0]["SEQ"] == 3
    assert customers[0]["CUS_NAME"] == "OTHER BANK"                                   # best score (99)
    assert [w["ID"] for w in watchlist] == [2775, 2776, 2777, 5000]                    # 2776 only once
    assert next(w for w in watchlist if w["ID"] == 2776)["SCORE"] == 93               # best score kept
    assert {w["SEQ"] for w in watchlist} == {3}
    fa = dict(a, result=dict(a["result"], screening_details={"screened_fields": [{"tag": "50K", "value": "X"}]}))
    fb = dict(b, result=dict(b["result"], screening_details={"screened_fields": [{"tag": "50K", "value": "x"},
                                                                                   {"tag": "59", "value": "Y"}]}))
    assert [(r["PARAMETER_CODE"], r["PARAMETER_VALUE"]) for r in ox.build_field_rows([fa, fb], {})] == [("Ordering customer (50K)", "X"), ("Beneficiary customer (59)", "Y")]


def test_cus_num_is_reference_and_message_type():
    message = {"message_reference": "REF123", "message_type": "MT103"}
    assert ox.cus_num(message) == "REF123-MT103"
    assert ox.cus_num(message, {"cus_num_format": "{type}{reference}"}) == "MT103REF123"
    assert ox.cus_num({"message_reference": "REF123"}) == "REF123"          # no type: no trailing '-'
    assert ox.cus_num({"message_type": "MT103"}) == ""
    assert ox.clean_config({"values": {"cus_num_format": ""}})["values"]["cus_num_format"] == "{reference}-{type}"
    with pytest.raises(ox.ExportError):
        ox.clean_config({"values": {"cus_num_format": "{type}"}})


def test_blocked_oracle_call_gives_a_clear_message():
    message = ox._oracle_message(Exception("DPY-4024: call timeout of 60000 ms exceeded"))
    assert "commit or roll back" in message


def test_send_gives_up_when_another_send_is_stuck(monkeypatch):
    exporter = ox.OracleExporter(ox.ExportSettings(ox.Path("unused.json")), lambda: None)
    monkeypatch.setattr(ox, "SEND_LOCK_WAIT_SECONDS", 0.1)
    exporter._send_lock.acquire()
    with pytest.raises(ox.ExportError, match="still running"):
        exporter.send_one(1)


def test_detected_message_is_sent_straight_away(tmp_path, monkeypatch):
    from sqlalchemy import create_engine, text as sql_text
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sql_text("CREATE TABLE screening_results (result_id INTEGER, message_id INTEGER, screening_status TEXT)"))
        conn.execute(sql_text("INSERT INTO screening_results VALUES (1, 7, 'CLEAR'), (2, 7, 'HIT'), (3, 8, 'CLEAR')"))
    store = type("Store", (), {"_qualified": staticmethod(lambda name: name)})()
    settings = ox.ExportSettings(tmp_path / "oracle_export.json")
    exporter = ox.OracleExporter(settings, lambda: None)
    monkeypatch.setattr(exporter, "_engine", lambda: (store, engine))
    sent = []
    monkeypatch.setattr(exporter, "send_one", lambda rid, config=None: sent.append(rid) or {"ok": True})

    assert exporter.send_detected(7) is None and sent == []          # automatic sending is off
    settings.path.write_text(ox.json.dumps({"enabled": True}), encoding="utf-8")
    assert exporter.send_detected(7) == {"ok": True} and sent == [2]  # the HIT result of message 7
    assert exporter.send_detected(8) is None and sent == [2]          # no detection: nothing sent
    settings.path.write_text(ox.json.dumps({"enabled": True, "send_from": "2999-01-01"}), encoding="utf-8")
    assert exporter.send_detected(7) is None


def test_notify_detected_does_nothing_without_the_sender(monkeypatch):
    exporter = ox.OracleExporter(ox.ExportSettings(ox.Path("unused.json")), lambda: None)
    exporter.notify_detected(7)        # not started (e.g. APP_ORACLE_EXPORT_LOOP=false): no task, no error
    assert not exporter._immediate


def test_parameter_code_is_business_name_and_code():
    assert ox.parameter_code("50K", "MT103") == "Ordering customer (50K)"
    assert ox.parameter_code("50", "MT700") == "Applicant (50)"                 # the type's own label
    assert ox.parameter_code("Dbtr", "pacs.008.001.08") == "Debtor (Dbtr)"
    assert ox.parameter_code("BIC", "MT103") == "Counterparty BIC (BIC)"
    assert ox.parameter_code("50K", "MT103", {"parameter_code_format": "{tag}"}) == "50K"
    long = ox.parameter_code("72", "MT103")
    assert len(long) <= 40 and long.endswith("(72)")
    assert len(ox.cus_num({"message_reference": "X" * 35, "message_type": "pacs.008.001.08"})) == 40
    with pytest.raises(ox.ExportError):
        ox.clean_config({"values": {"parameter_code_format": "fixed"}})


def test_mx_messages_use_the_mx_scenario_and_rule_codes():
    mx = sample_detail()
    mx["message"] = {"message_reference": "MSG-1", "message_type": "pacs.008.001.08"}
    customers, watchlist = ox.build_rows(mx, {"aml_rule_code": "999999"})
    assert customers[0]["AML_SCENARIO_CODE"] == 3000064 and customers[0]["CUS_NUM"] == "MSG-1-pacs.008.001.08"
    assert {row["AML_SCENARIO_CODE"] for row in watchlist} == {3000064}
    mx["result"]["screening_details"] = {"screened_fields": [{"tag": "Dbtr", "value": "QASEM SOLEIMANI"}]}
    field = ox.build_field_rows(mx, {"aml_rule_code": "999999"})[0]
    assert (field["AML_RULE_CODE"], field["AML_SCENARIO_CODE"], field["PARAMETER_CODE"]) == ("3000064", "3000064", "Debtor (Dbtr)")
    mt = sample_detail()                               # MT keeps its own codes
    assert ox.build_rows(mt, {})[0][0]["AML_SCENARIO_CODE"] == 3000063
    assert ox.is_mx_message({"message_type": "MTUNKNOWN", "raw_message": "<?xml version='1.0'?><Document/>"})


def test_mt_defaults_use_3000063():
    detail = sample_detail()
    detail["result"]["screening_details"] = {"screened_fields": [{"tag": "50K", "value": "X"}]}
    field = ox.build_field_rows(detail, {})[0]
    assert (field["AML_RULE_CODE"], field["AML_SCENARIO_CODE"]) == ("3000063", "3000063")
    assert ox.build_rows(detail, {})[0][0]["AML_SCENARIO_CODE"] == 3000063
