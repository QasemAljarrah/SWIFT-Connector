"""Login Alert Service for the SWIFT Screening Connector.

A standalone process that watches the application's ``app_login_events`` table
and e-mails the administrator whenever someone signs in (or fails to). It does
not touch the web application: it only reads the tables the app already writes.

Run:  python -m login_alert_service             (watch forever)
      python -m login_alert_service --test-email (send one sample alert)
      python -m login_alert_service --check      (check DB + SMTP settings)
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import smtplib
import ssl
import sys
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from html import escape
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, Engine, make_url

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.config import Settings, normalize_postgres_url  # noqa: E402

CONFIG_PATH = ROOT / "config" / "login_alert_config.json"
STATE_PATH = ROOT / "data" / "login_alert_state.json"
LOG_PATH = ROOT / "logs" / "login-alert.log"

EVENT_STYLE = {
    "LOGIN_SUCCESS": ("Successful sign-in", "#0f7b4f", "#e7f6ee", "&#10004;"),
    "LOGIN_FAILED": ("Failed sign-in attempt", "#b26a00", "#fff4e0", "&#9888;"),
    "LOGIN_BLOCKED": ("Blocked sign-in (deactivated account)", "#b42318", "#fdecea", "&#9940;"),
}

log = logging.getLogger("login_alert")


# ── Configuration ────────────────────────────────────────────────────────────
DEFAULTS: dict[str, Any] = {
    "enabled": True,
    "poll_interval_seconds": 5,
    "notify_on": ["LOGIN_SUCCESS", "LOGIN_FAILED", "LOGIN_BLOCKED"],
    "digest_threshold": 5,
    "app_name": "SWIFT Screening Connector",
    "public_url": "",
    "smtp": {
        "host": "smtp.gmail.com",
        "port": 587,
        "security": "starttls",
        "username": "",
        "password": "",
        "from_name": "SWIFT Login Alerts",
        "from_address": "",
        "timeout_seconds": 20,
    },
    "recipients": [],
}


def load_config() -> dict[str, Any]:
    if not CONFIG_PATH.is_file():
        raise SystemExit(
            f"Missing {CONFIG_PATH}. Copy config/login_alert_config.example.json to "
            "config/login_alert_config.json and fill in the SMTP settings.")
    with CONFIG_PATH.open(encoding="utf-8-sig") as fh:
        raw = json.load(fh)
    cfg = {**DEFAULTS, **raw, "smtp": {**DEFAULTS["smtp"], **(raw.get("smtp") or {})}}
    # Environment variable wins, so the password need not live in the file.
    cfg["smtp"]["password"] = os.getenv("LOGIN_ALERT_SMTP_PASSWORD") or cfg["smtp"]["password"]
    if not cfg["smtp"]["from_address"]:
        cfg["smtp"]["from_address"] = cfg["smtp"]["username"]
    if isinstance(cfg["recipients"], str):
        cfg["recipients"] = [cfg["recipients"]]
    return cfg


def make_engine(settings: Settings) -> Engine:
    if settings.pg_connection_string:
        url = make_url(normalize_postgres_url(settings.pg_connection_string)).set(
            drivername="postgresql+psycopg")
    else:
        url = URL.create("postgresql+psycopg", username=settings.pg_user,
                         password=settings.pg_password or None, host=settings.pg_host,
                         port=settings.pg_port, database=settings.pg_database)
    return create_engine(url, pool_pre_ping=True, pool_size=1, max_overflow=1,
                         pool_recycle=1800, hide_parameters=True)


def qualified(schema: str, table: str) -> str:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", schema):
        raise SystemExit("PGSCHEMA must be a valid PostgreSQL identifier.")
    return f'"{schema}"."{table}"'


# ── State (last event already handled) ──────────────────────────────────────
def read_state() -> int | None:
    try:
        return int(json.loads(STATE_PATH.read_text(encoding="utf-8"))["last_event_id"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_state(event_id: int) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps({"last_event_id": event_id,
                               "updated_at": datetime.now(timezone.utc).isoformat()}), encoding="utf-8")
    tmp.replace(STATE_PATH)


# ── Reading events and their context ────────────────────────────────────────
class EventReader:
    def __init__(self, engine: Engine, schema: str):
        self.engine = engine
        self.events = qualified(schema, "app_login_events")
        self.users = qualified(schema, "app_users")
        self.sessions = qualified(schema, "app_user_sessions")

    def max_event_id(self) -> int:
        with self.engine.connect() as conn:
            return int(conn.execute(text(f"SELECT COALESCE(MAX(event_id), 0) FROM {self.events}")).scalar_one())

    def new_events(self, after_id: int) -> list[dict[str, Any]]:
        # Events younger than 3 s are left for the next cycle, so the session row
        # the app writes right after a successful sign-in is already there.
        with self.engine.connect() as conn:
            rows = conn.execute(text(
                f"SELECT event_id, username, user_id, event_type, success, detail, ip_address, created_at "
                f"FROM {self.events} WHERE event_id > :after "
                "AND created_at < now() - interval '3 seconds' ORDER BY event_id LIMIT 200"),
                {"after": after_id}).mappings().all()
        return [dict(r) for r in rows]

    def enrich(self, ev: dict[str, Any]) -> dict[str, Any]:
        out = dict(ev)
        with self.engine.connect() as conn:
            user = conn.execute(text(
                f"SELECT display_name, email, role, is_active, last_login_at, created_at "
                f"FROM {self.users} WHERE lower(username) = lower(:u)"), {"u": ev["username"]}).mappings().first()
            out["user"] = dict(user) if user else None

            session = None
            if ev["event_type"] == "LOGIN_SUCCESS":
                session = conn.execute(text(
                    f"SELECT user_agent, ip_address, expires_at, created_at FROM {self.sessions} "
                    "WHERE lower(username) = lower(:u) AND created_at BETWEEN :t - interval '5 seconds' "
                    "AND :t + interval '60 seconds' ORDER BY created_at LIMIT 1"),
                    {"u": ev["username"], "t": ev["created_at"]}).mappings().first()
            out["session"] = dict(session) if session else None

            out["failed_24h"] = int(conn.execute(text(
                f"SELECT COUNT(*) FROM {self.events} WHERE lower(username) = lower(:u) AND success = FALSE "
                "AND created_at > now() - interval '24 hours'"), {"u": ev["username"]}).scalar_one())
            out["success_24h"] = int(conn.execute(text(
                f"SELECT COUNT(*) FROM {self.events} WHERE lower(username) = lower(:u) "
                "AND event_type = 'LOGIN_SUCCESS' AND created_at > now() - interval '24 hours'"),
                {"u": ev["username"]}).scalar_one())
            out["ip_failed_1h"] = int(conn.execute(text(
                f"SELECT COUNT(*) FROM {self.events} WHERE ip_address IS NOT DISTINCT FROM :ip "
                "AND success = FALSE AND created_at > now() - interval '1 hour'"),
                {"ip": ev["ip_address"]}).scalar_one())
            previous = conn.execute(text(
                f"SELECT created_at, ip_address FROM {self.events} WHERE lower(username) = lower(:u) "
                "AND event_type = 'LOGIN_SUCCESS' AND event_id < :id ORDER BY event_id DESC LIMIT 1"),
                {"u": ev["username"], "id": ev["event_id"]}).mappings().first()
            out["previous_login"] = dict(previous) if previous else None
            out["new_ip"] = bool(ev["ip_address"]) and not conn.execute(text(
                f"SELECT 1 FROM {self.events} WHERE lower(username) = lower(:u) AND ip_address = :ip "
                "AND event_type = 'LOGIN_SUCCESS' AND event_id < :id LIMIT 1"),
                {"u": ev["username"], "ip": ev["ip_address"], "id": ev["event_id"]}).first()
        return out


# ── Formatting helpers ──────────────────────────────────────────────────────
def local_time(value: datetime | None) -> str:
    if not value:
        return "-"
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    local = value.astimezone()
    offset = local.strftime("%z")
    return f"{local:%a %d %b %Y, %H:%M:%S} (UTC{offset[:3]}:{offset[3:]})"


def describe_agent(agent: str | None) -> str:
    if not agent:
        return "Unknown device"
    a = agent
    browser = next((name for pattern, name in [
        (r"Edg/", "Microsoft Edge"), (r"OPR/|Opera", "Opera"), (r"Firefox/", "Firefox"),
        (r"Chrome/", "Chrome"), (r"Safari/", "Safari")] if re.search(pattern, a)), "Unknown browser")
    system = next((name for pattern, name in [
        (r"Windows NT 10", "Windows 10/11"), (r"Windows", "Windows"), (r"iPhone", "iPhone"),
        (r"iPad", "iPad"), (r"Android", "Android"), (r"Mac OS X", "macOS"), (r"Linux", "Linux")]
        if re.search(pattern, a)), "Unknown OS")
    kind = "Mobile" if re.search(r"Mobile|iPhone|Android", a) else "Desktop"
    return f"{browser} on {system} ({kind})"


def ago(value: datetime | None) -> str:
    if not value:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    seconds = int((datetime.now(timezone.utc) - value).total_seconds())
    for size, unit in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds >= size:
            n = seconds // size
            return f"{n} {unit}{'s' if n != 1 else ''} ago"
    return "just now"


def risk_flags(ev: dict[str, Any]) -> list[tuple[str, str]]:
    """Return (level, text) pairs; level is 'high', 'medium' or 'info'."""
    flags: list[tuple[str, str]] = []
    if ev["event_type"] == "LOGIN_SUCCESS" and ev.get("new_ip"):
        flags.append(("medium", "First successful sign-in from this IP address for this user."))
    if ev.get("user") is None:
        flags.append(("high", "The username does not exist; someone may be guessing accounts."))
    if ev.get("ip_failed_1h", 0) >= 5:
        flags.append(("high", f"{ev['ip_failed_1h']} failed attempts from this IP in the last hour."))
    if ev["event_type"] == "LOGIN_SUCCESS" and ev.get("failed_24h", 0) >= 3:
        flags.append(("medium", f"Signed in after {ev['failed_24h']} failed attempts in the last 24 hours."))
    if ev["event_type"] == "LOGIN_BLOCKED":
        flags.append(("high", "A deactivated account tried to sign in."))
    user = ev.get("user") or {}
    if user.get("role") == "admin" and ev["event_type"] == "LOGIN_SUCCESS":
        flags.append(("info", "Administrator account: full access to settings and users."))
    return flags


# ── E-mail rendering ────────────────────────────────────────────────────────
def _row(label: str, value: str) -> str:
    return ("<tr><td style='padding:9px 0;color:#667085;font-size:13px;width:160px;vertical-align:top;"
            f"border-bottom:1px solid #f0f1f3'>{escape(label)}</td>"
            "<td style='padding:9px 0;color:#101828;font-size:14px;font-weight:500;"
            f"border-bottom:1px solid #f0f1f3'>{value}</td></tr>")


def _shell(cfg: dict[str, Any], color: str, title_html: str, body_html: str) -> str:
    link = cfg.get("public_url") or ""
    button = (f"<a href='{escape(link)}/users' style='display:inline-block;background:{color};color:#fff;"
              "text-decoration:none;padding:11px 20px;border-radius:8px;font-weight:600;font-size:14px'>"
              "Review users and sessions</a>") if link else ""
    return f"""<!doctype html><html><body style='margin:0;background:#f4f5f7;font-family:Segoe UI,Arial,sans-serif'>
<table role='presentation' width='100%' cellpadding='0' cellspacing='0' style='background:#f4f5f7;padding:24px 12px'>
<tr><td align='center'>
<table role='presentation' width='600' cellpadding='0' cellspacing='0' style='max-width:600px;width:100%;background:#fff;
border-radius:12px;overflow:hidden;box-shadow:0 1px 3px rgba(16,24,40,.08)'>
<tr><td style='background:#0b1f3a;padding:18px 28px;color:#fff'>
<div style='font-size:12px;letter-spacing:1.5px;text-transform:uppercase;opacity:.7'>Security alert</div>
<div style='font-size:17px;font-weight:600;margin-top:2px'>{escape(cfg['app_name'])}</div></td></tr>
<tr><td style='height:4px;background:{color}'></td></tr>
<tr><td style='padding:24px 28px 8px'>{title_html}</td></tr>
<tr><td style='padding:0 28px 24px'>{body_html}</td></tr>
<tr><td style='padding:0 28px 28px'>{button}</td></tr>
<tr><td style='background:#f9fafb;padding:16px 28px;color:#98a2b3;font-size:12px;line-height:1.5'>
Sent automatically by the Login Alert Service on {escape(os.environ.get('COMPUTERNAME', 'the application server'))}.
If you did not expect this sign-in, deactivate the account from the Users page and change its password.</td></tr>
</table></td></tr></table></body></html>"""


def render_single(cfg: dict[str, Any], ev: dict[str, Any]) -> tuple[str, str, str]:
    label, color, tint, icon = EVENT_STYLE.get(ev["event_type"], (ev["event_type"], "#475467", "#f2f4f7", "&#8226;"))
    user = ev.get("user") or {}
    session = ev.get("session") or {}
    name = user.get("display_name") or ev["username"]
    agent = session.get("user_agent")

    title = (f"<div style='display:inline-block;background:{tint};color:{color};font-weight:600;font-size:13px;"
             f"padding:5px 12px;border-radius:999px'>{icon} {escape(label)}</div>"
             f"<h1 style='margin:14px 0 4px;font-size:22px;color:#101828'>{escape(name)}</h1>"
             f"<div style='color:#667085;font-size:14px'>{escape(local_time(ev['created_at']))}</div>")

    flags_html = ""
    for level, text_ in risk_flags(ev):
        c = {"high": "#b42318", "medium": "#b26a00", "info": "#175cd3"}[level]
        bg = {"high": "#fdecea", "medium": "#fff4e0", "info": "#eff4ff"}[level]
        flags_html += (f"<div style='background:{bg};border-left:3px solid {c};color:#101828;padding:10px 14px;"
                       f"border-radius:6px;font-size:13px;margin:0 0 8px'>{escape(text_)}</div>")

    prev = ev.get("previous_login")
    prev_text = (f"{escape(local_time(prev['created_at']))}<br><span style='color:#667085;font-size:12px'>"
                 f"{escape(ago(prev['created_at']))} from {escape(prev.get('ip_address') or 'unknown IP')}</span>"
                 if prev else "No earlier successful sign-in")

    rows = [
        _row("Username", f"<code style='font-size:13px'>{escape(ev['username'] or '-')}</code>"),
        _row("Full name", escape(user.get("display_name") or "-")),
        _row("E-mail", escape(user.get("email") or "-")),
        _row("Role", escape((user.get("role") or "unknown").replace("analyst", "user"))),
        _row("Account status", "Active" if user.get("is_active") else ("Deactivated" if user else "No such user")),
        _row("Result", f"<span style='color:{color};font-weight:600'>{escape(label)}</span>"
                       f"<br><span style='color:#667085;font-size:12px'>{escape(ev.get('detail') or '')}</span>"),
        _row("IP address", escape(ev.get("ip_address") or "unknown")
             + (" <span style='background:#fff4e0;color:#b26a00;font-size:11px;padding:2px 6px;border-radius:4px'>NEW</span>"
                if ev.get("new_ip") and ev["event_type"] == "LOGIN_SUCCESS" else "")),
        _row("Device", escape(describe_agent(agent))
             + (f"<br><span style='color:#98a2b3;font-size:11px'>{escape(agent[:200])}</span>" if agent else "")),
        _row("Session expires", escape(local_time(session.get("expires_at"))) if session else "-"),
        _row("Previous sign-in", prev_text),
        _row("Last 24 hours", f"{ev.get('success_24h', 0)} successful, {ev.get('failed_24h', 0)} failed"),
    ]
    body = (flags_html + "<table role='presentation' width='100%' cellpadding='0' cellspacing='0'>"
            + "".join(rows) + "</table>")
    html = _shell(cfg, color, title, body)

    plain = "\n".join([
        f"{cfg['app_name']} - {label}", "",
        f"User:            {name} ({ev['username']})",
        f"E-mail:          {user.get('email') or '-'}",
        f"Role:            {user.get('role') or 'unknown'}",
        f"Time:            {local_time(ev['created_at'])}",
        f"IP address:      {ev.get('ip_address') or 'unknown'}",
        f"Device:          {describe_agent(agent)}",
        f"Detail:          {ev.get('detail') or '-'}",
        f"Previous login:  {local_time(prev['created_at']) if prev else 'none'}",
        f"Last 24 hours:   {ev.get('success_24h', 0)} successful, {ev.get('failed_24h', 0)} failed",
        *[f"! {t}" for _, t in risk_flags(ev)],
    ])
    prefix = {"LOGIN_SUCCESS": "Sign-in", "LOGIN_FAILED": "Failed sign-in", "LOGIN_BLOCKED": "BLOCKED sign-in"}
    flag = " [NEW IP]" if ev.get("new_ip") and ev["event_type"] == "LOGIN_SUCCESS" else ""
    subject = f"{prefix.get(ev['event_type'], 'Login event')}: {name} from {ev.get('ip_address') or 'unknown IP'}{flag}"
    return subject, plain, html


def render_digest(cfg: dict[str, Any], events: list[dict[str, Any]]) -> tuple[str, str, str]:
    failed = sum(1 for e in events if not e["success"])
    color = "#b42318" if failed else "#0f7b4f"
    title = (f"<h1 style='margin:0 0 4px;font-size:22px;color:#101828'>{len(events)} sign-in events</h1>"
             f"<div style='color:#667085;font-size:14px'>{failed} failed or blocked, "
             f"{len(events) - failed} successful</div>")
    head = "".join(f"<th align='left' style='padding:8px 6px;color:#667085;font-size:12px;border-bottom:1px solid #e4e7ec'>{h}</th>"
                   for h in ("Time", "User", "Result", "IP"))
    rows = ""
    for e in events:
        label, c, _, _ = EVENT_STYLE.get(e["event_type"], (e["event_type"], "#475467", "", ""))
        rows += (f"<tr><td style='padding:8px 6px;font-size:12px;border-bottom:1px solid #f0f1f3'>{escape(local_time(e['created_at'])[:22])}</td>"
                 f"<td style='padding:8px 6px;font-size:13px;border-bottom:1px solid #f0f1f3'>{escape(e['username'] or '-')}</td>"
                 f"<td style='padding:8px 6px;font-size:13px;color:{c};border-bottom:1px solid #f0f1f3'>{escape(label)}</td>"
                 f"<td style='padding:8px 6px;font-size:13px;border-bottom:1px solid #f0f1f3'>{escape(e.get('ip_address') or '-')}</td></tr>")
    body = f"<table role='presentation' width='100%' cellpadding='0' cellspacing='0'><tr>{head}</tr>{rows}</table>"
    plain = "\n".join(f"{local_time(e['created_at'])}  {e['username']:<20} {e['event_type']:<14} {e.get('ip_address') or '-'}"
                      for e in events)
    subject = f"{len(events)} sign-in events ({failed} failed) - {cfg['app_name']}"
    return subject, plain, _shell(cfg, color, title, body)


# ── Sending ─────────────────────────────────────────────────────────────────
def send_email(cfg: dict[str, Any], subject: str, plain: str, html: str) -> None:
    smtp = cfg["smtp"]
    if not cfg["recipients"]:
        raise RuntimeError("No recipients configured.")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((smtp["from_name"], smtp["from_address"]))
    msg["To"] = ", ".join(cfg["recipients"])
    msg["Message-ID"] = make_msgid(domain="login-alert.local")
    msg.set_content(plain)
    msg.add_alternative(html, subtype="html")
    context = ssl.create_default_context()
    security = (smtp.get("security") or "starttls").lower()
    timeout = int(smtp.get("timeout_seconds") or 20)
    if security == "ssl":
        server: smtplib.SMTP = smtplib.SMTP_SSL(smtp["host"], int(smtp["port"]), timeout=timeout, context=context)
    else:
        server = smtplib.SMTP(smtp["host"], int(smtp["port"]), timeout=timeout)
    with server:
        server.ehlo()
        if security == "starttls":
            server.starttls(context=context)
            server.ehlo()
        if smtp.get("username"):
            server.login(smtp["username"], smtp["password"])
        server.send_message(msg)


# ── Main loop ───────────────────────────────────────────────────────────────
def setup_logging(verbose: bool) -> None:
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s")
    file_handler = RotatingFileHandler(LOG_PATH, maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    file_handler.setFormatter(fmt)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    log.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.addHandler(file_handler)
    log.addHandler(console)


def process_cycle(cfg: dict[str, Any], reader: EventReader, last_id: int) -> int:
    rows = reader.new_events(last_id)
    if not rows:
        return last_id
    ready_upto = int(rows[-1]["event_id"])
    events = [reader.enrich(e) for e in rows if e["event_type"] in cfg["notify_on"]]
    if events:
        if len(events) >= int(cfg["digest_threshold"]):
            send_email(cfg, *render_digest(cfg, events))
            log.info("Sent digest of %d events (ids %s-%s)", len(events), events[0]["event_id"], events[-1]["event_id"])
        else:
            for ev in events:
                send_email(cfg, *render_single(cfg, ev))
                write_state(int(ev["event_id"]))  # a later failure will not resend this one
                log.info("Alert sent: %s %s from %s (event %s)", ev["event_type"], ev["username"],
                         ev.get("ip_address"), ev["event_id"])
    write_state(ready_upto)
    return ready_upto


def sample_event() -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    return {
        "event_id": 0, "username": "test.user", "user_id": 0, "event_type": "LOGIN_SUCCESS", "success": True,
        "detail": "Signed in. (This is a test alert.)", "ip_address": "203.0.113.25", "created_at": now,
        "user": {"display_name": "Test User", "email": "test.user@example.com", "role": "admin",
                 "is_active": True},
        "session": {"user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                                  "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
                    "expires_at": now + timedelta(hours=1)},
        "previous_login": {"created_at": now - timedelta(hours=3), "ip_address": "192.168.1.20"},
        "new_ip": True, "failed_24h": 1, "success_24h": 2, "ip_failed_1h": 0,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="E-mail alerts for application sign-ins.")
    parser.add_argument("--test-email", action="store_true", help="send one sample alert and exit")
    parser.add_argument("--check", action="store_true", help="check database and SMTP settings and exit")
    parser.add_argument("--once", action="store_true", help="process pending events once and exit")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)

    setup_logging(args.verbose)
    cfg = load_config()

    if args.test_email:
        send_email(cfg, *render_single(cfg, sample_event()))
        log.info("Test alert sent to %s", ", ".join(cfg["recipients"]))
        return 0

    settings = Settings.from_env()
    reader = EventReader(make_engine(settings), settings.pg_schema)

    if args.check:
        log.info("Database OK: latest login event id %s", reader.max_event_id())
        smtp = cfg["smtp"]
        log.info("SMTP: %s:%s (%s) as %s -> %s", smtp["host"], smtp["port"], smtp["security"],
                 smtp["username"] or "(no login)", ", ".join(cfg["recipients"]) or "(no recipients!)")
        return 0

    if not cfg["enabled"]:
        log.warning("Login alerts are disabled in %s; exiting.", CONFIG_PATH.name)
        return 0

    last_id = read_state()
    if last_id is None:
        last_id = reader.max_event_id()
        write_state(last_id)
        log.info("First start: alerts begin after event %s (older events are not e-mailed).", last_id)

    log.info("Login Alert Service started. Watching %s every %ss for %s; sending to %s.",
             reader.events, cfg["poll_interval_seconds"], ", ".join(cfg["notify_on"]),
             ", ".join(cfg["recipients"]))
    failures = 0
    while True:
        try:
            last_id = process_cycle(cfg, reader, last_id)
            failures = 0
        except Exception as exc:  # keep the service alive; retry with back-off
            failures += 1
            last_id = read_state() or last_id
            log.error("Cycle failed (%s: %s); retrying.", type(exc).__name__, exc)
        if args.once:
            return 0
        time.sleep(min(300, int(cfg["poll_interval_seconds"]) * (2 ** min(failures, 6))))


if __name__ == "__main__":
    raise SystemExit(main())
