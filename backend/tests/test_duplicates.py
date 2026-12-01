from copy import deepcopy

import pytest

import backend.duplicate_service as ds
from backend.sftp_service import _apply_duplicate_policy

UETR = "8E0C2A57-1F2B-4C3D-9E8F-0A1B2C3D4E5F"


def mt103(trailer: str = "") -> str:
    return ("{1:F01BANKDEFFAXXX0000000000}{2:I103BANKGB2LXXXXN}{3:{121:" + UETR + "}}{4:\n"
            ":20:TRN-001\n:23B:CRED\n:32A:261121EUR1250,50\n:50K:/12345\nACME LTD\n"
            ":59:/DE89370400440532013000\nJOHN DOE\nBERLIN\n:71A:SHA\n-}" + trailer)


@pytest.fixture(autouse=True)
def default_rules(monkeypatch):
    monkeypatch.setattr(ds, "load_duplicate_rules", lambda path=None: deepcopy(ds.DEFAULT_RULES))
    monkeypatch.setattr(ds.duplicate_registry, "_save", lambda: None)


def test_descriptors_match_stored_metadata():
    d = ds.extract_swift_descriptors(mt103())
    assert d["message_reference"] == "TRN-001"
    assert d["uetr"] == UETR.lower()
    assert (d["currency"], d["amount"], d["value_date"]) == ("EUR", 1250.5, "2026-11-21")
    assert d["beneficiary"] == "/DE89370400440532013000\nJOHN DOE\nBERLIN"
    assert d["ordering_customer"] == "/12345\nACME LTD"
    assert d["pde_flag"] is False and d["pdm_flag"] is False


def test_pde_in_trailer_and_mx_possible_duplicate_are_detected():
    assert ds.extract_swift_descriptors(mt103("{5:{CHK:123456789ABC}{PDE:}}"))["pde_flag"] is True
    assert ds.extract_swift_descriptors(mt103("{5:{PDM:}}"))["pdm_flag"] is True
    mx = ('<AppHdr xmlns="urn:iso:std:iso:20022:tech:xsd:head.001.001.02"><BizMsgIdr>X1</BizMsgIdr>'
          '<PssblDplct>true</PssblDplct></AppHdr>')
    assert ds.extract_swift_descriptors(mx)["pde_flag"] is True


def test_without_database_message_is_unique_but_marked_incomplete():
    result = ds.analyze_duplicate(mt103(), database_store=None)
    assert result["status"] == "UNIQUE" and result["is_duplicate"] is False
    assert result["complete"] is False and result["error"]


def test_protocol_flag_produces_duplicate_verdict_and_summary():
    result = ds.analyze_duplicate(mt103("{5:{PDE:}}"), database_store=None)
    assert result["status"] == "PROTOCOL_DUPLICATE"
    summary = ds.duplicate_summary(result)
    assert summary["is_duplicate"] is True and summary["match_levels"] == ["PROTOCOL_FLAG"]


def test_disabled_protocol_check_is_ignored():
    result = ds.analyze_duplicate(mt103("{5:{PDE:}}"), database_store=None, rules={"pde_pdm_enabled": False})
    assert result["is_duplicate"] is False


def test_party_normalization_ignores_case_spacing_and_punctuation():
    assert ds.normalize_party("John  Doe,\nBerlin.") == ds.normalize_party("JOHN DOE BERLIN")


def test_hold_policy_sends_clean_duplicate_to_manual_review():
    held = _apply_duplicate_policy({"status": "CLEAN", "summary": "ok"},
                                   {"is_duplicate": True, "policy_action": "HOLD", "headline": "Same transaction seen before"})
    assert held["status"] == "BLOCKED" and held["summary"].startswith("Possible duplicate payment")
    warned = _apply_duplicate_policy({"status": "CLEAN", "summary": "ok"},
                                     {"is_duplicate": True, "policy_action": "FLAG_AND_WARN", "headline": "x"})
    assert warned["status"] == "CLEAN"
    untouched = _apply_duplicate_policy({"status": "CLEAN", "summary": "ok"}, {"is_duplicate": False})
    assert untouched["status"] == "CLEAN" and untouched["summary"] == "ok"


# ── Matching on all selected fields (AND) ─────────────────────────────────────
from backend.duplicate_service import (  # noqa: E402
    DEFAULT_MATCH_FIELDS, clean_match_fields, compared_fields, fields_match, load_duplicate_rules,
)

BASE = {"sender_bic": "BANKDEFFXXX", "receiver_bic": "BANKGB2LXXX", "amount": 1500.0, "currency": "EUR",
        "value_date": "2026-12-01", "beneficiary": "JOHN SMITH", "message_reference": "REF1", "uetr": None,
        "ordering_customer": "ACME LTD"}


def test_every_selected_field_must_match():
    fields = ["sender_bic", "receiver_bic", "amount", "currency"]
    assert fields_match(BASE, dict(BASE), fields)
    # one field different is enough to say "not a duplicate" (AND, not OR)
    assert not fields_match(BASE, {**BASE, "receiver_bic": "OTHRUS33XXX"}, fields)
    assert not fields_match(BASE, {**BASE, "amount": 1500.01}, fields)
    assert not fields_match(BASE, {**BASE, "sender_bic": "OTHRDEFFXXX"}, fields)


def test_sender_and_receiver_compare_the_bank_not_the_branch():
    assert fields_match(BASE, {**BASE, "sender_bic": "BANKDEFF500", "receiver_bic": "bankgb2l"},
                        ["sender_bic", "receiver_bic"])


def test_a_field_missing_on_either_side_never_matches():
    assert not fields_match(BASE, {**BASE, "beneficiary": None}, ["beneficiary", "amount"])
    present, missing = compared_fields(BASE, ["sender_bic", "uetr"])
    assert present == ["sender_bic"] and missing == ["uetr"]


def test_parties_ignore_case_spacing_and_punctuation():
    assert fields_match(BASE, {**BASE, "beneficiary": "john  smith."}, ["beneficiary"])


def test_rules_default_to_sender_receiver_and_payment_details(tmp_path):
    rules = load_duplicate_rules(tmp_path / "missing.json")
    assert rules["field_match_enabled"] is True and rules["match_fields"] == DEFAULT_MATCH_FIELDS
    assert {"sender_bic", "receiver_bic"} <= set(rules["match_fields"])
    assert clean_match_fields(["amount", "bogus", "sender_bic"]) == ["sender_bic", "amount"]


def test_rules_need_a_field_when_matching_is_on():
    import pytest
    from backend.schemas import DuplicateRulesUpdate
    with pytest.raises(ValueError, match="at least one field"):
        DuplicateRulesUpdate(field_match_enabled=True, match_fields=[])
    assert DuplicateRulesUpdate(field_match_enabled=False, match_fields=[]).match_fields == []


def test_old_rule_files_keep_field_matching_off_when_every_comparison_was_off(tmp_path):
    import json
    old = tmp_path / "rules.json"
    old.write_text(json.dumps({"exact_hash_enabled": True, "trn_reference_enabled": False, "uetr_enabled": False,
                               "financial_attributes_enabled": False}))
    assert load_duplicate_rules(old)["field_match_enabled"] is False
    old.write_text(json.dumps({"trn_reference_enabled": True, "uetr_enabled": False, "financial_attributes_enabled": False}))
    assert load_duplicate_rules(old)["field_match_enabled"] is True
