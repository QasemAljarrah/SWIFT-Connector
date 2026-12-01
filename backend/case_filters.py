"""Filters for the Case results search, and the per-user choice of which filters are shown.

Every filter is whitelisted here and turned into a parameterised SQL condition: the
browser never sends SQL or column names, only a field id and a value.
"""
from __future__ import annotations

from datetime import date
from typing import Any

# id: (label, kind, extra). kinds: text, bic, number (0-100), count, date, choice
FIELDS: dict[str, tuple[str, str, Any]] = {
    "screened_name": ("Screened name", "text", None),
    "matched_name": ("Matched name (alert)", "text", None),
    "watchlist": ("Watchlist (alert)", "text", None),
    "reference": ("Payment reference", "text", None),
    "case_reference": ("Case / screening reference", "text", None),
    "uetr": ("UETR", "text", None),
    "message_type": ("Message type", "text", None),
    "direction": ("Direction", "choice", {"INBOUND": "Inbound (to SWIFT)", "OUTBOUND": "Outbound (from SWIFT)"}),
    "sender_bic": ("Sender bank (BIC)", "bic", None),
    "receiver_bic": ("Receiver bank (BIC)", "bic", None),
    "score_min": ("Score from", "number", None),
    "score_max": ("Score up to", "number", None),
    "matches_min": ("At least N matches", "count", None),
    "date_from": ("Screened from", "date", None),
    "date_to": ("Screened until", "date", None),
    "duplicate": ("Possible duplicate", "choice", {"yes": "Yes", "no": "No"}),
    # Message fields
    "message_family": ("Format", "choice", {"MT": "MT (FIN)", "MX": "MX (ISO 20022)"}),
    "related_reference": ("Related reference", "text", None),
    "currency": ("Currency", "text", None),
    "amount_min": ("Amount from", "money", None),
    "amount_max": ("Amount up to", "money", None),
    "value_date_from": ("Value date from", "date", None),
    "value_date_to": ("Value date until", "date", None),
    "message_text": ("Message text contains", "text", None),
}

# How the filter panel groups the fields.
GROUPS = {"case": "Case", "message": "Message", "alerts": "Alerts", "dates": "Dates and amounts"}
FIELD_GROUP = {
    "screened_name": "case", "case_reference": "case", "duplicate": "case",
    "reference": "message", "related_reference": "message", "uetr": "message", "message_type": "message",
    "message_family": "message", "direction": "message", "sender_bic": "message", "receiver_bic": "message",
    "currency": "message", "message_text": "message",
    "matched_name": "alerts", "watchlist": "alerts", "score_min": "alerts", "score_max": "alerts", "matches_min": "alerts",
    "date_from": "dates", "date_to": "dates", "value_date_from": "dates", "value_date_to": "dates",
    "amount_min": "dates", "amount_max": "dates",
}
# Filters on columns added by database migrations (older databases may not have them yet).
OPTIONAL_COLUMNS = {"message_family": "message_family", "related_reference": "related_reference",
                    "currency": "currency", "amount_min": "amount", "amount_max": "amount",
                    "value_date_from": "value_date", "value_date_to": "value_date"}
# Sortable table columns: id -> SQL expression (whitelisted; the browser only sends the id).
SORT_COLUMNS: dict[str, str] = {
    "screened_at": "r.screened_at", "score": "r.maximum_score", "matches": "r.total_detections",
    "reference": "m.message_reference", "status": "r.screening_status", "case_status": "r.screening_status",
    "type": "m.message_type", "direction": "m.direction", "sender": "m.sender_bic", "receiver": "m.receiver_bic",
    "name": "r.screening_details->'request_body'->>'name'", "result_id": "r.result_id",
    "case_reference": "r.screening_reference",
}

# Case-level sorting (one row per payment message): id -> SQL over m (message) and agg (its results).
CASE_SORT_COLUMNS: dict[str, str] = {
    "screened_at": "agg.last_screened", "score": "agg.max_score", "matches": "agg.alerts", "values": "agg.values_screened",
    "reference": "m.message_reference", "type": "m.message_type", "direction": "m.direction",
    "sender": "m.sender_bic", "receiver": "m.receiver_bic", "case_id": "m.message_id",
    "case_status": "CASE WHEN agg.any_hit THEN 1 WHEN agg.any_error THEN 2 ELSE 3 END",
}

# Columns a user can show in the Case results table (one row per case), and the ones shown at first.
TABLE_COLUMNS = ("case_status", "reference", "type", "direction", "sender", "receiver", "amount",
                 "values", "matches", "score", "screened_at", "uetr", "case_id")
DEFAULT_TABLE_COLUMNS = ["case_status", "reference", "type", "sender", "receiver", "amount", "matches", "score", "screened_at"]
LEGACY_COLUMNS = {"status": "case_status", "case_state": "case_status"}   # two old columns, now one

# One status per case, from the decision, the hold queue and the screening result.
DECISION_EVENTS = ("BANKBI_RELEASED", "BANKBI_BLOCKED", "MANUAL_RELEASED", "MANUAL_BLOCKED")


def case_status(screening_status: str | None, decision_event: str | None, on_hold: bool) -> str:
    """RELEASED, BLOCKED, ON_HOLD, POSSIBLE_MATCH, FAILED or CLEAR (first that applies)."""
    if decision_event:
        return "RELEASED" if decision_event.endswith("RELEASED") else "BLOCKED"
    if on_hold:
        return "ON_HOLD"
    status = (screening_status or "").upper()
    if status == "HIT":
        return "POSSIBLE_MATCH"
    if status == "ERROR":
        return "FAILED"
    return "CLEAR"
PAGE_SIZES = (10, 20, 50)


def case_order_by(sort: str | None, direction: str | None) -> str:
    """ORDER BY for the case list; most recently screened first by default."""
    column = CASE_SORT_COLUMNS.get(sort or "")
    if not column:
        return "agg.last_screened DESC NULLS LAST, m.message_id DESC"
    way = "ASC" if (direction or "").lower() == "asc" else "DESC"
    return f"{column} {way} NULLS LAST, m.message_id DESC"


def order_by(sort: str | None, direction: str | None) -> str:
    """ORDER BY for a whitelisted column; newest result first by default."""
    column = SORT_COLUMNS.get(sort or "")
    if not column:
        return "r.result_id DESC"
    way = "ASC" if (direction or "").lower() == "asc" else "DESC"
    return f"{column} {way} NULLS LAST, r.result_id DESC"


def clean_table_prefs(raw: Any) -> dict[str, Any]:
    """A user's table: visible columns (at least one, known ids, their order) and rows per page."""
    raw = raw if isinstance(raw, dict) else {}
    columns = [LEGACY_COLUMNS.get(c, c) for c in raw.get("columns")] if isinstance(raw.get("columns"), list) else []
    chosen = [c for i, c in enumerate(columns) if c in TABLE_COLUMNS and c not in columns[:i]]
    size = raw.get("page_size")
    return {"columns": chosen or list(DEFAULT_TABLE_COLUMNS),
            "page_size": size if size in PAGE_SIZES else PAGE_SIZES[0]}


DEFAULT_FIELDS = ["screened_name", "reference", "matched_name", "sender_bic", "receiver_bic", "currency",
                  "amount_min", "date_from", "date_to"]
MAX_TEXT = 100


class FilterError(ValueError):
    """A filter value that cannot be used; the message is shown to the user."""


def catalog() -> list[dict[str, Any]]:
    """The fields the page can offer, in display order."""
    return [{"id": key, "label": label, "kind": kind, "group": FIELD_GROUP.get(key, "case"),
             **({"options": [{"value": v, "label": l} for v, l in extra.items()]} if kind == "choice" else {})}
            for key, (label, kind, extra) in FIELDS.items()]


def clean_field_list(fields: Any) -> list[str]:
    """A user's chosen filter fields: known ids only, no repeats, their own order."""
    if not isinstance(fields, list):
        return list(DEFAULT_FIELDS)
    chosen: list[str] = []
    for field in fields:
        if isinstance(field, str) and field in FIELDS and field not in chosen:
            chosen.append(field)
    return chosen


def clean_filters(raw: dict[str, Any]) -> dict[str, Any]:
    """Known fields with usable values. Raises FilterError for a value that is not valid."""
    clean: dict[str, Any] = {}
    for key, value in (raw or {}).items():
        if key not in FIELDS or value is None or str(value).strip() == "":
            continue
        label, kind, extra = FIELDS[key]
        text_value = str(value).strip()[:MAX_TEXT]
        if kind == "text":
            clean[key] = text_value
        elif kind == "bic":
            bic = "".join(ch for ch in text_value.upper() if ch.isalnum())
            if not bic:
                raise FilterError(f"{label}: enter letters or digits of a BIC.")
            clean[key] = bic[:11]
        elif kind == "money":
            try:
                number = float(text_value.replace(",", ""))
            except ValueError:
                raise FilterError(f"{label}: enter an amount, e.g. 10000.") from None
            if number < 0:
                raise FilterError(f"{label}: enter 0 or more.")
            clean[key] = number
        elif kind in ("number", "count"):
            try:
                number = float(text_value)
            except ValueError:
                raise FilterError(f"{label}: enter a number.") from None
            if kind == "number" and not 0 <= number <= 100:
                raise FilterError(f"{label}: enter a score from 0 to 100.")
            if kind == "count" and number < 0:
                raise FilterError(f"{label}: enter 0 or more.")
            clean[key] = int(number) if kind == "count" else number
        elif kind == "date":
            try:
                clean[key] = date.fromisoformat(text_value).isoformat()
            except ValueError:
                raise FilterError(f"{label}: enter a date as YYYY-MM-DD.") from None
        elif kind == "choice":
            if text_value not in extra:
                raise FilterError(f"{label}: choose one of {', '.join(extra.values())}.")
            clean[key] = text_value
    if "score_min" in clean and "score_max" in clean and clean["score_min"] > clean["score_max"]:
        raise FilterError("Score from is higher than Score up to.")
    if "date_from" in clean and "date_to" in clean and clean["date_from"] > clean["date_to"]:
        raise FilterError("Screened from is after Screened until.")
    if "amount_min" in clean and "amount_max" in clean and clean["amount_min"] > clean["amount_max"]:
        raise FilterError("Amount from is higher than Amount up to.")
    if "value_date_from" in clean and "value_date_to" in clean and clean["value_date_from"] > clean["value_date_to"]:
        raise FilterError("Value date from is after Value date until.")
    return clean


def sql_conditions(filters: dict[str, Any], detections_table: str) -> tuple[list[str], dict[str, Any]]:
    """(conditions, params) for screening_results r JOIN swift_messages m. Values are bound, never inlined."""
    conditions: list[str] = []
    params: dict[str, Any] = {}

    def like(key: str, column: str) -> None:
        conditions.append(f"{column} ILIKE :f_{key}")
        params[f"f_{key}"] = f"%{filters[key]}%"

    for key in filters:
        if key == "screened_name":
            like(key, "r.screening_details->'request_body'->>'name'")
        elif key == "reference":
            like(key, "m.message_reference")
        elif key == "case_reference":
            like(key, "r.screening_reference")
        elif key == "uetr":
            like(key, "m.uetr")
        elif key == "message_type":
            like(key, "m.message_type")
        elif key in ("matched_name", "watchlist"):
            column = "d.matched_entity" if key == "matched_name" else "d.watchlist_name"
            conditions.append(f"EXISTS (SELECT 1 FROM {detections_table} d WHERE d.result_id = r.result_id "
                              f"AND {column} ILIKE :f_{key})")
            params[f"f_{key}"] = f"%{filters[key]}%"
        elif key in ("sender_bic", "receiver_bic"):
            conditions.append(f"upper(m.{key}) LIKE :f_{key}")
            params[f"f_{key}"] = f"{filters[key]}%"            # starts with: BANKDEFF matches every branch
        elif key == "direction":
            conditions.append("m.direction = :f_direction")
            params["f_direction"] = filters[key]
        elif key == "score_min":
            conditions.append("r.maximum_score >= :f_score_min")
            params["f_score_min"] = filters[key]
        elif key == "score_max":
            conditions.append("r.maximum_score <= :f_score_max")
            params["f_score_max"] = filters[key]
        elif key == "matches_min":
            conditions.append("COALESCE(r.total_detections, 0) >= :f_matches_min")
            params["f_matches_min"] = filters[key]
        elif key == "date_from":
            conditions.append("r.screened_at >= CAST(:f_date_from AS date)")
            params["f_date_from"] = filters[key]
        elif key == "date_to":
            conditions.append("r.screened_at < CAST(:f_date_to AS date) + interval '1 day'")
            params["f_date_to"] = filters[key]
        elif key == "related_reference":
            like(key, "m.related_reference")
        elif key == "message_text":
            like(key, "m.raw_message")
        elif key == "currency":
            conditions.append("upper(m.currency) = :f_currency")
            params["f_currency"] = str(filters[key]).upper()
        elif key == "message_family":
            conditions.append("m.message_family = :f_message_family")
            params["f_message_family"] = filters[key]
        elif key == "amount_min":
            conditions.append("m.amount >= :f_amount_min")
            params["f_amount_min"] = filters[key]
        elif key == "amount_max":
            conditions.append("m.amount <= :f_amount_max")
            params["f_amount_max"] = filters[key]
        elif key == "value_date_from":
            conditions.append("m.value_date >= CAST(:f_value_date_from AS date)")
            params["f_value_date_from"] = filters[key]
        elif key == "value_date_to":
            conditions.append("m.value_date <= CAST(:f_value_date_to AS date)")
            params["f_value_date_to"] = filters[key]
        elif key == "duplicate":
            flag = "COALESCE(r.screening_details->'duplicate_check'->>'is_duplicate','false') = 'true'"
            conditions.append(flag if filters[key] == "yes" else f"NOT ({flag})")
    return conditions, params
