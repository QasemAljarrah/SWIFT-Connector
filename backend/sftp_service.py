"""SFTP Service for SWIFT Screening Connector.

Handles SFTP connection, folder scanning, SWIFT MT message parsing, AML screening,
routing to Clean/Blocked/Error directories based on detection status, and background polling.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass, field
import fnmatch
import io
import json
import logging
from pathlib import Path
import re
import socket
import stat
import threading
import time
from typing import Any, Literal
from uuid import uuid4

import paramiko

from .aml_client import AMLClient, AMLClientError
from .config import DATA_DIR, SFTP_CONFIG_PATH
from .database import DatabaseStore, DatabaseUnavailable
from .country_service import apply_country_policy
from .duplicate_service import check_at_screening
from .mt_screening import (
    ALTERNATIVE_MT_REQUEST_TEMPLATE,
    build_alternative_mt_aml_request,
)
from .mt_catalog import is_mx_type, resolve_configured_type
from .mx_parser import (MXParseError, detect_mx_type, extract_mx_persisted_fields,
                        extract_mx_screening_fields, looks_like_mx, mx_agent_bics)
from .schemas import effective_minimum_score

logger = logging.getLogger("swift.sftp")

DEFAULT_SFTP_CONFIG_PATH = SFTP_CONFIG_PATH
HISTORY_FILE_PATH = DATA_DIR / "sftp_history.json"

DEFAULT_SFTP_CONFIG: dict[str, Any] = {
    "enabled": True,
    "host": "127.0.0.1",
    "port": 22,
    "auth_mode": "password",  # "password" or "key"
    "username": "sftpuser",
    "password": "",
    "private_key": "",
    "private_key_passphrase": "",
    "strict_host_key": False,
    "timeout": 30,
    "swift_root_dir": "/var/swift",
    "swift_to_core_dir": "/var/swift/2_SWIFT_TO_CORE",
    "clean_to_swift_dir": "/var/swift/3_CLEARED_TO_SWIFT",
    "clean_to_core_dir": "/var/swift/3_CLEARED_TO_CORE",
    "input_dir": "/var/swift/1_CORE_TO_SWIFT",
    "blocked_dir": "/var/swift/5_REJECTED",
    "error_dir": "/var/swift/6_ERRORS",
    "archive_dir": "/var/swift/7_ARCHIVE",
    "file_pattern": "*.txt,*.fin,*.swift,*.mt,*.xml",
    "delete_after_processing": True,
    "auto_poll": False,
    "poll_interval_seconds": 60,
    "archive_retention_enabled": False,
    "archive_retention_days": 90,
    # Copy of every message delivered from one server to the other (two-server mode, Core server).
    "transfer_copy_dir": "/var/swift/8_TRANSFERRED",
    # Optional second server. When enabled, core banking and SWIFT use different SFTP servers:
    # the connection above is the Core server and this is the SWIFT server (see FOLDER_SERVER).
    "swift_server": None,  # filled from DEFAULT_SWIFT_SERVER by load_sftp_config
}

DEFAULT_SWIFT_SERVER: dict[str, Any] = {
    "enabled": False,
    "host": "",
    "port": 22,
    "auth_mode": "password",
    "username": "",
    "password": "",
    "private_key": "",
    "private_key_passphrase": "",
    "strict_host_key": False,
    "timeout": 30,
    "hold_dir": "/var/swift/4_ON_HOLD",   # held incoming (SWIFT to Core) messages wait here
}
CONNECTION_KEYS = ("host", "port", "auth_mode", "username", "password", "private_key",
                   "private_key_passphrase", "strict_host_key", "timeout")
SECRET_KEYS = ("password", "private_key", "private_key_passphrase")
SECRET_PLACEHOLDERS = ("••••••••", "***")

# Which server holds each folder in two-server mode. With one server, everything is on it ("core").
FOLDER_SERVER: dict[str, str] = {
    "input_dir": "core",            # 1_CORE_TO_SWIFT: core banking drops outgoing messages
    "clean_to_core_dir": "core",    # 3_CLEARED_TO_CORE: cleared incoming messages for core banking
    "core_hold_dir": "core",        # 4_ON_HOLD: held outgoing messages
    "blocked_dir": "core",          # 5_REJECTED
    "error_dir": "core",            # 6_ERRORS
    "archive_dir": "core",          # 7_ARCHIVE
    "transfer_copy_dir": "core",    # 8_TRANSFERRED
    "swift_to_core_dir": "swift",   # 2_SWIFT_TO_CORE: SWIFT drops incoming messages
    "clean_to_swift_dir": "swift",  # 3_CLEARED_TO_SWIFT: cleared outgoing messages for SWIFT
    "swift_hold_dir": "swift",      # 4_ON_HOLD on the SWIFT server: held incoming messages
}

ARCHIVE_RETENTION_MIN_DAYS = 1
ARCHIVE_RETENTION_MAX_DAYS = 3650
ARCHIVE_CLEANUP_INTERVAL_SECONDS = 3600


# ── Configuration Store ────────────────────────────────────────────────────────

def get_config_file_path() -> Path:
    return DEFAULT_SFTP_CONFIG_PATH


def load_sftp_config(path: Path | None = None) -> dict[str, Any]:
    file_path = path or DEFAULT_SFTP_CONFIG_PATH
    config = deepcopy(DEFAULT_SFTP_CONFIG)
    if file_path.is_file():
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    for key, val in data.items():
                        if key in config and not key.startswith("_"):
                            config[key] = val
        except Exception as exc:
            logger.warning("Could not read SFTP config from %s: %s", file_path, exc)
    config["swift_server"] = clean_swift_server(config.get("swift_server"))
    return config


def clean_swift_server(raw: Any, current: dict[str, Any] | None = None) -> dict[str, Any]:
    """Normalise the SWIFT server block. Masked or blank secrets keep ``current``'s value."""
    base = deepcopy(current) if current else deepcopy(DEFAULT_SWIFT_SERVER)
    for key in DEFAULT_SWIFT_SERVER:
        base.setdefault(key, DEFAULT_SWIFT_SERVER[key])
    raw = raw if isinstance(raw, dict) else {}
    for key, val in raw.items():
        if key not in DEFAULT_SWIFT_SERVER or val is None:
            continue
        if key in SECRET_KEYS and (val in SECRET_PLACEHOLDERS or val == ""):
            continue  # keep the saved secret
        base[key] = val
    base["enabled"] = bool(base["enabled"])
    base["host"] = str(base["host"] or "").strip()
    base["username"] = str(base["username"] or "").strip()
    base["auth_mode"] = "key" if base["auth_mode"] == "key" else "password"
    base["strict_host_key"] = bool(base["strict_host_key"])
    try:
        base["port"] = min(65535, max(1, int(base["port"])))
    except (TypeError, ValueError):
        base["port"] = 22
    try:
        base["timeout"] = min(300, max(1, int(base["timeout"])))
    except (TypeError, ValueError):
        base["timeout"] = 30
    base["hold_dir"] = str(base["hold_dir"] or DEFAULT_SWIFT_SERVER["hold_dir"]).strip().rstrip("/") or DEFAULT_SWIFT_SERVER["hold_dir"]
    for key in SECRET_KEYS:
        base[key] = str(base[key] or "")
    return base


def two_server_mode(config: dict[str, Any]) -> bool:
    """True when core banking and SWIFT use different SFTP servers."""
    server = config.get("swift_server") or {}
    return bool(server.get("enabled") and str(server.get("host") or "").strip())


def swift_connection(config: dict[str, Any]) -> dict[str, Any]:
    """Connection settings for the SWIFT server, in the shape SFTPClientWrapper expects."""
    server = clean_swift_server(config.get("swift_server"))
    return {key: server[key] for key in CONNECTION_KEYS}


def gateway_folders(config: dict[str, Any]) -> dict[str, str]:
    """Every gateway folder by role (see FOLDER_SERVER for the server that holds it)."""
    root = str(config.get("swift_root_dir") or "/var/swift").rstrip("/")
    def folder(key: str, suffix: str) -> str:
        return str(config.get(key) or f"{root}/{suffix}").rstrip("/")
    core_hold = f"{root}/4_ON_HOLD"
    swift_hold = clean_swift_server(config.get("swift_server"))["hold_dir"] if two_server_mode(config) else core_hold
    return {
        "input_dir": folder("input_dir", "1_CORE_TO_SWIFT"),
        "swift_to_core_dir": folder("swift_to_core_dir", "2_SWIFT_TO_CORE"),
        "clean_to_swift_dir": folder("clean_to_swift_dir", "3_CLEARED_TO_SWIFT"),
        "clean_to_core_dir": folder("clean_to_core_dir", "3_CLEARED_TO_CORE"),
        "core_hold_dir": core_hold,
        "swift_hold_dir": swift_hold,
        "blocked_dir": folder("blocked_dir", "5_REJECTED"),
        "error_dir": folder("error_dir", "6_ERRORS"),
        "archive_dir": folder("archive_dir", "7_ARCHIVE"),
        "transfer_copy_dir": folder("transfer_copy_dir", "8_TRANSFERRED"),
    }


def folder_server(config: dict[str, Any], role: str) -> str:
    """'core' or 'swift': the server that holds a folder role."""
    return FOLDER_SERVER.get(role, "core") if two_server_mode(config) else "core"


def save_sftp_config(new_config: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    file_path = path or get_config_file_path()
    file_path.parent.mkdir(parents=True, exist_ok=True)

    # Load existing config to preserve password/private_key if masked or omitted
    existing = load_sftp_config(file_path)

    merged = deepcopy(existing)
    for key, val in new_config.items():
        if key in SECRET_KEYS and val in SECRET_PLACEHOLDERS:
            continue  # retain existing secret
        if key == "swift_server":
            merged[key] = clean_swift_server(val, existing.get("swift_server"))
            continue
        merged[key] = val
    merged["swift_server"] = clean_swift_server(merged.get("swift_server"))

    # Add explanatory comments when writing to file
    output = {
        "$schema_note": "Configuration file for SWIFT Screening SFTP Server Connection and Directory Routing",
        "enabled": bool(merged.get("enabled", True)),
        "host": str(merged.get("host", "127.0.0.1")),
        "port": int(merged.get("port", 22)),
        "auth_mode": str(merged.get("auth_mode", "password")),
        "username": str(merged.get("username", "")),
        "password": str(merged.get("password", "")),
        "private_key": str(merged.get("private_key", "")),
        "private_key_passphrase": str(merged.get("private_key_passphrase", "")),
        "strict_host_key": bool(merged.get("strict_host_key", False)),
        "timeout": int(merged.get("timeout", 30)),
        "swift_root_dir": str(merged.get("swift_root_dir", "/var/swift")),
        "swift_to_core_dir": str(merged.get("swift_to_core_dir", "/var/swift/2_SWIFT_TO_CORE")),
        "clean_to_swift_dir": str(merged.get("clean_to_swift_dir", "/var/swift/3_CLEARED_TO_SWIFT")),
        "clean_to_core_dir": str(merged.get("clean_to_core_dir", "/var/swift/3_CLEARED_TO_CORE")),
        "input_dir": str(merged.get("input_dir", "/var/swift/1_CORE_TO_SWIFT")),
        "blocked_dir": str(merged.get("blocked_dir", "/var/swift/5_REJECTED")),
        "error_dir": str(merged.get("error_dir", "/var/swift/6_ERRORS")),
        "archive_dir": str(merged.get("archive_dir", "/var/swift/7_ARCHIVE")),
        "file_pattern": str(merged.get("file_pattern", "*.txt,*.fin,*.swift,*.mt")),
        "delete_after_processing": bool(merged.get("delete_after_processing", True)),
        "auto_poll": bool(merged.get("auto_poll", False)),
        "poll_interval_seconds": max(5, int(merged.get("poll_interval_seconds", 60))),
        "archive_retention_enabled": bool(merged.get("archive_retention_enabled", False)),
        "archive_retention_days": clamp_retention_days(merged.get("archive_retention_days", 90)),
        "transfer_copy_dir": str(merged.get("transfer_copy_dir") or DEFAULT_SFTP_CONFIG["transfer_copy_dir"]),
        "swift_server": merged["swift_server"],
        "_comments": DEFAULT_SFTP_CONFIG.get("_comments", {})
    }

    with open(file_path, "w", encoding="utf-8") as f:
        json.dump(output, f, indent=2, ensure_ascii=False)

    return merged


def clamp_retention_days(value: Any) -> int:
    try:
        days = int(value)
    except (TypeError, ValueError):
        days = 90
    return max(ARCHIVE_RETENTION_MIN_DAYS, min(ARCHIVE_RETENTION_MAX_DAYS, days))


def mask_sftp_config(config: dict[str, Any]) -> dict[str, Any]:
    def mask(block: dict[str, Any]) -> dict[str, Any]:
        block["has_password"] = bool(block.get("password"))
        block["has_private_key"] = bool(block.get("private_key"))
        block["has_passphrase"] = bool(block.get("private_key_passphrase"))
        for key in SECRET_KEYS:
            if block.get(key):
                block[key] = "••••••••"
        return block

    safe = mask(deepcopy(config))
    safe["swift_server"] = mask(clean_swift_server(config.get("swift_server")))
    safe["two_server_mode"] = two_server_mode(config)
    return safe


# ── SWIFT MT Message Parser ───────────────────────────────────────────────────

def with_validation_flag(base: str, text: str) -> str:
    flag_match = re.search(r"\{119:([A-Z]+)\}", text, re.IGNORECASE) or re.search(r"119\s*:\s*([A-Z]+)", text, re.IGNORECASE)
    if not flag_match:
        return base
    flag = flag_match.group(1).upper()
    if (base in ("MT202", "MT205")) and flag == "COV":
        return f"{base}COV"
    if (base == "MT102" and flag == "STP") or (base == "MT103" and flag in ("STP", "REMIT")):
        return f"{base}{flag}"
    return base


def detect_message_type(text: str) -> str:
    """MT type (MT103, MT202COV ...) or MX id (pacs.008, pacs.009COV ...), else UNKNOWN."""
    if looks_like_mx(text):
        return detect_mx_type(text)
    block2 = re.search(r"\{2:[IO](\d{3})", text, re.IGNORECASE)
    if block2:
        return with_validation_flag(f"MT{block2.group(1)}", text)
    plain = re.search(r"^\s*(MT\d{3})\b", text, re.IGNORECASE | re.MULTILINE)
    if plain:
        return with_validation_flag(plain.group(1).upper(), text)
    return "UNKNOWN"


def detect_message_direction(text: str) -> str:
    match = re.search(r"\{2:([IO])\d{3}", text, re.IGNORECASE)
    return "TO_CORE" if match and match.group(1).upper() == "O" else "TO_SWIFT"


def detect_message_io(text: str) -> str:
    """Return the SWIFT block 2 input/output marker, or '?' if unavailable."""
    match = re.search(r"\{2:([IO])\d{3}", text, re.IGNORECASE)
    return match.group(1).upper() if match else "?"


def strip_qualifier(value: str) -> str:
    return re.sub(r"^:[A-Z0-9]{4}/[A-Z0-9]*/", "", value)


def _field_content(text: str) -> str:
    """Return Block 4 when present, so tags in Blocks 3/5 are never screened."""
    block4 = re.search(r"\{4:\s*(.*?)(?:\s*-\}|\Z)", text, re.DOTALL)
    return block4.group(1) if block4 else text


def split_party_value(tag: str, value: str) -> dict[str, str]:
    lines = [line.strip() for line in value.splitlines() if line.strip()]
    result: dict[str, str] = {}
    if not lines:
        return result
    if tag.endswith("F"):
        account_line = next((line for line in lines if line.startswith("/")), None)
        if account_line:
            result["account"] = account_line.lstrip("/")
        name_line = next((line for line in lines if line.startswith("1/")), None)
        if name_line:
            result["name"] = name_line[2:].strip()
        elif not account_line and lines[0].startswith("1/"):
            result["name"] = lines[0][2:].strip()
        address_lines = [line[2:].strip() for line in lines if re.match(r"^[2-4]/", line)]
        if address_lines:
            result["address"] = "\n".join(address_lines)
    else:
        account_idx = next((i for i, line in enumerate(lines) if line.startswith("/")), -1)
        if account_idx >= 0:
            result["account"] = lines[account_idx].lstrip("/")
        party_lines = [l for i, l in enumerate(lines) if i != account_idx]
        if party_lines:
            result["name"] = party_lines[0]
        if len(party_lines) > 1:
            result["address"] = "\n".join(party_lines[1:])
    return result


def extract_persisted_fields(text: str) -> list[dict[str, Any]]:
    if looks_like_mx(text):
        try:
            return extract_mx_persisted_fields(text)
        except MXParseError:
            return []
    text = _field_content(text)
    matches = list(re.finditer(r"^:([0-9]{2}[A-Z]?):", text, re.MULTILINE))
    fields = []
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        tag_str = match.group(1).upper()
        fields.append({
            "sequence": index + 1,
            "tag": tag_str[:2],
            "option": tag_str[2:] if len(tag_str) > 2 else None,
            "original_value": text[start:end]
        })
    return fields


def tag_matches(catalog_tag: str, occurrence_tag: str) -> bool:
    if catalog_tag.endswith("a"):
        return occurrence_tag[:2] == catalog_tag[:2]
    return occurrence_tag == catalog_tag


BIC_TOKEN_RE = re.compile(r"(?<![A-Z0-9])([A-Z]{4}[A-Z]{2}[A-Z0-9]{2}(?:[A-Z0-9]{3})?)(?![A-Z0-9])", re.IGNORECASE)


def extract_screening_fields(text: str, message_type: str, mt_config: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    if looks_like_mx(text) or is_mx_type(message_type):
        type_cfg = ((mt_config or {}).get("types") or {}).get(message_type) or {}
        if not type_cfg.get("enabled", False):
            return []
        return extract_mx_screening_fields(text, message_type, type_cfg)
    text = _field_content(text)
    configured_fields: list[str] = []
    if mt_config and "types" in mt_config:
        type_cfg = mt_config["types"].get(message_type)
        # A configured MT selection is authoritative: disabled or unlisted
        # message types must bypass AML screening and be routed as clean.
        if not type_cfg or not type_cfg.get("enabled", False):
            return []
        configured_fields = type_cfg.get("fields", [])
        if not configured_fields:
            return []

    if not configured_fields:
        # Default screenable party and narrative tags
        configured_fields = ["50a:name", "59a:name", "52a:name", "58a:name", "70:full", "72:full"]

    matches = list(re.finditer(r"^:([0-9]{2}[A-Z]?):", text, re.MULTILINE))
    tag_occurrences = []
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        tag = match.group(1).upper()
        val = strip_qualifier(text[start:end].replace("\r", "").strip()).strip()
        if not val:
            continue
        parts = split_party_value(tag, val)
        tag_occurrences.append({"tag": tag, "value": val, "parts": parts})

    screening_fields = []
    for key in configured_fields:
        catalog_tag, part = key.split(":") if ":" in key else (key, "name")
        for occ in tag_occurrences:
            if not tag_matches(catalog_tag, occ["tag"]):
                continue
            has_parts = bool(occ["parts"])
            if part == "full":
                val = occ["value"]
            elif part == "account":
                val = occ["parts"].get("account", "")
            elif part == "address":
                val = occ["parts"].get("address", "")
            else:  # name
                val = occ["parts"].get("name") or (occ["value"] if not has_parts else "")

            if part == "name" and BIC_TOKEN_RE.fullmatch(val or ""):
                # A BIC is an identifier, not a customer name. Its resolved
                # institution name is added by the BIC directory enrichment.
                continue

            if val and val.strip():
                screening_fields.append({
                    "field_tag": occ["tag"][:2],
                    "option": occ["tag"][2:] if len(occ["tag"]) > 2 else None,
                    "target": "name" if part == "name" else part,
                    "value": val.strip()
                })
    return screening_fields


def extract_message_bic_candidates(raw_message: str) -> list[dict[str, Any]]:
    """Return only the counterparty BIC: sender for O, receiver for I messages.

    For ISO 20022 (MX) messages every agent BIC is returned, since an MX
    message names each institution in the payment chain explicitly.
    """
    if looks_like_mx(raw_message):
        return mx_agent_bics(raw_message)
    direction = detect_message_io(raw_message)
    if direction == "O":
        # Block 1 is a 12-character FIN address: BIC8 + LT code + branch3.
        match = re.search(r"\{1:F\d{2}([A-Z0-9]{8})[A-Z0-9]([A-Z0-9]{3})", raw_message, re.IGNORECASE)
        source = "Block 1 sender"
    elif direction == "I":
        # Block 2 receiver address can be an 8/11 character BIC or the
        # 12-character FIN logical-terminal form: BIC8 + LT + branch3.
        match = re.search(r"\{2:I\d{3}([A-Z0-9]{8}(?:[A-Z0-9]{3}|[A-Z0-9]{4})?)(?=[SUN])", raw_message, re.IGNORECASE)
        source = "Block 2 receiver"
    else:
        return []
    if not match:
        return []
    bic = (f"{match.group(1)}{match.group(2)}" if direction == "O" else match.group(1)).upper()
    if len(bic) == 12:
        bic = bic[:8] + bic[-3:]
    return [{"bic_code": bic, "field_tag": "BIC", "option": None, "source": source}]


def detect_message_bics(raw_message: str, database: Any) -> list[dict[str, Any]]:
    """Return each message BIC with directory details or its lookup state."""
    candidates = extract_message_bic_candidates(raw_message)
    lookup = getattr(database, "lookup_bic", None)
    detected = []
    for candidate in candidates:
        if lookup is None:
            detected.append({**candidate, "found": False, "lookup_status": "unavailable"})
            continue
        try:
            detail = lookup(candidate["bic_code"])
        except DatabaseUnavailable as exc:
            logger.warning("message_bic_lookup_failed bic=%s reason=%s", candidate["bic_code"], exc)
            detected.append({**candidate, "found": False, "lookup_status": "unavailable"})
            continue
        if detail and detail.get("institution_name"):
            directory_bic = re.sub(r"[^A-Z0-9]", "", str(detail.get("full_bic") or "").upper())
            exact = directory_bic == candidate["bic_code"]
            detected.append({**candidate, **detail, "found": True,
                             "match_type": "exact" if exact else "bic8",
                             "lookup_status": "found" if exact else "found_by_bic8"})
        else:
            detected.append({**candidate, "found": False, "lookup_status": "not_found"})
    return detected


def resolve_message_bics(raw_message: str, database: Any) -> list[dict[str, Any]]:
    """Return only message BICs found in the loaded directory."""
    return [item for item in detect_message_bics(raw_message, database) if item["found"]]


def enrich_screening_fields_with_bics(
    raw_message: str,
    message_type: str,
    mt_config: dict[str, Any] | None,
    database: Any,
    screening_fields: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Add one screening request per bank name and per bank country found from the message BICs.

    Every value is screened on its own, in the request's ``name`` field:
    the selected party fields first, then each resolved bank name
    (``detect_bic``), then each distinct bank country (``detect_country``).
    The same bank or country found under several BICs is screened once.
    """
    setting = ((mt_config or {}).get("types") or {}).get(message_type) or {}
    detect_bic = bool(setting.get("detect_bic"))
    detect_country = bool(setting.get("detect_country"))
    if not detect_bic and not detect_country:
        return screening_fields, []

    resolved = resolve_message_bics(raw_message, database)
    if not resolved:
        return screening_fields, []

    enriched = [dict(item) for item in screening_fields]
    bank_fields: list[dict[str, Any]] = []
    country_fields: list[dict[str, Any]] = []
    seen_banks: set[str] = set()
    seen_countries: set[str] = set()
    for item in resolved:
        bank_name = str(item.get("institution_name") or "").strip()
        country = str(item.get("country_name") or item.get("iso_country") or "").strip()
        base = {
            "field_tag": item.get("field_tag") or "BIC",
            "option": item.get("option"),
            "bic_code": item["bic_code"],
            "bank_name": bank_name,
        }
        if detect_bic and bank_name and bank_name.upper() not in seen_banks:
            seen_banks.add(bank_name.upper())
            bank_fields.append({**base, "target": "bank_name", "value": bank_name})
        if detect_country and country and country.upper() not in seen_countries:
            seen_countries.add(country.upper())
            country_fields.append({**base, "target": "country", "value": country})
    return enriched + bank_fields + country_fields, resolved


def apply_screening_context(request_body: dict[str, Any], field: dict[str, Any]) -> dict[str, Any]:
    """Every screened value travels in ``name``; the other template fields are sent as configured."""
    return request_body


# ── Paramiko SFTP Client Helper ───────────────────────────────────────────────

class SFTPClientWrapper:
    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.client: paramiko.SSHClient | None = None
        self.sftp: paramiko.SFTPClient | None = None

    def connect(self) -> paramiko.SFTPClient:
        host = self.config.get("host", "127.0.0.1")
        port = int(self.config.get("port", 22))
        username = self.config.get("username", "")
        auth_mode = self.config.get("auth_mode", "password")
        password = self.config.get("password", "")
        private_key = self.config.get("private_key", "")
        passphrase = self.config.get("private_key_passphrase", "") or None
        strict = bool(self.config.get("strict_host_key", False))
        timeout = float(self.config.get("timeout", 30))

        client = paramiko.SSHClient()
        if strict:
            client.load_system_host_keys()
            client.set_missing_host_key_policy(paramiko.RejectPolicy())
        else:
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())

        pkey = None
        if auth_mode == "key" and private_key:
            pkey = self._parse_private_key(private_key, passphrase)

        client.connect(
            hostname=host,
            port=port,
            username=username,
            password=password if auth_mode == "password" else None,
            pkey=pkey,
            timeout=timeout,
            look_for_keys=False,
            allow_agent=False,
        )
        self.client = client
        self.sftp = client.open_sftp()
        return self.sftp

    def _parse_private_key(self, key_text: str, passphrase: str | None = None) -> paramiko.PKey:
        key_text = key_text.strip()
        # If key_text is a file path that exists
        if Path(key_text).is_file():
            with open(key_text, "r", encoding="utf-8") as f:
                key_text = f.read()

        for key_cls in (paramiko.RSAKey, paramiko.Ed25519Key, paramiko.ECDSAKey):
            try:
                stream = io.StringIO(key_text)
                return key_cls.from_private_key(stream, password=passphrase)
            except Exception:
                continue
        raise ValueError("Could not parse private key. Ensure it is a valid RSA, Ed25519, or ECDSA private key.")

    def close(self):
        if self.sftp:
            try:
                self.sftp.close()
            except Exception:
                pass
            self.sftp = None
        if self.client:
            try:
                self.client.close()
            except Exception:
                pass
            self.client = None

    def __enter__(self):
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def dir_exists(self, remote_path: str) -> bool:
        if not self.sftp:
            return False
        try:
            attr = self.sftp.stat(remote_path)
            return stat.S_ISDIR(attr.st_mode)
        except (IOError, OSError):
            return False

    def ensure_dir(self, remote_path: str) -> bool:
        if not self.sftp:
            return False
        path = remote_path.replace("\\", "/").rstrip("/")
        if not path:
            return True
        parts = path.split("/")
        current = "/" if path.startswith("/") else ""
        for part in parts:
            if not part:
                continue
            current = f"{current}/{part}" if current not in ("", "/") else f"{current}{part}"
            try:
                attr = self.sftp.stat(current)
                if not stat.S_ISDIR(attr.st_mode):
                    return False
            except (IOError, OSError):
                try:
                    self.sftp.mkdir(current)
                except Exception as exc:
                    logger.debug("Failed creating dir %s: %s", current, exc)
                    return False
        return True

    def list_files(self, remote_dir: str, patterns: list[str]) -> list[dict[str, Any]]:
        if not self.sftp:
            return []
        results = []
        try:
            for attr in self.sftp.listdir_attr(remote_dir):
                if stat.S_ISDIR(attr.st_mode):
                    continue
                filename = attr.filename
                # Check wildcard match
                matched = any(fnmatch.fnmatch(filename.lower(), pat.strip().lower()) for pat in patterns)
                if matched:
                    results.append({
                        "filename": filename,
                        "size": attr.st_size,
                        "modified": attr.st_mtime,
                        "path": f"{remote_dir.rstrip('/')}/{filename}"
                    })
        except Exception as exc:
            logger.warning("Failed listing files in %s: %s", remote_dir, exc)
        return results

    def read_text_file(self, remote_path: str) -> str:
        if not self.sftp:
            raise RuntimeError("SFTP client not connected")
        with self.sftp.file(remote_path, "rb") as f:
            data = f.read()
            try:
                return data.decode("utf-8")
            except UnicodeDecodeError:
                return data.decode("latin-1", errors="replace")

    def write_text_file(self, remote_path: str, content: str) -> None:
        if not self.sftp:
            raise RuntimeError("SFTP client not connected")
        target_dir = "/".join(remote_path.replace("\\", "/").rstrip("/").split("/")[:-1])
        if target_dir:
            self.ensure_dir(target_dir)
        with self.sftp.file(remote_path, "wb") as f:
            f.write(content.encode("utf-8"))

    def delete_file(self, remote_path: str) -> None:
        if not self.sftp:
            raise RuntimeError("SFTP client not connected")
        self.sftp.remove(remote_path)

    def write_text_file_atomic(self, remote_path: str, content: str) -> None:
        """Deliver a file so the receiving system never sees it half-written.

        The bytes go to "<name>.part" first (not matched by message file patterns),
        the size on the server is checked, and only then is it renamed to its name.
        """
        if not self.sftp:
            raise RuntimeError("SFTP client not connected")
        data = content.encode("utf-8")
        target_dir = "/".join(remote_path.replace("\\", "/").rstrip("/").split("/")[:-1])
        if target_dir:
            self.ensure_dir(target_dir)
        part_path = f"{remote_path}.part"
        with self.sftp.file(part_path, "wb") as f:
            f.write(data)
        written = self.sftp.stat(part_path).st_size
        if written != len(data):
            try:
                self.sftp.remove(part_path)
            except (IOError, OSError):
                pass
            raise IOError(f"Incomplete upload of {remote_path}: {written} of {len(data)} bytes written")
        try:
            self.sftp.posix_rename(part_path, remote_path)   # replaces an existing file in one step
        except (IOError, OSError):
            # Server without the posix-rename extension: replace explicitly.
            try:
                self.sftp.remove(remote_path)
            except (IOError, OSError):
                pass
            self.sftp.rename(part_path, remote_path)


class GatewayServerError(Exception):
    """A gateway SFTP server could not be reached; ``server`` is 'core' or 'swift'."""

    def __init__(self, server: str, error: Exception):
        self.server = server
        self.error = error
        label = "SWIFT" if server == "swift" else "Core banking"
        super().__init__(f"{label} SFTP server connection failed: {error}")


class GatewayConnections:
    """SFTP sessions used by the gateway.

    One server: ``core`` and ``swift`` are the same session. Two servers: ``core``
    is the core-banking server (the main connection settings) and ``swift`` the
    SWIFT server (``swift_server`` settings). Use ``on(FOLDER_SERVER[role])``.
    """

    def __init__(self, config: dict[str, Any]):
        self.config = config
        self.two_servers = two_server_mode(config)
        self.core = SFTPClientWrapper(config)
        self.swift = SFTPClientWrapper(swift_connection(config)) if self.two_servers else self.core

    def connect(self) -> None:
        """Connect to every server; nothing is moved unless both answer."""
        try:
            self.core.connect()
        except Exception as exc:
            if not self.two_servers:
                raise
            raise GatewayServerError("core", exc) from exc
        if self.two_servers:
            try:
                self.swift.connect()
            except Exception as exc:
                self.core.close()
                raise GatewayServerError("swift", exc) from exc

    def on(self, server: str) -> SFTPClientWrapper:
        return self.swift if server == "swift" else self.core

    def deliver(self, server: str, remote_path: str, content: str) -> None:
        """Write a cleared message into a delivery folder (safe write between servers)."""
        if self.two_servers:
            self.on(server).write_text_file_atomic(remote_path, content)
        else:
            self.on(server).write_text_file(remote_path, content)

    def keep_transfer_copy(self, filename: str, content: str) -> str | None:
        """Two-server mode: keep a copy of a message delivered to the other server (Core server)."""
        if not self.two_servers:
            return None
        path = f"{gateway_folders(self.config)['transfer_copy_dir']}/{filename}"
        try:
            self.core.write_text_file(path, content)
            return path
        except Exception as exc:
            logger.warning("Could not keep the transfer copy of %s: %s", filename, exc)
            return None

    def close(self) -> None:
        self.core.close()
        if self.two_servers:
            self.swift.close()


# ── Testing Connection & Verification ─────────────────────────────────────────

def server_directories(config: dict[str, Any], server: str) -> dict[str, str]:
    """Folders that live on one server in two-server mode ('core' or 'swift')."""
    folders = gateway_folders(config)
    if server == "swift":
        return {
            "swift_to_core_dir": folders["swift_to_core_dir"],
            "clean_to_swift_dir": folders["clean_to_swift_dir"],
            "hold_dir": clean_swift_server(config.get("swift_server"))["hold_dir"],
        }
    return {
        "input_dir": folders["input_dir"],
        "clean_to_core_dir": folders["clean_to_core_dir"],
        "hold_dir": folders["core_hold_dir"],
        "blocked_dir": folders["blocked_dir"],
        "error_dir": folders["error_dir"],
        "archive_dir": folders["archive_dir"],
        "transfer_copy_dir": folders["transfer_copy_dir"],
    }


def check_sftp_connection(config: dict[str, Any], server: str | None = None) -> dict[str, Any]:
    """Connect and check the folders. ``server``: None (one-server setup), 'core' or 'swift'."""
    connection = swift_connection(config) if server == "swift" else config
    wrapper = SFTPClientWrapper(connection)
    try:
        wrapper.connect()
        if server in ("core", "swift"):
            label = "SWIFT" if server == "swift" else "Core banking"
            directory_status = {key: {"path": path, "exists": wrapper.dir_exists(path)}
                                for key, path in server_directories(config, server).items() if path}
            return {
                "success": True, "server": server,
                "message": f"Connected to the {label} SFTP server {connection.get('host')}:{connection.get('port')}",
                "directories": directory_status,
            }
        # Verify configured directories
        dirs_to_check = {
            "input_dir": config.get("input_dir", "/var/swift/1_CORE_TO_SWIFT"),
            "blocked_dir": config.get("blocked_dir", "/var/swift/5_REJECTED"),
            "error_dir": config.get("error_dir", "/var/swift/6_ERRORS"),
            "archive_dir": config.get("archive_dir", "/var/swift/7_ARCHIVE"),
            "outbound_dir": f"{str(config.get('swift_root_dir') or '/var/swift').rstrip('/')}/2_SWIFT_TO_CORE",
            "hold_dir": f"{str(config.get('swift_root_dir') or '/var/swift').rstrip('/')}/4_ON_HOLD",
            "swift_to_core_dir": config.get("swift_to_core_dir", "/var/swift/2_SWIFT_TO_CORE"),
            "clean_to_swift_dir": config.get("clean_to_swift_dir", "/var/swift/3_CLEARED_TO_SWIFT"),
            "clean_to_core_dir": config.get("clean_to_core_dir", "/var/swift/3_CLEARED_TO_CORE"),
        }
        directory_status = {}
        for key, path in dirs_to_check.items():
            if path:
                directory_status[key] = {
                    "path": path,
                    "exists": wrapper.dir_exists(path)
                }

        return {
            "success": True,
            "message": f"Successfully connected to SFTP server {config.get('host')}:{config.get('port')}",
            "directories": directory_status
        }
    except paramiko.AuthenticationException as exc:
        return {"success": False, "message": f"Authentication failed: {exc}", "directories": {}}
    except paramiko.SSHException as exc:
        return {"success": False, "message": f"SSH connection error: {exc}", "directories": {}}
    except (socket.error, socket.timeout, TimeoutError, OSError) as exc:
        return {"success": False, "message": f"Network/Connection error: {exc}", "directories": {}}
    except Exception as exc:
        return {"success": False, "message": f"Connection failed ({type(exc).__name__}): {exc}", "directories": {}}
    finally:
        wrapper.close()


test_sftp_connection = check_sftp_connection


HEALTH_CONNECT_TIMEOUT = 10.0


def friendly_sftp_error(message: str, config: dict[str, Any]) -> str:
    """Turn a paramiko/socket error into a sentence an operator can act on."""
    text = (message or "").lower()
    where = f"{config.get('host') or '?'}:{config.get('port') or 22}"
    if "authentication" in text:
        return "Login refused: check the username and password or key"
    if "getaddrinfo" in text or "name or service not known" in text or "nodename nor servname" in text:
        return f"Host name {config.get('host')} could not be found"
    if "refused" in text or "10061" in text:
        return f"Connection refused on {where}: is the SFTP service running?"
    if "timed out" in text or "timeout" in text or "10060" in text:
        return f"No answer from {where}: check the host, port and firewall"
    if "unreachable" in text or "10051" in text or "10065" in text:
        return f"Network unreachable for {where}"
    if "host key" in text or "not found in known_hosts" in text:
        return "Server host key is not trusted (strict host key check)"
    return message or "Connection failed"


def sftp_health(config: dict[str, Any], poller: Any = None) -> dict[str, Any]:
    """Connect to the gateway for real and combine it with the poller's track record.

    State is ok only when the server answers, the inbox folder exists and
    polling (if switched on) is succeeding.
    """
    poller_info = {
        "auto_poll": bool(config.get("auto_poll")),
        "running": bool(poller and poller.is_running),
        "last_sync": getattr(poller, "last_sync_time", None),
        "last_success": getattr(poller, "last_success_time", None),
        "last_error": getattr(poller, "last_error", None),
        "consecutive_failures": getattr(poller, "consecutive_failures", 0),
        "interval_seconds": max(5, int(config.get("poll_interval_seconds", 60) or 60)),
    }
    base = {"host": config.get("host"), "port": config.get("port"), "poller": poller_info,
            "connected": False, "latency_ms": None, "missing_dirs": [], "issues": []}
    if not config.get("enabled", True):
        return {**base, "state": "off", "value": "Switched off", "detail": "Switch the gateway on in its settings"}
    if not config.get("host") or not config.get("username"):
        return {**base, "state": "bad", "value": "Not set up", "detail": "Enter the SFTP host and username"}

    two_servers = two_server_mode(config)
    swift = clean_swift_server(config.get("swift_server"))
    if two_servers:
        base["two_server_mode"] = True
        base["swift_host"] = swift["host"]
        if not swift["username"]:
            return {**base, "state": "bad", "value": "Not set up", "detail": "Enter the SWIFT server username"}

    probe = dict(config)
    probe["timeout"] = min(float(config.get("timeout", 30) or 30), HEALTH_CONNECT_TIMEOUT)
    started = time.perf_counter()
    result = check_sftp_connection(probe, "core") if two_servers else check_sftp_connection(probe)
    latency = round((time.perf_counter() - started) * 1000)
    if not result.get("success"):
        reason = friendly_sftp_error(result.get("message", ""), config)
        if two_servers:
            reason = f"Core banking server: {reason}"
        return {**base, "state": "bad", "value": "Not connected", "detail": reason,
                "error": result.get("message"), "issues": [reason]}

    dirs = result.get("directories") or {}
    missing = [info["path"] for info in dirs.values() if not info.get("exists")]
    issues = []
    state = "ok"
    if dirs.get("input_dir") and not dirs["input_dir"].get("exists"):
        state = "bad"
        issues.append(f"Inbox folder {dirs['input_dir']['path']} is missing")

    if two_servers:
        swift_probe = {**config, "swift_server": {**swift, "timeout": min(swift["timeout"], HEALTH_CONNECT_TIMEOUT)}}
        swift_result = check_sftp_connection(swift_probe, "swift")
        if not swift_result.get("success"):
            reason = f"SWIFT server: {friendly_sftp_error(swift_result.get('message', ''), swift)}"
            return {**base, "state": "bad", "value": "SWIFT server not connected", "detail": reason,
                    "error": swift_result.get("message"), "issues": [reason, *issues], "connected": True,
                    "latency_ms": latency, "missing_dirs": missing}
        swift_dirs = swift_result.get("directories") or {}
        missing += [f"SWIFT:{info['path']}" for info in swift_dirs.values() if not info.get("exists")]
        inbox = swift_dirs.get("swift_to_core_dir")
        if inbox and not inbox.get("exists"):
            state = "bad"
            issues.append(f"SWIFT server inbox folder {inbox['path']} is missing")

    if state == "ok" and missing:
        state = "warn"
        issues.append(f"{len(missing)} working folder(s) missing")

    now = time.time()
    interval = poller_info["interval_seconds"]
    if poller_info["auto_poll"] and not poller_info["running"]:
        state = "warn" if state == "ok" else state
        issues.append("Automatic polling is switched on but not running")
    elif poller_info["running"] and poller_info["consecutive_failures"]:
        state = "warn" if state == "ok" else state
        issues.append(f"Last {poller_info['consecutive_failures']} poll(s) failed: {poller_info['last_error']}")
    elif poller_info["running"] and poller_info["last_success"] and now - poller_info["last_success"] > max(3 * interval, 180):
        state = "warn" if state == "ok" else state
        issues.append(f"No successful poll for {round((now - poller_info['last_success']) / 60)} min")

    if poller_info["running"]:
        value = f"Connected · polling every {interval}s"
    else:
        value = "Connected · manual sync only"
        if state == "ok":
            state = "warn"
            issues.append("Files are only picked up when someone clicks Sync now")
    answered = (f"Core ({config.get('host')}) and SWIFT ({swift['host']}) servers answered" if two_servers
                else f"{config.get('host')} answered")
    detail = issues[0] if issues else f"{answered} in {latency} ms"
    return {**base, "state": state, "value": value, "detail": detail, "connected": True,
            "latency_ms": latency, "missing_dirs": missing, "issues": issues}


def ensure_remote_directories(config: dict[str, Any]) -> dict[str, Any]:
    if two_server_mode(config):
        return _ensure_two_server_directories(config)
    wrapper = SFTPClientWrapper(config)
    try:
        wrapper.connect()
        dirs = [
            config.get("input_dir"),
            config.get("blocked_dir"),
            config.get("error_dir"),
            config.get("archive_dir") or f"{str(config.get('swift_root_dir') or '/var/swift').rstrip('/')}/7_ARCHIVE",
            *[f"{str(config.get('swift_root_dir') or '/var/swift').rstrip('/')}/{name}" for name in ("2_SWIFT_TO_CORE", "4_ON_HOLD")],
            config.get("swift_to_core_dir") or f"{str(config.get('swift_root_dir') or '/var/swift').rstrip('/')}/2_SWIFT_TO_CORE",
            config.get("clean_to_swift_dir") or f"{str(config.get('swift_root_dir') or '/var/swift').rstrip('/')}/3_CLEARED_TO_SWIFT",
            config.get("clean_to_core_dir") or f"{str(config.get('swift_root_dir') or '/var/swift').rstrip('/')}/3_CLEARED_TO_CORE",
        ]
        results = {}
        for d in dirs:
            if d:
                created = wrapper.ensure_dir(d)
                results[d] = {"created_or_verified": created, "exists": wrapper.dir_exists(d)}
        return {"success": True, "directories": results}
    except Exception as exc:
        return {"success": False, "message": str(exc), "directories": {}}
    finally:
        wrapper.close()


def _ensure_two_server_directories(config: dict[str, Any]) -> dict[str, Any]:
    """Create each folder on the server that holds it (Core banking or SWIFT)."""
    connections = GatewayConnections(config)
    try:
        connections.connect()
    except GatewayServerError as exc:
        return {"success": False, "message": str(exc), "directories": {}}
    try:
        results: dict[str, Any] = {}
        failed = []
        for server in ("core", "swift"):
            wrapper = connections.on(server)
            for path in dict.fromkeys(server_directories(config, server).values()):
                created = wrapper.ensure_dir(path)
                exists = wrapper.dir_exists(path)
                results[f"{server}:{path}"] = {"server": server, "path": path,
                                               "created_or_verified": created, "exists": exists}
                if not exists:
                    failed.append(f"{'SWIFT' if server == 'swift' else 'Core'}:{path}")
        message = ("All folders exist on the Core banking and SWIFT servers." if not failed
                   else f"Could not create: {', '.join(failed)}")
        return {"success": not failed, "message": message, "directories": results}
    except Exception as exc:
        return {"success": False, "message": str(exc), "directories": {}}
    finally:
        connections.close()


# ── History Tracker ────────────────────────────────────────────────────────────

class SFTPHistoryTracker:
    def __init__(self, file_path: Path = HISTORY_FILE_PATH, max_items: int = 500):
        self.file_path = file_path
        self.max_items = max_items
        self.records: list[dict[str, Any]] = self._load()

    def _load(self) -> list[dict[str, Any]]:
        if self.file_path.is_file():
            try:
                with open(self.file_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, list):
                        return data[-self.max_items:]
            except Exception:
                pass
        return []

    def _save(self) -> None:
        try:
            self.file_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.file_path, "w", encoding="utf-8") as f:
                json.dump(self.records, f, indent=2, ensure_ascii=False)
        except Exception as exc:
            logger.warning("Could not persist SFTP history: %s", exc)

    def add_record(self, record: dict[str, Any]) -> None:
        record["id"] = uuid4().hex[:12]
        record["timestamp"] = time.time()
        record["formatted_time"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(record["timestamp"]))
        self.records.insert(0, record)
        if len(self.records) > self.max_items:
            self.records = self.records[:self.max_items]
        self._save()

    def get_records(self, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        return self.records[offset:offset + limit]

    def pending_reviews(self) -> list[dict[str, Any]]:
        return [record for record in self.records if record.get("review_state") == "PENDING"]

    def get_record(self, record_id: str) -> dict[str, Any] | None:
        return next((record for record in self.records if record.get("id") == record_id), None)

    def update_record(self, record_id: str, changes: dict[str, Any]) -> dict[str, Any] | None:
        record = self.get_record(record_id)
        if record is None:
            return None
        record.update(changes)
        self._save()
        return record

    def total_count(self) -> int:
        return len(self.records)

    def stats(self) -> dict[str, int]:
        clean_count = sum(1 for r in self.records if r.get("status") == "CLEAN")
        blocked_count = sum(1 for r in self.records if r.get("status") == "BLOCKED" and r.get("review_state") != "PENDING")
        pending_count = sum(1 for r in self.records if r.get("review_state") == "PENDING")
        error_count = sum(1 for r in self.records if r.get("status") == "ERROR")
        return {
            "total": len(self.records),
            "clean": clean_count,
            "blocked": blocked_count,
            "pending": pending_count,
            "error": error_count,
        }


    def decided_reviews(self, limit: int = 50) -> list[dict[str, Any]]:
        """Held messages that were released or blocked, newest decision first (audit trail)."""
        decided = [record for record in self.records if record.get("review_state") == "DECIDED"]
        decided.sort(key=lambda record: float(record.get("reviewed_at") or 0), reverse=True)
        return decided[:limit]


history_tracker = SFTPHistoryTracker()

_route_lock = threading.Lock()


def route_held_record(record_id: str, action: str, decided_by: str, extra: dict[str, Any] | None = None,
                      config: dict[str, Any] | None = None, tracker: SFTPHistoryTracker | None = None) -> dict[str, Any]:
    """Move a held message out of 4_ON_HOLD: ``release`` to its cleared folder, ``block`` to rejected.

    Blocking: call it from a worker thread. Raises LookupError when the record is no longer pending.
    """
    tracker = tracker or history_tracker
    action = str(action).lower()
    if action not in {"release", "block"}:
        raise ValueError("Action must be 'release' or 'block'")
    with _route_lock:                    # the BankBI checker and a user never route the same file twice
        record = tracker.get_record(record_id)
        if record is None or record.get("review_state") != "PENDING":
            raise LookupError("Pending SFTP review was not found")
        config = config or load_sftp_config()
        folders = gateway_folders(config)
        filename = Path(str(record.get("filename", ""))).name
        # Held on the server it came from. Records from a one-server setup carry no
        # hold_server: their file is on the main (core) server.
        hold_server = record.get("hold_server") or "core"
        hold_dir = (clean_swift_server(config.get("swift_server"))["hold_dir"] if hold_server == "swift"
                    else folders["core_hold_dir"])
        hold_path = f"{hold_dir}/{filename}"
        if action == "release":
            target_dir = str(record.get("clean_destination_dir") or folders["clean_to_core_dir"]).rstrip("/")
            target_server = record.get("clean_destination_server") or (
                "swift" if two_server_mode(config) and target_dir == folders["clean_to_swift_dir"] else "core")
        else:
            target_dir, target_server = folders["blocked_dir"], "core"
        target_path = f"{target_dir}/{filename}"
        connections = GatewayConnections(config)
        changes: dict[str, Any] = {}
        try:
            connections.connect()
            content = connections.on(hold_server).read_text_file(hold_path)
            connections.on(target_server).ensure_dir(target_dir)
            if action == "release":
                connections.deliver(target_server, target_path, content)
                if connections.two_servers and target_server != hold_server:
                    copy_path = connections.keep_transfer_copy(filename, content)
                    if copy_path:
                        changes["transfer_copy_path"] = copy_path
            else:
                connections.on(target_server).write_text_file(target_path, content)
            connections.on(hold_server).delete_file(hold_path)
        finally:
            connections.close()
        if connections.two_servers:
            changes["dest_server"] = target_server
        return tracker.update_record(record_id, {
            **(extra or {}), **changes,
            "status": "CLEAN" if action == "release" else "BLOCKED", "review_state": "DECIDED",
            "review_action": action.upper(), "decided_by": decided_by,
            "dest_path": target_path, "reviewed_at": time.time(),
        })


# ── SFTP File Processor & Synchronization ─────────────────────────────────────

async def screen_message_backend(
    raw_message: str,
    message_type: str,
    app_state: Any,
    screening_mode: str = "alternative"
) -> dict[str, Any]:
    """Screen an MT message using the application's configured AML or Alternative matcher."""
    if message_type == "UNKNOWN":
        raise ValueError("Unknown SWIFT message type; refusing to route it as clean")
    parsed_fields = extract_persisted_fields(raw_message)
    mt_config = getattr(app_state, "mt_config", {}) or {}
    # Apply base-type / catch-all settings so variants (MT103STP, pacs.009COV)
    # are screened when only their base type is configured.
    message_type = resolve_configured_type(message_type, mt_config)
    screening_fields = extract_screening_fields(raw_message, message_type, mt_config)
    db = getattr(app_state, "database", None)
    if db is None:
        raise DatabaseUnavailable("PostgreSQL is unavailable; the SFTP message was left in the inbox.")
    screening_fields, bic_details = enrich_screening_fields_with_bics(
        raw_message, message_type, mt_config, db, screening_fields)

    integration_config = getattr(app_state, "integration_config", None) or {}
    from .auth_api import screen_one_value, screening_mode
    api_mode = screening_mode(integration_config)

    minimum_score = effective_minimum_score(mt_config, message_type)

    from .auth_api import MissingServerAddress, matcher_url
    try:
        url = matcher_url(integration_config)
        url_error = None
    except MissingServerAddress as exc:
        url, url_error = None, str(exc)
    method = integration_config.get("alternative_screening_method", "POST")
    template = integration_config.get("alternative_screening_body_template", ALTERNATIVE_MT_REQUEST_TEMPLATE)
    request_bodies = [
        apply_screening_context(build_alternative_mt_aml_request(item["value"], template, minimum_score), item)
        for item in screening_fields
    ]

    try:
        stored = db.start_screening(raw_message, parsed_fields, message_type)
    except Exception as exc:
        logger.exception("sftp_message_persistence_failed message_type=%s", message_type)
        if isinstance(exc, DatabaseUnavailable):
            raise
        raise DatabaseUnavailable(f"Could not save the SFTP message to PostgreSQL ({type(exc).__name__}).") from exc

    duplicate_check, duplicate_brief = check_at_screening(raw_message, db, stored.get("message_id"))
    country_service = getattr(app_state, "country_detection", None)
    country_report = (await asyncio.to_thread(country_service.screen, raw_message, stored.get("message_id"), message_type)
                      if country_service is not None else None)
    request_results: list[dict[str, Any]] = []

    # If no screenable fields were found in the message, treat it as CLEAN
    if not screening_fields:
        try:
            db.finish_batch(stored["message_id"], "CLEAR", 0)
        except Exception as exc:
            logger.warning("Could not update no-field SFTP message status message_id=%s: %s", stored["message_id"], exc)
        return apply_country_policy(_apply_duplicate_policy({
            "status": "CLEAN",
            "message_type": message_type,
            "message_id": stored.get("message_id"),
            "duplicate_message": stored.get("duplicate_message", False),
            "field_count": 0,
            "detections_count": 0,
            "bic_details": bic_details,
            "results": [],
            "summary": "No screenable fields configured or found in message"
        }, duplicate_brief), country_report)

    for index, (field_item, body) in enumerate(zip(screening_fields, request_bodies), 1):
        # 1. Call the matcher for this one field.
        try:
            aml_client = getattr(app_state, "aml", None)
            if aml_client is None:
                raise RuntimeError("Matcher client is unavailable")
            if api_mode == "authenticated":
                outcome = await screen_one_value(app_state, field_item, minimum_score=minimum_score,
                                                 message_type=message_type, message_id=stored.get("message_id"))
                status_code, details, body = outcome["status_code"], outcome["details"], outcome["request_body"]
            else:
                if url is None:
                    raise RuntimeError(url_error)
                status_code, details = await aml_client.request_without_token(url, method, body)
            error_description = None
        except Exception as exc:
            logger.warning("sftp_field_screening_failed message_id=%s field=%s error_type=%s error=%s",
                           stored.get("message_id"), field_item.get("field_tag"), type(exc).__name__, exc)
            status_code, details = 0, {}
            error_description = f"SFTP screening request failed ({type(exc).__name__}): {exc}"[:1000]

        # 2. Save the outcome, success or failure, so it appears in Case Results.
        screening_status = "ERROR" if error_description else None
        if stored.get("message_id") is not None:
            try:
                persisted = db.finish_screening(
                    stored["message_id"], stored["message_hash"], status_code,
                    details, [field_item], parsed_fields, error_description=error_description,
                    request_body=body, screening_profile=api_mode, duplicate_check=duplicate_brief
                )
                screening_status = persisted.get("screening_status", screening_status or "CLEAR")
            except Exception as exc:
                logger.error("sftp_result_not_saved message_id=%s field=%s error_type=%s",
                             stored.get("message_id"), field_item.get("field_tag"), type(exc).__name__)
        if screening_status is None:
            # Not saved: classify from the response so routing still works.
            response_body = details.get("body") if isinstance(details.get("body"), dict) else {}
            detections = response_body.get("detections") or response_body.get("matches") or []
            screening_status = "HIT" if detections else "CLEAR"

        request_results.append({
            "request_number": index,
            "field": field_item,
            "status_code": status_code or 500,
            "screening_status": screening_status,
            "summary": error_description or details.get("summary", ""),
            "body": details.get("body")
        })

    statuses = [r["screening_status"] for r in request_results]
    overall_status = "HIT" if "HIT" in statuses else "ERROR" if "ERROR" in statuses else "HOLD" if any(s in ("HOLD", "ON_HOLD", "REVIEW", "PENDING") for s in statuses) else "CLEAR"

    try:
        db.finish_batch(stored["message_id"], overall_status, len(request_results))
    except Exception as exc:
        logger.warning("Could not update SFTP message status message_id=%s: %s", stored.get("message_id"), exc)
    exporter = getattr(app_state, "oracle_export", None)
    if overall_status == "HIT" and exporter is not None:   # possible match: insert into Oracle now
        try:
            exporter.notify_detected(stored.get("message_id"))
        except Exception as exc:
            logger.warning("oracle_export_notify_failed message_id=%s: %s", stored.get("message_id"), exc)

    # Map status to CLEAN vs BLOCKED
    final_status = "BLOCKED" if overall_status == "HIT" else "ON_HOLD" if overall_status == "HOLD" else "CLEAN" if overall_status == "CLEAR" else "ERROR"

    total_detections = sum(1 for r in request_results if r["screening_status"] == "HIT")

    return apply_country_policy(_apply_duplicate_policy({
        "status": final_status,
        "message_type": message_type,
        "message_id": stored.get("message_id"),
        "duplicate_message": stored.get("duplicate_message", False),
        "field_count": len(screening_fields),
        "detections_count": total_detections,
        "bic_details": bic_details,
        "results": request_results,
        "summary": f"Detected {total_detections} hits across {len(screening_fields)} fields"
    }, duplicate_brief), country_report)


def _apply_duplicate_policy(report: dict[str, Any], duplicate: dict[str, Any] | None) -> dict[str, Any]:
    """Attach the duplicate verdict; with the HOLD policy a clean duplicate goes to manual review."""
    report["duplicate_check"] = duplicate
    if not duplicate or not duplicate.get("is_duplicate"):
        return report
    note = f"Possible duplicate payment: {duplicate.get('headline')}"
    report["summary"] = f"{note}. {report.get('summary', '')}".strip()
    if duplicate.get("policy_action") == "HOLD" and report["status"] == "CLEAN":
        # BLOCKED routes to the hold folder with review_state PENDING (Release / Block).
        report["status"] = "BLOCKED"
    return report


async def sync_sftp_inbox(app_state: Any, config: dict[str, Any] | None = None) -> dict[str, Any]:
    """Scan SFTP input directory, screen SWIFT messages, and route to Clean or Blocked directories."""
    sftp_cfg = config or load_sftp_config()
    if not sftp_cfg.get("enabled", True):
        return {"success": False, "message": "SFTP integration is disabled in configuration."}

    folders = gateway_folders(sftp_cfg)
    input_dir = folders["input_dir"]
    blocked_dir = folders["blocked_dir"]
    error_dir = folders["error_dir"]
    archive_dir = folders["archive_dir"]
    outbound_dir = folders["swift_to_core_dir"]
    clean_to_swift_dir = folders["clean_to_swift_dir"]
    clean_to_core_dir = folders["clean_to_core_dir"]
    patterns = [p.strip() for p in sftp_cfg.get("file_pattern", "*.txt,*.fin,*.swift,*.mt").split(",") if p.strip()]
    delete_processed = bool(sftp_cfg.get("delete_after_processing", True))
    screening_mode = sftp_cfg.get("screening_mode", "auto")

    # One server: core and swift are the same session. Two servers: core banking
    # and SWIFT each have their own (see FOLDER_SERVER for which folder is where).
    connections = GatewayConnections(sftp_cfg)
    two_servers = connections.two_servers
    wrapper = connections.core
    server_of = lambda role: folder_server(sftp_cfg, role)
    try:
        # Off the event loop: a dead server must not freeze the web app for the connect timeout.
        await asyncio.to_thread(connections.connect)
    except Exception as exc:
        msg = str(exc) if isinstance(exc, GatewayServerError) else f"SFTP connection failed: {exc}"
        logger.error(msg)
        return {"success": False, "message": msg, "files_processed": 0}

    try:
        # Check if input directory exists
        if not wrapper.dir_exists(input_dir):
            where = "the Core banking SFTP server" if two_servers else "SFTP server"
            msg = f"Input directory '{input_dir}' does not exist on {where}."
            logger.warning(msg)
            return {"success": False, "message": msg, "files_processed": 0}

        # Ensure destination directories exist (each on the server that holds it)
        connections.on(server_of("blocked_dir")).ensure_dir(blocked_dir)
        hold_roles = ("core_hold_dir", "swift_hold_dir") if two_servers else ("core_hold_dir",)
        for role in ("error_dir", "archive_dir", "clean_to_swift_dir", "clean_to_core_dir", *hold_roles):
            connections.on(server_of(role)).ensure_dir(folders[role])
        if two_servers:
            connections.core.ensure_dir(folders["transfer_copy_dir"])

        # Poll both directions: Core to SWIFT and SWIFT to Core.
        source_dirs = [(input_dir, "CORE_TO_SWIFT", server_of("input_dir")),
                       (outbound_dir, "SWIFT_TO_CORE", server_of("swift_to_core_dir"))]
        file_list = []
        existing_source_dirs = []
        for source_dir, source_flow, source_server in source_dirs:
            source = connections.on(source_server)
            if not source.dir_exists(source_dir):
                continue
            existing_source_dirs.append(source_dir)
            for file_info in source.list_files(source_dir, patterns):
                file_list.append({**file_info, "source_flow": source_flow, "source_server": source_server})
        if not existing_source_dirs:
            msg = f"Neither SFTP input directory exists: {input_dir}, {outbound_dir}"
            logger.warning(msg)
            return {"success": False, "message": msg, "files_processed": 0}
        if not file_list:
            return {
                "success": True,
                "message": "No new SWIFT message files found in either input directory.",
                "files_processed": 0,
                "clean_count": 0,
                "blocked_count": 0,
                "error_count": 0,
                "items": []
            }

        processed_items = []
        clean_count = 0
        blocked_count = 0
        pending_count = 0
        error_count = 0

        for file_info in file_list:
            filename = file_info["filename"]
            source_path = file_info["path"]
            raw_content: str | None = None
            try:
                # Read SWIFT message from the server it arrived on
                source_server = file_info["source_server"]
                source = connections.on(source_server)
                raw_content = source.read_text_file(source_path)
                message_type = detect_message_type(raw_content)
                message_direction = detect_message_direction(raw_content)
                message_io = detect_message_io(raw_content)
                source_flow = file_info["source_flow"]
                clean_delivery_dir = clean_to_core_dir if source_flow == "SWIFT_TO_CORE" else (
                    clean_to_swift_dir if message_direction == "TO_SWIFT" else clean_to_core_dir
                )
                clean_delivery_server = server_of("clean_to_swift_dir" if clean_delivery_dir == clean_to_swift_dir
                                                  else "clean_to_core_dir")
                # Held messages wait on the server they came from.
                hold_dir = folders["swift_hold_dir"] if source_server == "swift" else folders["core_hold_dir"]

                # Screen message
                screening_report = await screen_message_backend(raw_content, message_type, app_state, screening_mode)
                status = screening_report["status"]  # CLEAN, BLOCKED, ON_HOLD, or ERROR

                # Determine destination
                if status == "CLEAN":
                    target_dir, target_server = clean_delivery_dir, clean_delivery_server
                    clean_count += 1
                elif status == "BLOCKED":
                    target_dir, target_server = hold_dir, source_server
                    pending_count += 1
                elif status == "ON_HOLD":
                    target_dir, target_server = hold_dir, source_server
                else:
                    target_dir, target_server = (error_dir or blocked_dir), "core"
                    error_count += 1

                dest_path = f"{target_dir}/{filename}"

                # Archive if requested
                if archive_dir:
                    archive_path = f"{archive_dir}/{filename}"
                    try:
                        connections.on(server_of("archive_dir")).write_text_file(archive_path, raw_content)
                    except Exception as arch_err:
                        logger.warning("Could not archive %s: %s", filename, arch_err)

                # Write to destination directory: a cleared message is delivered
                # (safe write when it goes to the other server).
                transfer_copy_path = None
                if status == "CLEAN":
                    connections.deliver(target_server, dest_path, raw_content)
                    if two_servers and target_server != source_server:
                        transfer_copy_path = connections.keep_transfer_copy(filename, raw_content)
                else:
                    connections.on(target_server).write_text_file(dest_path, raw_content)
                # Delete from inbox if requested
                if delete_processed:
                    try:
                        source.delete_file(source_path)
                    except Exception as del_err:
                        logger.warning("Could not delete processed file %s: %s", source_path, del_err)

                item_record = {
                    "filename": filename,
                    "source_path": source_path,
                    "dest_path": dest_path,
                    "message_id": screening_report.get("message_id"),
                    "status": "ON_HOLD" if status == "BLOCKED" else status,
                    "message_type": message_type,
                    "message_direction": message_direction,
                    "message_io": message_io,
                    "source_flow": source_flow,
                    "clean_destination_dir": clean_delivery_dir,
                    "detections_count": screening_report.get("detections_count", 0),
                    "fields_count": screening_report.get("field_count", 0),
                    "bic_details": screening_report.get("bic_details", []),
                    "summary": screening_report.get("summary", ""),
                    "duplicate_check": screening_report.get("duplicate_check"),
                    "country_check": screening_report.get("country_check"),
                    "review_state": "PENDING" if status == "BLOCKED" else None,
                    "size": file_info["size"]
                }
                if two_servers:
                    item_record.update({
                        "source_server": source_server,
                        "dest_server": target_server,
                        "clean_destination_server": clean_delivery_server,
                        "hold_server": source_server if status in ("BLOCKED", "ON_HOLD") else None,
                        "transfer_copy_path": transfer_copy_path,
                    })
                history_tracker.add_record(item_record)
                processed_items.append(item_record)

            except DatabaseUnavailable as file_exc:
                # Keep the original inbox file so a later sync can retry after
                # PostgreSQL is available; never route an unpersisted message.
                logger.error("Could not persist SFTP message %s; leaving it in inbox: %s", filename, file_exc)
                error_count += 1
                err_record = {
                    "filename": filename,
                    "source_path": source_path,
                    "dest_path": source_path,
                    "status": "ERROR",
                    "message_type": detect_message_type(raw_content) if raw_content is not None else "UNKNOWN",
                    "detections_count": 0,
                    "fields_count": 0,
                    "summary": f"Database save failed; message remains in SFTP inbox: {file_exc}",
                    "size": file_info.get("size", 0),
                }
                history_tracker.add_record(err_record)
                processed_items.append(err_record)
            except Exception as file_exc:
                logger.error("Failed processing SFTP file %s: %s", filename, file_exc)
                error_count += 1
                err_record = {
                    "filename": filename,
                    "source_path": source_path,
                    "dest_path": f"{error_dir}/{filename}" if error_dir else "None",
                    "status": "ERROR",
                    "message_type": "UNKNOWN",
                    "detections_count": 0,
                    "fields_count": 0,
                    "summary": f"Processing exception: {file_exc}",
                    "size": file_info.get("size", 0)
                }
                if two_servers:
                    err_record["source_server"] = file_info.get("source_server")
                if error_dir:
                    try:
                        source = connections.on(file_info.get("source_server", "core"))
                        raw_c = source.read_text_file(source_path)
                        connections.on(server_of("error_dir")).write_text_file(f"{error_dir}/{filename}", raw_c)
                        if delete_processed:
                            source.delete_file(source_path)
                    except Exception:
                        pass
                history_tracker.add_record(err_record)
                processed_items.append(err_record)

        summary_msg = f"Processed {len(processed_items)} files: {clean_count} Clean, {pending_count} On Hold, {blocked_count} Blocked, {error_count} Errors."
        return {
            "success": True,
            "message": summary_msg,
            "files_processed": len(processed_items),
            "clean_count": clean_count,
            "blocked_count": blocked_count,
            "pending_count": pending_count,
            "error_count": error_count,
            "items": processed_items
        }

    finally:
        connections.close()


# ── Archive retention ─────────────────────────────────────────────────────────

def resolve_archive_dir(config: dict[str, Any]) -> str:
    root = str(config.get("swift_root_dir") or "/var/swift").rstrip("/")
    return str(config.get("archive_dir") or f"{root}/7_ARCHIVE").rstrip("/")


def purge_archive(
    wrapper: Any,
    archive_dir: str,
    retention_days: int,
    patterns: list[str],
    *,
    now: float | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Delete archived message files older than ``retention_days``.

    Only plain files directly inside the archive folder that match the
    connector's file patterns are touched; sub-folders and other files stay.
    Age is the file's modification time, which is when it was archived.
    """
    days = clamp_retention_days(retention_days)
    cutoff = (now if now is not None else time.time()) - days * 86400
    expired = [item for item in wrapper.list_files(archive_dir, patterns)
               if item.get("modified") is not None and float(item["modified"]) < cutoff]
    deleted: list[str] = []
    failed: list[dict[str, str]] = []
    for item in expired:
        if dry_run:
            continue
        try:
            wrapper.delete_file(item["path"])
            deleted.append(item["filename"])
        except Exception as exc:
            failed.append({"filename": item["filename"], "error": str(exc)})
            logger.warning("Could not delete archived file %s: %s", item["path"], exc)
    return {
        "archive_dir": archive_dir,
        "retention_days": days,
        "cutoff": cutoff,
        "dry_run": dry_run,
        "expired_count": len(expired),
        "expired": [item["filename"] for item in expired][:200],
        "deleted_count": len(deleted),
        "failed_count": len(failed),
        "failed": failed[:50],
    }


def run_archive_cleanup(config: dict[str, Any] | None = None, *, dry_run: bool = False,
                        force: bool = False) -> dict[str, Any]:
    """Connect to the SFTP server and apply the archive retention policy.

    Without ``force`` nothing is deleted unless retention is switched on.
    """
    cfg = config or load_sftp_config()
    if not cfg.get("enabled", True):
        return {"success": False, "message": "SFTP is disabled."}
    if not force and not cfg.get("archive_retention_enabled", False):
        return {"success": False, "message": "Archive auto-deletion is switched off."}
    archive_dir = resolve_archive_dir(cfg)
    patterns = [p.strip() for p in str(cfg.get("file_pattern", "")).split(",") if p.strip()] or ["*"]
    wrapper = SFTPClientWrapper(cfg)
    try:
        wrapper.connect()
        if not wrapper.dir_exists(archive_dir):
            return {"success": False, "message": f"Archive folder does not exist: {archive_dir}"}
        result = purge_archive(wrapper, archive_dir, cfg.get("archive_retention_days", 90),
                               patterns, dry_run=dry_run)
    except Exception as exc:
        logger.error("Archive cleanup failed: %s", exc)
        return {"success": False, "message": f"Archive cleanup failed: {exc}"}
    finally:
        wrapper.close()
    if dry_run:
        message = f"{result['expired_count']} archived file(s) are older than {result['retention_days']} day(s)."
    else:
        message = f"Deleted {result['deleted_count']} archived file(s) older than {result['retention_days']} day(s)."
        if result["failed_count"]:
            message += f" {result['failed_count']} could not be deleted."
        logger.info("Archive cleanup: %s", message)
    return {"success": True, "message": message, "ran_at": time.time(), **result}


# ── Background Poller ─────────────────────────────────────────────────────────

POLL_BACKOFF_MAX_SECONDS = 300


class SFTPBackgroundPoller:
    def __init__(self, app_state: Any):
        self.app_state = app_state
        self._running = False
        self._task: asyncio.Task | None = None
        self.last_sync_time: float | None = None
        self.last_sync_result: dict[str, Any] | None = None
        self.last_cleanup_time: float | None = None
        self.last_cleanup_result: dict[str, Any] | None = None
        self.last_success_time: float | None = None
        self.last_error: str | None = None
        self.consecutive_failures = 0

    def record_sync(self, result: dict[str, Any]) -> None:
        """Remember the outcome of a sync (polled or manual) for the health check."""
        self.last_sync_time = time.time()
        self.last_sync_result = result
        if result.get("success"):
            self.last_success_time = self.last_sync_time
            self.last_error = None
            self.consecutive_failures = 0
        else:
            self.last_error = str(result.get("message") or "Sync failed")
            self.consecutive_failures += 1

    @property
    def is_running(self) -> bool:
        return self._running and self._task is not None and not self._task.done()

    def start(self) -> None:
        if self.is_running:
            return
        self._running = True
        self._task = asyncio.create_task(self._run_loop())
        logger.info("SFTP background poller started.")

    def stop(self) -> None:
        self._running = False
        if self._task and not self._task.done():
            self._task.cancel()
        logger.info("SFTP background poller stopped.")

    async def _maybe_cleanup_archive(self, config: dict[str, Any]) -> None:
        """Apply archive retention at most once per hour while polling runs."""
        if not config.get("archive_retention_enabled", False):
            return
        now = time.time()
        if self.last_cleanup_time and now - self.last_cleanup_time < ARCHIVE_CLEANUP_INTERVAL_SECONDS:
            return
        self.last_cleanup_time = now
        try:
            self.last_cleanup_result = await asyncio.to_thread(run_archive_cleanup, config)
        except Exception as exc:
            logger.error("Archive cleanup error: %s", exc)

    async def _run_loop(self) -> None:
        while self._running:
            try:
                config = load_sftp_config()
                if config.get("enabled", True) and config.get("auto_poll", False):
                    result = await sync_sftp_inbox(self.app_state, config)
                    self.record_sync(result)
                    await self._maybe_cleanup_archive(config)
                interval = max(5, int(config.get("poll_interval_seconds", 60)))
                if self.consecutive_failures:
                    # Back off while the server is down: 2x, 4x ... up to 5 minutes.
                    interval = min(max(interval, interval * 2 ** min(self.consecutive_failures, 6)), POLL_BACKOFF_MAX_SECONDS)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Error in SFTP background polling loop: %s", exc)
                self.record_sync({"success": False, "message": f"Polling error: {exc}"})
                interval = 30
            await asyncio.sleep(interval)
