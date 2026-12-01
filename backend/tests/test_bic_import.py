"""Loading the SWIFTRef BIC directory file by hand: checks before anything changes, permission, CSRF."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend import import_bic_directory as bic
from backend.tests.test_access_control import make_client, sign_in

HEADER = "\t".join(f"COL{i}" for i in range(18)) + "\n"


def line(bic8, branch="XXX", name="ARAB BANK PLC", city="AMMAN", country="JORDAN"):
    parts = ["", "", bic8, branch, name, "", city, "", "", "", "SHMEISANI", "", "", "", "AMMAN", country, "", ""]
    return "\t".join(parts) + "\n"


def write(tmp_path, text, name="bic.txt"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_lines_become_rows():
    row = bic.parse_line(line("arabjoax", "100"))
    assert row[:5] == ("ARABJOAX", "100", "ARABJOAX100", "JO", "ARAB BANK PLC")
    assert row[7] == "JORDAN" and row[8] == "SHMEISANI"
    assert bic.parse_line(line("ARABJOAX", ""))[1] == "XXX"          # no branch code: head office
    assert bic.parse_line(line("NOT A BIC")) is None
    assert bic.parse_line(line("ARABJOAX", name="")) is None


def test_the_file_is_checked_before_anything_changes(tmp_path):
    good = write(tmp_path, HEADER + line("ARABJOAX") + line("CITIUS33") + "\n")
    checked = bic.check_bic_file(good)
    assert (checked["valid_lines"], checked["skipped_lines"], checked["mode"]) == (2, 0, "full")
    with pytest.raises(bic.BicFileError, match="tab-separated"):
        bic.check_bic_file(write(tmp_path, "just,a,csv\n1,2,3\n", "x.txt"))
    with pytest.raises(bic.BicFileError, match="No bank codes"):
        bic.check_bic_file(write(tmp_path, HEADER, "empty.txt"))
    with pytest.raises(bic.BicFileError, match="could not be read"):
        bic.check_bic_file(write(tmp_path, HEADER + line("ARABJOAX") + "a\tb\tc\n" * 3, "bad.txt"))


def test_upload_needs_the_permission_csrf_and_a_txt_file(monkeypatch):
    calls = []
    monkeypatch.setattr(bic, "import_bic_file", lambda path, settings: calls.append(open(path, encoding="utf-8").read())
                        or {"total_records": 2, "countries": 2, "head_offices": 2, "branches": 0,
                            "skipped_lines": 0, "elapsed_seconds": 0.1})
    app, client = make_client()
    _, token = sign_in(client, "admin", "Admin@123")
    body = (HEADER + line("ARABJOAX")).encode()
    assert client.post("/api/bic-directory/import?filename=b.txt", content=body).status_code == 403   # no CSRF token
    assert client.post("/api/bic-directory/import?filename=b.xlsx", content=body,
                       headers={"X-CSRF-Token": token}).status_code == 422
    ok = client.post("/api/bic-directory/import?filename=BICDIR_FULL.txt", content=body, headers={"X-CSRF-Token": token})
    assert ok.status_code == 200 and ok.json()["total_records"] == 2 and calls == [body.decode()]

    client.post("/api/users", headers={"X-CSRF-Token": token}, json={
        "username": "viewer1", "password": "Passw0rd!", "permissions": ["bic.view"]})
    other = TestClient(app)
    _, other_token = sign_in(other, "viewer1", "Passw0rd!")
    denied = other.post("/api/bic-directory/import?filename=b.txt", content=body, headers={"X-CSRF-Token": other_token})
    assert denied.status_code == 403 and len(calls) == 1


def test_a_bad_file_is_refused_with_a_readable_message(monkeypatch):
    def refuse(path, settings):
        raise bic.BicFileError("No bank codes (BIC) were found in this file.")
    monkeypatch.setattr(bic, "import_bic_file", refuse)
    _, client = make_client()
    _, token = sign_in(client, "admin", "Admin@123")
    response = client.post("/api/bic-directory/import?filename=b.txt", content=b"x", headers={"X-CSRF-Token": token})
    assert response.status_code == 422 and "No bank codes" in response.json()["detail"]


def flagged(flag, bic8):
    return "\t".join(["FI", flag] + line(bic8).split("\t")[2:])


def test_full_and_delta_files_are_told_apart(tmp_path):
    full = write(tmp_path, HEADER + flagged("U", "ARABJOAX") + flagged("D", "OLDBJOAX") + flagged("A", "NEWBJOAX"), "f.txt")
    checked = bic.check_bic_file(full)
    assert checked["mode"] == "full" and checked["flags"] == {"U": 1, "A": 1, "M": 0, "D": 1}
    delta = write(tmp_path, HEADER + flagged("M", "ARABJOAX") + flagged("D", "OLDBJOAX"), "d.txt")
    assert bic.check_bic_file(delta)["mode"] == "delta"
    assert bic.parse_record(flagged("D", "OLDBJOAX"))[0] == "D"
