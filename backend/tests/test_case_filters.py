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
    saved = prefs.set("ana", "case-filters", {"fields": ["watchlist", "bogus", "score_min", "watchlist"]})
    assert saved == {"fields": ["watchlist", "score_min"]}                  # unknown and repeated ids dropped
    assert prefs.get("bob", "case-filters")["fields"] == cf.DEFAULT_FIELDS  # another user is unaffected
    assert prefs.set("ana", "case-filters", {"fields": []})["fields"] == []  # a user may remove every filter


def test_catalog_lists_choices_for_choice_fields():
    fields = {field["id"]: field for field in cf.catalog()}
    assert set(cf.DEFAULT_FIELDS) <= set(fields)
    assert [option["value"] for option in fields["direction"]["options"]] == ["INBOUND", "OUTBOUND"]
