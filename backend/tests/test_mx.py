"""Tests for ISO 20022 (MX) parsing, settings validation and screening."""
import pytest
from fastapi.testclient import TestClient

from backend.main import create_app
from backend.mt_catalog import normalize_type, resolve_configured_type, valid_field_keys
from backend.mx_parser import (MXParseError, detect_mx_type, extract_mx_persisted_fields,
                               mx_agent_bics, mx_metadata, parse_xml)
from backend.schemas import MTConfigurationUpdate
from backend.session_manager import InMemorySessionStore
from backend.sftp_service import detect_message_type, extract_screening_fields

from test_auth import MockAML, MockDatabase, make_settings, sign_in

PACS008 = """<?xml version="1.0" encoding="UTF-8"?>
<Envelope>
<AppHdr xmlns="urn:iso:std:iso:20022:tech:xsd:head.001.001.02">
  <Fr><FIId><FinInstnId><BICFI>BANKGB2LXXX</BICFI></FinInstnId></FIId></Fr>
  <To><FIId><FinInstnId><BICFI>BANKDEFFXXX</BICFI></FinInstnId></FIId></To>
  <BizMsgIdr>MSG-0001</BizMsgIdr>
  <MsgDefIdr>pacs.008.001.08</MsgDefIdr>
</AppHdr>
<Document xmlns="urn:iso:std:iso:20022:tech:xsd:pacs.008.001.08">
 <FIToFICstmrCdtTrf>
  <GrpHdr><MsgId>MSG-0001</MsgId><NbOfTxs>1</NbOfTxs></GrpHdr>
  <CdtTrfTxInf>
   <PmtId><InstrId>I1</InstrId><EndToEndId>E2E1</EndToEndId><UETR>eb6305c9-1f7f-49de-aed0-16487c27b42d</UETR></PmtId>
   <Dbtr><Nm>JOHN DOE</Nm><PstlAdr><StrtNm>MAIN STREET</StrtNm><TwnNm>LONDON</TwnNm><Ctry>GB</Ctry></PstlAdr></Dbtr>
   <DbtrAcct><Id><IBAN>GB29NWBK60161331926819</IBAN></Id></DbtrAcct>
   <DbtrAgt><FinInstnId><BICFI>BANKGB2LXXX</BICFI></FinInstnId></DbtrAgt>
   <CdtrAgt><FinInstnId><BICFI>BANKDEFFXXX</BICFI></FinInstnId></CdtrAgt>
   <Cdtr><Nm>ACME TRADING GMBH</Nm><PstlAdr><AdrLine>HAUPTSTRASSE 1</AdrLine><AdrLine>BERLIN</AdrLine><Ctry>DE</Ctry></PstlAdr></Cdtr>
   <CdtrAcct><Id><Othr><Id>998877</Id></Othr></Id></CdtrAcct>
   <RmtInf><Ustrd>INVOICE 42</Ustrd></RmtInf>
  </CdtTrfTxInf>
 </FIToFICstmrCdtTrf>
</Document>
</Envelope>"""

PACS009_COV = """<Document xmlns="urn:iso:std:iso:20022:tech:xsd:pacs.009.001.08">
 <FICdtTrf><GrpHdr><MsgId>COV-1</MsgId></GrpHdr>
  <CdtTrfTxInf>
   <Dbtr><FinInstnId><BICFI>BANKGB2L</BICFI><Nm>BANK OF LONDON</Nm></FinInstnId></Dbtr>
   <Cdtr><FinInstnId><BICFI>BANKDEFF</BICFI></FinInstnId></Cdtr>
   <UndrlygCstmrCdtTrf>
    <Dbtr><Nm>UNDERLYING PAYER</Nm></Dbtr>
    <Cdtr><Nm>UNDERLYING PAYEE</Nm></Cdtr>
   </UndrlygCstmrCdtTrf>
  </CdtTrfTxInf>
 </FICdtTrf>
</Document>"""


def test_detects_mx_types_from_header_namespace_and_root():
    assert detect_message_type(PACS008) == "pacs.008"
    assert detect_mx_type(PACS009_COV) == "pacs.009COV"
    bare = "<Document><BkToCstmrStmt><GrpHdr><MsgId>S1</MsgId></GrpHdr></BkToCstmrStmt></Document>"
    assert detect_mx_type(bare) == "camt.053"
    unknown = '<Document xmlns="urn:iso:std:iso:20022:tech:xsd:acmt.007.001.03"><AcctOpngReq/></Document>'
    assert detect_mx_type(unknown) == "MX-Other"


def test_rejects_doctype_and_entities():
    with pytest.raises(MXParseError):
        parse_xml('<!DOCTYPE x [<!ENTITY a "b">]><Document>&a;</Document>')
    assert detect_message_type('<!DOCTYPE x><Document/>') == "UNKNOWN"


def test_screening_fields_extract_name_address_account():
    config = {"types": {"pacs.008": {"enabled": True, "detect_country": True,
                                     "fields": ["Dbtr:name", "Cdtr:name", "Cdtr:address", "Dbtr:account", "RmtInf:full"]}}}
    fields = extract_screening_fields(PACS008, "pacs.008", config)
    by_key = {(item["field_tag"], item["target"]): item for item in fields}
    assert by_key[("Dbtr", "name")]["value"] == "JOHN DOE"
    assert "country" not in by_key[("Dbtr", "name")]  # countries are screened as their own requests
    assert by_key[("Cdtr", "name")]["value"] == "ACME TRADING GMBH"
    assert "HAUPTSTRASSE 1" in by_key[("Cdtr", "address")]["value"]
    assert by_key[("Dbtr", "account")]["value"] == "GB29NWBK60161331926819"
    assert by_key[("RmtInf", "full")]["value"] == "INVOICE 42"


def test_cover_underlying_parties_are_not_double_counted():
    config = {"types": {"pacs.009COV": {"enabled": True, "fields": ["Dbtr:name", "UDbtr:name", "UCdtr:name"]}}}
    values = [(f["field_tag"], f["value"]) for f in extract_screening_fields(PACS009_COV, "pacs.009COV", config)]
    assert values == [("Dbtr", "BANK OF LONDON"), ("UDbtr", "UNDERLYING PAYER"), ("UCdtr", "UNDERLYING PAYEE")]


def test_disabled_mx_type_is_not_screened():
    config = {"types": {"pacs.008": {"enabled": False, "fields": ["Dbtr:name"]}}}
    assert extract_screening_fields(PACS008, "pacs.008", config) == []


def test_metadata_bics_and_persisted_fields():
    meta = mx_metadata(PACS008)
    assert meta["message_reference"] == "MSG-0001"
    assert meta["uetr"] == "eb6305c9-1f7f-49de-aed0-16487c27b42d"
    assert meta["sender_bic"] == "BANKGB2LXXX" and meta["receiver_bic"] == "BANKDEFFXXX"
    assert {item["bic_code"] for item in mx_agent_bics(PACS008)} == {"BANKGB2LXXX", "BANKDEFFXXX"}
    persisted = extract_mx_persisted_fields(PACS008)
    assert persisted[0]["sequence"] == 1
    assert all(len(item["tag"]) <= 20 for item in persisted)
    assert any(item["original_value"] == "JOHN DOE" for item in persisted)


def test_settings_accept_mx_types_case_insensitively():
    assert normalize_type("PACS.008.001.10") == "pacs.008"
    assert "UDbtr:name" in valid_field_keys("pacs.009COV")
    config = MTConfigurationUpdate.model_validate(
        {"types": {"pacs.008": {"enabled": True, "fields": ["Dbtr:name"]}, "MT103": {"enabled": True, "fields": ["59a:name"]}}})
    assert set(config.types) == {"pacs.008", "MT103"}
    with pytest.raises(ValueError):
        MTConfigurationUpdate.model_validate({"types": {"pacs.008": {"enabled": True, "fields": ["59a:name"]}}})


def test_variant_falls_back_to_base_type_settings():
    config = {"types": {"MT103": {"enabled": True, "fields": ["50a:name"]},
                        "pacs.009": {"enabled": True, "fields": ["Dbtr:name"]}}}
    assert resolve_configured_type("MT103STP", config) == "MT103"
    assert resolve_configured_type("pacs.009COV", config) == "pacs.009"
    assert resolve_configured_type("MT202", config) == "MT202"
    config["types"]["Other"] = {"enabled": True, "fields": ["59a:name"]}
    assert resolve_configured_type("MT202", config) == "Other"


def _client():
    database = MockDatabase()
    aml = MockAML()
    client = TestClient(create_app(make_settings(), aml, InMemorySessionStore(), database))
    csrf = sign_in(client)
    return client, csrf, aml, database


def test_screen_message_endpoint_screens_mx_with_one_request_per_field():
    client, csrf, aml, database = _client()
    client.app.state.mt_config = {"minimum_score": 80, "types": {
        "pacs.008": {"enabled": True, "fields": ["Dbtr:name", "Cdtr:name"]}}}
    response = client.post("/api/aml/screen-message", headers={"X-CSRF-Token": csrf},
                           json={"raw_message": PACS008})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["message"]["family"] == "MX" and body["message"]["detected_type"] == "pacs.008"
    assert [req[2]["name"] for req in aml.unauthenticated_requests] == ["JOHN DOE", "ACME TRADING GMBH"]
    assert all(req[2]["minimumNameScore"] == "80" for req in aml.unauthenticated_requests)
    assert database.started[0][2] == "pacs.008"


def test_mt_variant_is_screened_when_only_base_type_is_configured():
    client, csrf, aml, _database = _client()
    client.app.state.mt_config = {"minimum_score": 85, "types": {"MT103": {"enabled": True, "fields": ["50a:name"]}}}
    raw = "{2:I103BANKBEBBXXXXN}{3:{119:STP}}{4:\r\n:50K:/ACC-1\r\nORDERED PERSON\r\n-}"
    response = client.post("/api/aml/screen-mt", headers={"X-CSRF-Token": csrf},
                           json={"raw_message": raw, "message_type": "MT103"})
    assert response.status_code == 200, response.text
    assert [req[2]["name"] for req in aml.unauthenticated_requests] == ["ORDERED PERSON"]


def test_preview_endpoint_reports_fields_without_calling_matcher():
    client, csrf, aml, _database = _client()
    client.app.state.mt_config = {"minimum_score": 85, "types": {"pacs.008": {"enabled": True, "fields": ["Cdtr:name"]}}}
    response = client.post("/api/messages/preview", headers={"X-CSRF-Token": csrf}, json={"raw_message": PACS008})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["family"] == "MX" and body["metadata"]["message_reference"] == "MSG-0001"
    assert [item["value"] for item in body["screening_fields"]] == ["ACME TRADING GMBH"]
    assert aml.unauthenticated_requests == []


def test_database_config_never_returns_plaintext_password():
    client, _csrf, _aml, _database = _client()
    body = client.get("/api/database/config").json()
    assert "***" in body["connection_string"] or not body.get("has_password")
    assert body["connection_string"] == body["connection_string_masked"]


def test_catalog_lists_both_families():
    client, _csrf, _aml, _database = _client()
    catalog = client.get("/api/mt-catalog").json()
    families = {entry["family"] for entry in catalog["message_types"]}
    assert families == {"MT", "MX"}
    assert any(cat["family"] == "MX" for cat in catalog["categories"])


PAIN001_BATCH = """<Document xmlns="urn:iso:std:iso:20022:tech:xsd:pain.001.001.09"><CstmrCdtTrfInitn>
 <GrpHdr><MsgId>BATCH-7</MsgId><CreDtTm>2026-11-20T10:15:00Z</CreDtTm><NbOfTxs>2</NbOfTxs><CtrlSum>300.00</CtrlSum></GrpHdr>
 <PmtInf><ReqdExctnDt><Dt>2026-11-21</Dt></ReqdExctnDt>
  <Dbtr><Nm>CORP PAYER LTD</Nm><PstlAdr><Ctry>JO</Ctry></PstlAdr></Dbtr>
  <DbtrAcct><Id><IBAN>JO94CBJO0010000000000131000302</IBAN></Id></DbtrAcct>
  <CdtTrfTxInf><PmtId><EndToEndId>E-1</EndToEndId></PmtId><Amt><InstdAmt Ccy="USD">100.00</InstdAmt></Amt><Cdtr><Nm>SUPPLIER ONE</Nm></Cdtr></CdtTrfTxInf>
  <CdtTrfTxInf><PmtId><EndToEndId>E-2</EndToEndId></PmtId><Amt><InstdAmt Ccy="USD">200.00</InstdAmt></Amt><Cdtr><Nm>SUPPLIER TWO</Nm></Cdtr></CdtTrfTxInf>
 </PmtInf></CstmrCdtTrfInitn></Document>"""


def test_mx_details_summarise_batch_for_mx_messages_table():
    from decimal import Decimal
    from backend.mx_parser import mx_details
    details = mx_details(PAIN001_BATCH)
    assert details["message_definition"] == "pain.001.001.09" and details["business_area"] == "pain"
    assert details["msg_id"] == "BATCH-7" and details["number_of_txs"] == 2
    assert details["creation_date_time"].year == 2026
    assert details["debtor_name"] == "CORP PAYER LTD" and details["debtor_country"] == "JO"
    assert details["debtor_account"] == "JO94CBJO0010000000000131000302"
    assert details["creditor_name"] == "SUPPLIER ONE"
    assert details["settlement_amount"] == Decimal("100.00") and details["settlement_currency"] == "USD"
    assert str(details["settlement_date"]) == "2026-11-21"
    assert [tx["creditor"] for tx in details["transactions"]] == ["SUPPLIER ONE", "SUPPLIER TWO"]
    assert [tx["debtor"] for tx in details["transactions"]] == ["CORP PAYER LTD", "CORP PAYER LTD"]


def test_mt_metadata_fills_amount_value_date_uetr_and_related_reference():
    from decimal import Decimal
    from backend.database import _message_metadata
    raw = ("{1:F01BANKGB2LAXXX0000000000}{2:I103BANKDEFFXXXXN}{3:{121:eb6305c9-1f7f-49de-aed0-16487c27b42d}}"
           "{4:\n:20:REF1\n:21:REL1\n:32A:261120EUR1250,50\n-}")
    meta = _message_metadata(raw)
    assert meta["message_family"] == "MT" and meta["currency"] == "EUR"
    assert meta["amount"] == Decimal("1250.50") and str(meta["value_date"]) == "2026-11-20"
    assert meta["uetr"] == "eb6305c9-1f7f-49de-aed0-16487c27b42d" and meta["related_reference"] == "REL1"
    mx = _message_metadata(PACS008)
    assert mx["message_family"] == "MX" and mx["mx_details"]["end_to_end_id"] == "E2E1"
