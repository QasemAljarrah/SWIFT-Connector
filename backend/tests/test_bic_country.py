"""BIC -> country -> high-risk decision: resolution order, audit record, coverage and failure handling."""
import pytest

from backend.country_detection import (CountryCheckError, build_index, clean_settings, code_for_name, detect_countries,
                                       normalize_bic, resolve_bic)
from backend.country_service import BicDirectory, CountryDetectionService, apply_country_policy

RISK = [
    {"iso_alpha2": "IR", "iso_alpha3": "IRN", "country_name": "Iran", "risk_category": "Black List", "risk_level": "CRITICAL"},
    {"iso_alpha2": "SY", "iso_alpha3": "SYR", "country_name": "Syria", "risk_category": "Black List", "risk_level": "CRITICAL"},
    {"iso_alpha2": "KP", "iso_alpha3": "PRK", "country_name": "North Korea", "risk_category": "Black List", "risk_level": "CRITICAL"},
    {"iso_alpha2": "VG", "iso_alpha3": "VGB", "country_name": "British Virgin Islands", "risk_category": "Grey List", "risk_level": "HIGH"},
]
KNOWN = {"DE": "GERMANY", "JO": "JORDAN", "GB": "UNITED KINGDOM", "GG": "GUERNSEY", "XK": "KOSOVO"}
INDEX = build_index(RISK, KNOWN, [], {})

ROWS = [  # a small bank file, as loaded in the database
    {"full_bic": "MELIIRTHXXX", "iso_country": "IR", "institution_name": "BANK MELLI IRAN", "city": "TEHRAN",
     "country_name": "IRAN, ISLAMIC REPUBLIC OF"},
    {"full_bic": "MELIIRTH123", "iso_country": "IR", "institution_name": "BANK MELLI IRAN", "city": "MASHHAD",
     "country_name": "IRAN, ISLAMIC REPUBLIC OF"},
    {"full_bic": "CBSYSYDAXXX", "iso_country": "SY", "institution_name": "CENTRAL BANK OF SYRIA", "city": "DAMASCUS",
     "country_name": "SYRIAN ARAB REPUBLIC"},
    {"full_bic": "DEUTDEFFXXX", "iso_country": "DE", "institution_name": "DEUTSCHE BANK", "city": "FRANKFURT",
     "country_name": "GERMANY"},
    {"full_bic": "RAIFXKPRXXX", "iso_country": "XK", "institution_name": "RAIFFEISEN BANK KOSOVO", "city": "PRISTINA",
     "country_name": "KOSOVO, REPUBLIC OF"},
    {"full_bic": "ODDBDEFFXXX", "iso_country": "DE", "institution_name": "ODD BANK", "city": "DAMASCUS",
     "country_name": "SYRIAN ARAB REPUBLIC"},          # file country disagrees with the BIC code
    {"full_bic": "VGBKVGVGXXX", "iso_country": "VG", "institution_name": "VIRGIN BANK", "city": "ROAD TOWN",
     "country_name": "VIRGIN ISLANDS, BRITISH"},
    {"full_bic": "GUERGGSPXXX", "iso_country": "GG", "institution_name": "GUERNSEY BANK", "city": "ST PETER PORT",
     "country_name": "GUERNSEY"},
    {"full_bic": "not a bic", "iso_country": "", "institution_name": "CORRUPT ROW", "city": "", "country_name": ""},
]
DIRECTORY = BicDirectory.build(ROWS, version=(len(ROWS), "t0"))


def mt(body: str, receiver: str = "DEUTDEFFXXXX") -> str:
    return "{1:F01JOBKJOAXAXXX0000000000}{2:I103" + receiver + "N}{4:\n" + body.strip("\n") + "\n-}"


@pytest.mark.parametrize("value, header, expected", [
    ("MELIIRTH", False, "MELIIRTH"),
    ("MELIIRTHXXX", False, "MELIIRTHXXX"),
    (" meli irth xxx ", False, "MELIIRTHXXX"),          # lower case and spaces
    ("MELIIRTHAXXX", True, "MELIIRTHXXX"),              # 12-character header address
    ("MELIIRTHAXXX", False, None),                      # 12 characters outside a header: not a BIC
    ("MELIIRT", False, None),
    ("1ELIIRTH", False, None),                          # bank code must be letters
    ("MELI1RTH", False, None),                          # country code must be letters
    ("", False, None),
])
def test_normalize_bic(value, header, expected):
    assert normalize_bic(value, header) == expected


@pytest.mark.parametrize("bic, status, country, source, conflict", [
    ("MELIIRTHXXX", "FOUND", "IR", "BIC_FILE", False),
    ("meliirthxxx", "FOUND", "IR", "BIC_FILE", False),
    ("MELIIRTH", "FOUND_BY_BIC8", "IR", "BIC_FILE", False),         # BIC8 -> head office
    ("MELIIRTH999", "FOUND_BY_BIC8", "IR", "BIC_FILE", False),      # unknown branch -> head office
    ("BKMTIRTHXXX", "NOT_IN_DIRECTORY", "IR", "BIC_CODE", False),   # not in the file: country from the BIC itself
    ("RAIFXKPRXXX", "FOUND", "XK", "BIC_FILE", False),              # Kosovo (SWIFT code XK) via the name alias data
    ("ODDBDEFFXXX", "FOUND", "SY", "BIC_FILE", True),               # file says Syria, BIC code says Germany
    ("ABCDZZ22XXX", "NOT_IN_DIRECTORY", None, None, False),         # unknown country code -> unresolved
    ("XX", "INVALID", None, None, False),
])
def test_resolution_order_and_record(bic, status, country, source, conflict):
    record = resolve_bic(":57A:", bic, INDEX, DIRECTORY.lookup)
    assert (record["status"], record["country"], record["source"], record["conflict"]) == (status, country, source, conflict)


@pytest.mark.parametrize("name, code", [
    ("IRAN, ISLAMIC REPUBLIC OF", "IR"), ("Iran", "IR"), ("  iran  ", "IR"),
    ("RUSSIAN FEDERATION", "RU"), ("Russia", "RU"), ("TURKIYE", "TR"), ("Turkey", "TR"),
    ("MYANMAR", "MM"), ("BURMA", "MM"), ("SYRIAN ARAB REPUBLIC", "SY"), ("Syria", "SY"),
    ("KOREA, DEMOCRATIC PEOPLE'S REPUBLIC OF", "KP"), ("North Korea", "KP"),
    ("COTE D'IVOIRE", "CI"), ("Côte d’Ivoire", "CI"), ("Ivory Coast", "CI"),
    ("KOSOVO, REPUBLIC OF", "XK"), ("ST HELENA,ASCENSION AND TRISTAN DA CUNHA", "SH"),
    ("VIRGIN ISLANDS, BRITISH", "VG"), ("NOWHERELAND", None), ("", None),
])
def test_country_names_become_one_code(name, code):
    assert code_for_name(name) == code


def test_every_bic_in_a_message_gets_a_decision():
    message = mt(":20:REF\n:52A:CBSYSYDAXXX\n:56A:/DE123\nDEUTDEFFXXX\n:57A:BANK OF NOWHERE\n:59:/1\nJOHN", receiver="MELIIRTHXXXX")
    report = detect_countries(message, INDEX, {"detect_message_countries": False}, DIRECTORY.lookup)
    decisions = {record["bic"]: (record["decision"], record["source"]) for record in report["bics"]}
    assert decisions["MELIIRTHXXX"] == ("HIT", "BIC_FILE")          # block 2 receiver
    assert decisions["CBSYSYDAXXX"] == ("HIT", "BIC_FILE")
    assert decisions["DEUTDEFFXXX"] == ("CLEAR", "BIC_FILE")
    assert decisions["JOBKJOAXXXX"] == ("CLEAR", "BIC_CODE")        # block 1, not in the file
    assert decisions["BANKOFNOWHERE"][0] == "UNRESOLVED"           # malformed BIC in :57A: is not skipped
    assert {hit["iso2"] for hit in report["hits"]} == {"IR", "SY"} and report["action"] == "HOLD"
    assert report["unresolved_bics"] == ["BANKOFNOWHERE"] and "unresolved" in report["headline"]


@pytest.mark.parametrize("body, bic", [
    (":50G:/123456\nMELIIRTHXXX", "MELIIRTHXXX"),                   # MT101 ordering customer, option G
    (":95P::DEAG//MELIIRTHXXX", "MELIIRTHXXX"),                     # MT5xx party
    (":72:/INS/MELIIRTH", "MELIIRTH"),                              # instructing institution codeword
    (":57A:meliirthxxx", "MELIIRTHXXX"),                            # lower case
    (":57A://FW123456789\nMELIIRTHXXX", "MELIIRTHXXX"),             # clearing code line first
])
def test_bic_bearing_fields_are_all_read(body, bic):
    report = detect_countries(mt(":20:R\n" + body), INDEX, {"detect_message_countries": False}, DIRECTORY.lookup)
    record = next(record for record in report["bics"] if record["bic"] == bic)
    assert record["decision"] == "HIT" and record["country"] == "IR"


def test_conflicting_sources_flag_the_listed_country():
    report = detect_countries(mt(":20:R\n:57A:ODDBDEFFXXX"), INDEX, {"detect_message_countries": False}, DIRECTORY.lookup)
    record = next(record for record in report["bics"] if record["bic"] == "ODDBDEFFXXX")
    assert record["conflict"] and record["file_country"] == "SY" and record["bic_country"] == "DE"
    assert record["decision"] == "HIT" and "SY" in {hit["iso2"] for hit in report["hits"]}


def test_territories_match_their_own_code_not_the_sovereign():
    report = detect_countries(mt(":20:R\n:57A:VGBKVGVGXXX\n:56A:GUERGGSPXXX"), INDEX, {"detect_message_countries": False},
                              DIRECTORY.lookup)
    decisions = {record["bic"]: record["decision"] for record in report["bics"]}
    assert decisions["VGBKVGVGXXX"] == "HIT"          # British Virgin Islands is itself on the list
    assert decisions["GUERGGSPXXX"] == "CLEAR"        # Guernsey is not covered by a 'GB' entry


def test_excluded_and_unresolved_decisions():
    report = detect_countries(mt(":20:R", receiver="MELIIRTHXXXX"), INDEX,
                              {"detect_message_countries": False, "ignore_countries": ["IR"]}, DIRECTORY.lookup)
    assert next(r for r in report["bics"] if r["bic"] == "MELIIRTHXXX")["decision"] == "EXCLUDED" and not report["hits"]
    unresolved = detect_countries(mt(":20:R\n:57A:ABCDZZ22XXX"), INDEX, {"detect_message_countries": False}, DIRECTORY.lookup)
    assert unresolved["action"] == "FLAG" and unresolved["unresolved_bics"] == ["ABCDZZ22XXX"]
    routed = apply_country_policy({"status": "CLEAN", "summary": "ok"}, unresolved)
    assert routed["status"] == "CLEAN" and routed["summary"].startswith("BIC country unresolved")
    assert routed["country_check"]["unresolved_bics"] == ["ABCDZZ22XXX"]


def test_sensitivity_can_never_drop_a_bic_that_is_not_in_the_file():
    assert clean_settings({"min_confidence": 100})["min_confidence"] == 95
    report = detect_countries(mt(":20:R\n:57A:BKMTIRTHXXX"), INDEX, {"min_confidence": 100, "detect_message_countries": False},
                              DIRECTORY.lookup)
    assert "IR" in {hit["iso2"] for hit in report["hits"]}


# ── service: in-memory BIC file, reloads, failures ───────────────────────────

class Store:
    def __init__(self, rows, risk=RISK):
        self.rows, self.risk, self.version, self.reads, self.fail = list(rows), list(risk), 1, 0, False
        self.recorded = []

    def load_country_settings(self):
        return {"detect_message_countries": False}

    def country_reference(self):
        if self.fail:
            raise RuntimeError("database down")
        return {"risk": self.risk, "known": KNOWN, "cities": {}, "has_risk_table": True, "has_bic_table": True}

    def list_country_aliases(self):
        return []

    def bic_directory_version(self):
        if self.fail:
            raise RuntimeError("database down")
        return (len(self.rows), self.version)

    def bic_directory_rows(self):
        self.reads += 1
        return self.rows

    def record_country_detections(self, message_id, message_type, reference, hits):
        self.recorded.append([hit["iso2"] for hit in hits])


def test_directory_is_read_once_and_reloaded_when_the_file_changes(tmp_path, monkeypatch):
    import backend.country_service as service_module
    store = Store(ROWS[:4])
    service = CountryDetectionService(store, tmp_path / "lcd.json")
    for _ in range(3):
        service.screen(mt(":20:R\n:57A:CBSYSYDAXXX"), 1, "MT103")
    assert store.reads == 1                                        # one bulk read, then memory
    monkeypatch.setattr(service_module, "DIRECTORY_CHECK_SECONDS", 0)
    store.rows = ROWS[:3]                                          # a new BIC file without Deutsche Bank
    store.version = 2
    report = service.screen(mt(":20:R\n:57A:DEUTDEFFXXX"), 2, "MT103")
    assert store.reads == 2
    assert next(r for r in report["bics"] if r["bic"] == "DEUTDEFFXXX")["status"] == "NOT_IN_DIRECTORY"


def test_risk_list_reload_is_used_after_invalidate(tmp_path):
    store = Store(ROWS, risk=RISK[1:])                             # Iran not listed yet
    service = CountryDetectionService(store, tmp_path / "lcd.json")
    assert not service.screen(mt(":20:R", receiver="MELIIRTHXXXX"), 1, "MT103")["hits"]
    store.risk = RISK
    service.invalidate()
    assert service.screen(mt(":20:R", receiver="MELIIRTHXXXX"), 2, "MT103")["hits"][0]["iso2"] == "IR"


def test_empty_bic_file_falls_back_to_the_bic_code(tmp_path):
    service = CountryDetectionService(Store([]), tmp_path / "lcd.json")
    report = service.screen(mt(":20:R", receiver="MELIIRTHXXXX"), 1, "MT103")
    record = next(r for r in report["bics"] if r["bic"] == "MELIIRTHXXX")
    assert (record["status"], record["source"], record["decision"]) == ("NOT_IN_DIRECTORY", "BIC_CODE", "HIT")


def test_corrupt_rows_are_skipped_and_head_office_preferred():
    assert "NOTABIC" not in " ".join(DIRECTORY.by_bic)
    assert DIRECTORY.by_bic8["MELIIRTH"][0] == "MELIIRTHXXX"


def test_country_check_failure_holds_the_message(tmp_path):
    store = Store(ROWS)
    store.fail = True
    report = CountryDetectionService(store, tmp_path / "lcd.json").screen(mt(":20:R"), 9, "MT103")
    assert report["error"] and report["action"] == "HOLD"
    routed = apply_country_policy({"status": "CLEAN", "summary": "ok"}, report)
    assert routed["status"] == "BLOCKED" and routed["summary"].startswith("Country check could not run")


def test_a_failing_single_lookup_is_not_swallowed():
    def broken(_bic):
        raise ConnectionError("lost")
    with pytest.raises(CountryCheckError):
        resolve_bic(":57A:", "MELIIRTHXXX", INDEX, broken)


def test_audit_line_per_bic(tmp_path, caplog):
    caplog.set_level("INFO", logger="swift_connector.country_audit")
    CountryDetectionService(Store(ROWS), tmp_path / "lcd.json").screen(mt(":20:R\n:57A:CBSYSYDAXXX"), 5, "MT103")
    lines = [r.getMessage() for r in caplog.records if r.name == "swift_connector.country_audit"]
    assert any("bic=CBSYSYDAXXX" in line and "source=BIC_FILE" in line and "decision=HIT" in line for line in lines)
    assert any("bic=DEUTDEFFXXX" in line and "decision=CLEAR" in line for line in lines)
