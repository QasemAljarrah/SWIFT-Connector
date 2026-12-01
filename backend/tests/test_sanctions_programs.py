"""Sanctions line of a risk country: which authorities (UN, OFAC, EU, UK) have a programme."""
from __future__ import annotations

import json

import pytest

from backend import risk_country_sync as rs
from backend import sanctions_programs as sp

EU_MAP = {"data": [
    {"id": 18, "type": 0, "special": 0, "specification": "Restrictive measures in relation to the non-proliferation of WMD",
     "country": {"data": {"code": "IR", "title": "Iran"}}, "adopted_by": {"data": {"title": "UN and EU"}}},
    {"id": 17, "type": 0, "special": 0, "specification": "Restrictive measures in relation to serious human rights violations in Iran",
     "country": {"data": {"code": "IR", "title": "Iran"}}, "adopted_by": {"data": {"title": "EU"}}},
    {"id": 8, "type": 0, "special": 0, "specification": "Restrictive measures in view of the situation in Myanmar/Burma",
     "country": {"data": {"code": "MM", "title": "Myanmar (Burma)"}}, "adopted_by": {"data": {"title": "EU"}}},
    {"id": 38, "type": 0, "special": 1, "specification": "Blocking statute",
     "country": {"data": {"code": "US", "title": "United States"}}, "adopted_by": {"data": {"title": "EU"}}},
    {"id": 6, "type": 1, "special": 0, "specification": "Cyber-attacks", "country": None,
     "adopted_by": {"data": {"title": "EU"}}},
]}
OFAC_PAGE = """<ul>
<li><a href="/sanctions-programs-and-country-information/iran-sanctions">Iran Sanctions</a></li>
<li><a href="/sanctions-programs-and-country-information/burma-related-sanctions">Burma-Related Sanctions</a></li>
<li><a href="/sanctions-programs-and-country-information/counter-terrorism-sanctions">Counter Terrorism Sanctions</a></li>
<li><a href="/sanctions-programs-and-country-information/foreign-interference">Foreign Interference in a United States Election Sanctions</a></li>
<li><a href="/sanctions-programs-and-country-information/venezuela-related-sanctions">Venezuela-related Sanctions</a></li>
<li><a href="/sanctions-programs-and-country-information/venezuela-related-sanctions-2">Venezuela-Related Sanctions</a></li>
</ul>"""
UK_COLLECTION = {
    "details": {"collection_groups": [
        {"title": "Regimes listed by country", "documents": ["a", "b", "c"]},
        {"title": "Regimes listed by theme", "documents": ["d"]}]},
    "links": {"documents": [
        {"content_id": "a", "title": "Iran sanctions: guidance"},
        {"content_id": "b", "title": "Iran (nuclear): list of designations and sanctions notices"},
        {"content_id": "c", "title": "Myanmar sanctions: guidance"},
        {"content_id": "d", "title": "Global human rights sanctions: guidance"}]},
}


def fake_fetch(failing: tuple[str, ...] = ()):
    bodies = {sp.EU_MAP_API: json.dumps(EU_MAP).encode(), sp.OFAC_PROGRAMS: OFAC_PAGE.encode(),
              sp.UK_REGIMES_API: json.dumps(UK_COLLECTION).encode()}

    def fetch(url, accept):
        if url in failing:
            raise rs.SyncError("No answer within 30 seconds.")
        return bodies[url]
    return fetch


def test_iran_gets_every_authority_in_a_fixed_order():
    collected = sp.collect(fake_fetch())
    assert collected["errors"] == {}
    regimes = sp.regimes_for("IR", collected["programs"])
    assert sp.regime_text(regimes) == "UN, OFAC, EU, UK"
    assert regimes["UK"] == ["Iran", "Iran (nuclear)"]
    assert sp.regime_text(sp.regimes_for("MM", collected["programs"])) == "OFAC, EU, UK"


def test_thematic_and_special_regimes_name_no_country():
    collected = sp.collect(fake_fetch())
    assert "US" not in collected["programs"]["EU"]        # EU blocking statute is not a sanction on the US
    assert "US" not in collected["programs"]["OFAC"]      # "...United States Election" names the issuer
    assert all("human rights" not in " ".join(v).lower() for v in collected["programs"]["UK"].values())


def test_programme_names_differing_only_in_case_count_once():
    assert sp.collect(fake_fetch())["programs"]["OFAC"]["VE"] == ["Venezuela-related Sanctions"]


def test_an_authority_that_fails_keeps_its_previous_programmes():
    collected = sp.collect(fake_fetch(failing=(sp.OFAC_PROGRAMS,)))
    assert "OFAC" in collected["errors"] and "OFAC" not in collected["programs"]
    merged = sp.merged_regimes("IR", collected, {"OFAC": ["Iran Sanctions"]})
    assert sp.regime_text(merged) == "UN, OFAC, EU, UK"
    # an authority that WAS read and no longer lists the country is dropped
    merged = sp.merged_regimes("MM", collected, {"UN": ["old"]})
    assert "UN" not in merged


class RecordingConnection:
    def __init__(self):
        self.statements = []

    def execute(self, statement, params=None):
        self.statements.append((str(statement), params or {}))


def rows():
    return {
        "IR": {"country_id": 1, "country_name": "Iran", "is_active": True, "sanctions_regime": None, "metadata": {}},
        "KE": {"country_id": 2, "country_name": "Kenya", "is_active": True, "sanctions_regime": "Local note", "metadata": {}},
        "MM": {"country_id": 3, "country_name": "Myanmar", "is_active": False, "sanctions_regime": None, "metadata": {}},
    }


def test_sync_fills_the_sanctions_line_and_logs_the_change():
    sync = rs.RiskCountrySync(rs.SyncSettings("unused.json"), lambda: None)
    conn, table, changes = RecordingConnection(), rows(), []
    updated = sync._apply_sanctions(conn, "risk", table, sp.collect(fake_fetch()), "Sanctions programmes", changes)

    assert updated == 1 and table["IR"]["sanctions_regime"] == "UN, OFAC, EU, UK"
    assert table["IR"]["metadata"]["sanctions"]["programs"]["UK"] == ["Iran", "Iran (nuclear)"]
    assert changes[0]["iso2"] == "IR" and changes[0]["details"]["after"] == {"sanctions_regime": "UN, OFAC, EU, UK"}
    assert table["KE"]["sanctions_regime"] == "Local note"     # no official programme: text typed by hand stays
    assert table["MM"]["sanctions_regime"] is None             # switched-off countries are left alone
    assert len(conn.statements) == 1


def test_sanctions_can_be_switched_off_in_the_settings(tmp_path):
    settings = rs.SyncSettings(tmp_path / "s.json")
    assert settings.load()["sanctions_enabled"] is True
    assert settings.save({"sanctions_enabled": False})["sanctions_enabled"] is False


@pytest.mark.parametrize("bad", [b"<html>not json</html>", json.dumps({"data": []}).encode()])
def test_an_unreadable_eu_map_is_reported_not_guessed(bad):
    with pytest.raises(sp.ProgramsError):
        sp.read_eu_map(bad)
