"""Duplicate SWIFT payment detection.

Signals, strongest first:
- EXACT_HASH            the identical message (SHA-256) was received before.
- UETR                  another message of the same type reuses the UETR.
- TRN_REFERENCE         the same sender reused its :20: / MsgId reference on the same message type.
- PROTOCOL_FLAG         the sender marked the message {PDE} / {PDM} (possible duplicate).
- FINANCIAL_ATTRIBUTES  same type, currency, amount, value date and beneficiary
                        (and ordering customer when both messages carry one).

Every database comparison is limited to the configured look-back window around
the message's own receipt time and never compares a message with itself.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal
import hashlib
import json
import logging
from pathlib import Path
import re
import time
from typing import Any
from uuid import uuid4

from sqlalchemy import text

from .config import DATA_DIR, DUPLICATE_RULES_PATH
from .mx_parser import looks_like_mx

logger = logging.getLogger("swift.duplicate_detection")

RULES_FILE = DUPLICATE_RULES_PATH
REGISTRY_FILE = DATA_DIR / "duplicate_registry.json"

# Fields an earlier payment is compared on. A stored message is a duplicate only when it
# matches on ALL of the selected fields (AND).
MATCH_FIELDS: dict[str, str] = {
    "sender_bic": "Sender bank (BIC)",
    "receiver_bic": "Receiver bank (BIC)",
    "message_reference": "Sender reference (:20: / MsgId)",
    "uetr": "UETR",
    "ordering_customer": "Ordering customer",
    "beneficiary": "Beneficiary",
    "amount": "Amount",
    "currency": "Currency",
    "value_date": "Value date",
}
DEFAULT_MATCH_FIELDS = ["sender_bic", "receiver_bic", "beneficiary", "amount", "currency", "value_date"]

DEFAULT_RULES = {
    "exact_hash_enabled": True,
    "field_match_enabled": True,
    "match_fields": list(DEFAULT_MATCH_FIELDS),
    "pde_pdm_enabled": True,
    # Earlier versions checked these one by one (any match = duplicate). Kept so old rule files
    # load; matching now uses match_fields.
    "trn_reference_enabled": True,
    "uetr_enabled": True,
    "financial_attributes_enabled": True,
    "lookback_window_days": 30,
    "policy_action": "FLAG_AND_WARN",  # "FLAG_AND_WARN", "HOLD", "LOG_ONLY"
}

MATCH_COLUMNS = ("message_id, message_reference, message_type, direction, sender_bic, receiver_bic, "
                 "uetr, message_status, received_at")
FINANCIAL_CANDIDATE_LIMIT = 25


def load_duplicate_rules(path: Path | None = None) -> dict[str, Any]:
    target = path or RULES_FILE
    rules = deepcopy(DEFAULT_RULES)
    if target.is_file():
        try:
            with open(target, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    rules.update({k: v for k, v in data.items() if k in DEFAULT_RULES})
                    if "field_match_enabled" not in data:
                        # Rules saved before field matching existed: it is on only if one of the old
                        # comparison checks (reference, UETR, payment details) was on.
                        rules["field_match_enabled"] = any(
                            data.get(key, True) is not False
                            for key in ("trn_reference_enabled", "uetr_enabled", "financial_attributes_enabled"))
        except Exception as exc:
            logger.warning("Could not load duplicate rules from %s: %s", target, exc)
    rules["match_fields"] = clean_match_fields(rules.get("match_fields"))
    return rules


def clean_match_fields(fields: Any) -> list[str]:
    """Known match fields in catalog order (unknown names dropped)."""
    chosen = {str(f) for f in fields} if isinstance(fields, (list, tuple)) else set(DEFAULT_MATCH_FIELDS)
    return [key for key in MATCH_FIELDS if key in chosen]


def save_duplicate_rules(new_rules: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    target = path or RULES_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    current = load_duplicate_rules(target)
    current.update({k: v for k, v in new_rules.items() if k in DEFAULT_RULES})
    current["match_fields"] = clean_match_fields(current.get("match_fields"))
    with open(target, "w", encoding="utf-8") as f:
        json.dump(current, f, indent=2)
    return current


def _window_days(rules: dict[str, Any]) -> int:
    try:
        return max(1, min(365, int(rules.get("lookback_window_days") or 30)))
    except (TypeError, ValueError):
        return 30


# ── Message parsing ───────────────────────────────────────────────────────────

def _mt_field(text_content: str, tag_pattern: str) -> str | None:
    """Full (multi-line) value of an MT block-4 field, up to the next tag or block end."""
    match = re.search(rf"(?ms)^:{tag_pattern}:(.*?)(?=^:\d{{2}}[A-Z]?:|^-\}}|\Z)", text_content)
    if not match:
        return None
    value = match.group(1).strip()
    return value or None


def normalize_party(value: Any) -> str | None:
    """Comparable form of a party field: upper-case, single spaces, punctuation dropped."""
    if value in (None, ""):
        return None
    cleaned = re.sub(r"[^A-Z0-9/ ]+", " ", str(value).upper())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or None


def _mx_party(raw_message: str, element: str) -> str | None:
    """Party name plus account (IBAN / Othr Id) for an ISO 20022 Cdtr or Dbtr."""
    def block(tag: str) -> str:
        match = re.search(rf"<(?:\w+:)?{tag}>(.*?)</(?:\w+:)?{tag}>", raw_message, re.S)
        return match.group(1) if match else ""
    party, account = block(element), block(f"{element}Acct")
    name = re.search(r"<(?:\w+:)?Nm>([^<]+)<", party)
    iban = re.search(r"<(?:\w+:)?(?:IBAN|Id)>([^<]+)<", account)
    parts = [part.group(1).strip() for part in (iban, name) if part]
    return " ".join(parts) or None


def comparable(field: str, value: Any) -> Any:
    """The form a match field is compared in; None when the value is missing."""
    if value in (None, ""):
        return None
    if field in ("sender_bic", "receiver_bic"):
        bic = re.sub(r"[^A-Z0-9]", "", str(value).upper())
        return bic[:8] or None              # the bank (institution), whatever the branch code
    if field in ("ordering_customer", "beneficiary"):
        return normalize_party(value)
    if field == "amount":
        try:
            return round(float(value), 2)
        except (TypeError, ValueError):
            return None
    if field == "uetr":
        return str(value).strip().lower() or None
    return str(value).strip().upper() or None


def compared_fields(descriptors: dict[str, Any], fields: list[str]) -> tuple[list[str], list[str]]:
    """(fields this message can be compared on, selected fields it does not carry)."""
    present = [f for f in fields if comparable(f, descriptors.get(f)) is not None]
    return present, [f for f in fields if f not in present]


def fields_match(mine: dict[str, Any], other: dict[str, Any], fields: list[str]) -> bool:
    """True only when every field is present in both messages and equal (AND)."""
    if not fields:
        return False
    for field in fields:
        value = comparable(field, mine.get(field))
        if value is None or value != comparable(field, other.get(field)):
            return False
    return True


def _jsonable(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def extract_swift_descriptors(raw_message: str) -> dict[str, Any]:
    """Business and technical identifiers used to compare messages.

    Uses the same metadata extraction as message storage so references, UETRs
    and amounts compare like-for-like with what is in swift_messages.
    """
    from .database import _message_metadata  # local import: database imports are heavy

    text_content = raw_message.replace("\r", "")
    metadata = _message_metadata(raw_message)
    is_mx = looks_like_mx(raw_message)

    block5 = re.search(r"\{5:(.*?)\}\s*$", text_content, re.S)
    trailer = block5.group(1).upper() if block5 else ""
    # PDE = Possible Duplicate Emission (sender side), PDM = Possible Duplicate Message (network side).
    pde_detected = bool(re.search(r"\{PDE[:}]", text_content, re.I) or "{PDE" in trailer)
    pdm_detected = bool(re.search(r"\{PDM[:}]", text_content, re.I) or "{PDM" in trailer)
    if is_mx:
        # ISO 20022 business application header: <PssblDplct>true</PssblDplct>
        if re.search(r"<(?:\w+:)?PssblDplct>\s*true\s*</", raw_message, re.I):
            pde_detected = True

    if is_mx:
        beneficiary = _mx_party(raw_message, "Cdtr")
        ordering_customer = _mx_party(raw_message, "Dbtr")
    else:
        beneficiary = _mt_field(text_content, r"59[AF]?")
        ordering_customer = _mt_field(text_content, r"50[AFK]?")

    return {
        "message_hash": hashlib.sha256(raw_message.encode("utf-8")).hexdigest(),
        "message_family": "MX" if is_mx else "MT",
        "message_type": metadata.get("message_type"),
        "message_reference": metadata.get("message_reference"),
        "related_reference": metadata.get("related_reference"),
        "uetr": (metadata.get("uetr") or None) and str(metadata["uetr"]).strip().lower(),
        "sender_bic": metadata.get("sender_bic"),
        "receiver_bic": metadata.get("receiver_bic"),
        "pde_flag": pde_detected,
        "pdm_flag": pdm_detected,
        "currency": metadata.get("currency"),
        "amount": _jsonable(metadata.get("amount")),
        "value_date": _jsonable(metadata.get("value_date")),
        "beneficiary": beneficiary,
        "ordering_customer": ordering_customer,
    }


# ── Audit registry ────────────────────────────────────────────────────────────

class DuplicateRegistry:
    """Logged duplicate incidents for auditing and reporting."""

    def __init__(self, file_path: Path = REGISTRY_FILE, max_items: int = 500):
        self.file_path = file_path
        self.max_items = max_items
        self.records: list[dict[str, Any]] = self._load()

    def _load(self) -> list[dict[str, Any]]:
        if self.file_path.is_file():
            try:
                with open(self.file_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, list):
                        return data[:self.max_items]
            except Exception:
                pass
        return []

    def _save(self) -> None:
        try:
            self.file_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.file_path, "w", encoding="utf-8") as f:
                json.dump(self.records, f, indent=2, ensure_ascii=False, default=str)
        except Exception as exc:
            logger.warning("Could not persist duplicate registry: %s", exc)

    def log_incident(self, incident: dict[str, Any]) -> dict[str, Any]:
        incident["id"] = uuid4().hex[:12]
        incident["timestamp"] = time.time()
        incident["formatted_time"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(incident["timestamp"]))
        self.records.insert(0, incident)
        if len(self.records) > self.max_items:
            self.records = self.records[:self.max_items]
        self._save()
        return incident

    def get_records(self, limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
        return self.records[offset:offset + limit]

    def total_count(self) -> int:
        return len(self.records)

    def stats(self) -> dict[str, int]:
        levels = [r.get("match_level") for r in self.records]
        return {
            "total_incidents": len(self.records),
            "exact_matches": levels.count("EXACT_HASH"),
            "business_matches": sum(1 for level in levels if level in ("TRN_REFERENCE", "UETR")),
            "protocol_flags": levels.count("PROTOCOL_FLAG"),
            "financial_matches": levels.count("FINANCIAL_ATTRIBUTES"),
        }


duplicate_registry = DuplicateRegistry()


# ── Database comparison ───────────────────────────────────────────────────────

def _summarize_row(row: Any) -> dict[str, Any]:
    return {key: _jsonable(row[key]) for key in ("message_id", "message_reference", "message_type", "direction",
                                                  "sender_bic", "receiver_bic", "uetr", "message_status", "received_at")}


def _detection(level: str, severity: str, confidence: int, title: str, description: str,
               matched: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    return {"match_level": level, "severity": severity, "confidence_score": confidence, "title": title,
            "description": description, "matched_message_id": matched["message_id"] if matched else None,
            "matched_message": matched, **extra}


def find_duplicates_in_database(descriptors: dict[str, Any], database_store: Any, rules: dict[str, Any],
                                message_id: int | None = None) -> tuple[list[dict[str, Any]], str | None]:
    """Compare a message with stored messages. Returns (detections, error)."""
    if not database_store or getattr(database_store, "engine", None) is None:
        return [], "Database unavailable; stored messages could not be compared."

    detections: list[dict[str, Any]] = []
    seen: set[int] = set()
    messages = database_store._qualified("swift_messages")
    history = database_store._qualified("swift_message_history")
    has = getattr(database_store, "_has", lambda table, column: False)
    days = _window_days(rules)
    self_id = int(message_id) if message_id is not None else -1
    # Window centred on this message's receipt time (now, for a message not stored yet).
    anchor = f"COALESCE((SELECT received_at FROM {messages} WHERE message_id = :self_id), now())"
    window = (f"m.message_id <> :self_id AND m.received_at BETWEEN {anchor} - (:days * interval '1 day') "
              f"AND {anchor} + (:days * interval '1 day')")
    base = {"self_id": self_id, "days": days}
    message_type = descriptors.get("message_type")

    def add(level, severity, confidence, title, description, row, **extra):
        matched = _summarize_row(row)
        if matched["message_id"] in seen:
            return
        seen.add(matched["message_id"])
        detections.append(_detection(level, severity, confidence, title, description, matched, **extra))

    try:
        with database_store.engine.connect() as conn:
            if rules.get("exact_hash_enabled", True):
                # Storage keeps one row per identical message, so a resubmission shows up as
                # repeated screening runs of the same message rather than as a second row.
                if message_id is not None:
                    runs = conn.execute(text(
                        f"SELECT event_at FROM {history} WHERE message_id = :self_id AND event_type = 'SCREENING_STARTED' "
                        f"ORDER BY event_at, history_id"), base).scalars().all()
                    if len(runs) > 1:
                        first, last = runs[0], runs[-1]
                        within = (last - first).total_seconds() <= days * 86400 if first and last else True
                        if within:
                            detections.append(_detection(
                                "EXACT_HASH", "CRITICAL", 100, "Identical message received again",
                                f"This exact message was submitted {len(runs)} times "
                                f"(first {_jsonable(first)}, latest {_jsonable(last)}).",
                                None, occurrences=len(runs),
                                occurrence_times=[_jsonable(value) for value in runs]))
                rows = conn.execute(text(
                    f"SELECT {MATCH_COLUMNS} FROM {messages} m WHERE m.message_hash = :hash AND {window} "
                    f"ORDER BY m.received_at DESC LIMIT 5"), {**base, "hash": descriptors["message_hash"]}).mappings().all()
                for row in rows:
                    add("EXACT_HASH", "CRITICAL", 100, "Identical message content",
                        f"Byte-for-byte identical to message #{row['message_id']} (SHA-256 {descriptors['message_hash'][:12]}…).", row)

            fields = clean_match_fields(rules.get("match_fields"))
            compared, missing = compared_fields(descriptors, fields)
            # Strict AND: a selected field this message does not carry cannot match, so the
            # check is not run (the result lists it under "not_compared").
            if rules.get("field_match_enabled", True) and compared and not missing:
                # Narrow the candidates with the stored columns, then compare every selected
                # field on the candidate itself: a duplicate matches on ALL of them (AND).
                conditions, params = ["m.message_type = :mt"], {**base, "mt": message_type}
                column_ready = {
                    "message_reference": True, "uetr": True, "sender_bic": True, "receiver_bic": True,
                    "currency": has("swift_messages", "currency"), "amount": has("swift_messages", "amount"),
                    "value_date": has("swift_messages", "value_date"),
                }
                for field in compared:
                    value = comparable(field, descriptors.get(field))
                    if not column_ready.get(field):
                        continue                    # party fields: compared on the message text below
                    if field in ("sender_bic", "receiver_bic"):
                        conditions.append(f"upper(substr(m.{field}, 1, 8)) = :{field}")
                    elif field == "uetr":
                        conditions.append("lower(m.uetr) = :uetr")
                    elif field == "value_date":
                        conditions.append("m.value_date = CAST(:value_date AS date)")
                    elif field == "currency":
                        conditions.append("upper(m.currency) = :currency")
                    else:
                        conditions.append(f"m.{field} = :{field}")
                    params[field] = descriptors.get(field) if field in ("amount", "value_date", "message_reference") else value
                limit = FINANCIAL_CANDIDATE_LIMIT if len(conditions) > 1 else 200
                rows = conn.execute(text(
                    f"SELECT {MATCH_COLUMNS}, m.raw_message FROM {messages} m WHERE {' AND '.join(conditions)} "
                    f"AND {window} ORDER BY m.received_at DESC LIMIT {limit}"), params).mappings().all()
                labels = [MATCH_FIELDS[f].split(" (")[0].lower() for f in compared]
                for row in rows:
                    other = extract_swift_descriptors(row["raw_message"] or "")
                    if not fields_match(descriptors, other, compared):
                        continue
                    add("FIELD_MATCH", "HIGH", min(98, 70 + 4 * len(compared)), "Matches an earlier payment",
                        f"Message #{row['message_id']} matches on all selected fields: {', '.join(labels)}.",
                        row, matched_fields=compared)
    except Exception as exc:
        logger.warning("duplicate_check_failed message_id=%s error=%s", message_id, exc)
        return detections, f"Stored messages could not be fully compared ({type(exc).__name__})."

    return detections, None


# ── Verdict ───────────────────────────────────────────────────────────────────

LEVEL_ORDER = ("EXACT_HASH", "FIELD_MATCH", "UETR", "TRN_REFERENCE", "PROTOCOL_FLAG", "FINANCIAL_ATTRIBUTES")
VERDICTS = {
    "EXACT_HASH": ("EXACT_DUPLICATE", "CRITICAL", "Identical message received again",
                   "This exact message was already received. Confirm the resubmission was intentional before releasing it."),
    "FIELD_MATCH": ("BUSINESS_DUPLICATE", "HIGH", "Matches an earlier payment",
                    "An earlier payment matches on every selected field. Hold for duplicate payment review before releasing."),
    "UETR": ("BUSINESS_DUPLICATE", "HIGH", "Same transaction seen before",
             "The transaction identifier already exists. Hold for duplicate payment review before releasing."),
    "TRN_REFERENCE": ("BUSINESS_DUPLICATE", "HIGH", "Same transaction seen before",
                      "The transaction identifier already exists. Hold for duplicate payment review before releasing."),
    "PROTOCOL_FLAG": ("PROTOCOL_DUPLICATE", "HIGH", "Sender flagged a possible duplicate",
                      "The message is marked as a possible duplicate. Check whether the original was already settled."),
    "FINANCIAL_ATTRIBUTES": ("POTENTIAL_DUPLICATE", "MEDIUM", "Looks like an earlier payment",
                             "Amount, currency, value date and beneficiary match another payment. Verify with the customer."),
}


def analyze_duplicate(raw_message: str, database_store: Any = None, rules: dict[str, Any] | None = None,
                      message_id: int | None = None, log_incident: bool = False) -> dict[str, Any]:
    """Run every enabled duplicate check on one message.

    message_id: the stored id of this message, so it is not compared with itself.
    log_incident: write a positive result to the audit registry (screening time only).
    """
    active_rules = {**load_duplicate_rules(), **(rules or {})}
    descriptors = extract_swift_descriptors(raw_message)
    detections: list[dict[str, Any]] = []

    if active_rules.get("pde_pdm_enabled", True):
        if descriptors.get("pde_flag"):
            detections.append(_detection(
                "PROTOCOL_FLAG", "HIGH", 85, "Possible Duplicate Emission (PDE)",
                "The sender marked this message as a possible duplicate of one sent earlier."))
        if descriptors.get("pdm_flag"):
            detections.append(_detection(
                "PROTOCOL_FLAG", "HIGH", 85, "Possible Duplicate Message (PDM)",
                "The SWIFT network marked this message as possibly delivered before."))

    db_detections, error = find_duplicates_in_database(descriptors, database_store, active_rules, message_id)
    detections.extend(db_detections)
    detections.sort(key=lambda item: (LEVEL_ORDER.index(item["match_level"]), -item["confidence_score"]))

    is_duplicate = bool(detections)
    if is_duplicate:
        status, risk_level, headline, recommendation = VERDICTS[detections[0]["match_level"]]
    else:
        status, risk_level = "UNIQUE", "NONE"
        headline = "No duplicate found"
        recommendation = ("No earlier copy of this payment was found in the look-back window."
                          if not error else "Duplicate check incomplete: " + error)

    result = {
        "is_duplicate": is_duplicate,
        "status": status,
        "risk_level": risk_level,
        "headline": headline,
        "recommendation": recommendation,
        "policy_action": active_rules.get("policy_action", "FLAG_AND_WARN"),
        "lookback_window_days": _window_days(active_rules),
        "checks": {key: bool(active_rules.get(key, True))
                   for key in ("exact_hash_enabled", "field_match_enabled", "pde_pdm_enabled")},
        "match_fields": clean_match_fields(active_rules.get("match_fields")),
        "not_compared": compared_fields(descriptors, clean_match_fields(active_rules.get("match_fields")))[1],
        "complete": error is None,
        "error": error,
        "descriptors": descriptors,
        "detections": detections,
        "detections_count": len(detections),
        "checked_at": datetime.now().astimezone().isoformat(timespec="seconds"),
    }

    if is_duplicate and log_incident:
        primary = detections[0]
        duplicate_registry.log_incident({
            "message_id": message_id,
            "message_reference": descriptors.get("message_reference") or "UNKNOWN",
            "uetr": descriptors.get("uetr"),
            "message_type": descriptors.get("message_type"),
            "message_hash": descriptors.get("message_hash"),
            "status": status,
            "match_level": primary["match_level"],
            "severity": risk_level,
            "matched_message_id": primary.get("matched_message_id"),
            "description": primary.get("description", ""),
            "currency": descriptors.get("currency"),
            "amount": descriptors.get("amount"),
            "policy_action": result["policy_action"],
        })
    return result


def duplicate_summary(result: dict[str, Any]) -> dict[str, Any]:
    """Compact form stored with each screening result (screening_details.duplicate_check)."""
    return {
        "is_duplicate": result["is_duplicate"],
        "status": result["status"],
        "risk_level": result["risk_level"],
        "headline": result["headline"],
        "policy_action": result["policy_action"],
        "complete": result["complete"],
        "match_levels": [item["match_level"] for item in result["detections"]],
        "matched_message_ids": [item["matched_message_id"] for item in result["detections"] if item["matched_message_id"]],
        "checked_at": result["checked_at"],
    }


def check_at_screening(raw_message: str, database_store: Any, message_id: int | None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Duplicate check run as a message is screened: logs the incident and the history event.

    Never raises; screening continues if the check itself fails.
    Returns (full result, compact summary) or (None, None).
    """
    try:
        result = analyze_duplicate(raw_message, database_store, message_id=message_id, log_incident=True)
    except Exception as exc:
        logger.exception("duplicate_check_crashed message_id=%s error_type=%s", message_id, type(exc).__name__)
        return None, None
    summary = duplicate_summary(result)
    if message_id is not None and hasattr(database_store, "record_duplicate_check"):
        database_store.record_duplicate_check(message_id, summary)
    return result, summary
