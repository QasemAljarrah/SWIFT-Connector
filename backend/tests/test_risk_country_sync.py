from datetime import datetime

import pytest

from backend import iso_countries
from backend import risk_country_sync as rs


def source(**extra):
    return rs.clean_source({"name": "Test", "url": "https://example.org/list", "category": "Grey List", **extra})


def test_names_in_text_longest_first():
    text = ("Democratic Republic of the Congo, Niger, Nigeria, Papua New Guinea, Guinea-Bissau, "
            "Côte d’Ivoire, Türkiye, Viet Nam, Lao People's Democratic Republic, DPRK")
    codes = [code for code, _ in iso_countries.find_in_text(text)]
    assert codes == ["CD", "NE", "NG", "PG", "GW", "CI", "TR", "VN", "LA", "KP"]
    assert "CG" not in codes and "GN" not in codes          # no "Congo" / "Guinea" inside longer names


def test_html_page_with_start_and_end_text():
    page = b"""<html><head><title>FATF</title><script>var x='Iran';</script></head><body>
      <nav>Mexico plenary</nav><h2>Jurisdictions under increased monitoring</h2>
      <ul><li>Algeria</li><li>Bulgaria</li><li>South Sudan</li></ul><h2>Related</h2><p>France</p></body></html>"""
    read = rs.read_countries(page, "text/html", source(start_text="increased monitoring", end_text="Related"))
    assert read["format"] == "html"
    assert [c["iso2"] for c in read["countries"]] == ["DZ", "BG", "SS"]
    with pytest.raises(rs.SyncError, match="not on the page"):
        rs.read_countries(page, "text/html", source(start_text="call for action"))


def test_json_and_csv_sources():
    data = b'{"countries": [{"iso2": "IR"}, {"country": "Myanmar"}, "PRK", {"name": "Atlantis"}]}'
    read = rs.read_countries(data, "application/json", source())
    assert [c["iso2"] for c in read["countries"]] == ["IR", "MM", "KP"] and read["unknown"] == ["Atlantis"]
    table = "Country;ISO3\nIran;IRN\nSyria;SYR\nNowhere;XYZ\n".encode()
    read = rs.read_countries(table, "text/csv", source())
    assert read["format"] == "csv" and [c["iso2"] for c in read["countries"]] == ["IR", "SY"]


def test_lookup_codes_and_names():
    assert iso_countries.lookup_code("ir") == "IR"
    assert iso_countries.lookup_code("IRN") == "IR"
    assert iso_countries.lookup_code("Iran (Islamic Republic of)") == "IR"
    assert iso_countries.lookup_code("Nowhere") is None


def test_cloudflare_page_is_reported():
    assert rs._is_challenge(b"<!DOCTYPE html><html><head><title>Just a moment...</title>")


def test_schedule_slots():
    config = rs.clean_config({"frequency": "daily", "time": "06:00"})
    now = datetime(2026, 11, 28, 7, 0).astimezone()
    assert rs.last_slot(config, now).strftime("%Y-%m-%d %H:%M") == "2026-11-28 06:00"
    assert rs.next_slot(config, now).strftime("%Y-%m-%d %H:%M") == "2026-11-29 06:00"
    early = datetime(2026, 11, 28, 5, 0).astimezone()
    assert rs.last_slot(config, early).strftime("%Y-%m-%d") == "2026-11-27"
    weekly = rs.clean_config({"frequency": "weekly", "weekday": 0, "time": "06:00"})   # Mondays
    assert rs.next_slot(weekly, now).strftime("%Y-%m-%d %a") == "2026-11-30 Mon"
    monthly = rs.clean_config({"frequency": "monthly", "month_day": 31, "time": "06:00"})
    assert rs.next_slot(monthly, now).strftime("%Y-%m-%d") == "2026-11-30"       # last day of a short month
    assert rs.next_slot(monthly, datetime(2026, 11, 30, 7, 0).astimezone()).strftime("%Y-%m-%d") == "2026-12-31"


def test_settings_validation():
    with pytest.raises(rs.SyncError, match="HH:MM"):
        rs.clean_config({"time": "25:00"})
    with pytest.raises(rs.SyncError, match="link"):
        rs.clean_config({"sources": [{"name": "X", "url": "ftp://x", "category": "Grey List"}]})
    with pytest.raises(rs.SyncError, match="enabled source"):
        rs.clean_config({"enabled": True, "sources": []})
    config = rs.clean_config({"enabled": True, "sources": [{"name": "Share", "url": r"\\server\lists\fatf.csv",
                                                             "category": "Black List", "risk_level": "critical"}]})
    assert config["enabled_at"] and config["sources"][0]["risk_level"] == "CRITICAL" and config["sources"][0]["id"]


def test_scheduled_slot_before_switching_on_does_not_run(tmp_path, monkeypatch):
    settings = rs.SyncSettings(tmp_path / "sync.json")
    sync = rs.RiskCountrySync(settings, lambda: None)
    settings.save({"enabled": True, "time": "06:00"})
    stored = settings.load()
    stored["enabled_at"] = "2026-11-28T07:00:00+03:00"
    settings.path.write_text(rs.json.dumps(stored), encoding="utf-8")
    monkeypatch.setattr(sync, "last_scheduled", lambda: None)
    assert not sync.due(datetime.fromisoformat("2026-11-28T08:00:00+03:00"))     # 06:00 passed before switching on
    assert sync.due(datetime.fromisoformat("2026-11-29T06:01:00+03:00"))         # the next one runs


def test_local_file_source(tmp_path):
    path = tmp_path / "list.csv"
    path.write_text("iso2\nIR\nKP\n", encoding="utf-8")
    body, kind = rs.download(str(path), {})
    assert [c["iso2"] for c in rs.read_countries(body, kind, source())["countries"]] == ["IR", "KP"]
    with pytest.raises(rs.SyncError, match="Could not read"):
        rs.download(str(tmp_path / "missing.csv"), {})


def test_pasted_list_ignores_missing_markers_and_uses_the_source(tmp_path, monkeypatch):
    settings = rs.SyncSettings(tmp_path / "sync.json")
    settings.save({"sources": [{"id": "grey", "name": "Grey", "url": "https://example.org/grey", "category": "Grey List",
                                "start_text": "increased monitoring", "end_text": "Related"}]})
    sync = rs.RiskCountrySync(settings, lambda: None)
    calls = []
    monkeypatch.setattr(sync, "run", lambda trigger, user, preview, only, supplied: calls.append(
        (trigger, preview, only, supplied)) or {"ok": True})
    sync.import_list("grey", "Algeria\nBulgaria", "", "ann", preview=True)
    trigger, preview, only, supplied = calls[0]
    assert (trigger, preview, only) == ("import", True, ["grey"]) and supplied["grey"][0] == b"Algeria\nBulgaria"
    sync.import_list("grey", "<html>x</html>", "fatf.htm")
    assert calls[1][3]["grey"][1] == "text/html"
    with pytest.raises(rs.SyncError, match="Paste the list"):
        sync.import_list("grey", "  ")
    with pytest.raises(rs.SyncError, match="Choose the source"):
        sync.import_list("nope", "Iran")
    # Markers that are not in a pasted list are ignored; a downloaded page still needs them.
    read = rs.read_countries(b"Algeria\nBulgaria", "", {**rs.clean_source(settings.load()["sources"][0]), "_markers_optional": True})
    assert [c["iso2"] for c in read["countries"]] == ["DZ", "BG"]
    with pytest.raises(rs.SyncError):
        rs.read_countries(b"Algeria\nBulgaria", "", rs.clean_source(settings.load()["sources"][0]))
