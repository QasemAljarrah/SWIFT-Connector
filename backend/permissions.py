"""Roles, permissions and the route access map.

There are two roles:

* ``admin`` – every permission, plus user management. Cannot be restricted.
* ``user``  – only the permissions an administrator grants explicitly.

Every request is checked against ``ACCESS_RULES`` by the authentication
middleware in ``main.py``. Any API route that is not listed here is reachable
only by administrators, so a newly added endpoint is never accidentally public.
"""
from __future__ import annotations

import re
from typing import Iterable

ROLE_ADMIN = "admin"
ROLE_USER = "user"
ROLES = (ROLE_ADMIN, ROLE_USER)

# Legacy role names stored by earlier versions are treated as standard users.
LEGACY_USER_ROLES = {"analyst", "viewer"}

# ── Permission catalog (shown on the Users & permissions page) ────────────────
PERMISSIONS: list[dict[str, str]] = [
    {"key": "screening.run", "group": "Operations", "label": "Run screening",
     "description": "Message Screening page; screen SWIFT MT and MX messages."},
    {"key": "cases.view", "group": "Operations", "label": "View case results",
     "description": "Open Case Result, the review queue and stored screening results."},
    {"key": "cases.decide", "group": "Operations", "label": "Decide held cases",
     "description": "Release or reject held messages that BankBI does not decide (held without a possible match). Requires “View case results”."},
    {"key": "sftp.operate", "group": "Operations", "label": "SFTP operations",
     "description": "Sync the inbox, browse remote files, view history and pause or resume polling."},
    {"key": "risk.view", "group": "Intelligence & data", "label": "View high-risk countries",
     "description": "Open the High Risk Countries list."},
    {"key": "risk.manage", "group": "Intelligence & data", "label": "Edit high-risk countries",
     "description": "Add countries to the high-risk list. Requires “View high-risk countries”."},
    {"key": "bic.view", "group": "Intelligence & data", "label": "BIC directory",
     "description": "Search the SWIFT BIC directory."},
    {"key": "bic.manage", "group": "Intelligence & data", "label": "Load the BIC directory file",
     "description": "Upload a new SWIFTRef BIC directory file, which replaces the whole directory. Requires “BIC directory”."},
    {"key": "reports.view", "group": "Intelligence & data", "label": "Reports",
     "description": "Generate and export operational reports."},
    {"key": "format.mt", "group": "Message formats", "label": "MT messages (SWIFT FIN)", "kind": "format",
     "description": "Screen MT messages and see their cases."},
    {"key": "format.mx", "group": "Message formats", "label": "MX messages (ISO 20022)", "kind": "format",
     "description": "Screen MX messages and see their cases."},
    {"key": "settings.manage", "group": "System", "label": "Control Center & configuration",
     "description": "Change matcher, database, message rules, SFTP and duplicate-check settings."},
]
ALL_PERMISSIONS: tuple[str, ...] = tuple(item["key"] for item in PERMISSIONS)

# Permissions that only make sense together with another one.
PERMISSION_REQUIRES = {"cases.decide": "cases.view", "risk.manage": "risk.view", "bic.manage": "bic.view"}

DEFAULT_USER_PERMISSIONS: tuple[str, ...] = (
    "screening.run", "cases.view", "risk.view", "bic.view", "reports.view", "format.mt", "format.mx",
)
# Used only for accounts created by older versions with the read-only "viewer" role.
LEGACY_VIEWER_PERMISSIONS: tuple[str, ...] = (
    "cases.view", "risk.view", "bic.view", "reports.view",
)

# Pages in sidebar order; "/" sends a user to the first one they may open.
LANDING_PAGES: list[tuple[str, str]] = [
    ("/configuration", "settings.manage"),
    ("/swift-configuration", "settings.manage"),
    ("/system-configuration", "settings.manage"),
    ("/mt-screening", "screening.run"),
    ("/case-result", "cases.view"),
    ("/sftp-configuration", "sftp.operate"),
    ("/high-risk", "risk.view"),
    ("/bic-directory", "bic.view"),
    ("/reports", "reports.view"),
]


def normalize_role(role: str | None) -> str:
    return ROLE_ADMIN if role == ROLE_ADMIN else ROLE_USER


def clean_permissions(permissions: Iterable[str] | None) -> list[str]:
    """Drop unknown keys, add implied prerequisites, keep catalog order."""
    granted = {p for p in (permissions or []) if p in ALL_PERMISSIONS}
    # A user always works with at least one message format; none chosen (e.g. accounts from
    # before formats existed) means both.
    if not granted & set(FORMAT_PERMISSIONS.values()):
        granted |= set(FORMAT_PERMISSIONS.values())
    for permission, prerequisite in PERMISSION_REQUIRES.items():
        if permission in granted:
            granted.add(prerequisite)
    return [p for p in ALL_PERMISSIONS if p in granted]


FORMAT_PERMISSIONS = {"MT": "format.mt", "MX": "format.mx"}
BOTH_FORMATS = ["format.mt", "format.mx"]

# ── Access by area (the Users page edits permissions through these levels) ────
# Each area offers levels from none to full; a level grants exactly its permissions.
ACCESS_AREAS: list[dict] = [
    {"id": "cases", "label": "Case results", "description": "Screened payments, their alerts and decisions.",
     "levels": [["none", "No access", []], ["view", "View", ["cases.view"]],
                ["decide", "View and decide", ["cases.view", "cases.decide"]]]},
    {"id": "screening", "label": "Message screening", "description": "Screen a message by hand.",
     "levels": [["none", "No access", []], ["run", "Screen messages", ["screening.run"]]]},
    {"id": "reports", "label": "Reports", "description": "Operational reports and exports.",
     "levels": [["none", "No access", []], ["view", "View and export", ["reports.view"]]]},
    {"id": "risk", "label": "High-risk countries", "description": "The risk-country list and its updates.",
     "levels": [["none", "No access", []], ["view", "View", ["risk.view"]],
                ["manage", "View and edit", ["risk.view", "risk.manage"]]]},
    {"id": "bic", "label": "BIC directory", "description": "The SWIFT bank directory.",
     "levels": [["none", "No access", []], ["view", "View", ["bic.view"]],
                ["manage", "View and load file", ["bic.view", "bic.manage"]]]},
    {"id": "gateway", "label": "Secure transfer gateway", "description": "Sync the inbox, pause or resume polling.",
     "levels": [["none", "No access", []], ["operate", "Operate", ["sftp.operate"]]]},
    {"id": "settings", "label": "Configuration", "description": "System monitor, SWIFT and system configuration.",
     "levels": [["none", "No access", []], ["manage", "Change settings", ["settings.manage"]]]},
]

# Ready-made permission sets for common jobs; a user can be adjusted afterwards ("Custom").
PERMISSION_PRESETS: list[dict] = [
    {"id": "officer", "label": "Compliance officer",
     "description": "Reviews and decides cases, screens messages, reads reports and reference data.",
     "permissions": ["screening.run", "cases.view", "cases.decide", "reports.view", "risk.view", "bic.view", *BOTH_FORMATS]},
    {"id": "analyst", "label": "Analyst",
     "description": "Screens messages and reviews cases, but does not decide them.",
     "permissions": ["screening.run", "cases.view", "reports.view", "risk.view", "bic.view", *BOTH_FORMATS]},
    {"id": "auditor", "label": "Auditor (read only)",
     "description": "Sees cases, reports and reference data; changes nothing.",
     "permissions": ["cases.view", "reports.view", "risk.view", "bic.view", *BOTH_FORMATS]},
    {"id": "operations", "label": "Operations",
     "description": "Runs the transfer gateway and keeps the reference data up to date.",
     "permissions": ["sftp.operate", "risk.view", "risk.manage", "bic.view", "bic.manage", *BOTH_FORMATS]},
]


def message_formats(role: str | None, permissions: Iterable[str] | None) -> set[str]:
    """The message formats ("MT", "MX") a user may screen and see."""
    granted = set(effective_permissions(role, permissions))
    return {family for family, key in FORMAT_PERMISSIONS.items() if key in granted}


def message_family(message_type: str | None) -> str:
    """MX types are ISO 20022 names with a dot (pacs.008.001.08); everything else is MT."""
    return "MX" if "." in str(message_type or "") else "MT"


def default_permissions_for(stored_role: str | None) -> list[str]:
    if stored_role == "viewer":
        return list(LEGACY_VIEWER_PERMISSIONS)
    return list(DEFAULT_USER_PERMISSIONS)


def effective_permissions(role: str | None, permissions: Iterable[str] | None) -> list[str]:
    if normalize_role(role) == ROLE_ADMIN:
        # Administrators have everything, except that they too can be limited to MT or MX.
        chosen = set(clean_permissions(permissions)) & set(FORMAT_PERMISSIONS.values())
        return [p for p in ALL_PERMISSIONS if p not in FORMAT_PERMISSIONS.values() or p in chosen]
    return clean_permissions(permissions)


def landing_page(role: str | None, permissions: Iterable[str]) -> str | None:
    if normalize_role(role) == ROLE_ADMIN:
        return LANDING_PAGES[0][0]
    granted = set(permissions)
    for path, permission in LANDING_PAGES:
        if permission in granted:
            return path
    return None


# ── Route access map ──────────────────────────────────────────────────────────
PUBLIC = "public"          # no sign-in needed
AUTHENTICATED = "auth"     # any signed-in user
ADMIN = "admin"            # administrators only

_ANY = None  # matches every HTTP method

# (methods, path regex, requirement). The first matching rule wins.
# A requirement is PUBLIC, AUTHENTICATED, ADMIN, or a tuple of permissions of
# which the user needs at least one.
_RULES: list[tuple[set[str] | None, str, object]] = [
    # Static assets and sign-in
    (_ANY, r"/static/.*", PUBLIC),
    (_ANY, r"/favicon\.ico", PUBLIC),
    ({"GET"}, r"/login", PUBLIC),
    ({"GET"}, r"/api/auth/csrf", PUBLIC),
    ({"GET"}, r"/api/auth/status", PUBLIC),
    ({"POST"}, r"/api/auth/login", PUBLIC),
    ({"POST"}, r"/api/auth/logout", PUBLIC),

    # Own account
    ({"GET"}, r"/", AUTHENTICATED),
    ({"GET"}, r"/api/me", AUTHENTICATED),
    ({"GET", "PUT"}, r"/api/me/preferences/[^/]+", AUTHENTICATED),
    ({"GET"}, r"/api/auth/ping", AUTHENTICATED),
    ({"POST"}, r"/api/users/me/password", AUTHENTICATED),

    # User administration
    ({"GET"}, r"/users", ADMIN),
    (_ANY, r"/api/users(/.*)?", ADMIN),
    ({"GET"}, r"/api/permissions", ADMIN),

    # Pages
    ({"GET"}, r"/(configuration|settings|mt-configuration|swift-configuration)", ("settings.manage",)),
    # The Secure Transfer Gateway tab also holds SFTP operations.
    ({"GET"}, r"/system-configuration", ("settings.manage", "sftp.operate")),
    ({"GET"}, r"/oracle-export", ("settings.manage",)),
    ({"GET"}, r"/mt-screening", ("screening.run",)),
    ({"GET"}, r"/case-result", ("cases.view",)),
    ({"GET"}, r"/sftp-configuration", ("sftp.operate",)),
    ({"GET"}, r"/high-risk", ("risk.view",)),
    ({"GET"}, r"/risk-sync(-log)?", ("risk.view",)),
    ({"GET"}, r"/bic-directory", ("bic.view",)),
    ({"GET"}, r"/reports", ("reports.view",)),

    # Read-only configuration used by the screening pages
    ({"GET"}, r"/api/config", ("screening.run", "settings.manage")),
    ({"GET"}, r"/api/mt-config", ("screening.run", "settings.manage")),
    ({"GET"}, r"/api/mt-catalog", ("screening.run", "settings.manage")),
    ({"GET"}, r"/api/database/status", AUTHENTICATED),
    ({"GET"}, r"/api/sftp/config", ("settings.manage", "sftp.operate")),

    # Configuration changes
    ({"POST"}, r"/api/config", ("settings.manage",)),
    # Choosing the screening API method (token-protected or not) is for administrators only.
    (_ANY, r"/api/auth-api(/(test|preview))?", ADMIN),
    # Session security (inactivity sign-out, maximum session length): administrators only.
    (_ANY, r"/api/security-settings", ADMIN),
    # Installing the connector's tables on Oracle: administrators only.
    (_ANY, r"/api/oracle-install/(structure|check|script|download|install)", ADMIN),
    ({"POST"}, r"/api/mt-config", ("settings.manage",)),
    (_ANY, r"/api/database/(config|test-connection)", ("settings.manage",)),
    ({"GET"}, r"/api/system/overview", ("settings.manage",)),
    ({"GET"}, r"/api/system/health", ("settings.manage",)),
    ({"GET"}, r"/api/system/monitor", ("settings.manage",)),
    ({"GET"}, r"/api/system/activity", ("settings.manage",)),
    (_ANY, r"/api/oracle-export(/(config|test|log|run|delete|send/[^/]+|preview/[^/]+))?", ("settings.manage",)),
    ({"POST"}, r"/api/sftp/config", ("settings.manage",)),
    (_ANY, r"/api/sftp/archive/cleanup", ("settings.manage",)),
    (_ANY, r"/api/duplicate-rules", ("settings.manage",)),
    (_ANY, r"/api/country-detection(/(test|aliases(/[^/]+)?|recent))?", ("settings.manage",)),
    ({"POST"}, r"/api/sftp/(test|directories/create)", ("settings.manage", "sftp.operate")),
    ({"POST"}, r"/api/aml/test-connection", ("screening.run", "settings.manage")),

    # Screening
    ({"POST"}, r"/api/aml/(screen-mt|screen-message)", ("screening.run",)),
    ({"POST"}, r"/api/messages/preview", ("screening.run",)),
    ({"POST"}, r"/api/mt-bic-detect", ("screening.run", "cases.view")),
    ({"POST"}, r"/api/duplicate-check", ("screening.run", "settings.manage")),

    # Cases and stored data
    ({"GET"}, r"/api/sftp/review-queue", ("cases.view",)),
    # Reads the BankBI decisions now (the same check the background loop runs).
    ({"POST"}, r"/api/sftp/review-queue/check", ("cases.view",)),
    ({"POST"}, r"/api/sftp/review/[^/]+", ("cases.decide",)),
    ({"GET"}, r"/api/screening-results(/[^/]+)?", ("cases.view",)),
    ({"GET"}, r"/api/cases", ("cases.view",)),
    ({"GET"}, r"/api/mt-messages(/.*)?", ("cases.view", "screening.run")),
    ({"GET"}, r"/api/duplicate-registry(/stats)?", ("settings.manage",)),

    # SFTP operations
    ({"POST"}, r"/api/sftp/(sync|poll/toggle)", ("sftp.operate",)),
    ({"GET"}, r"/api/sftp/(files|history)", ("sftp.operate",)),

    # Intelligence
    ({"GET"}, r"/api/risk-countries", ("risk.view",)),
    ({"POST"}, r"/api/risk-countries", ("risk.manage",)),
    ({"DELETE"}, r"/api/risk-countries/[^/]+", ("risk.manage",)),
    # High-risk country automatic updates: settings and runs need "Edit", the log needs "View".
    ({"GET"}, r"/api/risk-sync", ("risk.manage",)),
    ({"POST"}, r"/api/risk-sync/(config|test|run|import)", ("risk.manage",)),
    ({"GET"}, r"/api/risk-sync/(status|runs|runs/[^/]+|changes)", ("risk.view",)),
    ({"POST"}, r"/api/bic-directory/import", ("bic.manage",)),
    ({"GET"}, r"/api/bic-directory(/[^/]+)?", ("bic.view",)),
    # The configuration report lists endpoints and connection details: technical users only.
    ({"GET"}, r"/api/reports/configuration", ("settings.manage",)),
    ({"GET"}, r"/api/reports(/[^/]+)?", ("reports.view",)),
]
ACCESS_RULES = [(methods, re.compile(pattern), requirement) for methods, pattern, requirement in _RULES]


def requirement_for(method: str, path: str) -> object:
    """Return the access requirement for a request; unknown routes are admin-only."""
    method = method.upper()
    if method == "HEAD":
        method = "GET"
    for methods, pattern, requirement in ACCESS_RULES:
        if (methods is None or method in methods) and pattern.fullmatch(path):
            return requirement
    return ADMIN


def is_allowed(requirement: object, role: str | None, permissions: Iterable[str]) -> bool:
    if requirement in (PUBLIC, AUTHENTICATED):
        return True
    if normalize_role(role) == ROLE_ADMIN:
        return True
    if requirement == ADMIN:
        return False
    granted = set(permissions)
    return any(permission in granted for permission in requirement)  # type: ignore[union-attr]
