"""Reports for the Reports page.

Every report has the same shape so one page can render, print and export them:

    {id, title, subtitle, generated_at, generated_by, period,
     summary:  [{label, value, tone?, hint?}],
     findings: [{level: ok|info|warn|risk, text}],
     sections: [{id, title, description?, kind: "kv"|"table", items|columns+rows, empty?}]}

Secrets (passwords, private keys, tokens) are never included.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
import time
from typing import Any, Callable

from .database import DatabaseUnavailable
from .duplicate_service import DEFAULT_RULES as DUPLICATE_DEFAULTS, duplicate_registry, load_duplicate_rules
from .mt_catalog import field_label, message_catalog
from .sftp_service import history_tracker, load_sftp_config

logger = logging.getLogger("swift.reports")

REPORTS = {
    "activity": {
        "title": "Screening activity",
        "description": "Volumes, possible matches, failures and the most frequent matches.",
        "period": True,
    },
    "decisions": {
        "title": "Case decisions",
        "description": "Released and blocked payments, who decided, and cases still waiting.",
        "period": True,
    },
    "countries": {
        "title": "High-risk country exposure",
        "description": "High-risk countries found in screened messages, by country and action.",
        "period": True,
    },
    "duplicates": {
        "title": "Duplicate payments",
        "description": "Messages flagged as possible duplicate payments, with the reason.",
        "period": True,
    },
    "configuration": {
        "title": "SWIFT configuration",
        "description": "Every connector setting in one document, with findings to review.",
        "period": False,
    },
}

DUPLICATE_CHECK_LABELS = {
    "exact_hash_enabled": "Identical message (SHA-256)",
    "uetr_enabled": "Same UETR",
    "trn_reference_enabled": "Same sender reference (:20: / MsgId)",
    "pde_pdm_enabled": "PDE / PDM possible-duplicate flags",
    "financial_attributes_enabled": "Same payment details (amount, currency, value date, beneficiary)",
}
POLICY_WORDS = {"FLAG_AND_WARN": "Flag and warn", "HOLD": "Hold for manual review", "LOG_ONLY": "Log only"}
MATCH_LEVEL_WORDS = {
    "EXACT_HASH": "Identical message", "UETR": "Same UETR", "TRN_REFERENCE": "Same sender reference",
    "PROTOCOL_FLAG": "PDE / PDM flag", "FINANCIAL_ATTRIBUTES": "Same payment details",
    "FIELD_MATCH": "All selected fields match",
}
SFTP_DIRECTORIES = (
    ("input_dir", "Inbox (core → SWIFT)"), ("swift_to_core_dir", "Inbox (SWIFT → core)"),
    ("clean_to_swift_dir", "Cleared to SWIFT"), ("clean_to_core_dir", "Cleared to core"),
    ("blocked_dir", "Rejected / blocked"), ("error_dir", "Errors"), ("archive_dir", "Archive"),
)


def yes_no(value: Any) -> str:
    return "Yes" if value else "No"


def _present(value: Any) -> bool:
    return value not in (None, "", "None", "null")


def kv(title: str, items: list[tuple[str, Any]], section_id: str, description: str = "") -> dict[str, Any]:
    return {"id": section_id, "title": title, "description": description, "kind": "kv",
            "items": [{"label": label, "value": "—" if value in (None, "") else value} for label, value in items]}


def table(title: str, columns: list[str], rows: list[list[Any]], section_id: str,
          description: str = "", empty: str = "Nothing to show.") -> dict[str, Any]:
    return {"id": section_id, "title": title, "description": description, "kind": "table",
            "columns": columns, "rows": rows, "empty": empty}


def _envelope(report_id: str, generated_by: str | None, period: tuple[date, date] | None = None) -> dict[str, Any]:
    meta = REPORTS[report_id]
    return {
        "id": report_id, "title": meta["title"], "subtitle": meta["description"],
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "generated_by": generated_by or "Not signed in",
        "period": {"from": period[0].isoformat(), "to": period[1].isoformat()} if period else None,
        "summary": [], "findings": [], "sections": [],
    }


# ── Configuration ────────────────────────────────────────────────────────────

def configuration_report(state: Any, generated_by: str | None = None) -> dict[str, Any]:
    report = _envelope("configuration", generated_by)
    findings: list[dict[str, str]] = report["findings"]
    integration = getattr(state, "integration_config", None) or {}
    mt_config = getattr(state, "mt_config", None) or {}
    database = getattr(state, "database", None)
    catalog = message_catalog()

    # Database
    try:
        db_status = database.connection_status() if database is not None else {"connected": False}
    except Exception as exc:  # pragma: no cover - defensive
        db_status = {"connected": False, "error": type(exc).__name__}
    if not db_status.get("connected"):
        findings.append({"level": "risk", "text": "PostgreSQL is not reachable: messages cannot be stored or screened."})

    # Matcher
    template = integration.get("alternative_screening_body_template") or {}
    from .auth_api import MissingServerAddress, matcher_url as resolve_matcher_url
    try:
        matcher_url = resolve_matcher_url(integration)
    except MissingServerAddress:
        matcher_url = ""
    if not matcher_url:
        findings.append({"level": "risk", "text": "No matcher URL is configured, so nothing can be screened."})
    elif str(matcher_url).startswith("http://"):
        findings.append({"level": "info", "text": "The matcher is called over plain HTTP. Use HTTPS if it is reachable outside a trusted network."})

    # Message rules
    global_score = mt_config.get("minimum_score", 85)
    types = mt_config.get("types") or {}
    active, inactive = [], []
    for name in sorted(types, key=lambda item: ((catalog.get(item) or {}).get("family", "MT"), item)):
        setting = types[name]
        screened = setting.get("enabled") and (setting.get("fields") or setting.get("detect_bic") or setting.get("detect_country"))
        (active if screened else inactive).append(name)
    rule_rows = []
    for name in active:
        setting = types[name]
        info = catalog.get(name) or {}
        fields = [field_label(name, key) for key in setting.get("fields") or []]
        override = setting.get("minimum_score")
        rule_rows.append([name, info.get("title") or "—", info.get("family", "MT"),
                          "; ".join(fields) or "None (BIC / country only)",
                          yes_no(setting.get("detect_bic")), yes_no(setting.get("detect_country")),
                          f"{override} (override)" if override is not None else f"{global_score} (global)"])
        if override is not None and int(override) < 70:
            findings.append({"level": "warn", "text": f"{name} uses a low minimum score of {override}; expect many false positives."})
    if not active:
        findings.append({"level": "risk", "text": "No message type is set up for screening."})
    if int(global_score or 0) < 70:
        findings.append({"level": "warn", "text": f"The global minimum score is {global_score}; expect many false positives."})
    elif int(global_score or 0) > 95:
        findings.append({"level": "warn", "text": f"The global minimum score is {global_score}; close spelling variants may be missed."})

    # SFTP
    sftp = load_sftp_config()
    patterns = [item.strip().lower() for item in str(sftp.get("file_pattern", "")).split(",") if item.strip()]
    accepts_xml = any(pattern.endswith(".xml") or pattern == "*" for pattern in patterns)
    mx_active = [name for name in active if (catalog.get(name) or {}).get("family") == "MX"]
    poller = getattr(state, "sftp_poller", None)
    if sftp.get("enabled", True):
        if not sftp.get("strict_host_key"):
            findings.append({"level": "warn", "text": "SFTP host-key checking is off, so the server's identity is not verified."})
        if mx_active and not accepts_xml:
            findings.append({"level": "warn", "text": "MX rules are enabled but the SFTP file pattern has no *.xml, so XML files are not picked up."})
        if sftp.get("delete_after_processing") and not _present(sftp.get("archive_dir")):
            findings.append({"level": "warn", "text": "Processed inbox files are deleted and no archive folder is set: originals are not kept."})
        missing = [label for key, label in SFTP_DIRECTORIES if key != "archive_dir" and not _present(sftp.get(key))]
        if missing:
            findings.append({"level": "warn", "text": f"SFTP folders not set: {', '.join(missing)}."})

    # Duplicates
    dup_rules = load_duplicate_rules()
    off = [label for key, label in DUPLICATE_CHECK_LABELS.items() if not dup_rules.get(key, True)]
    if len(off) == len(DUPLICATE_CHECK_LABELS):
        findings.append({"level": "risk", "text": "Every duplicate payment check is turned off."})
    elif off:
        findings.append({"level": "warn", "text": f"{len(off)} of {len(DUPLICATE_CHECK_LABELS)} duplicate checks are off: {', '.join(off)}."})
    window = dup_rules.get("lookback_window_days", DUPLICATE_DEFAULTS["lookback_window_days"])
    if int(window or 0) < 3:
        findings.append({"level": "warn", "text": f"The duplicate look-back window is only {window} day(s); a payment resent later is not caught."})

    # Reference data
    risk_totals, bic_total, reference_error = {}, None, None
    if db_status.get("connected"):
        try:
            risk_totals = database.list_risk_countries().get("totals", {})
            bic_total = (database.list_bic_directory(limit=1).get("kpis") or {}).get("total")
        except (DatabaseUnavailable, AttributeError) as exc:
            reference_error = str(exc)
    if db_status.get("connected") and bic_total == 0:
        findings.append({"level": "warn", "text": "The BIC directory is empty, so bank names and countries cannot be resolved."})

    if not findings:
        findings.append({"level": "ok", "text": "No configuration issues found."})

    report["summary"] = [
        {"label": "Database", "value": "Connected" if db_status.get("connected") else "Offline",
         "tone": "ok" if db_status.get("connected") else "risk"},
        {"label": "Message types screened", "value": len(active), "hint": f"{len(inactive)} not screened"},
        {"label": "Global minimum score", "value": global_score},
        {"label": "SFTP", "value": "Auto-polling" if sftp.get("auto_poll") and sftp.get("enabled", True)
         else "Enabled" if sftp.get("enabled", True) else "Disabled"},
        {"label": "Duplicate checks on", "value": f"{len(DUPLICATE_CHECK_LABELS) - len(off)} of {len(DUPLICATE_CHECK_LABELS)}",
         "tone": "ok" if not off else "warn"},
        {"label": "Findings to review", "value": sum(1 for item in findings if item["level"] in ("warn", "risk")),
         "tone": "risk" if any(item["level"] == "risk" for item in findings)
         else "warn" if any(item["level"] == "warn" for item in findings) else "ok"},
    ]

    sections = report["sections"]
    sections.append(kv("Database", [
        ("Status", "Connected" if db_status.get("connected") else f"Offline — {db_status.get('error') or 'unreachable'}"),
        ("Host", f"{db_status.get('host') or '—'}:{db_status.get('port') or '—'}"),
        ("Database", db_status.get("database")), ("Schema", db_status.get("schema")),
        ("User", db_status.get("user")),
    ], "database", "Where messages, results and history are stored. The password is never shown."))
    sections.append(kv("AML matcher", [
        ("Matcher URL", matcher_url), ("HTTP method", integration.get("alternative_screening_method")),
        ("Response format", template.get("format")),
        ("Score sent per request", "Taken from the message rules below (per type, else global)"),
        ("Request fields", ", ".join(sorted(key for key in template)) or "—"),
    ], "matcher", "The service every screened value is sent to, one request per value."))
    sections.append(table("Message screening rules",
                          ["Type", "Name", "Family", "Fields screened", "Bank BIC", "Bank country", "Minimum score"],
                          rule_rows, "rules",
                          f"Message types that are screened. Global minimum score: {global_score}.",
                          "No message type is screened."))
    if inactive:
        sections.append(kv("Not screened", [("Message types", ", ".join(inactive))], "rules-off",
                           "Configured but disabled, or enabled with nothing selected."))
    sections.append(kv("SFTP connection", [
        ("Enabled", yes_no(sftp.get("enabled", True))), ("Host", f"{sftp.get('host') or '—'}:{sftp.get('port') or 22}"),
        ("Username", sftp.get("username")),
        ("Sign-in method", "Private key" if sftp.get("auth_mode") == "key" else "Password"),
        ("Password stored", yes_no(_present(sftp.get("password")))),
        ("Private key stored", yes_no(_present(sftp.get("private_key")))),
        ("Host-key checking", "Strict" if sftp.get("strict_host_key") else "Off"),
        ("Timeout", f"{sftp.get('timeout') or '—'} s"),
        ("File pattern", sftp.get("file_pattern")),
        ("Auto-poll", f"{yes_no(sftp.get('auto_poll'))} — every {sftp.get('poll_interval_seconds') or '—'} s"
         + (" (running)" if getattr(poller, "is_running", False) else "")),
        ("Delete inbox file after processing", yes_no(sftp.get("delete_after_processing"))),
        ("Archive retention", f"{sftp.get('archive_retention_days')} days" if sftp.get("archive_retention_enabled") else "Off"),
    ], "sftp", "How messages are collected from and delivered to the SFTP server."))
    sections.append(table("SFTP folders", ["Purpose", "Path"],
                          [[label, sftp.get(key) if _present(sftp.get(key)) else "Not set"] for key, label in SFTP_DIRECTORIES]
                          + [["On hold (manual review)", f"{str(sftp.get('swift_root_dir') or '/var/swift').rstrip('/')}/4_ON_HOLD"]],
                          "sftp-folders", "Where each message ends up after screening."))
    sections.append(kv("Duplicate payment checks",
                       [(label, "On" if dup_rules.get(key, True) else "Off") for key, label in DUPLICATE_CHECK_LABELS.items()]
                       + [("Look-back window", f"{window} days"),
                          ("When a duplicate is found", POLICY_WORDS.get(dup_rules.get("policy_action"), dup_rules.get("policy_action")))],
                       "duplicates", "Signals used to spot a payment that was already sent."))
    sections.append(kv("Reference data", [
        ("High-risk countries (black list)", risk_totals.get("Black List", 0) if db_status.get("connected") else "—"),
        ("High-risk countries (grey list)", risk_totals.get("Grey List", 0) if db_status.get("connected") else "—"),
        ("BIC directory records", bic_total if bic_total is not None else "—"),
        ("Note", reference_error or ""),
    ], "reference", "Lookup tables used to resolve banks and countries."))
    return report


# ── Screening activity ───────────────────────────────────────────────────────

def _score(value: Any) -> str:
    return "—" if value is None else f"{float(value):.0f}"


def activity_report(state: Any, date_from: date, date_to: date, generated_by: str | None = None) -> dict[str, Any]:
    report = _envelope("activity", generated_by, (date_from, date_to))
    data = state.database.report_activity(date_from, date_to)
    by_status = {row["status"]: row for row in data["totals"]}
    total = sum(int(row["results"]) for row in data["totals"])
    hits = int((by_status.get("HIT") or {}).get("results", 0))
    errors = int((by_status.get("ERROR") or {}).get("results", 0))
    clear = int((by_status.get("CLEAR") or {}).get("results", 0))
    hit_messages = int((by_status.get("HIT") or {}).get("messages", 0))
    sftp = history_tracker.stats()

    report["summary"] = [
        {"label": "Messages screened", "value": data["messages"]},
        {"label": "Screening requests", "value": total, "hint": "one per screened value"},
        {"label": "Possible matches", "value": hits, "tone": "risk" if hits else "ok",
         "hint": f"in {hit_messages} message(s)"},
        {"label": "Clear", "value": clear, "tone": "ok"},
        {"label": "Failed", "value": errors, "tone": "warn" if errors else "ok"},
        {"label": "Possible duplicates", "value": len(data["duplicates"]), "tone": "warn" if data["duplicates"] else "ok"},
    ]
    findings = report["findings"]
    if not total:
        findings.append({"level": "info", "text": "No messages were screened in this period."})
    else:
        if errors:
            findings.append({"level": "warn", "text": f"{errors} of {total} requests ({errors * 100 / total:.0f}%) failed and need re-screening."})
        if hits:
            findings.append({"level": "risk", "text": f"{hit_messages} message(s) produced possible sanctions matches."})
        if data["duplicates"]:
            findings.append({"level": "warn", "text": f"{len(data['duplicates'])} message(s) were flagged as possible duplicate payments."})
        if not (errors or hits or data["duplicates"]):
            findings.append({"level": "ok", "text": "Every screened value was clear."})

    sections = report["sections"]
    sections.append(table("By message type", ["Type", "Messages", "Requests", "Possible matches", "Failed", "Top score"],
                          [[row["message_type"], row["messages"], row["results"], row["hits"], row["errors"], _score(row["top_score"])]
                           for row in data["by_type"]], "by-type", empty="No messages in this period."))
    sections.append(table("By day", ["Day", "Requests", "Possible matches", "Clear", "Failed"],
                          [[row["day"], row["results"], row["hits"], row["clear"], row["errors"]] for row in data["by_day"]],
                          "by-day", empty="No messages in this period."))
    sections.append(table("Most frequent matches", ["Matched entity", "Watch list", "Detections", "Top score"],
                          [[row["matched_entity"], row["watchlist"] or "—", row["detections"], _score(row["top_score"])]
                           for row in data["top_entities"]], "entities",
                          "Watch-list entries that matched most often.", "No matches in this period."))
    sections.append(table("Failure reasons", ["Reason", "Requests"],
                          [[row["reason"], row["results"]] for row in data["errors"]], "errors",
                          empty="No failed requests in this period."))
    sections.append(kv("SFTP processing (all time)", [
        ("Files processed", sftp.get("total", 0)),
        ("Routed clean", sftp.get("clean", 0)),
        ("Waiting for review", sftp.get("pending", 0)),
        ("Blocked", sftp.get("blocked", 0)),
        ("Errors", sftp.get("error", 0)),
    ], "sftp", "From the SFTP history file; not limited to the selected period."))
    return report


# ── Duplicate payments ───────────────────────────────────────────────────────

def duplicates_report(state: Any, date_from: date, date_to: date, generated_by: str | None = None) -> dict[str, Any]:
    report = _envelope("duplicates", generated_by, (date_from, date_to))
    data = state.database.report_activity(date_from, date_to)
    rules = load_duplicate_rules()
    flagged = data["duplicates"]
    level_counts: dict[str, int] = {}
    rows = []
    for item in flagged:
        verdict = item.get("duplicate_check") or {}
        levels = verdict.get("match_levels") or []
        for level in set(levels):
            level_counts[level] = level_counts.get(level, 0) + 1
        rows.append([
            item["screened_at"], f"#{item['message_id']}", item["message_type"], item["message_reference"] or "—",
            f"{item['sender_bic'] or '?'} → {item['receiver_bic'] or '?'}",
            verdict.get("headline") or "—", ", ".join(MATCH_LEVEL_WORDS.get(level, level) for level in levels) or "—",
            ", ".join(f"#{value}" for value in verdict.get("matched_message_ids") or []) or "—",
            item["screening_status"],
        ])
    critical = sum(1 for item in flagged if (item.get("duplicate_check") or {}).get("risk_level") == "CRITICAL")
    off = [label for key, label in DUPLICATE_CHECK_LABELS.items() if not rules.get(key, True)]

    report["summary"] = [
        {"label": "Flagged messages", "value": len(flagged), "tone": "warn" if flagged else "ok"},
        {"label": "Identical resends", "value": critical, "tone": "risk" if critical else "ok"},
        {"label": "Checks on", "value": f"{len(DUPLICATE_CHECK_LABELS) - len(off)} of {len(DUPLICATE_CHECK_LABELS)}",
         "tone": "warn" if off else "ok"},
        {"label": "Look-back window", "value": f"{rules.get('lookback_window_days')} days"},
        {"label": "Policy", "value": POLICY_WORDS.get(rules.get("policy_action"), rules.get("policy_action"))},
        {"label": "Audit log entries", "value": duplicate_registry.total_count(), "hint": "all time"},
    ]
    findings = report["findings"]
    if flagged:
        findings.append({"level": "warn", "text": f"{len(flagged)} message(s) may repeat an earlier payment. Confirm each before release."})
    else:
        findings.append({"level": "ok", "text": "No possible duplicate payments were flagged in this period."})
    if off:
        findings.append({"level": "warn", "text": f"These checks are off, so their duplicates are not caught: {', '.join(off)}."})
    findings.append({"level": "info", "text": "Only messages screened since duplicate detection was switched on carry a verdict."})

    report["sections"] = [
        table("Flagged messages", ["Screened", "Message", "Type", "Reference", "Sender → receiver", "Verdict",
                                   "Signals", "Matches", "Sanctions status"],
              rows, "flagged", empty="No possible duplicates in this period."),
        table("Signals", ["Signal", "Messages"],
              [[MATCH_LEVEL_WORDS.get(level, level), count] for level, count in
               sorted(level_counts.items(), key=lambda pair: -pair[1])], "signals",
              empty="No signals in this period."),
        kv("Checks in force", [(label, "On" if rules.get(key, True) else "Off") for key, label in DUPLICATE_CHECK_LABELS.items()],
           "rules"),
    ]
    return report


# ── Case decisions ───────────────────────────────────────────────────────────

DECISION_WORDS = {"BANKBI_RELEASED": ("Released", "BankBI"), "BANKBI_BLOCKED": ("Blocked", "BankBI"),
                  "MANUAL_RELEASED": ("Released", "Manual"), "MANUAL_BLOCKED": ("Blocked", "Manual")}


def _parse_time(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.astimezone()


def _hours(delta_seconds: float) -> str:
    hours = delta_seconds / 3600
    return f"{hours:.1f} h" if hours < 48 else f"{hours / 24:.1f} days"


def decisions_report(state: Any, date_from: date, date_to: date, generated_by: str | None = None) -> dict[str, Any]:
    report = _envelope("decisions", generated_by, (date_from, date_to))
    decisions = state.database.report_decisions(date_from, date_to)["decisions"]
    released = sum(1 for row in decisions if DECISION_WORDS.get(row["event_type"], ("",))[0] == "Released")
    blocked = len(decisions) - released
    manual = sum(1 for row in decisions if row["event_type"].startswith("MANUAL_"))
    waits = []
    rows = []
    for row in decisions:
        outcome, source = DECISION_WORDS.get(row["event_type"], (row["event_type"], "—"))
        decided, screened = _parse_time(row["event_at"]), _parse_time(row.get("screened_at"))
        wait = (decided - screened).total_seconds() if decided and screened and decided >= screened else None
        if wait is not None:
            waits.append(wait)
        rows.append([row["event_at"], row["message_reference"] or f"#{row['message_id']}", row["message_type"],
                     f"{row['sender_bic'] or '?'} → {row['receiver_bic'] or '?'}", outcome, source,
                     row.get("actor") or "—", _hours(wait) if wait is not None else "—"])
    now = time.time()
    held = history_tracker.pending_reviews()
    held_rows = sorted(([record.get("formatted_time") or "—", record.get("filename") or "—", record.get("message_type") or "—",
                         record.get("detections_count", 0), _hours(now - float(record.get("timestamp") or now))]
                        for record in held), key=lambda item: item[0])
    oldest = max((now - float(record.get("timestamp") or now) for record in held), default=0)

    report["summary"] = [
        {"label": "Decisions", "value": len(decisions)},
        {"label": "Released", "value": released, "tone": "ok"},
        {"label": "Blocked", "value": blocked, "tone": "risk" if blocked else "ok"},
        {"label": "Decided by hand", "value": manual, "hint": "not decided in BankBI"},
        {"label": "Average time to decide", "value": _hours(sum(waits) / len(waits)) if waits else "—"},
        {"label": "Waiting now", "value": len(held), "tone": "warn" if held else "ok",
         "hint": f"oldest {_hours(oldest)}" if held else "none on hold"},
    ]
    findings = report["findings"]
    if not decisions:
        findings.append({"level": "info", "text": "No release or block decisions in this period."})
    if blocked:
        findings.append({"level": "risk", "text": f"{blocked} payment(s) were blocked."})
    if held and oldest > 24 * 3600:
        findings.append({"level": "warn", "text": f"{len(held)} case(s) are waiting; the oldest for {_hours(oldest)}."})
    elif held:
        findings.append({"level": "info", "text": f"{len(held)} case(s) are waiting for a decision."})
    if decisions and not blocked and not held:
        findings.append({"level": "ok", "text": "Every held case in this period was decided."})
    report["sections"] = [
        table("Decisions", ["Decided", "Payment", "Type", "Sender → receiver", "Outcome", "Decided in", "By", "Time to decide"],
              rows, "decisions", empty="No decisions in this period."),
        table("Waiting for a decision", ["Held since", "File", "Type", "Alerts", "Waiting"], held_rows, "waiting",
              "Cases on hold right now, oldest first; not limited to the selected period.", "No cases are waiting."),
    ]
    return report


# ── High-risk country exposure ───────────────────────────────────────────────

ACTION_WORDS = {"HOLD": "Held for review", "FLAG": "Flagged", "LOG": "Logged only"}


def country_exposure_report(state: Any, date_from: date, date_to: date, generated_by: str | None = None) -> dict[str, Any]:
    report = _envelope("countries", generated_by, (date_from, date_to))
    data = state.database.report_country_exposure(date_from, date_to)
    totals = data["totals"]
    report["summary"] = [
        {"label": "Detections", "value": totals.get("detections", 0), "tone": "warn" if totals.get("detections") else "ok"},
        {"label": "Messages involved", "value": totals.get("messages", 0)},
        {"label": "Countries", "value": totals.get("countries", 0)},
        {"label": "Held for review", "value": totals.get("held", 0), "tone": "risk" if totals.get("held") else "ok"},
    ]
    findings = report["findings"]
    if not totals.get("detections"):
        findings.append({"level": "ok", "text": "No high-risk countries were found in screened messages in this period."})
    else:
        top = data["by_country"][0]
        findings.append({"level": "warn", "text": f"Most frequent: {top['country_name'] or top['iso_alpha2']} "
                                                  f"({top['detections']} detection(s) in {top['messages']} message(s))."})
        if totals.get("held"):
            findings.append({"level": "risk", "text": f"{totals['held']} detection(s) put a message on hold."})
    report["sections"] = [
        table("By country", ["Country", "Code", "Risk list", "Level", "Detections", "Messages", "Held", "Avg. confidence"],
              [[row["country_name"] or "—", row["iso_alpha2"], row["risk_category"] or "—", row["risk_level"] or "—",
                row["detections"], row["messages"], row["held"], f"{int(row['confidence'] or 0)}%"]
               for row in data["by_country"]], "by-country", empty="No detections in this period."),
        table("By risk list", ["Risk list", "Detections", "Messages"],
              [[row["risk_category"], row["detections"], row["messages"]] for row in data["by_category"]],
              "by-category", empty="No detections in this period."),
        table("By action", ["Action", "Detections"],
              [[ACTION_WORDS.get(row["action"], row["action"]), row["detections"]] for row in data["by_action"]],
              "by-action", empty="No detections in this period."),
    ]
    return report


BUILDERS: dict[str, Callable[..., dict[str, Any]]] = {
    "configuration": configuration_report, "activity": activity_report, "duplicates": duplicates_report,
    "decisions": decisions_report, "countries": country_exposure_report,
}


def default_period(days: int = 30) -> tuple[date, date]:
    today = date.today()
    return today - timedelta(days=days - 1), today


def build_report(report_id: str, state: Any, date_from: date | None = None, date_to: date | None = None,
                 generated_by: str | None = None) -> dict[str, Any]:
    if report_id not in BUILDERS:
        raise KeyError(report_id)
    if not REPORTS[report_id]["period"]:
        return BUILDERS[report_id](state, generated_by=generated_by)
    start, end = default_period()
    date_from, date_to = date_from or start, date_to or end
    if date_from > date_to:
        date_from, date_to = date_to, date_from
    return BUILDERS[report_id](state, date_from, date_to, generated_by=generated_by)
