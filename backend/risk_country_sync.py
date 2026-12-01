"""Automatic update of the high-risk country list (``risk_countries``) from links.

Each *source* is a link (web page, CSV, JSON or text file, or a file path on the network)
that lists countries for one category, e.g. the FATF "call for action" page for the Black
List. On a schedule (daily / weekly / monthly at a set time) or on "Run now":

  1. every enabled source is downloaded and the countries it names are found
     (ISO codes or names, see ``iso_countries``);
  2. a country that is not on the list is ADDED, one that was switched off is REACTIVATED,
     one whose category / level / status changed is UPDATED;
  3. optionally, a country this source added before and that is no longer on its list is
     REMOVED (switched off, never deleted).

A source that cannot be downloaded or yields no countries changes nothing. Countries added
by hand under another category are left alone unless the source may overwrite them.
Every run and every change is logged in PostgreSQL (risk_country_sync_runs / _changes).
"""
from __future__ import annotations

import asyncio
import calendar
import csv
import html
import io
import json
import logging
import os
import re
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from . import iso_countries, sanctions_programs

logger = logging.getLogger("swift_connector.diagnostics")

CATEGORIES = ("Black List", "Grey List", "High Risk Jurisdiction", "Comprehensive Sanctions")
LEVELS = ("CRITICAL", "HIGH", "MEDIUM", "LOW")
FREQUENCIES = ("daily", "weekly", "monthly")
MAX_DOWNLOAD_BYTES = 5 * 1024 * 1024
LARGE_REMOVAL_SHARE = 0.5      # never remove more than half of a source's countries in one run
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) SWIFT-Screening-Connector/1.0"

FATF_BLACK = "https://www.fatf-gafi.org/en/topics/high-risk-and-other-monitored-jurisdictions/call-for-action.html"
FATF_GREY = "https://www.fatf-gafi.org/en/topics/high-risk-and-other-monitored-jurisdictions/increased-monitoring.html"

# fatf-gafi.org sits behind a Cloudflare browser check, so no program can download it. HM Treasury
# republishes both FATF lists on GOV.UK after every FATF plenary (three times a year) and GOV.UK has
# an official JSON content API for programs. The notice is read through that API.
GOVUK_FATF_NOTICE = ("https://www.gov.uk/government/publications/"
                     "money-laundering-advisory-notice-high-risk-third-countries--2")
GOVUK_BLACK_HEADING = "High-Risk Jurisdictions subject to a Call for Action"
GOVUK_GREY_HEADING = "Jurisdictions under Increased Monitoring"
BLOCKED_HOSTS = ("fatf-gafi.org",)         # sites that refuse automated downloads
STALE_AFTER_DAYS = 150                     # FATF plenaries are about four months apart

DEFAULT_SOURCE: dict[str, Any] = {
    "id": "", "name": "", "url": "", "enabled": True,
    "category": "Grey List", "risk_level": "HIGH",
    "fatf_status": "", "action_required": "", "sanctions_regime": "",
    "start_text": "", "end_text": "",           # only read the part of the page between these
    "list_heading": "",                         # only read the list right under this heading
    "replaced_url": "",                         # earlier link, when a blocked site was replaced
    "remove_missing": False,                    # switch off countries no longer on this list
    "overwrite_manual": False,                  # may change countries added by hand
}

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "frequency": "daily", "time": "06:00", "weekday": 0, "month_day": 1,
    "timeout_seconds": 30, "proxy": "", "verify_tls": True,
    "sanctions_enabled": True,                  # fill each country's sanctions (UN, OFAC, EU, UK)
    "enabled_at": None,
    "sources": [
        {**DEFAULT_SOURCE, "id": "fatf-black", "name": "FATF - Call for action (HM Treasury notice)",
         "url": GOVUK_FATF_NOTICE, "list_heading": GOVUK_BLACK_HEADING,
         "category": "Black List", "risk_level": "CRITICAL",
         "fatf_status": "High-Risk Jurisdiction (Call for Action)", "action_required": "Counter-measures / EDD"},
        {**DEFAULT_SOURCE, "id": "fatf-grey", "name": "FATF - Increased monitoring (HM Treasury notice)",
         "url": GOVUK_FATF_NOTICE, "list_heading": GOVUK_GREY_HEADING,
         "category": "Grey List", "risk_level": "HIGH",
         "fatf_status": "Jurisdiction under Increased Monitoring", "action_required": "Enhanced Due Diligence (EDD)"},
    ],
}

RUNS_DDL = """CREATE TABLE IF NOT EXISTS {runs} (
    run_id BIGSERIAL PRIMARY KEY,
    started_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ,
    trigger VARCHAR(20) NOT NULL,
    requested_by VARCHAR(150),
    status VARCHAR(10) NOT NULL,
    found INTEGER NOT NULL DEFAULT 0,
    added INTEGER NOT NULL DEFAULT 0,
    updated INTEGER NOT NULL DEFAULT 0,
    reactivated INTEGER NOT NULL DEFAULT 0,
    removed INTEGER NOT NULL DEFAULT 0,
    unchanged INTEGER NOT NULL DEFAULT 0,
    skipped INTEGER NOT NULL DEFAULT 0,
    sources JSONB NOT NULL DEFAULT '[]'::jsonb,
    error TEXT)"""
CHANGES_DDL = """CREATE TABLE IF NOT EXISTS {changes} (
    change_id BIGSERIAL PRIMARY KEY,
    run_id BIGINT NOT NULL REFERENCES {runs}(run_id) ON DELETE CASCADE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_name VARCHAR(150),
    iso_alpha2 CHAR(2),
    country_name VARCHAR(150),
    action VARCHAR(12) NOT NULL,
    details JSONB NOT NULL DEFAULT '{{}}'::jsonb)"""
INDEX_DDL = ("CREATE INDEX IF NOT EXISTS ix_risk_country_sync_changes_run ON {changes} (run_id)",
             "CREATE INDEX IF NOT EXISTS ix_risk_country_sync_runs_started ON {runs} (started_at DESC)")

CHANGE_ACTIONS = ("ADDED", "UPDATED", "REACTIVATED", "REMOVED", "SKIPPED")
TRACKED = ("risk_category", "risk_level", "fatf_status", "action_required", "sanctions_regime", "source_url")


class SyncError(ValueError):
    """Bad settings, or a source that cannot be read."""


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def _text(value: Any, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value if value is not None else "")).strip()[:limit]


def clean_source(raw: dict[str, Any], index: int = 0) -> dict[str, Any]:
    source = {**DEFAULT_SOURCE, **{k: v for k, v in (raw or {}).items() if k in DEFAULT_SOURCE}}
    source["name"] = _text(source["name"], 150) or f"Source {index + 1}"
    source["url"] = str(source["url"] or "").strip()[:2048]
    if not source["url"]:
        raise SyncError(f"{source['name']}: enter the link.")
    if not (re.match(r"(?i)^https?://", source["url"]) or re.match(r"(?i)^file://", source["url"])
            or re.match(r"^([A-Za-z]:[\\/]|\\\\|/)", source["url"])):
        raise SyncError(f"{source['name']}: the link must start with http://, https:// or be a file path.")
    source["id"] = re.sub(r"[^a-z0-9-]", "", str(source["id"] or "").lower())[:40] or uuid.uuid4().hex[:12]
    source["enabled"] = bool(source["enabled"])
    source["category"] = _text(source["category"], 50)
    if not source["category"]:
        raise SyncError(f"{source['name']}: choose the risk category.")
    source["risk_level"] = str(source["risk_level"] or "HIGH").strip().upper()
    if source["risk_level"] not in LEVELS:
        raise SyncError(f"{source['name']}: the risk level must be one of {', '.join(LEVELS)}.")
    source["fatf_status"] = _text(source["fatf_status"], 150)
    source["action_required"] = _text(source["action_required"], 255)
    source["sanctions_regime"] = _text(source["sanctions_regime"], 255)
    source["start_text"] = _text(source["start_text"], 300)
    source["end_text"] = _text(source["end_text"], 300)
    source["list_heading"] = _text(source["list_heading"], 300)
    source["replaced_url"] = str(source["replaced_url"] or "").strip()[:2048]
    source["remove_missing"] = bool(source["remove_missing"])
    source["overwrite_manual"] = bool(source["overwrite_manual"])
    return source


def clean_config(raw: dict[str, Any], stored: dict[str, Any] | None = None) -> dict[str, Any]:
    config = {**DEFAULT_CONFIG, **(stored or {})}
    raw = raw or {}
    was_enabled = bool(config.get("enabled"))
    for key in ("enabled", "verify_tls", "sanctions_enabled"):
        if key in raw:
            config[key] = bool(raw[key])
    if "frequency" in raw:
        config["frequency"] = str(raw["frequency"] or "").lower()
    if config["frequency"] not in FREQUENCIES:
        raise SyncError("Choose daily, weekly or monthly.")
    if "time" in raw:
        config["time"] = str(raw["time"] or "").strip()
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", config["time"] or ""):
        raise SyncError("The update time must be HH:MM (24-hour), e.g. 06:00.")
    for key, low, high, label in (("weekday", 0, 6, "Day of the week"), ("month_day", 1, 31, "Day of the month"),
                                  ("timeout_seconds", 5, 300, "Timeout")):
        if key in raw:
            try:
                config[key] = int(raw[key])
            except (TypeError, ValueError):
                raise SyncError(f"{label} must be a number.") from None
        if not low <= int(config[key]) <= high:
            raise SyncError(f"{label} must be between {low} and {high}.")
    if "proxy" in raw:
        config["proxy"] = str(raw["proxy"] or "").strip()[:500]
    if config["proxy"] and not re.match(r"(?i)^(https?|socks5h?)://", config["proxy"]):
        raise SyncError("The proxy must look like http://proxy.bank.local:8080.")
    if "sources" in raw:
        sources = [clean_source(item, i) for i, item in enumerate(raw.get("sources") or [])]
        ids = [s["id"] for s in sources]
        if len(ids) != len(set(ids)):
            raise SyncError("Two sources have the same id.")
        config["sources"] = sources
    if config["enabled"] and not was_enabled:
        config["enabled_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    if config["enabled"] and not any(s.get("enabled") for s in config["sources"]):
        raise SyncError("Add at least one enabled source before switching automatic updates on.")
    return config


def _host(url: str) -> str:
    from urllib.parse import urlparse
    return (urlparse(url).hostname or "").lower()


def migrate_blocked_source(source: dict[str, Any]) -> dict[str, Any]:
    """A FATF source on fatf-gafi.org can never be downloaded (Cloudflare browser check).

    The two built-in FATF sources move to the HM Treasury notice on GOV.UK, which carries the
    same two lists; the original link is kept in ``replaced_url``. Other sources are unchanged.
    """
    host = _host(str(source.get("url") or ""))
    if not any(host == blocked or host.endswith("." + blocked) for blocked in BLOCKED_HOSTS):
        return source
    heading = {"fatf-black": GOVUK_BLACK_HEADING, "fatf-grey": GOVUK_GREY_HEADING}.get(str(source.get("id")))
    if heading is None:
        return source
    name = str(source.get("name") or "")
    return {**source, "replaced_url": source.get("url"), "url": GOVUK_FATF_NOTICE, "list_heading": heading,
            "start_text": "", "end_text": "",
            "name": name if "HM Treasury" in name else f"{name} (HM Treasury notice)".strip()}


class SyncSettings:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = None
        if not isinstance(data, dict):
            return json.loads(json.dumps(DEFAULT_CONFIG))
        config = {**DEFAULT_CONFIG, **data}
        config["sources"] = [migrate_blocked_source({**DEFAULT_SOURCE, **s})
                             for s in (data.get("sources") or []) if isinstance(s, dict)]
        return config

    def save(self, raw: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            config = clean_config(raw, self.load())
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(config, indent=2, ensure_ascii=False), encoding="utf-8")
            os.replace(temp, self.path)
            return config


# ---------------------------------------------------------------------------
# Schedule
# ---------------------------------------------------------------------------
def _slot(config: dict[str, Any], day: date) -> datetime:
    hour, minute = (int(part) for part in config["time"].split(":"))
    return datetime(day.year, day.month, day.day, hour, minute).astimezone()


def _month_day(config: dict[str, Any], year: int, month: int) -> date:
    return date(year, month, min(int(config["month_day"]), calendar.monthrange(year, month)[1]))


def last_slot(config: dict[str, Any], now: datetime | None = None) -> datetime:
    """The most recent scheduled time at or before ``now``."""
    now = now or datetime.now().astimezone()
    today = now.date()
    if config["frequency"] == "daily":
        slot = _slot(config, today)
        return slot if slot <= now else _slot(config, today - timedelta(days=1))
    if config["frequency"] == "weekly":
        back = (today.weekday() - int(config["weekday"])) % 7
        slot = _slot(config, today - timedelta(days=back))
        return slot if slot <= now else slot - timedelta(days=7)
    slot = _slot(config, _month_day(config, today.year, today.month))
    if slot <= now:
        return slot
    year, month = (today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)
    return _slot(config, _month_day(config, year, month))


def next_slot(config: dict[str, Any], now: datetime | None = None) -> datetime:
    """The next scheduled time after ``now``."""
    now = now or datetime.now().astimezone()
    if config["frequency"] == "daily":
        return last_slot(config, now) + timedelta(days=1)
    if config["frequency"] == "weekly":
        return last_slot(config, now) + timedelta(days=7)
    last = last_slot(config, now)
    year, month = (last.year, last.month + 1) if last.month < 12 else (last.year + 1, 1)
    return _slot(config, _month_day(config, year, month))


# ---------------------------------------------------------------------------
# Download and read a source
# ---------------------------------------------------------------------------
def _local_path(url: str) -> Path | None:
    if re.match(r"(?i)^file://", url):
        from urllib.parse import unquote, urlparse
        parsed = urlparse(url)
        path = unquote(parsed.path)
        if parsed.netloc:                      # file://server/share/list.csv
            return Path(f"//{parsed.netloc}{path}")
        return Path(path[1:] if re.match(r"^/[A-Za-z]:", path) else path)
    if re.match(r"^([A-Za-z]:[\\/]|\\\\|/)", url):
        return Path(url)
    return None


def download(url: str, config: dict[str, Any]) -> tuple[bytes, str]:
    """The source's bytes and content type. Raises SyncError with a readable reason."""
    path = _local_path(url)
    if path is not None:
        try:
            if path.stat().st_size > MAX_DOWNLOAD_BYTES:
                raise SyncError(f"The file is larger than {MAX_DOWNLOAD_BYTES // 1024 // 1024} MB.")
            return path.read_bytes(), ""
        except OSError as exc:
            raise SyncError(f"Could not read the file {path}: {exc.strerror or exc}") from None
    host = _host(url)
    if any(host == blocked or host.endswith("." + blocked) for blocked in BLOCKED_HOSTS):
        raise SyncError(f"{host} blocks automated downloads (a Cloudflare browser check), so it cannot be "
                        "updated automatically. Use the HM Treasury notice on GOV.UK (the default FATF sources), "
                        "or paste the list under \"Load a list by hand\".")
    if host == "www.gov.uk":
        return _govuk_notice(url, config)
    return _http_get(url, config)


def _http_get(url: str, config: dict[str, Any], accept: str = "text/html,application/json,text/csv,*/*") -> tuple[bytes, str]:
    import httpx
    try:
        with httpx.Client(timeout=float(config.get("timeout_seconds") or 30), follow_redirects=True,
                          verify=bool(config.get("verify_tls", True)), proxy=config.get("proxy") or None,
                          headers={"User-Agent": USER_AGENT, "Accept": accept}) as client:
            with client.stream("GET", url) as response:
                chunks, size = [], 0
                for chunk in response.iter_bytes():
                    size += len(chunk)
                    if size > MAX_DOWNLOAD_BYTES:
                        raise SyncError(f"The download is larger than {MAX_DOWNLOAD_BYTES // 1024 // 1024} MB.")
                    chunks.append(chunk)
                body = b"".join(chunks)
                if _is_challenge(body):
                    raise SyncError("The site blocks automated downloads (a browser check such as Cloudflare). "
                                    "Open the page in your browser and paste the list under \"Load a list by "
                                    "hand\", or save it to a file or an internal link and use that instead.")
                if response.status_code >= 400:
                    raise SyncError(f"The link answered HTTP {response.status_code}.")
                return body, response.headers.get("content-type", "")
    except SyncError:
        raise
    except httpx.TimeoutException:
        raise SyncError(f"No answer within {config.get('timeout_seconds') or 30} seconds.") from None
    except httpx.HTTPError as exc:
        raise SyncError(f"Could not download the link: {type(exc).__name__}: {exc}"[:400]) from None


GOVUK_META = re.compile(r"<!-- govuk-notice updated=(?P<updated>[^ ]*) title=(?P<title>.*?) -->")


def _govuk_api_url(url: str) -> str:
    """A GOV.UK page link as its content API link (https://www.gov.uk/api/content/<path>)."""
    from urllib.parse import urlparse
    path = urlparse(url).path.rstrip("/")
    return url if path.startswith("/api/content/") else f"https://www.gov.uk/api/content{path}"


def _govuk_notice(url: str, config: dict[str, Any]) -> tuple[bytes, str]:
    """Read a GOV.UK page through the official content API (JSON for programs).

    A publication's text is usually in a child HTML publication: follow the first one. Returns
    the notice's HTML with its "last updated" date in a leading comment (see GOVUK_META).
    """
    item = _govuk_item(_govuk_api_url(url), config)
    children = [c for c in (item.get("links") or {}).get("children") or []
                if c.get("document_type") == "html_publication" and c.get("api_url")]
    if children:
        item = _govuk_item(children[0]["api_url"], config)
    body = (item.get("details") or {}).get("body")
    if not isinstance(body, str) or not body.strip():
        raise SyncError("The GOV.UK page has no text to read. Check the link.")
    if item.get("withdrawn_notice"):
        raise SyncError("HM Treasury has withdrawn this GOV.UK notice; nothing was changed. "
                        "Open GOV.UK and use the link of the current notice.")
    updated = str(item.get("public_updated_at") or "")
    title = re.sub(r"\s+", " ", str(item.get("title") or "")).replace("-->", "")[:200]
    return f"<!-- govuk-notice updated={updated} title={title} -->\n{body}".encode("utf-8"), "text/html"


def _govuk_item(api_url: str, config: dict[str, Any]) -> dict[str, Any]:
    body, _ = _http_get(api_url, config, accept="application/json")
    try:
        item = json.loads(body)
    except ValueError:
        raise SyncError("GOV.UK did not answer with its content data (JSON). Check the link.") from None
    if not isinstance(item, dict) or "details" not in item:
        raise SyncError("The link is not a GOV.UK page. Check the link.")
    return item


def notice_age_warning(body: bytes, now: datetime | None = None) -> tuple[str | None, str | None]:
    """(published date, warning) for a GOV.UK notice; a warning when it looks out of date."""
    match = GOVUK_META.search(body[:600].decode("utf-8", "ignore"))
    if not match or not match.group("updated"):
        return None, None
    try:
        updated = datetime.fromisoformat(match.group("updated").replace("Z", "+00:00"))
    except ValueError:
        return match.group("updated"), None
    now = now or datetime.now(updated.tzinfo)
    age = (now - updated).days
    warning = None
    if age > STALE_AFTER_DAYS:
        warning = (f"The HM Treasury notice was last updated {age} days ago ({updated.date().isoformat()}). "
                   "FATF updates its lists about every four months: check GOV.UK for a newer notice.")
    return updated.date().isoformat(), warning


def _is_challenge(body: bytes) -> bool:
    head = body[:20000].decode("utf-8", "ignore")
    return "challenges.cloudflare.com" in head or ("<title>Just a moment...</title>" in head)


def _decode(body: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return body.decode(encoding)
        except UnicodeDecodeError:
            continue
    return body.decode("utf-8", "ignore")


def html_to_text(markup: str) -> str:
    markup = re.sub(r"(?is)<(script|style|noscript|svg|head)\b.*?</\1>", " ", markup)
    markup = re.sub(r"(?is)<!--.*?-->", " ", markup)
    markup = re.sub(r"(?i)<(br|/p|/li|/tr|/h\d|/div|/td|/th)\b[^>]*>", "\n", markup)
    markup = re.sub(r"(?s)<[^>]+>", " ", markup)
    return re.sub(r"[ \t\r\f\v]+", " ", html.unescape(markup))


def _between(content: str, start_text: str, end_text: str, optional: bool = False) -> str:
    """The part of the text between the markers. ``optional``: a marker that is missing is
    ignored (a list pasted by hand usually holds only the countries)."""
    lower = content.lower()
    if start_text and optional and lower.find(start_text.lower()) == -1:
        start_text = ""
    if end_text and optional and lower.find(end_text.lower()) == -1:
        end_text = ""
    if start_text:
        at = lower.find(start_text.lower())
        if at == -1:
            raise SyncError(f"The start text \"{start_text}\" is not on the page any more; nothing was changed. "
                            "Check the page and the start text.")
        content, lower = content[at + len(start_text):], lower[at + len(start_text):]
    if end_text:
        at = lower.find(end_text.lower())
        if at == -1:
            raise SyncError(f"The end text \"{end_text}\" is not on the page any more; nothing was changed.")
        content = content[:at]
    return content


HEADING = re.compile(r"(?is)<h([1-6])\b[^>]*>(.*?)</h\1\s*>")
LIST_BLOCK = re.compile(r"(?is)<(ul|ol)\b[^>]*>.*?</\1\s*>")


def _plain(markup: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"(?s)<[^>]+>", " ", markup))).strip().lower()


def list_after_heading(markup: str, heading: str, optional: bool = False) -> str:
    """Only the first bulleted / numbered list under a heading (up to the next heading).

    Pages that mention the same lists in their prose (e.g. "subject to a call to action") are
    read safely this way. A heading that is no longer on the page stops the update.
    """
    wanted = re.sub(r"\s+", " ", heading).strip().lower()
    headings = list(HEADING.finditer(markup))
    match = (next((h for h in headings if _plain(h.group(2)) == wanted), None)
             or next((h for h in headings if wanted in _plain(h.group(2))), None))
    if match is None:
        if optional:
            return markup
        raise SyncError(f"The heading \"{heading}\" is not on the page any more; nothing was changed. "
                        "Check the page and the list heading.")
    following = next((h for h in headings if h.start() > match.end()), None)
    section = markup[match.end(): following.start() if following else len(markup)]
    block = LIST_BLOCK.search(section)
    if block is None:
        if optional:
            return markup
        raise SyncError(f"There is no list under the heading \"{heading}\"; nothing was changed.")
    return block.group(0)


CODE_KEYS = ("iso_alpha2", "iso2", "alpha2", "alpha_2", "iso", "code", "country_code", "iso_code",
             "iso_alpha3", "iso3", "alpha3", "alpha_3")
NAME_KEYS = ("country_name", "country", "name", "jurisdiction", "state")


def _from_record(record: Any) -> tuple[str | None, str]:
    """(alpha-2, label) for one JSON/CSV record."""
    if isinstance(record, str):
        return iso_countries.lookup_code(record), record
    if not isinstance(record, dict):
        return None, str(record)
    lowered = {str(k).strip().lower().replace(" ", "_").replace("-", "_"): v for k, v in record.items()}
    label = next((str(lowered[k]) for k in NAME_KEYS if lowered.get(k)), "")
    for key in CODE_KEYS:
        if lowered.get(key):
            code = iso_countries.lookup_code(str(lowered[key]))
            if code:
                return code, label or str(lowered[key])
    return (iso_countries.lookup_code(label) if label else None), label


def read_countries(body: bytes, content_type: str, source: dict[str, Any]) -> dict[str, Any]:
    """The countries a downloaded source names: {format, countries: [{iso2, text}], unknown: [...]}."""
    content = _decode(body)
    stripped = content.lstrip()
    found: list[tuple[str, str]] = []
    unknown: list[str] = []
    kind = "text"
    if "json" in content_type or stripped[:1] in ("[", "{"):
        try:
            data = json.loads(stripped)
            kind = "json"
        except ValueError:
            data = None
        if data is not None:
            if isinstance(data, dict):        # {"countries": [...]} or {"data": [...]}
                data = next((v for v in data.values() if isinstance(v, list)), [data])
            for record in data if isinstance(data, list) else []:
                code, label = _from_record(record)
                (found.append((code, label)) if code else unknown.append(label))
    is_html = "html" in content_type or bool(re.search(r"(?i)<(html|body|div|p|table|ul)\b", content[:5000]))
    if kind == "text" and not is_html and ("csv" in content_type or _looks_like_csv(content)):
        kind = "csv"
        rows = list(csv.DictReader(io.StringIO(content), dialect=_dialect(content)))
        for record in rows:
            code, label = _from_record(record)
            if not code:
                values = [str(v) for v in record.values() if v]
                code = next((iso_countries.lookup_code(v) for v in values if iso_countries.lookup_code(v)), None)
                label = label or (values[0] if values else "")
            (found.append((code, label)) if code else unknown.append(label))
    if kind == "text":
        if is_html:
            kind = "html"
            if source.get("list_heading"):
                content = list_after_heading(content, source["list_heading"],
                                             optional=bool(source.get("_markers_optional")))
            content = html_to_text(content)
        content = _between(content, source.get("start_text") or "", source.get("end_text") or "",
                           optional=bool(source.get("_markers_optional")))
        found = iso_countries.find_in_text(content)
    elif source.get("start_text") or source.get("end_text"):
        pass                                   # markers only apply to pages and text
    seen: set[str] = set()
    countries = []
    for code, label in found:
        if code not in seen:
            seen.add(code)
            countries.append({"iso2": code, "text": str(label)[:150]})
    return {"format": kind, "countries": countries, "unknown": [u for u in unknown if u][:50]}


def _looks_like_csv(content: str) -> bool:
    first = content.lstrip().splitlines()[0] if content.strip() else ""
    if not re.search(r"(?i)(country|iso|alpha|jurisdiction|name|code)", first):
        return False
    # A header row with separators, or a one-column file with a header such as "iso2".
    return bool(re.search(r"[,;\t|]", first)) or bool(re.fullmatch(r"(?i)\s*[a-z_ 0-9-]{2,40}\s*", first))


def _dialect(content: str):
    try:
        return csv.Sniffer().sniff(content[:4000], delimiters=",;\t|")
    except csv.Error:
        return csv.excel


# ---------------------------------------------------------------------------
# The updater
# ---------------------------------------------------------------------------
def collect_programs(config: dict[str, Any]) -> dict[str, Any]:
    """Sanctions programmes by authority, downloaded with the update's proxy and timeout."""
    return sanctions_programs.collect(lambda url, accept: _http_get(url, config, accept=accept)[0])


class RiskCountrySync:
    def __init__(self, settings: SyncSettings, database: Callable[[], Any],
                 on_change: Callable[[], None] | None = None,
                 fetch: Callable[[str, dict[str, Any]], tuple[bytes, str]] = download,
                 programs: Callable[[dict[str, Any]], dict[str, Any]] | None = None):
        self.settings = settings
        self._database = database
        self._on_change = on_change
        self._fetch = fetch
        self._programs = programs or collect_programs
        self._tables_ready_for: int | None = None
        self._run_lock = threading.Lock()
        self._task: asyncio.Task | None = None
        self.progress: dict[str, Any] | None = None    # the run in progress, for the log page

    # -- tables ---------------------------------------------------------
    def _engine(self):
        store = self._database()
        engine = store._ready()
        if self._tables_ready_for != id(store):
            runs, changes = store._qualified("risk_country_sync_runs"), store._qualified("risk_country_sync_changes")
            try:
                with engine.begin() as conn:
                    conn.execute(text(RUNS_DDL.format(runs=runs)))
                    conn.execute(text(CHANGES_DDL.format(runs=runs, changes=changes)))
                    for ddl in INDEX_DDL:
                        conn.execute(text(ddl.format(runs=runs, changes=changes)))
                    # A run cut short by a restart is not running any more.
                    conn.execute(text(f"UPDATE {runs} SET status = 'FAILED', finished_at = now(), "
                                      f"error = COALESCE(error, 'Interrupted (the application was restarted).') "
                                      f"WHERE status = 'RUNNING'"))
            except SQLAlchemyError as exc:
                from .database import DatabaseUnavailable
                raise DatabaseUnavailable(
                    f"Could not prepare the update log tables ({type(exc).__name__}). If the database role cannot "
                    "create tables, run sql/migrations/005_risk_country_sync.sql as a DBA.") from exc
            self._tables_ready_for = id(store)
        return store, engine

    # -- one source -----------------------------------------------------
    def check_source(self, source: dict[str, Any], config: dict[str, Any] | None = None) -> dict[str, Any]:
        """Download and read one source; no changes. Used by "Test" on the settings page."""
        config = config or self.settings.load()
        source = clean_source(source)
        started = time.monotonic()
        body, content_type = self._fetch(source["url"], config)
        result = read_countries(body, content_type, source)
        result["bytes"] = len(body)
        result["published"], result["warning"] = notice_age_warning(body)
        result["elapsed_ms"] = int((time.monotonic() - started) * 1000)
        result["countries"] = [{**c, "name": iso_countries.COUNTRIES[c["iso2"]]["name"]} for c in result["countries"]]
        return result

    # -- a run ------------------------------------------------------------
    def run(self, trigger: str = "manual", user: str | None = None, dry_run: bool = False,
            only: list[str] | None = None, supplied: dict[str, tuple[bytes, str]] | None = None) -> dict[str, Any]:
        """Update the list from every enabled source. ``dry_run`` shows the changes without saving."""
        if not self._run_lock.acquire(blocking=False):
            raise SyncError("An update is already running.")
        try:
            return self._run(trigger, user, dry_run, only, supplied or {})
        finally:
            self.progress = None
            self._run_lock.release()

    def import_list(self, source_id: str, content: str, filename: str = "", user: str | None = None,
                    preview: bool = False) -> dict[str, Any]:
        """Update from a list pasted or uploaded by hand, using one source's settings.

        For sites that block automated downloads (FATF): open the page in a browser, then paste
        the list or upload the saved page. Missing start / end text is ignored here.
        """
        if not str(content or "").strip():
            raise SyncError("Paste the list or choose a file first.")
        body = str(content).encode("utf-8")
        if len(body) > MAX_DOWNLOAD_BYTES:
            raise SyncError(f"The list is larger than {MAX_DOWNLOAD_BYTES // 1024 // 1024} MB.")
        name = str(filename or "").lower()
        kind = ("text/csv" if name.endswith(".csv") else "application/json" if name.endswith(".json")
                else "text/html" if name.endswith((".html", ".htm")) else "")
        sources = {s.get("id") for s in self.settings.load().get("sources") or []}
        if source_id not in sources:
            raise SyncError("Choose the source whose category and settings the list should use.")
        return self.run("import", user, preview, [source_id], {source_id: (body, kind)})

    def _run(self, trigger: str, user: str | None, dry_run: bool, only: list[str] | None,
             supplied: dict[str, tuple[bytes, str]] | None = None) -> dict[str, Any]:
        supplied = supplied or {}
        config = self.settings.load()
        sources = [clean_source(s, i) for i, s in enumerate(config.get("sources") or [])]
        sources = [s for s in sources if (s["id"] in only if only else s["enabled"])]
        if not sources:
            raise SyncError("There is no enabled source to update from.")
        store, engine = self._engine()
        runs, changes_table = store._qualified("risk_country_sync_runs"), store._qualified("risk_country_sync_changes")
        risk = store._qualified("risk_countries")
        run_id = None
        if not dry_run:
            with engine.begin() as conn:
                run_id = conn.execute(text(
                    f"INSERT INTO {runs} (trigger, requested_by, status) VALUES (:trigger, :user, 'RUNNING') "
                    f"RETURNING run_id"), {"trigger": trigger, "user": (user or "")[:150] or None}).scalar_one()
        self.progress = {"run_id": run_id, "trigger": trigger, "started_at": time.time(), "total": len(sources),
                         "done": 0, "source": None, "step": "Starting", "dry_run": dry_run}

        # 1. Download every source first (slow; no database transaction open meanwhile).
        downloads: list[dict[str, Any]] = []
        for source in sources:
            self.progress.update(source=source["name"], step="Downloading")
            started = time.monotonic()
            entry = {"id": source["id"], "name": source["name"], "url": source["url"], "category": source["category"]}
            try:
                if source["id"] in supplied:          # pasted or uploaded by hand
                    body, content_type = supplied[source["id"]]
                    entry["url"] = "(pasted / uploaded list)"
                    read_source = {**source, "_markers_optional": True}
                else:
                    body, content_type = self._fetch(source["url"], config)
                    read_source = source
                    published, warning = notice_age_warning(body)
                    if published:
                        entry["published"] = published
                    if warning:
                        entry["warning"] = warning
                self.progress["step"] = "Reading"
                read = read_countries(body, content_type, read_source)
                entry.update(bytes=len(body), format=read["format"], found=len(read["countries"]),
                             unknown=read["unknown"][:20])
                if not read["countries"]:
                    raise SyncError("No countries were found in the downloaded list; nothing was changed. "
                                    "Check the link and the start / end text.")
                entry["status"], entry["countries"] = "OK", [c["iso2"] for c in read["countries"]]
            except SyncError as exc:
                entry.update(status="FAILED", error=str(exc))
            except Exception as exc:              # never let one source stop the others
                logger.exception("risk_sync_source_failed source=%s", source["name"])
                entry.update(status="FAILED", error=f"{type(exc).__name__}: {exc}"[:400])
            entry["elapsed_ms"] = int((time.monotonic() - started) * 1000)
            downloads.append(entry)
            self.progress["done"] += 1

        # 1b. Sanctions programmes (UN, OFAC, EU, UK) for the countries' "Sanctions" line.
        programs, sanctions_entry = None, None
        if config.get("sanctions_enabled", True) and trigger != "import":
            self.progress.update(source="Sanctions programmes", step="Checking UN, OFAC, EU and UK")
            started = time.monotonic()
            sanctions_entry = {"id": "sanctions", "name": "Sanctions programmes (UN, OFAC, EU, UK)",
                               "url": ", ".join(dict.fromkeys(sanctions_programs.SOURCES.values())),
                               "category": "Sanctions"}
            try:
                programs = self._programs(config)
            except Exception as exc:              # the lists above are still applied
                logger.exception("risk_sync_sanctions_failed")
                programs = None
                sanctions_entry.update(status="FAILED", error=f"{type(exc).__name__}: {exc}"[:400])
            if programs is not None:
                errors = programs.get("errors") or {}
                read = [a for a in sanctions_programs.AUTHORITIES if a in (programs.get("programs") or {})]
                if not read:
                    sanctions_entry.update(status="FAILED", error="; ".join(f"{a}: {e}" for a, e in errors.items())[:400])
                    programs = None
                else:
                    sanctions_entry.update(status="OK", authorities=read)
                    if errors:
                        sanctions_entry["warning"] = ("Not read this time (kept as before): "
                                                      + "; ".join(f"{a}: {e}" for a, e in errors.items()))[:400]
            sanctions_entry["elapsed_ms"] = int((time.monotonic() - started) * 1000)

        # 2. Apply the changes in one transaction.
        self.progress.update(source=None, step="Saving changes")
        changes: list[dict[str, Any]] = []
        try:
            with engine.connect() as conn, conn.begin() as transaction:
                rows = {str(r["iso_alpha2"]).strip().upper(): dict(r) for r in conn.execute(text(
                    f"SELECT country_id, country_name, iso_alpha2, iso_alpha3, risk_category, risk_level, fatf_status, "
                    f"action_required, sanctions_regime, source_url, is_active, metadata FROM {risk}")).mappings()}
                for row in rows.values():
                    row["metadata"] = row["metadata"] if isinstance(row["metadata"], dict) else {}
                sync_ids = {s["id"] for s in config.get("sources") or [] if s.get("id")}
                sync_urls = {s["url"] for s in config.get("sources") or [] if s.get("url")}
                sync_categories = {s["category"] for s in config.get("sources") or [] if s.get("category")}
                claimed: dict[str, str] = {}              # iso2 -> source that set it in this run
                removals: list = []
                for source, entry in zip(sources, downloads):
                    if entry["status"] != "OK":
                        continue
                    counts = self._apply_source(conn, risk, rows, source, entry["countries"], sync_ids,
                                                (sync_urls, sync_categories), claimed, changes, removals)
                    entry.update(counts)
                self._remove(conn, risk, removals, claimed, downloads, sources, changes)
                if sanctions_entry is not None:
                    if programs is not None:
                        sanctions_entry["updated"] = self._apply_sanctions(conn, risk, rows, programs,
                                                                           sanctions_entry["name"], changes)
                    downloads.append(sanctions_entry)
                totals = {key: sum(int(e.get(key) or 0) for e in downloads)
                          for key in ("found", "added", "updated", "reactivated", "removed", "unchanged", "skipped")}
                failed = [e for e in downloads if e["status"] != "OK"]
                status = "FAILED" if len(failed) == len(downloads) else "PARTIAL" if failed else "OK"
                error = "; ".join(f"{e['name']}: {e['error']}" for e in failed)[:2000] or None
                if dry_run:
                    transaction.rollback()      # a preview: show what would change, save nothing
                else:
                    for change in changes:
                        conn.execute(text(
                            f"INSERT INTO {changes_table} (run_id, source_name, iso_alpha2, country_name, action, details) "
                            f"VALUES (:run, :source, :iso2, :name, :action, CAST(:details AS jsonb))"),
                            {"run": run_id, "source": change["source"][:150], "iso2": change["iso2"],
                             "name": change["country"][:150], "action": change["action"],
                             "details": json.dumps(change["details"], ensure_ascii=False, default=str)})
                    conn.execute(text(
                        f"UPDATE {runs} SET finished_at = now(), status = :status, error = :error, "
                        f"found = :found, added = :added, updated = :updated, reactivated = :reactivated, "
                        f"removed = :removed, unchanged = :unchanged, skipped = :skipped, "
                        f"sources = CAST(:sources AS jsonb) WHERE run_id = :run"),
                        {**totals, "status": status, "error": error, "run": run_id,
                         "sources": json.dumps([{k: v for k, v in e.items() if k != "countries"} for e in downloads],
                                               ensure_ascii=False)})
        except Exception as exc:
            logger.exception("risk_sync_failed run_id=%s", run_id)
            if run_id is not None:
                try:
                    with engine.begin() as conn:
                        conn.execute(text(f"UPDATE {runs} SET finished_at = now(), status = 'FAILED', error = :error, "
                                          f"sources = CAST(:sources AS jsonb) WHERE run_id = :run"),
                                     {"error": f"Saving the changes failed: {type(exc).__name__}: {exc}"[:2000],
                                      "run": run_id, "sources": json.dumps(
                                          [{k: v for k, v in e.items() if k != "countries"} for e in downloads])})
                except SQLAlchemyError:
                    pass
            raise
        if not dry_run and any(c["action"] in ("ADDED", "UPDATED", "REACTIVATED", "REMOVED") for c in changes):
            if self._on_change:
                try:
                    self._on_change()               # country detection rebuilds its index
                except Exception:
                    logger.exception("risk_sync_on_change_failed")
        logger.info("risk_sync_finished run_id=%s trigger=%s status=%s %s", run_id, trigger, status,
                    " ".join(f"{k}={v}" for k, v in totals.items()))
        return {"run_id": run_id, "dry_run": dry_run, "status": status, "error": error, **totals,
                "sources": [{k: v for k, v in e.items() if k != "countries"} for e in downloads],
                "changes": changes}

    def _apply_sanctions(self, conn, risk: str, rows: dict[str, dict[str, Any]], programs: dict[str, Any],
                         source_name: str, changes: list[dict[str, Any]]) -> int:
        """Fill "Sanctions" (e.g. "UN, OFAC, EU, UK") for every active country on the list.

        The programme names per authority are kept in metadata.sanctions. A country with no
        official programme keeps a value typed by hand; an authority that could not be read
        this time keeps what it had.
        """
        updated = 0
        for iso2, row in rows.items():
            if not row.get("is_active"):
                continue
            metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
            previous = metadata.get("sanctions") if isinstance(metadata.get("sanctions"), dict) else {}
            regimes = sanctions_programs.merged_regimes(iso2, programs, previous.get("programs"))
            value = sanctions_programs.regime_text(regimes)
            if value is None and not previous:
                continue                          # nothing official; leave any text typed by hand
            info = {"sanctions": {"programs": regimes, "checked_at": programs.get("checked_at"),
                                  "sources": {a: sanctions_programs.SOURCES[a] for a in regimes}}}
            before = row.get("sanctions_regime") or None
            if before != value:
                conn.execute(text(
                    f"UPDATE {risk} SET sanctions_regime = :value, metadata = COALESCE(metadata, '{{}}'::jsonb) "
                    f"|| CAST(:meta AS jsonb) WHERE country_id = :id"),
                    {"value": value, "meta": json.dumps(info, ensure_ascii=False), "id": row["country_id"]})
                changes.append({"source": source_name, "iso2": iso2, "country": str(row["country_name"]),
                                "action": "UPDATED",
                                "details": {"before": {"sanctions_regime": before},
                                            "after": {"sanctions_regime": value}, "programs": regimes}})
                updated += 1
            else:
                conn.execute(text(
                    f"UPDATE {risk} SET metadata = COALESCE(metadata, '{{}}'::jsonb) || CAST(:meta AS jsonb) "
                    f"WHERE country_id = :id"), {"meta": json.dumps(info, ensure_ascii=False), "id": row["country_id"]})
            row["sanctions_regime"] = value
            row["metadata"] = {**metadata, **info}
        return updated

    def _apply_source(self, conn, risk: str, rows: dict[str, dict[str, Any]], source: dict[str, Any],
                      found: list[str], sync_ids: set[str], adopt: tuple[set[str], set[str]], claimed: dict[str, str],
                      changes: list[dict[str, Any]], removals: list) -> dict[str, int]:
        counts = {"added": 0, "updated": 0, "reactivated": 0, "removed": 0, "unchanged": 0, "skipped": 0}
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        wanted = {"risk_category": source["category"], "risk_level": source["risk_level"], "source_url": source["url"]}
        for key in ("fatf_status", "action_required", "sanctions_regime"):
            if source[key]:
                wanted[key] = source[key]

        def log(action: str, iso2: str, name: str, details: dict[str, Any]) -> None:
            counts[{"ADDED": "added", "UPDATED": "updated", "REACTIVATED": "reactivated", "REMOVED": "removed",
                    "SKIPPED": "skipped"}[action]] += 1
            changes.append({"source": source["name"], "iso2": iso2, "country": name, "action": action, "details": details})

        def owned_by_sync(row: dict[str, Any]) -> bool:
            """Set by an update source before (or loaded from a source's link under its category)."""
            if row["metadata"].get("sync_source") in sync_ids:
                return True
            urls, categories = adopt
            return (row.get("source_url") or "") in urls and row.get("risk_category") in categories

        for iso2 in found:
            iso = iso_countries.COUNTRIES[iso2]
            row = rows.get(iso2)
            if iso2 in claimed:
                if claimed[iso2] != source["name"]:
                    log("SKIPPED", iso2, str(row["country_name"] if row else iso["name"]),
                        {"reason": f"Already set by \"{claimed[iso2]}\" in this run (sources run top to bottom)."})
                continue
            claimed[iso2] = source["name"]
            meta = {"sync_source": source["id"], "sync_source_name": source["name"], "last_seen": now}
            if row is None:
                values = {"country_name": iso["name"], "iso_alpha2": iso2, "iso_alpha3": iso["iso_alpha3"],
                          "country_code_numeric": iso["country_code_numeric"], "fatf_status": None,
                          "action_required": None, "sanctions_regime": None, **wanted}
                clash = next((r for r in rows.values() if str(r["iso_alpha3"]).strip() == iso["iso_alpha3"]), None)
                if clash:
                    log("SKIPPED", iso2, iso["name"], {"reason": f"ISO code {iso['iso_alpha3']} is already used by "
                                                                 f"{clash['country_name']}."})
                    continue
                new_id = conn.execute(text(
                    f"INSERT INTO {risk} (country_name, iso_alpha2, iso_alpha3, country_code_numeric, risk_category, "
                    f"risk_level, fatf_status, action_required, sanctions_regime, source_url, is_active, metadata) "
                    f"VALUES (:country_name, :iso_alpha2, :iso_alpha3, :country_code_numeric, :risk_category, "
                    f":risk_level, :fatf_status, :action_required, :sanctions_regime, :source_url, TRUE, "
                    f"CAST(:metadata AS jsonb)) RETURNING country_id"),
                    {**values, "metadata": json.dumps(meta)}).scalar_one()
                rows[iso2] = {**values, "country_id": new_id, "is_active": True, "metadata": meta}
                log("ADDED", iso2, iso["name"], {"after": {k: values.get(k) for k in TRACKED}})
                continue
            name = str(row["country_name"])
            same_category = row["risk_category"] == source["category"]
            if row["is_active"] and not same_category and not owned_by_sync(row) and not source["overwrite_manual"]:
                log("SKIPPED", iso2, name, {"reason": f"Kept as {row['risk_category']} (added by hand). "
                                                      f"Tick \"May change countries added by hand\" to move it."})
                continue
            if row["is_active"] and same_category and not owned_by_sync(row) and not source["overwrite_manual"]:
                counts["unchanged"] += 1           # already on the list as this category: leave it as it is
                continue
            before = {k: row.get(k) for k in TRACKED}
            diff = {k: v for k, v in wanted.items() if (row.get(k) or None) != (v or None)}
            if row["is_active"] and not diff:
                counts["unchanged"] += 1
                conn.execute(text(f"UPDATE {risk} SET metadata = COALESCE(metadata, '{{}}'::jsonb) || "
                                  f"CAST(:meta AS jsonb) WHERE country_id = :id"),
                             {"meta": json.dumps(meta), "id": row["country_id"]})
                row["metadata"] = {**row["metadata"], **meta}
                continue
            assignments = ", ".join(f"{key} = :{key}" for key in diff)
            conn.execute(text(
                f"UPDATE {risk} SET {assignments + ', ' if assignments else ''}is_active = TRUE, "
                f"metadata = COALESCE(metadata, '{{}}'::jsonb) || CAST(:meta AS jsonb) WHERE country_id = :id"),
                {**diff, "meta": json.dumps(meta), "id": row["country_id"]})
            action = "UPDATED" if row["is_active"] else "REACTIVATED"
            row.update(diff, is_active=True, metadata={**row["metadata"], **meta})
            log(action, iso2, name, {"before": {k: before[k] for k in diff} if diff else {},
                                     "after": diff, **({"was": "switched off"} if action == "REACTIVATED" else {})})

        if source["remove_missing"]:
            mine = [r for r in rows.values() if r["is_active"] and r["metadata"].get("sync_source") == source["id"]]
            gone = [r for r in mine if str(r["iso_alpha2"]).strip().upper() not in set(found)]
            if gone and len(gone) > 3 and len(gone) > LARGE_REMOVAL_SHARE * len(mine):
                for r in gone:
                    log("SKIPPED", str(r["iso_alpha2"]).strip(), str(r["country_name"]),
                        {"reason": f"Not removed: {len(gone)} of {len(mine)} countries would be removed at once, which "
                                   f"usually means the page changed. Check the source."})
            else:
                # Removed after every source ran: a country that moved to another source's list
                # (e.g. from the Black List to the Grey List) is updated there, not removed.
                removals.extend((source, r) for r in gone)
        return counts

    def _remove(self, conn, risk: str, removals: list, claimed: dict[str, str], downloads: list[dict[str, Any]],
                sources: list[dict[str, Any]], changes: list[dict[str, Any]]) -> None:
        now = datetime.now().astimezone().isoformat(timespec="seconds")
        entries = {source["id"]: entry for source, entry in zip(sources, downloads)}
        for source, row in removals:
            iso2 = str(row["iso_alpha2"]).strip().upper()
            if iso2 in claimed or not row["is_active"]:
                continue
            conn.execute(text(f"UPDATE {risk} SET is_active = FALSE, metadata = COALESCE(metadata, '{{}}'::jsonb) "
                              f"|| CAST(:meta AS jsonb) WHERE country_id = :id"),
                         {"meta": json.dumps({"removed_by": source["id"], "removed_at": now}), "id": row["country_id"]})
            row["is_active"] = False
            entry = entries[source["id"]]
            entry["removed"] = int(entry.get("removed") or 0) + 1
            changes.append({"source": source["name"], "iso2": iso2, "country": str(row["country_name"]),
                            "action": "REMOVED",
                            "details": {"reason": f"No longer on \"{source['name']}\".",
                                        "before": {"risk_category": row["risk_category"], "risk_level": row["risk_level"]}}})

    # -- log ------------------------------------------------------------
    def runs(self, limit: int = 50, status: str | None = None, trigger: str | None = None) -> list[dict[str, Any]]:
        store, engine = self._engine()
        runs = store._qualified("risk_country_sync_runs")
        where, params = ["TRUE"], {"limit": limit}
        if status:
            where.append("status = :status")
            params["status"] = status.upper()
        if trigger:
            where.append("trigger = :trigger")
            params["trigger"] = trigger.lower()
        with engine.connect() as conn:
            rows = conn.execute(text(f"SELECT * FROM {runs} WHERE {' AND '.join(where)} "
                                     f"ORDER BY run_id DESC LIMIT :limit"), params).mappings().all()
        return [_safe(dict(row)) for row in rows]

    def run_detail(self, run_id: int) -> dict[str, Any] | None:
        store, engine = self._engine()
        runs, changes = store._qualified("risk_country_sync_runs"), store._qualified("risk_country_sync_changes")
        with engine.connect() as conn:
            run = conn.execute(text(f"SELECT * FROM {runs} WHERE run_id = :id"), {"id": run_id}).mappings().first()
            if not run:
                return None
            items = conn.execute(text(f"SELECT * FROM {changes} WHERE run_id = :id ORDER BY change_id"),
                                 {"id": run_id}).mappings().all()
        return {**_safe(dict(run)), "changes": [_safe(dict(row)) for row in items]}

    def changes(self, limit: int = 100, action: str | None = None, query: str = "") -> list[dict[str, Any]]:
        store, engine = self._engine()
        changes, runs = store._qualified("risk_country_sync_changes"), store._qualified("risk_country_sync_runs")
        where, params = ["TRUE"], {"limit": limit}
        if action:
            where.append("c.action = :action")
            params["action"] = action.upper()
        if query:
            where.append("(c.country_name ILIKE :like OR c.iso_alpha2 ILIKE :like OR c.source_name ILIKE :like)")
            params["like"] = f"%{query}%"
        with engine.connect() as conn:
            rows = conn.execute(text(
                f"SELECT c.*, r.trigger, r.requested_by FROM {changes} c JOIN {runs} r ON r.run_id = c.run_id "
                f"WHERE {' AND '.join(where)} ORDER BY c.change_id DESC LIMIT :limit"), params).mappings().all()
        return [_safe(dict(row)) for row in rows]

    def last_scheduled(self) -> datetime | None:
        store, engine = self._engine()
        runs = store._qualified("risk_country_sync_runs")
        with engine.connect() as conn:
            return conn.execute(text(f"SELECT MAX(started_at) FROM {runs} WHERE trigger = 'scheduled'")).scalar()

    def status(self) -> dict[str, Any]:
        config = self.settings.load()
        info: dict[str, Any] = {"enabled": bool(config.get("enabled")), "running": self.progress is not None,
                                "progress": self.progress, "scheduler": self.is_running, "next_run": None,
                                "last_run": None}
        try:
            info["next_run"] = next_slot(clean_config({}, config)).isoformat() if config.get("enabled") else None
        except SyncError:
            pass
        try:
            last = self.runs(limit=1)
            info["last_run"] = last[0] if last else None
        except Exception as exc:
            info["log_error"] = str(exc)[:300]
        return info

    # -- schedule -------------------------------------------------------
    def due(self, now: datetime | None = None) -> bool:
        config = self.settings.load()
        if not config.get("enabled"):
            return False
        try:
            config = clean_config({}, config)
        except SyncError:
            return False
        now = now or datetime.now().astimezone()
        slot = last_slot(config, now)
        enabled_at = config.get("enabled_at")
        if enabled_at and slot < datetime.fromisoformat(enabled_at):
            return False                       # the slot passed before updates were switched on
        last = self.last_scheduled()
        return last is None or last < slot

    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if not self.is_running:
            self._task = asyncio.create_task(self._loop())

    def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()

    async def _loop(self) -> None:
        while True:
            try:
                if await asyncio.to_thread(self.due):
                    await asyncio.to_thread(self.run, "scheduled")
            except SyncError as exc:
                logger.warning("risk_sync_scheduled_skipped reason=%s", exc)
            except Exception as exc:          # database down etc.: try again next round
                logger.warning("risk_sync_scheduled_failed error=%s", exc)
            await asyncio.sleep(30)


def _safe(row: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for key, value in row.items():
        if isinstance(value, (datetime, date)):
            value = value.isoformat()
        elif isinstance(value, str) and key == "iso_alpha2":
            value = value.strip()
        out[key] = value
    return out
