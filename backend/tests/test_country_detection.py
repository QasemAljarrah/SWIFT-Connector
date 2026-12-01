"""Local Country Detection: engine, pipeline policy and API."""
from fastapi.testclient import TestClient

from backend.country_detection import (build_index, clean_settings, combine, damerau_one, detect_countries,
                                       iban_valid, normalize)
from backend.country_service import CountryDetectionService, apply_country_policy
from backend.main import create_app
from backend.tests.test_sftp import login_test_admin, make_test_settings

RISK = [
    {"iso_alpha2": "IR", "iso_alpha3": "IRN", "country_name": "Iran", "risk_category": "Black List", "risk_level": "CRITICAL"},
    {"iso_alpha2": "KP", "iso_alpha3": "PRK", "country_name": "Democratic People's Republic of Korea (DPRK)",
     "risk_category": "Black List", "risk_level": "CRITICAL"},
    {"iso_alpha2": "SY", "iso_alpha3": "SYR", "country_name": "Syria", "risk_category": "Comprehensive Sanctions", "risk_level": "CRITICAL"},
    {"iso_alpha2": "AF", "iso_alpha3": "AFG", "country_name": "Afghanistan", "risk_category": "Grey List", "risk_level": "HIGH"},
    {"iso_alpha2": "OM", "iso_alpha3": "OMN", "country_name": "Oman", "risk_category": "Grey List", "risk_level": "HIGH"},
    {"iso_alpha2": "NA", "iso_alpha3": "NAM", "country_name": "Namibia", "risk_category": "Grey List", "risk_level": "HIGH"},
]
KNOWN = {"JO": "JORDAN", "DE": "GERMANY", "US": "UNITED STATES", "IR": "IRAN"}
CITIES = {"MASHHAD": "IR", "WINDHOEK": "NA"}
INDEX = build_index(RISK, KNOWN, [{"iso_alpha2": "IR", "alias": "Pars Land", "alias_type": "NAME"}], CITIES)


def mt(body: str, receiver: str = "DEUTDEFFXXXX") -> str:
    return "{1:F01JOBKJOAXAXXX0000000000}{2:I103" + receiver + "N}{4:\n" + body.strip("\n") + "\n-}"


def run(message: str, **settings):
    return detect_countries(message, INDEX, settings)


def hit(report, iso2):
    return next((item for item in report["countries"] if item["iso2"] == iso2), None)


# ── helpers ────────────────────────────────────────────────────────────────────

def test_helpers():
    assert normalize("Côte d'Ivoire, Abidjan") == "COTE DIVOIRE ABIDJAN"
    assert iban_valid("IR820540102680020817909002")
    assert not iban_valid("IR820540102680020817909003")
    assert damerau_one("AFGHANISTAN", "AFGANISTAN") and damerau_one("SYRIA", "SYIRA") and not damerau_one("OLIVIA", "BOLIVIAX")
    assert combine([70, 70]) == 91 and combine([]) == 0
    assert clean_settings({"min_confidence": 5})["min_confidence"] == 40


# ── signals ────────────────────────────────────────────────────────────────────

def test_receiver_bic_country_is_detected_and_held():
    report = run(mt(":20:REF1\n:59:/123\nJOHN SMITH\nBERLIN", receiver="MELIIRTHXXXX"))
    iran = hit(report, "IR")
    assert iran["is_hit"] and iran["action"] == "HOLD" and "BIC" in iran["sources"]
    assert report["action"] == "HOLD" and "Iran" in report["headline"]
    assert any(item["bic"] == "MELIIRTHXXX" for item in report["bics"])


def test_bic_directory_details_are_used():
    lookup = lambda bic: {"iso_country": "IR", "institution_name": "BANK MELLI IRAN", "city": "TEHRAN"} if bic.startswith("MELI") else None
    report = detect_countries(mt(":20:R\n:57A:MELIIRTH"), INDEX, {}, lookup)
    signal = hit(report, "IR")["signals"][0]
    assert signal["confidence"] == 100 and "BANK MELLI IRAN" in signal["text"]


def test_bic_detection_can_be_switched_off():
    report = run(mt(":20:R\n:57A:MELIIRTH"), detect_bic_country=False)
    assert hit(report, "IR") is None


def test_structured_codes_iban_and_currency():
    report = run(mt(":20:R\n:32A:250101SYP1000,\n:50F:/1234\n1/ALI\n3/KP/PYONGYANG\n:59:/IR820540102680020817909002\nX\n:77B:/BENEFRES/AF//"))
    assert "CURRENCY" in hit(report, "SY")["sources"]
    assert "STRUCTURED" in hit(report, "KP")["sources"]
    assert "STRUCTURED" in hit(report, "AF")["sources"]
    iban = [s for s in hit(report, "IR")["signals"] if s["source"] == "IBAN"][0]
    assert iban["confidence"] == 98


def test_names_aliases_custom_aliases_and_cities():
    report = run(mt(":20:R\n:70:GOODS FROM THE ISLAMIC REPUBLIC OF IRAN\n:72:/REC/DELIVERY TO PYONGYANG\n:59:/1\nACME\nPARS LAND"))
    assert hit(report, "IR")["is_hit"]
    assert hit(report, "KP")["is_hit"] is False or hit(report, "KP")["confidence"] >= 55  # city in narrative: weaker
    custom = [s for s in hit(report, "IR")["signals"] if "PARS LAND" in s["detail"]]
    assert custom


def test_disguised_spellings_are_caught():
    for text, iso2 in (("PAYMENT VIA I R A N", "IR"), ("SHIPMENT N0RTH KOREA", "KP"), ("AID FOR AFGANISTAN", "AF")):
        report = run(mt(f":20:R\n:70:{text}"))
        assert hit(report, iso2) and hit(report, iso2)["is_hit"], text


def test_person_named_like_a_country_is_not_a_hit():
    # OMAN/OMAR-style collisions: a party *name* line never counts an ambiguous single word.
    report = run(mt(":20:R\n:50K:/JO12\nCHAD OMAN SMITH\nAMMAN JORDAN"))
    assert hit(report, "OM") is None


def test_bare_two_letter_code_needs_a_second_clue():
    weak = run(mt(":20:R\n:59:/1\nJOHN\nPO BOX 5 NA"))
    assert hit(weak, "NA") and not hit(weak, "NA")["is_hit"]
    strong = run(mt(":20:R\n:59:/1\nJOHN\nWINDHOEK NA"))
    assert hit(strong, "NA")["is_hit"]


def test_signals_combine_and_ignore_list_and_actions():
    message = mt(":20:R\n:59:/1\nJOHN\nMASHHAD\n:70:ORIGIN IRANIAN")
    report = run(message)
    assert hit(report, "IR")["confidence"] > 90
    assert not hit(run(message, ignore_countries=["IR"]), "IR")["is_hit"]
    flagged = run(message, actions={"Black List": "FLAG"})
    assert flagged["action"] == "FLAG"


def test_sources_can_be_switched_off():
    report = run(mt(":20:R\n:32A:250101SYP1,\n:70:SYRIA"), sources={"currency": False, "country_names": False})
    assert hit(report, "SY") is None


def test_mx_message():
    xml = """<?xml version="1.0"?><Document xmlns="urn:iso:std:iso:20022:tech:xsd:pacs.008.001.08"><FIToFICstmrCdtTrf>
      <CdtTrfTxInf><IntrBkSttlmAmt Ccy="USD">10</IntrBkSttlmAmt>
      <CdtrAgt><FinInstnId><BICFI>BKSYSYDAXXX</BICFI></FinInstnId></CdtrAgt>
      <Cdtr><Nm>ACME</Nm><PstlAdr><TwnNm>KABUL</TwnNm><Ctry>AF</Ctry></PstlAdr></Cdtr>
      <CdtrAcct><Id><IBAN>IR820540102680020817909002</IBAN></Id></CdtrAcct>
      </CdtTrfTxInf></FIToFICstmrCdtTrf></Document>"""
    report = run(xml)
    assert report["message_family"] == "MX"
    assert {"SY", "AF", "IR"} <= {item["iso2"] for item in report["hits"]}
    assert hit(report, "AF")["signals"][0]["confidence"] == 98


def test_disabled_returns_nothing():
    assert run(mt(":20:R\n:70:IRAN"), enabled=False)["hits"] == []


# ── policy ─────────────────────────────────────────────────────────────────────

def test_hold_policy_sends_clean_message_to_review():
    report = run(mt(":20:R", receiver="MELIIRTHXXXX"))
    routed = apply_country_policy({"status": "CLEAN", "summary": "ok"}, report)
    assert routed["status"] == "BLOCKED" and routed["summary"].startswith("High-risk country")
    assert routed["country_check"]["hits"][0]["iso2"] == "IR"
    flagged = apply_country_policy({"status": "CLEAN", "summary": ""}, run(mt(":20:R", receiver="MELIIRTHXXXX"), actions={"Black List": "FLAG"}))
    assert flagged["status"] == "CLEAN"
    assert apply_country_policy({"status": "CLEAN"}, None)["country_check"] is None


# ── service and API ───────────────────────────────────────────────────────────

class FakeDB:
    def __init__(self):
        self.settings = None
        self.aliases = []
        self.recorded = []

    def load_country_settings(self):
        return self.settings

    def save_country_settings(self, config, user=None):
        self.settings = config

    def country_reference(self):
        return {"risk": RISK, "known": KNOWN, "cities": CITIES, "has_risk_table": True, "has_bic_table": True}

    def list_country_aliases(self):
        return self.aliases

    def add_country_alias(self, iso2, alias, alias_type, normalized, user=None):
        self.aliases.append({"alias_id": len(self.aliases) + 1, "iso_alpha2": iso2, "alias": alias, "alias_type": alias_type, "is_active": True})
        return {"alias_id": len(self.aliases)}

    def delete_country_alias(self, alias_id):
        before = len(self.aliases)
        self.aliases = [item for item in self.aliases if item["alias_id"] != alias_id]
        return len(self.aliases) < before

    def record_country_detections(self, message_id, message_type, reference, hits):
        self.recorded.append((message_id, reference, [item["iso2"] for item in hits]))
        return len(hits)

    def recent_country_detections(self, limit=25):
        return {"items": [], "stats": {"total": 0}, "top": []}

    def lookup_bic(self, bic):
        return None


def test_service_screen_records_hits(tmp_path):
    db = FakeDB()
    service = CountryDetectionService(db, tmp_path / "lcd.json")
    report = service.screen(mt(":20:TRN-9\n:70:PAYMENT TO SYRIA"), 7, "MT103")
    assert report["action"] == "HOLD"
    assert db.recorded == [(7, "TRN-9", ["SY"])]
    service.save_settings({"enabled": False})
    assert service.screen(mt(":20:R\n:70:SYRIA"), 8, "MT103") is None
    assert (tmp_path / "lcd.json").exists()


def test_alias_validation(tmp_path):
    service = CountryDetectionService(FakeDB(), tmp_path / "lcd.json")
    for iso2, alias, kind in (("I", "PERSIA", "NAME"), ("IR", "AB", "NAME"), ("IR", "PERSIA", "BAD")):
        try:
            service.add_alias(iso2, alias, kind)
        except ValueError:
            continue
        raise AssertionError((iso2, alias, kind))


def test_country_detection_api(tmp_path, monkeypatch):
    app = create_app(make_test_settings())
    db = FakeDB()
    app.state.database = db
    app.state.country_detection = CountryDetectionService(lambda: app.state.database, tmp_path / "lcd.json")
    client = TestClient(app)
    csrf = login_test_admin(client)
    headers = {"X-CSRF-Token": csrf}

    data = client.get("/api/country-detection").json()
    assert data["config"]["enabled"] is True and data["overview"]["risk_countries"] == len(RISK)
    # The "Excluded countries" picker lists every known country and marks the risk-list ones.
    picker = {item["iso2"]: item for item in data["overview"]["all_countries"]}
    codes = {row["iso_alpha2"] for row in RISK}
    assert codes <= set(picker) and all(picker[code]["on_list"] for code in codes)
    assert any(not item["on_list"] for item in picker.values())

    excluded = client.post("/api/country-detection", headers=headers,
                           json={**data["config"], "ignore_countries": ["ir", "IR", "XX1"]}).json()
    assert excluded["config"]["ignore_countries"] == ["IR"]
    tested = client.post("/api/country-detection/test", headers=headers,
                         json={"raw_message": ":59:/IR123\nALI\nTEHRAN IRAN\n"}).json()
    assert all(not hit["is_hit"] for hit in tested["countries"] if hit["iso2"] == "IR")

    saved = client.post("/api/country-detection", headers=headers,
                        json={**data["config"], "actions": {"Grey List": "HOLD"}, "min_confidence": 80}).json()
    assert saved["saved"] and saved["config"]["actions"] == {"Grey List": "HOLD"} and db.settings["min_confidence"] == 80

    report = client.post("/api/country-detection/test", headers=headers,
                         json={"raw_message": mt(":20:R\n:70:AID FOR AFGHANISTAN")}).json()
    assert report["hits"][0]["iso2"] == "AF" and report["action"] == "HOLD"
    assert client.post("/api/country-detection/test", headers=headers, json={"raw_message": " "}).status_code == 422

    assert client.post("/api/country-detection/aliases", headers=headers,
                       json={"iso2": "IR", "alias": "Persia Land", "alias_type": "NAME"}).status_code == 200
    assert client.get("/api/country-detection/aliases").json()["items"][0]["alias"] == "Persia Land"
    assert client.delete("/api/country-detection/aliases/1", headers=headers).status_code == 200
    assert client.delete("/api/country-detection/aliases/1", headers=headers).status_code == 404
    assert client.get("/api/country-detection/recent").status_code == 200
    # CSRF is required for changes.
    assert client.post("/api/country-detection", json={}).status_code in (400, 403)


# ── pipeline ──────────────────────────────────────────────────────────────────

import pytest
from unittest.mock import MagicMock

from backend.sftp_service import screen_message_backend


@pytest.mark.asyncio
async def test_pipeline_holds_clean_message_with_iranian_bank(tmp_path):
    class Database(FakeDB):
        def start_screening(self, raw, fields, message_type):
            return {"message_id": 51, "message_hash": "h51"}

        def finish_batch(self, message_id, status, count):
            pass

    db = Database()
    app_state = MagicMock()
    app_state.mt_config = {"minimum_score": 85, "types": {}}   # nothing selected for the external API
    app_state.database = db
    app_state.integration_config = {"screening_api_mode": "primary"}
    app_state.country_detection = CountryDetectionService(db, tmp_path / "lcd.json")

    report = await screen_message_backend(mt(":20:PIPE-1\n:57A:MELIIRTH"), "MT103", app_state)

    assert report["status"] == "BLOCKED"            # routed to the hold folder for review
    assert report["country_check"]["action"] == "HOLD"
    assert report["country_check"]["hits"][0]["iso2"] == "IR"
    assert db.recorded == [(51, "PIPE-1", ["IR"])]


def test_address_is_never_read_as_an_iban():
    report = run(mt(":20:R\n:59:/1\nJOHN\nNO 12 VALI ASR AVE"))
    assert all(signal["source"] != "IBAN" for item in report["countries"] for signal in item["signals"])
    grouped = run(mt(":20:R\n:59:/IR82 0540 1026 8002 0817 9090 02\nJOHN"))
    assert hit(grouped, "IR")["signals"][0]["source"] == "IBAN"
