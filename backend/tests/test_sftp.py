"""Tests for SFTP configuration, connection, SWIFT MT message parsing, and routing."""
from copy import deepcopy
import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from backend.config import Settings
from backend.main import create_app
from backend.schemas import MTConfigurationUpdate, SFTPConfigUpdate
from backend.sftp_service import (
    DEFAULT_SFTP_CONFIG,
    check_sftp_connection,
    detect_message_type,
    detect_message_io,
    detect_message_bics,
    enrich_screening_fields_with_bics,
    apply_screening_context,
    ensure_remote_directories,
    extract_persisted_fields,
    extract_screening_fields,
    history_tracker,
    load_sftp_config,
    mask_sftp_config,
    save_sftp_config,
    screen_message_backend,
    split_party_value,
    sync_sftp_inbox,
)
import backend.sftp_service as sftp_service_module


SAMPLE_MT103_CLEAN = """{1:F01TESTUS33AXXX0000000000}{2:I103BANKDEFFXXXXN}{4:
:20:TRADEREF-1001
:23B:CRED
:32A:261118USD5000,00
:50K:/12345678
JOHN DOE
123 MAIN STREET
NEW YORK NY
:59:/98765432
JANE SMITH
456 BROADWAY
LONDON
:70:INVOICE PAYMENT
:71A:OUR
-}"""

SAMPLE_MT103_BLOCKED = """{1:F01TESTUS33AXXX0000000000}{2:I103BANKDEFFXXXXN}{4:
:20:TRADEREF-1002
:23B:CRED
:32A:261118USD9999,00
:50K:/12345678
OSAMA BIN LADEN
KABUL
AFGHANISTAN
:59:/98765432
BAD GUY
TEHRAN
:70:BLOCKED PAYMENT
:71A:OUR
-}"""


@pytest.fixture
def temp_sftp_config_file(tmp_path):
    config_file = tmp_path / "sftp_config.json"
    return config_file


@pytest.fixture(autouse=True)
def isolate_sftp_runtime_files(monkeypatch, tmp_path):
    monkeypatch.setattr(sftp_service_module, "DEFAULT_SFTP_CONFIG_PATH", tmp_path / "sftp_config.json")
    old_path = sftp_service_module.history_tracker.file_path
    old_records = sftp_service_module.history_tracker.records
    sftp_service_module.history_tracker.file_path = tmp_path / "sftp_history.json"
    sftp_service_module.history_tracker.records = []
    yield
    sftp_service_module.history_tracker.file_path = old_path
    sftp_service_module.history_tracker.records = old_records


def make_test_settings(**overrides):
    values = dict(
        aml_request_timeout=1,
        session_secret_key="test-secret-key-123",
        session_cookie_secure=False,
        app_users_in_memory=True,
        app_admin_username="admin",
        app_admin_password="Admin@123",
    )
    values.update(overrides)
    return Settings(**values)


def login_test_admin(client):
    csrf = client.get("/api/auth/csrf").json()["csrf_token"]
    response = client.post("/api/auth/login", headers={"X-CSRF-Token": csrf},
                           json={"username": "admin", "password": "Admin@123"})
    assert response.status_code == 200
    return csrf


# ── Configuration Tests ────────────────────────────────────────────────────────

def test_sftp_config_defaults(temp_sftp_config_file):
    cfg = load_sftp_config(temp_sftp_config_file)
    assert cfg["host"] == "127.0.0.1"
    assert cfg["port"] == 22
    assert cfg["input_dir"] == "/var/swift/1_CORE_TO_SWIFT"
    assert cfg["swift_to_core_dir"] == "/var/swift/2_SWIFT_TO_CORE"
    assert cfg["clean_to_core_dir"] == "/var/swift/3_CLEARED_TO_CORE"
    assert cfg["clean_to_swift_dir"] == "/var/swift/3_CLEARED_TO_SWIFT"
    assert cfg["blocked_dir"] == "/var/swift/5_REJECTED"
    assert "clean_dir" not in cfg


def test_sftp_config_save_and_reload(temp_sftp_config_file):
    new_data = {
        "host": "192.168.10.50",
        "port": 2222,
        "username": "bankuser",
        "password": "supersecretpassword",
        "input_dir": "/swift/in",
        "swift_to_core_dir": "/swift/to-core",
        "clean_to_core_dir": "/swift/cleared-to-core",
        "clean_to_swift_dir": "/swift/cleared-to-swift",
        "blocked_dir": "/swift/held",
        "auto_poll": True,
        "poll_interval_seconds": 30,
    }
    save_sftp_config(new_data, temp_sftp_config_file)

    loaded = load_sftp_config(temp_sftp_config_file)
    assert loaded["host"] == "192.168.10.50"
    assert loaded["port"] == 2222
    assert loaded["username"] == "bankuser"
    assert loaded["password"] == "supersecretpassword"
    assert loaded["input_dir"] == "/swift/in"
    assert loaded["swift_to_core_dir"] == "/swift/to-core"
    assert loaded["clean_to_core_dir"] == "/swift/cleared-to-core"
    assert loaded["clean_to_swift_dir"] == "/swift/cleared-to-swift"
    assert loaded["blocked_dir"] == "/swift/held"
    assert loaded["auto_poll"] is True
    assert loaded["poll_interval_seconds"] == 30


def test_sftp_config_masking(temp_sftp_config_file):
    data = {
        "host": "10.0.0.1",
        "username": "testuser",
        "password": "plainpassword123",
        "private_key": "-----BEGIN RSA PRIVATE KEY-----\nMIIE...",
    }
    save_sftp_config(data, temp_sftp_config_file)
    loaded = load_sftp_config(temp_sftp_config_file)

    masked = mask_sftp_config(loaded)
    assert masked["password"] == "••••••••"
    assert masked["has_password"] is True
    assert masked["has_private_key"] is True
    assert masked["private_key"] == "••••••••"


def test_sftp_config_preserve_password(temp_sftp_config_file):
    initial = {
        "host": "10.0.0.1",
        "username": "user1",
        "password": "secret_initial_pw",
    }
    save_sftp_config(initial, temp_sftp_config_file)

    # Now simulate GUI update sending masked password
    update_from_gui = {
        "host": "10.0.0.2",
        "username": "user1",
        "password": "••••••••",
    }
    save_sftp_config(update_from_gui, temp_sftp_config_file)

    reloaded = load_sftp_config(temp_sftp_config_file)
    assert reloaded["host"] == "10.0.0.2"
    assert reloaded["password"] == "secret_initial_pw"


# ── SWIFT MT Message Parser Tests ──────────────────────────────────────────────

def test_detect_message_type():
    assert detect_message_type("{1:F01BANKBEBBAXXX0000000000}{2:I103BANKDEFFXXXXN}{4:\n:20:123\n-}") == "MT103"
    assert detect_message_type("{1:F01BANKBEBBAXXX0000000000}{2:O202BANKDEFFXXXXN}{4:\n:20:123\n-}") == "MT202"
    assert detect_message_type("{1:F01BANKBEBBAXXX0000000000}{2:I103BANKDEFFXXXXN}{3:{119:STP}}{4:\n:20:123\n-}") == "MT103STP"
    assert detect_message_type("{1:F01BANKBEBBAXXX0000000000}{2:I202BANKDEFFXXXXN}{3:{119:COV}}{4:\n:20:123\n-}") == "MT202COV"
    assert detect_message_type("MT103\n:20:123\n-}") == "MT103"
    assert detect_message_type("garbage without an MT header") == "UNKNOWN"


def test_fields_are_extracted_only_from_block4():
    raw = "{1:F01BANKBEBBAXXX0000000000}{2:I103BANKDEFFXXXXN}{3:{108:REF:20:NOT_A_FIELD}}{4:\n:20:REAL\n:50K:JOHN DOE\n-}{5:{CHK:ABC}}"
    assert [item["tag"] for item in extract_persisted_fields(raw)] == ["20", "50"]
    config = {"types": {"MT103": {"enabled": True, "fields": ["50a:name"]}}}
    assert [item["value"] for item in extract_screening_fields(raw, "MT103", config)] == ["JOHN DOE"]


def test_detect_message_io():
    assert detect_message_io("{2:O202BANKDEFFXXXXN}") == "O"
    assert detect_message_io("{2:I202BANKDEFFXXXXN}") == "I"
    assert detect_message_io("MT202 without block 2") == "?"


def test_mt_settings_accept_bic_and_country_detection():
    config = MTConfigurationUpdate.model_validate({"types": {"MT103": {
        "enabled": True, "fields": [], "detect_bic": True, "detect_country": True
    }}}).model_dump()
    assert config["types"]["MT103"]["detect_bic"] is True
    assert config["types"]["MT103"]["detect_country"] is True


def test_message_bic_directory_enrichment_adds_bank_name_and_country():
    class Directory:
        def lookup_bic(self, bic):
            if bic != "DEUTDEFFXXX":
                return None
            return {"full_bic": bic, "bic8": "DEUTDEFF", "institution_name": "Deutsche Bank AG",
                    "country_name": "Germany", "iso_country": "DE", "city": "Frankfurt"}

    raw = "{2:I103DEUTDEFFXXXN}\n:50K:/123\nCUSTOMER NAME\n:57A:OTHERUS33XXX\n-}"
    mt_config = {"types": {"MT103": {"enabled": True, "fields": [],
                                       "detect_bic": True, "detect_country": True}}}
    selected = [{"field_tag": "50", "option": "K", "target": "name", "value": "CUSTOMER NAME"}]

    enriched, details = enrich_screening_fields_with_bics(raw, "MT103", mt_config, Directory(), selected)

    # One request per value, in this order: selected fields, bank name, bank country.
    assert [(item["target"], item["value"]) for item in enriched] == [
        ("name", "CUSTOMER NAME"), ("bank_name", "Deutsche Bank AG"), ("country", "Germany")]
    assert all("country" not in item for item in enriched)  # nothing is added to the "country" request field
    assert enriched[1]["bic_code"] == enriched[2]["bic_code"] == "DEUTDEFFXXX"
    assert details[0]["iso_country"] == "DE"
    body = {"name": "Germany", "country": ""}
    assert apply_screening_context(dict(body), enriched[2]) == body


def test_user_scenario_two_names_bank_and_country_make_four_requests_with_value_in_name():
    from backend.mt_screening import build_alternative_mt_aml_request

    class Directory:
        def lookup_bic(self, bic):
            return {"full_bic": "DEUTDEFFXXX", "institution_name": "Deutsche Bank AG",
                    "country_name": "Germany", "iso_country": "DE"} if bic == "DEUTDEFFXXX" else None

    template = {"customerType": "", "country": "", "city": "", "countryOfBirth": "", "state": "", "idNum": "",
                "dateOfBirth": "", "motherNameEnglish": "", "motherNameArabic": "", "name": "{name}",
                "listType": "", "minimumNameScore": "50", "filteredMethod": 3, "format": "xml"}
    raw = "{2:I103DEUTDEFFXXXN}{4:\n:50K:/1\nSENDER PERSON\n:59:/2\nRECEIVER PERSON\n-}"
    mt_config = {"types": {"MT103": {"enabled": True, "fields": ["50a:name", "59a:name"],
                                       "detect_bic": True, "detect_country": True}}}
    fields = extract_screening_fields(raw, "MT103", mt_config)
    fields, _ = enrich_screening_fields_with_bics(raw, "MT103", mt_config, Directory(), fields)
    bodies = [apply_screening_context(build_alternative_mt_aml_request(f["value"], template, 50), f) for f in fields]
    assert [b["name"] for b in bodies] == ["SENDER PERSON", "RECEIVER PERSON", "Deutsche Bank AG", "Germany"]
    for body in bodies:
        assert {k: v for k, v in body.items() if k != "name"} == {k: v for k, v in template.items() if k != "name"}


def test_mx_agents_in_same_country_screen_each_bank_once_and_the_country_once():
    from test_mx import PACS008

    banks = {"BANKGB2L": ("Bank of London", "United Kingdom"), "BANKDEFF": ("Frankfurt Bank", "Germany")}

    class Directory:
        def lookup_bic(self, bic):
            for prefix, (name, country) in banks.items():
                if bic.startswith(prefix):
                    return {"full_bic": bic, "institution_name": name, "country_name": country}
            return {"full_bic": bic, "institution_name": "Other Bank", "country_name": "Germany"}

    mx_config = {"types": {"pacs.008": {"enabled": True, "fields": [], "detect_bic": True, "detect_country": True}}}
    fields, resolved = enrich_screening_fields_with_bics(PACS008, "pacs.008", mx_config, Directory(), [])
    names = [f["value"] for f in fields if f["target"] == "bank_name"]
    countries = [f["value"] for f in fields if f["target"] == "country"]
    assert len(names) == len(set(names)) and len(countries) == len(set(countries))
    assert len(resolved) >= len(names)
    assert set(countries) <= {"United Kingdom", "Germany"}


def test_block1_bic_can_match_directory_by_bic8_when_branch_is_not_listed():
    class Directory:
        def lookup_bic(self, bic):
            assert bic == "ARABJOAXXX0"
            return {"full_bic": "ARABJOAXXXX", "bic8": "ARABJOAX", "institution_name": "ARAB BANK PLC",
                    "country_name": "JORDAN", "iso_country": "JO", "city": "AMMAN"}

    detected = detect_message_bics("{1:F01ARABJOAXXXX0000000000}{2:O103BANKDEFFXXXXN}", Directory())

    assert len(detected) == 1
    assert detected[0]["source"] == "Block 1 sender"
    assert detected[0]["bic_code"] == "ARABJOAXXX0"
    assert detected[0]["found"] is True
    assert detected[0]["match_type"] == "bic8"
    assert detected[0]["full_bic"] == "ARABJOAXXXX"


def test_block2_twelve_character_fin_address_normalizes_to_bic11():
    class Directory:
        def lookup_bic(self, bic):
            assert bic == "AFGUAFKAXXX"
            return {"full_bic": "AFGUAFKAXXX", "bic8": "AFGUAFKA",
                    "institution_name": "Example Bank", "country_name": "Afghanistan"}

    detected = detect_message_bics("{2:I103AFGUAFKATXXXN}", Directory())

    assert len(detected) == 1
    assert detected[0]["source"] == "Block 2 receiver"
    assert detected[0]["bic_code"] == "AFGUAFKAXXX"
    assert detected[0]["found"] is True


def test_extract_persisted_fields():
    fields = extract_persisted_fields(SAMPLE_MT103_CLEAN)
    assert len(fields) >= 6
    assert fields[0]["tag"] == "20"
    assert fields[0]["sequence"] == 1
    assert "TRADEREF" in fields[0]["original_value"]

    tag50k = next(f for f in fields if f["tag"] == "50")
    assert tag50k["option"] == "K"
    assert "JOHN DOE" in tag50k["original_value"]


def test_split_party_value():
    val = "/12345678\nJOHN DOE\n123 MAIN STREET\nBERLIN"
    parsed = split_party_value("50K", val)
    assert parsed["account"] == "12345678"
    assert parsed["name"] == "JOHN DOE"
    assert parsed["address"] == "123 MAIN STREET\nBERLIN"

    # Option F structured
    val_f = "/ACC888\n1/ACME CORP\n2/SUITE 100\n3/LONDON"
    parsed_f = split_party_value("50F", val_f)
    assert parsed_f["account"] == "ACC888"
    assert parsed_f["name"] == "ACME CORP"
    assert "SUITE 100" in parsed_f["address"]


def test_extract_screening_fields():
    screening_fields = extract_screening_fields(SAMPLE_MT103_CLEAN, "MT103")
    assert len(screening_fields) >= 2
    names = [f["value"] for f in screening_fields if f["target"] == "name"]
    assert "JOHN DOE" in names
    assert "JANE SMITH" in names


def test_extract_screening_fields_skips_unselected_or_disabled_type():
    assert extract_screening_fields(SAMPLE_MT103_CLEAN, "MT103", {
        "types": {"MT103": {"enabled": False, "fields": ["50a:name"]}}
    }) == []
    assert extract_screening_fields(SAMPLE_MT103_CLEAN, "MT103", {
        "types": {"MT202": {"enabled": True, "fields": ["50a:name"]}}
    }) == []


@pytest.mark.asyncio
async def test_sftp_unselected_mt_type_is_saved_and_marked_clean_without_screening():
    class Database:
        started = []
        finished = []

        def start_screening(self, raw, fields, message_type):
            self.started.append(message_type)
            return {"message_id": 41, "message_hash": "hash-41"}

        def finish_batch(self, message_id, status, count):
            self.finished.append((message_id, status, count))

    class AML:
        async def request_with_token(self, *args, **kwargs):
            raise AssertionError("Unselected MT must not be sent for screening")

    app_state = MagicMock()
    app_state.mt_config = {"minimum_score": 85, "types": {
        "MT202": {"enabled": False, "fields": ["50a:name"]}
    }}
    app_state.database = Database()
    app_state.aml = AML()
    app_state.integration_config = {"screening_api_mode": "primary"}

    report = await screen_message_backend(SAMPLE_MT103_CLEAN, "MT202", app_state)

    assert report["status"] == "CLEAN"
    assert report["field_count"] == 0
    assert app_state.database.started == ["MT202"]
    assert app_state.database.finished == [(41, "CLEAR", 0)]


@pytest.mark.asyncio
async def test_sftp_failed_matcher_request_is_saved_as_error_result():
    class Database:
        def __init__(self):
            self.saved = []
            self.batches = []

        def start_screening(self, raw, fields, message_type):
            return {"message_id": 77, "message_hash": "hash-77", "duplicate_message": False}

        def finish_screening(self, message_id, message_hash, response_status, response, screening_fields,
                             parsed_fields, error_description=None, request_body=None, screening_profile=None,
                             duplicate_check=None):
            self.saved.append((message_id, response_status, error_description, request_body))
            return {"screening_status": "ERROR" if error_description else "CLEAR"}

        def finish_batch(self, message_id, status, count):
            self.batches.append((message_id, status, count))

    class FailingAML:
        async def request_without_token(self, url, method, body, request_id="-"):
            raise ConnectionError("matcher unreachable")

    app_state = MagicMock()
    app_state.mt_config = {"minimum_score": 85, "types": {"MT103": {"enabled": True, "fields": ["50a:name"]}}}
    app_state.database = Database()
    app_state.aml = FailingAML()
    app_state.integration_config = {"alternative_screening_url": "http://matcher.test/match"}

    report = await screen_message_backend(SAMPLE_MT103_CLEAN, "MT103", app_state)

    saved = app_state.database.saved
    assert saved, "a failed request must still be written to screening_results"
    assert all(message_id == 77 and status == 0 and request_body for message_id, status, _, request_body in saved)
    assert all("ConnectionError" in error and "matcher unreachable" in error for _, _, error, _ in saved)
    assert report["status"] == "ERROR"
    assert app_state.database.batches == [(77, "ERROR", len(saved))]
    assert all(item["screening_status"] == "ERROR" for item in report["results"])


# ── SFTP Connection & Remote Operations Tests (Mocked) ─────────────────────────

@patch("backend.sftp_service.paramiko.SSHClient")
def test_test_sftp_connection_success(mock_ssh_cls):
    mock_ssh = MagicMock()
    mock_sftp = MagicMock()
    mock_ssh.open_sftp.return_value = mock_sftp
    mock_ssh_cls.return_value = mock_ssh

    # Make directories exist
    mock_stat = MagicMock()
    mock_stat.st_mode = 0o040755  # Directory
    mock_sftp.stat.return_value = mock_stat

    config = {
        "host": "test.sftp.com",
        "port": 22,
        "username": "user",
        "password": "pass",
        "input_dir": "/sftp/swift/inbox",
        "clean_to_core_dir": "/sftp/swift/cleared-to-core",
        "blocked_dir": "/sftp/swift/blocked",
    }
    result = check_sftp_connection(config)
    assert result["success"] is True
    assert "test.sftp.com" in result["message"]
    assert result["directories"]["input_dir"]["exists"] is True
    assert result["directories"]["clean_to_core_dir"]["exists"] is True


@patch("backend.sftp_service.paramiko.SSHClient")
def test_test_sftp_connection_failure(mock_ssh_cls):
    mock_ssh = MagicMock()
    mock_ssh.connect.side_effect = Exception("Connection refused by peer")
    mock_ssh_cls.return_value = mock_ssh

    config = {"host": "bad.host", "port": 22, "username": "u", "password": "p"}
    result = check_sftp_connection(config)
    assert result["success"] is False
    assert "Connection refused" in result["message"]


@patch("backend.sftp_service.paramiko.SSHClient")
def test_ensure_remote_directories(mock_ssh_cls):
    mock_ssh = MagicMock()
    mock_sftp = MagicMock()
    mock_ssh.open_sftp.return_value = mock_sftp
    mock_ssh_cls.return_value = mock_ssh

    mock_stat = MagicMock()
    mock_stat.st_mode = 0o040755
    mock_sftp.stat.return_value = mock_stat

    config = {
        "host": "test.sftp.com",
        "port": 22,
        "username": "u",
        "password": "p",
        "input_dir": "/swift/in",
        "swift_to_core_dir": "/swift/to-core",
        "clean_to_core_dir": "/swift/cleared-to-core",
        "clean_to_swift_dir": "/swift/cleared-to-swift",
        "blocked_dir": "/swift/blocked",
    }
    result = ensure_remote_directories(config)
    assert result["success"] is True
    assert "/swift/in" in result["directories"]


# ── SFTP Sync & Routing Tests (Mocked AML & SFTP) ─────────────────────────────

@pytest.mark.asyncio
@patch("backend.sftp_service.paramiko.SSHClient")
async def test_sftp_sync_routes_clean_and_blocked_messages(mock_ssh_cls):
    mock_ssh = MagicMock()
    mock_sftp = MagicMock()
    mock_ssh.open_sftp.return_value = mock_sftp
    mock_ssh_cls.return_value = mock_ssh

    # Stat for directory check
    dir_stat = MagicMock()
    dir_stat.st_mode = 0o040755
    mock_sftp.stat.return_value = dir_stat

    # Mock listdir_attr: 2 files in inbox
    file_clean = MagicMock()
    file_clean.filename = "msg_clean.txt"
    file_clean.st_size = 500
    file_clean.st_mtime = 1700000000
    file_clean.st_mode = 0o100644  # Regular file

    file_blocked = MagicMock()
    file_blocked.filename = "msg_blocked.txt"
    file_blocked.st_size = 600
    file_blocked.st_mtime = 1700000100
    file_blocked.st_mode = 0o100644

    mock_sftp.listdir_attr.side_effect = lambda path: [file_clean, file_blocked] if path == "/swift/inbox" else []

    # Mock file reading
    def mock_file_open(path, mode="r"):
        stream = MagicMock()
        if "msg_clean.txt" in path:
            stream.read.return_value = SAMPLE_MT103_CLEAN.encode("utf-8")
        elif "msg_blocked.txt" in path:
            stream.read.return_value = SAMPLE_MT103_BLOCKED.encode("utf-8")
        else:
            stream.read.return_value = b""

        # Context manager support
        cm = MagicMock()
        cm.__enter__.return_value = stream
        return cm

    mock_sftp.file.side_effect = mock_file_open

    # Mock written files tracker
    written_files = {}

    def mock_write(path, mode="w"):
        cm = MagicMock()
        stream = MagicMock()

        def capture_write(data):
            written_files[path] = data

        stream.write.side_effect = capture_write
        cm.__enter__.return_value = stream
        return cm

    # We can inspect write_text_file calls
    removed_files = []
    mock_sftp.remove.side_effect = lambda p: removed_files.append(p)

    # Mock app_state with AML client
    class MockAppAML:
        async def request_with_token(self, url, method, body, token, request_id="-"):
            name = body.get("name", "")
            if "OSAMA" in name or "BAD GUY" in name:
                # HIT!
                return 200, {
                    "summary": "Match found",
                    "headers": {},
                    "body": {"detections": [{"score": 95, "name": name, "list": "OFAC"}]}
                }
            # CLEAR!
            return 200, {
                "summary": "Clear",
                "headers": {},
                "body": {"detections": []}
            }

        async def request_without_token(self, url, method, body, request_id="-"):
            return await self.request_with_token(url, method, body, "", request_id)

    app_state = MagicMock()
    app_state.aml = MockAppAML()
    class MockDatabase:
        next_id = 1

        def start_screening(self, raw_message, parsed_fields, message_type):
            message_id = self.next_id
            self.next_id += 1
            return {"message_id": message_id, "message_hash": f"hash-{message_id}", "duplicate_message": False}

        def finish_screening(self, message_id, message_hash, response_status, response, screening_fields,
                             parsed_fields, error_description=None, request_body=None, screening_profile=None,
                             duplicate_check=None):
            if error_description:
                return {"screening_status": "ERROR"}
            hit = bool((response.get("body") or {}).get("detections"))
            return {"screening_status": "HIT" if hit else "CLEAR"}

        def finish_batch(self, message_id, status, request_count):
            return None

    app_state.database = MockDatabase()
    app_state.mt_config = {"minimum_score": 85, "types": {
        "MT103": {"enabled": True, "fields": ["50a:name", "59a:name", "70:full"]}
    }}
    app_state.integration_config = {
        "screening_api_mode": "primary",
        "alternative_base_url": "http://matcher.test:5001",
        "alternative_screening_url": "/match",
        "base_url": "http://127.0.0.1:8000",
        "screening_path": "/api/screening",
        "screening_method": "POST",
    }

    config = {
        "enabled": True,
        "swift_root_dir": "/swift",
        "host": "sftp.test.com",
        "port": 22,
        "username": "tester",
        "password": "pw",
        "input_dir": "/swift/inbox",
        "swift_to_core_dir": "/swift/to-core",
        "clean_to_swift_dir": "/swift/cleared-to-swift",
        "clean_to_core_dir": "/swift/cleared-to-core",
        "blocked_dir": "/swift/blocked",
        "error_dir": "/swift/error",
        "delete_after_processing": True,
        "file_pattern": "*.txt",
        "screening_mode": "primary",
    }

    result = await sync_sftp_inbox(app_state, config)

    assert result["success"] is True
    assert result["files_processed"] == 2
    assert result["clean_count"] == 1
    assert result["blocked_count"] == 0
    assert result["pending_count"] == 1
    assert result["error_count"] == 0

    clean_item = next(it for it in result["items"] if it["filename"] == "msg_clean.txt")
    assert clean_item["status"] == "CLEAN"
    assert clean_item["message_io"] == "I"
    assert clean_item["dest_path"] == "/swift/cleared-to-swift/msg_clean.txt"

    blocked_item = next(it for it in result["items"] if it["filename"] == "msg_blocked.txt")
    assert blocked_item["status"] == "ON_HOLD"
    assert blocked_item["dest_path"] == "/swift/4_ON_HOLD/msg_blocked.txt"

    # Verify both original inbox files were deleted after routing
    assert "/swift/inbox/msg_clean.txt" in removed_files
    assert "/swift/inbox/msg_blocked.txt" in removed_files


# ── FastApi API Endpoints Tests ───────────────────────────────────────────────

def test_sftp_configuration_page_returns_200():
    app = create_app(make_test_settings())
    client = TestClient(app)
    login_test_admin(client)
    # SFTP operations moved into System Configuration → Secure Transfer Gateway.
    response = client.get("/sftp-configuration", follow_redirects=False)
    assert response.status_code == 307
    assert response.headers["location"] == "/system-configuration#sftp"
    page = client.get("/system-configuration")
    assert page.status_code == 200
    assert 'id="gw-ops"' in page.text and 'id="ops-sync"' in page.text and 'id="sftp-save"' in page.text


def test_api_sftp_get_config():
    app = create_app(make_test_settings())
    client = TestClient(app)
    login_test_admin(client)
    response = client.get("/api/sftp/config")
    assert response.status_code == 200
    data = response.json()
    assert "config" in data
    assert "auto_poll_running" in data
    assert "stats" in data
    assert "input_dir" in data["config"]


def test_api_sftp_post_config_csrf_required():
    app = create_app(make_test_settings())
    client = TestClient(app)
    token = login_test_admin(client)
    # Missing CSRF should fail with 403
    payload = {
        "enabled": True,
        "host": "127.0.0.1",
        "port": 22,
        "auth_mode": "password",
        "username": "sftpuser",
        "input_dir": "/sftp/swift/inbox",
        "blocked_dir": "/sftp/swift/blocked",
    }
    response = client.post("/api/sftp/config", json=payload, cookies={"swift_csrf": token})
    assert response.status_code == 403


def test_api_sftp_post_config_success():
    app = create_app(make_test_settings())
    client = TestClient(app)
    csrf_res = client.get("/api/auth/csrf")
    token = csrf_res.json()["csrf_token"]
    login_test_admin(client)

    payload = {
        "enabled": True,
        "host": "10.20.30.40",
        "port": 2222,
        "auth_mode": "password",
        "username": "swift_admin",
        "password": "NewSecretPassword123!",
        "input_dir": "/var/swift/inbox",
        "blocked_dir": "/var/swift/blocked",
        "error_dir": "/var/swift/error",
        "auto_poll": False,
        "poll_interval_seconds": 45,
    }
    response = client.post(
        "/api/sftp/config",
        json=payload,
        headers={"X-CSRF-Token": token},
        cookies={"swift_csrf": token},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["saved"] is True
    assert data["config"]["host"] == "10.20.30.40"
    assert data["config"]["port"] == 2222
    assert data["config"]["password"] != "secret"


def test_api_sftp_config_can_be_saved_by_signed_in_admin():
    client = TestClient(create_app(make_test_settings()))
    csrf = login_test_admin(client)
    payload = {
        "enabled": True,
        "host": "sftp.example.test",
        "port": 22,
        "auth_mode": "password",
        "username": "swift_admin",
        "password": "secret",
        "input_dir": "/swift/inbox",
        "blocked_dir": "/swift/blocked",
        "auto_poll": False,
    }
    response = client.post("/api/sftp/config", json=payload,
                           headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200
    assert response.json()["saved"] is True


def test_api_sftp_connection_test_by_signed_in_admin(monkeypatch):
    import backend.main as main_module
    monkeypatch.setattr(main_module, "check_sftp_connection",
                        lambda config: {"success": True, "message": "Connection verified"})
    client = TestClient(create_app(make_test_settings()))
    csrf = login_test_admin(client)
    response = client.post("/api/sftp/test", json={"host": "sftp.example.test"},
                           headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200
    assert response.json()["success"] is True


def test_sftp_page_apis_work_for_signed_in_admin(monkeypatch):
    import backend.main as main_module
    async def fake_sync(state):
        return {"success": True, "message": "Sync complete"}
    monkeypatch.setattr(main_module, "sync_sftp_inbox", fake_sync)
    monkeypatch.setattr(main_module, "ensure_remote_directories",
                        lambda config: {"success": True, "message": "Directories ready"})
    app = create_app(make_test_settings())
    app.state.sftp_poller.start = lambda: None
    app.state.sftp_poller.stop = lambda: None
    client = TestClient(app)
    assert client.get("/api/sftp/files").status_code == 401
    csrf = login_test_admin(client)

    assert client.get("/api/sftp/files").status_code == 200
    assert client.get("/api/sftp/history").status_code == 200
    assert client.get("/api/sftp/review-queue").status_code == 200
    headers = {"X-CSRF-Token": csrf}
    assert client.post("/api/sftp/sync", headers=headers).status_code == 200
    assert client.post("/api/sftp/directories/create", headers=headers).status_code == 200
    assert client.post("/api/sftp/poll/toggle", headers=headers).status_code == 200


def test_api_sftp_history():
    app = create_app(make_test_settings())
    client = TestClient(app)
    login_test_admin(client)

    # Add a mock record
    history_tracker.add_record({
        "filename": "test_record.txt",
        "status": "CLEAN",
        "dest_path": "/swift/clean/test_record.txt",
        "message_type": "MT103",
        "detections_count": 0,
    })

    response = client.get("/api/sftp/history")
    assert response.status_code == 200
    data = response.json()
    assert "records" in data
    assert "stats" in data
    assert len(data["records"]) > 0
    assert data["records"][0]["filename"] == "test_record.txt"


# ── Archive retention ─────────────────────────────────────────────────────────

class FakeArchive:
    """Minimal stand-in for SFTPClientWrapper over an in-memory archive folder."""

    def __init__(self, files):
        self.files = dict(files)          # filename -> mtime
        self.deleted = []

    def list_files(self, remote_dir, patterns):
        import fnmatch
        return [{"filename": name, "size": 1, "modified": mtime, "path": f"{remote_dir}/{name}"}
                for name, mtime in self.files.items()
                if any(fnmatch.fnmatch(name.lower(), p.lower()) for p in patterns)]

    def delete_file(self, path):
        self.deleted.append(path)
        self.files.pop(path.rsplit("/", 1)[-1], None)


def test_purge_archive_deletes_only_matching_files_older_than_retention():
    from backend.sftp_service import purge_archive
    now = 1_800_000_000.0
    day = 86400
    archive = FakeArchive({
        "old.txt": now - 40 * day,
        "old.xml": now - 31 * day,
        "fresh.txt": now - 5 * day,
        "edge.txt": now - 30 * day + 60,     # just inside the window
        "notes.doc": now - 400 * day,        # does not match the patterns
    })
    result = purge_archive(archive, "/swift/7_ARCHIVE", 30, ["*.txt", "*.xml"], now=now)
    assert sorted(archive.deleted) == ["/swift/7_ARCHIVE/old.txt", "/swift/7_ARCHIVE/old.xml"]
    assert result["deleted_count"] == 2 and result["expired_count"] == 2
    assert "notes.doc" in archive.files and "fresh.txt" in archive.files and "edge.txt" in archive.files


def test_purge_archive_dry_run_counts_without_deleting():
    from backend.sftp_service import purge_archive
    now = 1_800_000_000.0
    archive = FakeArchive({"a.txt": now - 100 * 86400})
    result = purge_archive(archive, "/a", 10, ["*.txt"], now=now, dry_run=True)
    assert result["expired_count"] == 1 and result["deleted_count"] == 0
    assert archive.deleted == []


def test_retention_settings_are_saved_and_clamped(tmp_path):
    path = tmp_path / "sftp.json"
    save_sftp_config({**DEFAULT_SFTP_CONFIG, "archive_retention_enabled": True,
                      "archive_retention_days": 99999}, path)
    loaded = load_sftp_config(path)
    assert loaded["archive_retention_enabled"] is True
    assert loaded["archive_retention_days"] == 3650
    with pytest.raises(Exception):
        SFTPConfigUpdate(host="h", username="u", input_dir="/i", blocked_dir="/b", archive_retention_days=0)


def test_run_archive_cleanup_respects_switch_unless_forced(monkeypatch):
    from backend import sftp_service
    cfg = {**DEFAULT_SFTP_CONFIG, "enabled": True, "archive_retention_enabled": False}
    assert sftp_service.run_archive_cleanup(cfg)["success"] is False

    archive = FakeArchive({"x.txt": 0.0})
    archive.connect = lambda: None
    archive.close = lambda: None
    archive.dir_exists = lambda path: True
    monkeypatch.setattr(sftp_service, "SFTPClientWrapper", lambda config: archive)
    result = sftp_service.run_archive_cleanup(cfg, force=True)
    assert result["success"] is True and result["deleted_count"] == 1
