"""Case results filters: whitelisted fields, validated values, bound SQL parameters, per-user field list."""
from __future__ import annotations

import pytest

from backend import case_filters as cf
from backend.user_preferences import UserPreferences


def test_unknown_fields_and_empty_values_are_dropped():
    assert cf.clean_filters({"screened_name": "  ACME ", "bogus": "x", "sender_bic": "", "reference": None}) == \
        {"screened_name": "ACME"}


def test_values_are_validated_with_readable_messages():
    with pytest.raises(cf.FilterError, match="score from 0 to 100"):
        cf.clean_filters({"score_min": "150"})
    with pytest.raises(cf.FilterError, match="YYYY-MM-DD"):
        cf.clean_filters({"date_from": "01/12/2026"})
    with pytest.raises(cf.FilterError, match="choose one of"):
        cf.clean_filters({"duplicate": "maybe"})
    with pytest.raises(cf.FilterError, match="higher than"):
        cf.clean_filters({"score_min": "90", "score_max": "50"})
    with pytest.raises(cf.FilterError, match="after"):
        cf.clean_filters({"date_from": "2026-12-02", "date_to": "2026-12-01"})


def test_bic_filters_match_every_branch_of_a_bank():
    clean = cf.clean_filters({"sender_bic": "bank-deff"})
    conditions, params = cf.sql_conditions(clean, "public.screening_detections")
    assert conditions == ["upper(m.sender_bic) LIKE :f_sender_bic"] and params == {"f_sender_bic": "BANKDEFF%"}


def test_every_value_is_a_bound_parameter_never_part_of_the_sql():
    hostile = "x'; DROP TABLE swift_messages; --"
    clean = cf.clean_filters({key: hostile for key in ("screened_name", "matched_name", "watchlist", "reference",
                                                       "case_reference", "uetr", "message_type")})
    conditions, params = cf.sql_conditions(clean, "public.screening_detections")
    assert len(conditions) == 7
    assert all("DROP" not in condition for condition in conditions)
    assert all(hostile in value for value in params.values())               # passed as data, not code


def test_alert_filters_search_the_detections_of_each_case():
    conditions, params = cf.sql_conditions({"matched_name": "SOLEIMANI", "watchlist": "OFAC"}, "public.screening_detections")
    assert all("EXISTS (SELECT 1 FROM public.screening_detections d WHERE d.result_id = r.result_id" in c for c in conditions)
    assert params == {"f_matched_name": "%SOLEIMANI%", "f_watchlist": "%OFAC%"}


def test_date_until_includes_the_whole_day():
    conditions, _ = cf.sql_conditions(cf.clean_filters({"date_to": "2026-12-01"}), "d")
    assert conditions == ["r.screened_at < CAST(:f_date_to AS date) + interval '1 day'"]


def test_each_user_keeps_their_own_filter_fields(tmp_path):
    prefs = UserPreferences(tmp_path / "prefs.json")
    assert prefs.get("ana", "case-filters")["fields"] == cf.DEFAULT_FIELDS
    saved = prefs.set("ana", "case-filters", {"fields": ["watchlist", "bogus", "score_min", "watchlist"], "custom": True})
    assert saved == {"fields": [*cf.DEFAULT_FIELDS, "watchlist", "score_min"], "custom": True}  # defaults first; extras after
    assert prefs.get("bob", "case-filters")["fields"] == cf.DEFAULT_FIELDS  # another user is unaffected
    assert prefs.set("ana", "case-filters", {"fields": [], "custom": True})["fields"] == cf.DEFAULT_FIELDS  # defaults stay
    # Not changed by the user (or saved before the flag existed): the current default always applies.
    assert prefs.set("ana", "case-filters", {"fields": ["watchlist"]})["fields"] == cf.DEFAULT_FIELDS
    assert prefs.set("ana", "case-filters", {"custom": False})["fields"] == cf.DEFAULT_FIELDS


def test_catalog_lists_choices_for_choice_fields():
    fields = {field["id"]: field for field in cf.catalog()}
    assert set(cf.DEFAULT_FIELDS) <= set(fields)
    assert [option["value"] for option in fields["direction"]["options"]] == ["INBOUND", "OUTBOUND"]


def test_sorting_uses_whitelisted_columns_only():
    assert cf.order_by("score", "asc") == "r.maximum_score ASC NULLS LAST, r.result_id DESC"
    assert cf.order_by("m.message_status; DROP TABLE x", "asc") == "r.result_id DESC"   # unknown: default order
    assert cf.order_by(None, None) == "r.result_id DESC"


def test_each_user_keeps_their_own_table_columns_and_page_size(tmp_path):
    prefs = UserPreferences(tmp_path / "prefs.json")
    first = prefs.get("ana", "case-table")
    assert first == {"columns": cf.DEFAULT_TABLE_COLUMNS, "page_size": 10}
    saved = prefs.set("ana", "case-table", {"columns": ["case_status", "bogus", "score", "score"], "page_size": 20})
    assert saved == {"columns": ["case_status", "score"], "page_size": 20}
    assert prefs.set("ana", "case-table", {"columns": [], "page_size": 999}) == \
        {"columns": cf.DEFAULT_TABLE_COLUMNS, "page_size": 10}           # never an empty table or odd page size
    assert prefs.get("bob", "case-table")["columns"] == cf.DEFAULT_TABLE_COLUMNS


def test_one_case_status_per_case():
    assert cf.case_status("HIT", "BANKBI_RELEASED", False) == "RELEASED"      # a decision wins
    assert cf.case_status("CLEAR", "MANUAL_BLOCKED", True) == "BLOCKED"
    assert cf.case_status("HIT", None, True) == "ON_HOLD"                     # waiting for a decision
    assert cf.case_status("CLEAR", None, True) == "ON_HOLD"                   # e.g. held as a possible duplicate
    assert cf.case_status("HIT", None, False) == "POSSIBLE_MATCH"
    assert cf.case_status("ERROR", None, False) == "FAILED"
    assert cf.case_status("CLEAR", None, False) == "CLEAR"


def test_saved_tables_with_the_two_old_status_columns_get_the_new_one(tmp_path):
    prefs = UserPreferences(tmp_path / "prefs.json")
    saved = prefs.set("ana", "case-table", {"columns": ["status", "case_state", "score"], "page_size": 20})
    assert saved["columns"] == ["case_status", "score"]


def test_message_filters_amounts_and_formats():
    clean = cf.clean_filters({"amount_min": "10,000", "amount_max": "50000", "currency": "eur", "message_family": "MX",
                              "message_text": "INVOICE 77", "value_date_from": "2026-12-01"})
    assert clean["amount_min"] == 10000.0 and clean["currency"] == "eur"
    conditions, params = cf.sql_conditions(clean, "d")
    assert "m.amount >= :f_amount_min" in conditions and "upper(m.currency) = :f_currency" in conditions
    assert params["f_currency"] == "EUR" and params["f_message_family"] == "MX"
    assert params["f_message_text"] == "%INVOICE 77%"
    with pytest.raises(cf.FilterError, match="enter an amount"):
        cf.clean_filters({"amount_min": "lots"})
    with pytest.raises(cf.FilterError, match="Amount from is higher"):
        cf.clean_filters({"amount_min": "9", "amount_max": "1"})
    with pytest.raises(cf.FilterError, match="choose one of"):
        cf.clean_filters({"message_family": "SWIFT"})


def test_every_field_has_a_group_and_50_rows_are_allowed(tmp_path):
    assert all(field["group"] in cf.GROUPS for field in cf.catalog())
    assert "watchlist" not in cf.DEFAULT_FIELDS
    prefs = UserPreferences(tmp_path / "prefs.json")
    assert prefs.set("ana", "case-table", {"columns": ["score"], "page_size": 50})["page_size"] == 50


def test_case_list_sorting_is_whitelisted():
    assert cf.case_order_by(None, None) == "agg.last_screened DESC NULLS LAST, m.message_id DESC"
    assert cf.case_order_by("score", "asc") == "agg.max_score ASC NULLS LAST, m.message_id DESC"
    assert cf.case_order_by("1; DROP TABLE x", "asc") == "agg.last_screened DESC NULLS LAST, m.message_id DESC"
    assert set(cf.DEFAULT_TABLE_COLUMNS) <= set(cf.TABLE_COLUMNS)
