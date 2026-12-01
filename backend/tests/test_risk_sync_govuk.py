"""Automatic FATF list updates from the HM Treasury notice on GOV.UK.

fatf-gafi.org blocks automated downloads (Cloudflare), so the FATF sources read the
HM Treasury advisory notice through GOV.UK's official JSON content API instead.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest

from backend import risk_country_sync as rs

PARENT_API = ("https://www.gov.uk/api/content/government/publications/"
              "money-laundering-advisory-notice-high-risk-third-countries--2")
CHILD_API = PARENT_API + "/money-laundering-advisory-notice-high-risk-third-countries--2"

# Same structure as the real notice: prose that names the lists first, then the two
# lists under h4 headings, then a separate UK sanctions list that must not be read.
NOTICE_BODY = """<div class="govspeak">
<h2 id="hm-treasury-advisory-notice">HM Treasury Advisory Notice: Changes to the FATF's Public Lists</h2>
<p>Regulation 33 covers High-Risk Jurisdictions subject to a Call to Action, such as Iran, and
jurisdictions under increased monitoring such as Kenya. Firms in France and Spain take note.</p>
<h2 id="fatf-public-statement">FATF public statement</h2>
<p>On 30 October 2026, the FATF published the most recent update to its lists.</p>
<h4 id="jurisdictions-under-increased-monitoring">Jurisdictions under Increased Monitoring</h4>
<ul>
  <li>Angola</li>
  <li>Bosnia and Herzegovina</li>
  <li>British Virgin Islands</li>
  <li>Kenya</li>
  <li>Lao PDR</li>
</ul>
<h4 id="high-risk-jurisdictions-subject-to-a-call-for-action">High-Risk Jurisdictions subject to a Call for Action</h4>
<ul>
  <li>Democratic People’s Republic of Korea</li>
  <li>Iran</li>
  <li>Myanmar</li>
</ul>
<p>The following are also subject to financial sanctions measures at the time of publication:</p>
<ul>
  <li>Bosnia and Herzegovina</li>
  <li>Haiti</li>
  <li>Iraq</li>
</ul>
<h2 id="background-information">Background Information</h2>
<p>1. This advice replaces all previous advisory notices.</p>
</div>"""


def govuk_server(monkeypatch, *, updated="2026-11-11T12:29:00+00:00", withdrawn=None, body=NOTICE_BODY):
    calls: list[str] = []
    items = {
        PARENT_API: {"base_path": "/government/publications/x", "title": "Money laundering advisory notice",
                     "document_type": "policy_paper", "details": {"body": "<p>Introduction only.</p>"},
                     "links": {"children": [{"document_type": "html_publication", "api_url": CHILD_API}]}},
        CHILD_API: {"title": "Money Laundering Advisory Notice: High Risk Third Countries",
                    "document_type": "html_publication", "public_updated_at": updated,
                    "withdrawn_notice": withdrawn, "details": {"body": body}, "links": {}},
    }

    def fake_get(url, config, accept="*/*"):
        calls.append(url)
        if url not in items:
            raise rs.SyncError("The link answered HTTP 404.")
        return json.dumps(items[url]).encode(), "application/json"

    monkeypatch.setattr(rs, "_http_get", fake_get)
    return calls


def source(source_id: str) -> dict:
    return rs.clean_source(next(s for s in rs.DEFAULT_CONFIG["sources"] if s["id"] == source_id))


def countries(source_id: str) -> list[str]:
    src = source(source_id)
    body, content_type = rs.download(src["url"], {})
    return [c["iso2"] for c in rs.read_countries(body, content_type, src)["countries"]]


def test_default_fatf_sources_read_the_hm_treasury_notice(monkeypatch):
    calls = govuk_server(monkeypatch)
    assert countries("fatf-black") == ["KP", "IR", "MM"]
    assert countries("fatf-grey") == ["AO", "BA", "VG", "KE", "LA"]
    # the page link is read through the content API, and the publication's HTML notice is followed
    assert calls[:2] == [PARENT_API, CHILD_API]


def test_lists_mentioned_in_prose_or_after_the_list_are_not_read(monkeypatch):
    govuk_server(monkeypatch)
    black = countries("fatf-black")
    assert "BA" not in black and "HT" not in black and "IQ" not in black   # UK sanctions list after it
    assert "FR" not in black and "ES" not in black                         # countries named in the prose
    assert "KE" not in black                                               # grey list country in the prose


def test_a_missing_heading_stops_the_update(monkeypatch):
    govuk_server(monkeypatch, body=NOTICE_BODY.replace("Jurisdictions under Increased Monitoring", "Monitored"))
    with pytest.raises(rs.SyncError, match="is not on the page any more; nothing was changed"):
        countries("fatf-grey")


def test_a_heading_is_optional_for_a_list_pasted_by_hand():
    pasted = "<ul><li>Iran</li><li>Myanmar</li></ul>".encode()
    src = {**source("fatf-black"), "_markers_optional": True}
    found = rs.read_countries(pasted, "text/html", src)
    assert [c["iso2"] for c in found["countries"]] == ["IR", "MM"]


def test_fatf_site_is_refused_without_a_download(monkeypatch):
    def no_network(*args, **kwargs):
        raise AssertionError("fatf-gafi.org must not be requested")
    monkeypatch.setattr(rs, "_http_get", no_network)
    with pytest.raises(rs.SyncError, match="blocks automated downloads"):
        rs.download("https://www.fatf-gafi.org/en/publications/increased-monitoring-october-2026.html", {})


def test_saved_fatf_sources_move_to_the_notice_and_keep_their_settings(tmp_path):
    path = tmp_path / "risk_country_sync.json"
    old_grey = ("https://www.fatf-gafi.org/en/publications/High-risk-and-other-monitored-jurisdictions/"
                "increased-monitoring-october-2026.html")
    path.write_text(json.dumps({"enabled": True, "sources": [
        {"id": "fatf-grey", "name": "FATF - Increased monitoring", "url": old_grey, "category": "Grey List",
         "risk_level": "HIGH", "remove_missing": True, "start_text": "old marker"},
        {"id": "eu-list", "name": "EU list", "url": "https://intranet.bank.local/eu.csv", "category": "Grey List"},
    ]}), encoding="utf-8")
    settings = rs.SyncSettings(path)
    grey, eu = settings.load()["sources"]

    assert grey["url"] == rs.GOVUK_FATF_NOTICE and grey["list_heading"] == rs.GOVUK_GREY_HEADING
    assert grey["replaced_url"] == old_grey and grey["start_text"] == ""
    assert grey["remove_missing"] is True and grey["risk_level"] == "HIGH"   # the bank's choices are kept
    assert grey["name"] == "FATF - Increased monitoring (HM Treasury notice)"
    assert eu["url"] == "https://intranet.bank.local/eu.csv" and not eu.get("replaced_url")

    saved = settings.save({"sources": settings.load()["sources"]})       # the switch survives a save
    assert saved["sources"][0]["url"] == rs.GOVUK_FATF_NOTICE
    assert json.loads(path.read_text(encoding="utf-8"))["sources"][0]["replaced_url"] == old_grey


def test_an_old_notice_is_flagged_but_still_used(monkeypatch):
    govuk_server(monkeypatch, updated="2026-01-05T09:00:00+00:00")
    body, _ = rs.download(rs.GOVUK_FATF_NOTICE, {})
    published, warning = rs.notice_age_warning(body, now=datetime(2026, 12, 1, tzinfo=timezone.utc))
    assert published == "2026-01-05" and "check GOV.UK for a newer notice" in warning

    govuk_server(monkeypatch)
    body, _ = rs.download(rs.GOVUK_FATF_NOTICE, {})
    assert rs.notice_age_warning(body, now=datetime(2026, 12, 1, tzinfo=timezone.utc)) == ("2026-11-11", None)


def test_a_withdrawn_notice_changes_nothing(monkeypatch):
    govuk_server(monkeypatch, withdrawn={"explanation": "Replaced"})
    with pytest.raises(rs.SyncError, match="withdrawn"):
        rs.download(rs.GOVUK_FATF_NOTICE, {})


def test_govuk_page_links_use_the_content_api():
    assert rs._govuk_api_url("https://www.gov.uk/government/publications/abc/") == \
        "https://www.gov.uk/api/content/government/publications/abc"
    assert rs._govuk_api_url("https://www.gov.uk/api/content/x") == "https://www.gov.uk/api/content/x"
