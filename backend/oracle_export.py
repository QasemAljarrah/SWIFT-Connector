"""Send possible-match screening results to an Oracle data warehouse.

Each HIT result becomes:
  * one row per screened name in  <schema>.PIO_AML_CUSTOMERS
  * one row per match             in  <schema>.PIO_AML_CUSTOMERS_WATCHLIST
both inserted in a single Oracle transaction (all rows or none).

Value sources
  CUS_NUM, REL_CUS_NUM        message reference + message type (CUS_NUM format, e.g. REF-MT103)
  CIF                         SWIFT message reference (field 20 / MsgId)
  CUS_NAME                    the screened name
  SEQ                         1, 2, ... per screened name in the message
  ID                          the ID the AML API returned for the match
  SDNENTRY_ID, LIST_ID        from the AML API match
  SCORE                       match score (whole number)
  REL_TYPE                    match type from the API (e.g. "a.k.a.")
  DAY_DATE                    TRUNC(SYSDATE);  CREATION_DATE  SYSDATE
  everything else             the fixed values saved on the Oracle Export page

Sending is automatic: a background loop picks up HIT results screened on or
after ``send_from`` that were not sent yet. Every attempt is written to the
PostgreSQL table ``oracle_export_log`` so a result is never sent twice, and a
failed result is retried a few times before it waits for a manual retry.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import inspect, text
from sqlalchemy.exc import SQLAlchemyError

logger = logging.getLogger("swift_connector.oracle_export")

MASK = "••••••••"
IDENTIFIER = re.compile(r"^[A-Za-z][A-Za-z0-9_$#]{0,127}$")
MAX_AUTO_ATTEMPTS = 5
RETRY_AFTER_SECONDS = 300
BATCH_SIZE = 25
SETTLE_SECONDS = 60       # wait this long after a message's last result before sending it
# Longest wait for one Oracle call. A statement blocked by another session's uncommitted
# changes (row lock) would otherwise wait forever and freeze the sender.
CALL_TIMEOUT_SECONDS = 60
SEND_LOCK_WAIT_SECONDS = CALL_TIMEOUT_SECONDS * 2
LOCK_HINT = ("Oracle did not answer within {s} s. Usually another session (Toad, SQL Developer ...) has "
             "uncommitted changes on these tables: commit or roll back there, then send again.")

DEFAULT_VALUES: dict[str, Any] = {
    "country_code": 400, "inst_code": 1, "initial_status": 5, "bra_code": 1,
    "aml_scenario_code": 3000063, "filter_method": 3, "minimum_score": 0,
    "line_value": "0", "tag_no": 0, "req_id": 0,
    # PIO_AML_CUST_NO_TRA_DET (screened fields)
    "aml_rule_code": "3000063", "fields_scenario_code": "3000063",
    # CUS_NUM / REL_CUS_NUM: {reference} = field 20 / MsgId, {type} = message type (MT103, pacs.008 ...)
    "cus_num_format": "{reference}-{type}",
    # PARAMETER_CODE (screened fields table): {name} = field business name, {tag} = field code
    "parameter_code_format": "{name} ({tag})",
    # ISO 20022 (MX) messages use their own scenario and rule codes.
    "mx_aml_scenario_code": 3000064, "mx_aml_rule_code": "3000064", "mx_fields_scenario_code": "3000064",
}
TEXT_VALUES = {"line_value", "aml_rule_code", "fields_scenario_code", "cus_num_format", "parameter_code_format",
               "mx_aml_rule_code", "mx_fields_scenario_code"}
MX_TYPE = re.compile(r"^[a-z]{4}\.\d{3}", re.I)        # pacs.008, camt.053.001.08 ...


def is_mx_message(message: dict[str, Any] | None) -> bool:
    message = message or {}
    if MX_TYPE.match(str(message.get("message_type") or "").strip()):
        return True
    return str(message.get("raw_message") or "").lstrip().startswith("<")


def values_for(message: dict[str, Any] | None, values: dict[str, Any] | None) -> dict[str, Any]:
    """The fixed values for this message: MX messages take the MX scenario and rule codes."""
    values = {**DEFAULT_VALUES, **(values or {})}
    if is_mx_message(message):
        values = {**values, "aml_scenario_code": values["mx_aml_scenario_code"],
                  "aml_rule_code": values["mx_aml_rule_code"],
                  "fields_scenario_code": values["mx_fields_scenario_code"]}
    return values
# Oracle column sizes (BI_DWH.PIO_AML_CUST_NO_TRA_DET).
CUS_NUM_MAX, PARAMETER_CODE_MAX, PARAMETER_VALUE_MAX = 40, 40, 100


def cus_num(message: dict[str, Any] | None, values: dict[str, Any] | None = None) -> str:
    """CUS_NUM for a message: its reference and message type, per the CUS_NUM format."""
    message = message or {}
    reference = str(message.get("message_reference") or "").strip()
    if not reference:
        return ""
    fmt = str((values or {}).get("cus_num_format") or DEFAULT_VALUES["cus_num_format"])
    kind = str(message.get("message_type") or "").strip()
    value = fmt.replace("{reference}", reference).replace("{type}", kind).strip()
    return (value.strip("-_ /") if not kind else value)[:CUS_NUM_MAX]


SPECIAL_FIELDS = {"BIC": "Counterparty BIC", "BAH": "Business application header BIC", "UNKNOWN": "Screened field"}


def field_business_name(tag: str, message_type: str | None = None) -> str:
    """The business name of a screened field: 50K -> "Ordering customer", Dbtr -> "Debtor"."""
    from .mt_catalog import TAG_DEFAULTS, message_catalog
    from .mx_catalog import MX_FIELDS
    tag = str(tag or "").strip()
    if tag.upper() in SPECIAL_FIELDS:
        return SPECIAL_FIELDS[tag.upper()]
    if tag in MX_FIELDS:
        return MX_FIELDS[tag][0]
    kind = str(message_type or "").strip()
    catalog = message_catalog()
    entry = catalog.get(kind) or catalog.get(".".join(kind.split(".")[:2])) or {}
    candidates = [tag, tag[:2] + "a", tag[:2]]
    for field in entry.get("fields") or []:          # the type's own label (e.g. MT700 50 = Applicant)
        if field["tag"] in candidates:
            return field["label"]
    for candidate in candidates:
        if candidate in TAG_DEFAULTS:
            return TAG_DEFAULTS[candidate][0]
    return "Field"


def parameter_code(tag: str, message_type: str | None, values: dict[str, Any] | None = None) -> str:
    """PARAMETER_CODE: the field business name and its code, e.g. "Ordering customer (50K)"."""
    fmt = str((values or {}).get("parameter_code_format") or DEFAULT_VALUES["parameter_code_format"])
    name = field_business_name(tag, message_type)
    text_value = fmt.replace("{tag}", tag)
    full = text_value.replace("{name}", name).strip()
    if len(full) <= PARAMETER_CODE_MAX:
        return full
    room = PARAMETER_CODE_MAX - len(text_value.replace("{name}", ""))
    return (text_value.replace("{name}", name[:max(room, 0)].rstrip()) if room > 3 else full)[:PARAMETER_CODE_MAX]

# PL/SQL run after the inserts, in the same transaction. A ":status" bind (optional)
# is read back and kept in the send log, e.g. "... P_STATUS); :status := P_STATUS; END;".
DEFAULT_AFTER_INSERT = "DECLARE P_STATUS NUMBER; BEGIN FILL_PIO_WATCH_SDN_AKA_HIS(400, 1, P_STATUS); END;"
STATUS_BIND = re.compile(r":status\b", re.I)

DEFAULT_CONFIG: dict[str, Any] = {
    "enabled": False,
    "dsn": "", "username": "", "password": "",
    "schema": "BI_DWH",
    "customers_table": "PIO_AML_CUSTOMERS",
    "watchlist_table": "PIO_AML_CUSTOMERS_WATCHLIST",
    "fields_table": "PIO_AML_CUST_NO_TRA_DET",
    "fields_enabled": True,
    # Edited INSERT statements; empty = built from the table settings above.
    "customers_sql": "", "watchlist_sql": "", "fields_sql": "",
    "interval_seconds": 30,
    "after_insert_enabled": True,
    "after_insert_sql": DEFAULT_AFTER_INSERT,
    "send_from": None,
    "values": dict(DEFAULT_VALUES),
    # Held messages are released or blocked from BankBI: FINAL_STATUS of the message's customer row.
    "decision_enabled": True,
    "decision_sql": "",                 # empty = DEFAULT_DECISION_SQL on the customers table
    "decision_block_status": "4",
    "decision_release_status": "2",
}
INTERVALS = (15, 30, 60, 300)
DECISION_BINDS = ("CUS_NUM", "SEQ", "DAY_DATE")
DEFAULT_DECISION_SQL = "SELECT FINAL_STATUS FROM {table} WHERE CUS_NUM = :CUS_NUM ORDER BY DAY_DATE DESC, SEQ DESC"

CUSTOMER_COLUMNS = ("DAY_DATE", "COUNTRY_CODE", "INST_CODE", "CUS_NUM", "SEQ", "CUS_NAME",
                    "INITIAL_STATUS", "CIF", "BRA_CODE", "AML_SCENARIO_CODE", "CREATION_DATE")
WATCHLIST_COLUMNS = ("ID", "DAY_DATE", "COUNTRY_CODE", "INST_CODE", "CUS_NUM", "SDNENTRY_ID", "LIST_ID",
                     "FILTER_METHOD", "SCORE", "SEQ", "REL_TYPE", "REL_CUS_NUM", "AML_SCENARIO_CODE",
                     "CUS_NAME", "MINIMUM_SCORE", "LINE_VALUE", "TAG_NO", "REQ_ID")
FIELD_COLUMNS = ("DAY_DATE", "COUNTRY_CODE", "INST_CODE", "TRA_DATE", "CUS_NUM", "AML_RULE_CODE",
                 "AML_SCENARIO_CODE", "PARAMETER_CODE", "PARAMETER_VALUE")
# Columns filled by an Oracle expression instead of a bind value.
SQL_EXPRESSIONS = {"DAY_DATE": "TRUNC(SYSDATE)", "CREATION_DATE": "SYSDATE"}

LOG_DDL = """CREATE TABLE IF NOT EXISTS {log} (
    result_id BIGINT PRIMARY KEY,
    message_reference VARCHAR(100),
    status VARCHAR(10) NOT NULL CHECK (status IN ('SENT','FAILED')),
    attempts INTEGER NOT NULL DEFAULT 0,
    customers INTEGER NOT NULL DEFAULT 0,
    matches INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    last_attempt_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at TIMESTAMPTZ)"""


class ExportError(ValueError):
    """The settings or a result cannot be turned into Oracle rows."""


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------
def driver_available() -> bool:
    try:
        import oracledb  # noqa: F401
        return True
    except ImportError:
        return False


def _int(value: Any, name: str) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        raise ExportError(f"{name} must be a whole number.") from None


def clean_config(raw: dict[str, Any], stored: dict[str, Any] | None = None) -> dict[str, Any]:
    stored = stored or DEFAULT_CONFIG
    raw = raw if isinstance(raw, dict) else {}
    config = {**DEFAULT_CONFIG, **stored}
    for key in ("dsn", "username", "schema", "customers_table", "watchlist_table", "fields_table"):
        if key in raw:
            config[key] = str(raw.get(key) or "").strip()
    password = raw.get("password")
    if password not in (None, "", MASK):
        config["password"] = str(password)
    if "fields_enabled" in raw:
        config["fields_enabled"] = bool(raw["fields_enabled"])
    if "after_insert_enabled" in raw:
        config["after_insert_enabled"] = bool(raw["after_insert_enabled"])
    if "after_insert_sql" in raw:
        block = str(raw.get("after_insert_sql") or "").strip()
        if len(block) > 4000:
            raise ExportError("The statement to run after the insert is too long (4000 characters at most).")
        config["after_insert_sql"] = block
    if config.get("after_insert_enabled") and not config.get("after_insert_sql"):
        raise ExportError("Enter the statement to run after the insert, or switch that step off.")
    if "enabled" in raw:
        config["enabled"] = bool(raw["enabled"])
    if "interval_seconds" in raw:
        interval = _int(raw["interval_seconds"], "Check every")
        config["interval_seconds"] = interval if interval in INTERVALS else 30
    if "send_from" in raw:
        value = str(raw.get("send_from") or "").strip()
        if value:
            try:
                date.fromisoformat(value)
            except ValueError:
                raise ExportError("Send results from must be a date.") from None
        config["send_from"] = value or None
    values = dict(DEFAULT_VALUES)
    values.update(stored.get("values") or {})
    for key, value in (raw.get("values") or {}).items():
        if key not in DEFAULT_VALUES:
            continue
        label = key.upper()
        values[key] = str(value if value is not None else "").strip()[:100] if key in TEXT_VALUES else _int(value, label)
    if not values["cus_num_format"]:
        values["cus_num_format"] = DEFAULT_VALUES["cus_num_format"]
    if "{reference}" not in values["cus_num_format"]:
        raise ExportError("The CUS_NUM format must contain {reference}.")
    if not values["parameter_code_format"]:
        values["parameter_code_format"] = DEFAULT_VALUES["parameter_code_format"]
    if "{name}" not in values["parameter_code_format"] and "{tag}" not in values["parameter_code_format"]:
        raise ExportError("The PARAMETER_CODE format must contain {name} or {tag}.")
    config["values"] = values
    for key in ("schema", "customers_table", "watchlist_table", "fields_table"):
        if config[key] and not IDENTIFIER.match(config[key]):
            raise ExportError(f"{key.replace('_', ' ').capitalize()} is not a valid Oracle name.")
    for key, (_, _, setting, _) in STATEMENTS.items():
        if setting in raw:
            config[setting] = clean_statement(config, key, raw.get(setting))
    if "decision_enabled" in raw:
        config["decision_enabled"] = bool(raw["decision_enabled"])
    for key, label in (("decision_block_status", "Block"), ("decision_release_status", "Release")):
        if key in raw:
            value = str(raw.get(key) if raw.get(key) is not None else "").strip()
            if not value or len(value) > 20:
                raise ExportError(f"Enter the FINAL_STATUS value that means {label}.")
            config[key] = value
    if str(config["decision_block_status"]) == str(config["decision_release_status"]):
        raise ExportError("The Block and Release FINAL_STATUS values must be different.")
    if "decision_sql" in raw:
        config["decision_sql"] = clean_decision_sql(config, raw.get("decision_sql"))
    if config["enabled"]:
        missing = [label for key, label in (("dsn", "connection string"), ("username", "user name"),
                                            ("password", "password"), ("customers_table", "customers table"),
                                            ("watchlist_table", "watchlist table")) if not config[key]]
        if config.get("fields_enabled") and not config.get("fields_table"):
            missing.append("screened fields table")
        if missing:
            raise ExportError("To turn on automatic sending, enter the " + ", ".join(missing) + ".")
        if not config["send_from"]:
            config["send_from"] = date.today().isoformat()
    return config


def public_config(config: dict[str, Any]) -> dict[str, Any]:
    safe = {key: value for key, value in config.items() if key != "password"}
    safe["has_password"] = bool(config.get("password"))
    safe["password"] = MASK if config.get("password") else ""
    return safe


class ExportSettings:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def load(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        config = {**DEFAULT_CONFIG, **(data if isinstance(data, dict) else {})}
        config["values"] = {**DEFAULT_VALUES, **(config.get("values") or {})}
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
# Building rows
# ---------------------------------------------------------------------------
def _blank(value: Any) -> bool:
    return value is None or str(value).strip() in ("", "None", "null", "NULL")


def _evidence(detection: dict[str, Any]) -> dict[str, Any]:
    evidence = detection.get("matching_evidence")
    if isinstance(evidence, str):
        try:
            evidence = json.loads(evidence)
        except ValueError:
            evidence = {}
    return {str(key).upper(): value for key, value in (evidence or {}).items()} if isinstance(evidence, dict) else {}


def _pick(evidence: dict[str, Any], *keys: str) -> Any:
    for key in keys:
        value = evidence.get(key.upper())
        if not _blank(value):
            return value
    return None


def _number(value: Any, what: str) -> int:
    try:
        return int(round(float(str(value).strip())))
    except (TypeError, ValueError):
        raise ExportError(f"{what} is not a number ({value!r}).") from None


def build_rows(details: dict[str, Any] | list[dict[str, Any]], values: dict[str, Any],
               seq_start: int = 1) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Turn one screened message into Oracle rows.

    ``details`` are the stored results (``DatabaseStore.get_result``) of one screening of a
    message: every screened field is its own result. They become ONE customer row and one
    watchlist row per match (all fields together). CUS_NAME on the customer row is the screened
    name with the highest match score; each watchlist row keeps the name that matched.
    SEQ is ``seq_start`` (1, or the next number when the same CUS_NUM was already sent today).
    A match ID that appears twice (two fields matched the same entry) is sent once, best score.
    """
    if isinstance(details, dict):
        details = [details]
    if not details:
        raise ExportError("Nothing to send.")
    message = details[0].get("message") or {}
    reference = str(message.get("message_reference") or "").strip()
    if not reference:
        raise ExportError("The message has no reference (field 20 / MsgId), so CUS_NUM cannot be filled.")
    values = values_for(message, values)
    number = cus_num(message, values)
    common = {"COUNTRY_CODE": values["country_code"], "INST_CODE": values["inst_code"],
              "CUS_NUM": number, "AML_SCENARIO_CODE": values["aml_scenario_code"]}
    by_id: dict[int, dict[str, Any]] = {}
    for detail in details:
        for detection in detail.get("detections") or []:
            name = re.sub(r"\s+", " ", str(detection.get("original_value") or detection.get("normalized_value") or "")).strip()
            if not name:
                raise ExportError("A match has no screened name.")
            evidence = _evidence(detection)
            match_id = _pick(evidence, "ID")
            if match_id is None:
                raise ExportError(f"The AML API returned no ID for a match on '{name}'.")
            sdn = _pick(evidence, "SDNENTRY_ID", "SDN_ENTRY_ID", "ENTRY_ID")
            if sdn is None:
                raise ExportError(f"The AML API returned no SDNENTRY_ID for a match on '{name}'.")
            list_id = _pick(evidence, "LIST_ID") if _pick(evidence, "LIST_ID") is not None else detection.get("watchlist_id")
            score = detection.get("match_score")
            if _blank(score):
                score = _pick(evidence, "SCORE")
            row = {
                **common, "ID": _number(match_id, "ID"), "SDNENTRY_ID": _number(sdn, "SDNENTRY_ID"),
                "LIST_ID": _number(list_id, "LIST_ID") if not _blank(list_id) else None,
                "FILTER_METHOD": values["filter_method"],
                "SCORE": _number(score, "SCORE") if not _blank(score) else None,
                "SEQ": seq_start,
                "REL_TYPE": str(_pick(evidence, "TYPE", "REL_TYPE") or detection.get("match_type") or "")[:100] or None,
                "REL_CUS_NUM": number, "CUS_NAME": name,
                "MINIMUM_SCORE": values["minimum_score"], "LINE_VALUE": str(values["line_value"]),
                "TAG_NO": values["tag_no"], "REQ_ID": values["req_id"],
            }
            current = by_id.get(row["ID"])
            if current is None or (row["SCORE"] or 0) > (current["SCORE"] or 0):
                by_id[row["ID"]] = row
    if not by_id:
        raise ExportError("The message has no matches to send.")
    watchlist = list(by_id.values())
    best = max(watchlist, key=lambda row: row["SCORE"] or 0)
    customers = [{**common, "SEQ": seq_start, "CUS_NAME": best["CUS_NAME"],
                  "INITIAL_STATUS": values["initial_status"], "CIF": reference, "BRA_CODE": values["bra_code"]}]
    return customers, watchlist


def _screened_fields(detail: dict[str, Any]) -> list[tuple[str, str]]:
    """(PARAMETER_CODE, PARAMETER_VALUE) for each field screened in this result.

    New results keep the screened field in screening_details. Older ones fall back to the
    value sent to the API, with the tag of the message field that holds that value.
    """
    details = (detail.get("result") or {}).get("screening_details") or {}
    if isinstance(details, str):
        try:
            details = json.loads(details)
        except ValueError:
            details = {}
    out: list[tuple[str, str]] = []
    for item in details.get("screened_fields") or []:
        value = str(item.get("value") or "").strip()
        if value:
            out.append((str(item.get("tag") or "UNKNOWN")[:100], value))
    if out:
        return out
    body = details.get("request_body") if isinstance(details.get("request_body"), dict) else {}
    value = str(body.get("name") or body.get("value") or "").strip()
    if not value:
        names = [str(d.get("original_value") or "").strip() for d in detail.get("detections") or []]
        value = next((name for name in names if name), "")
    if not value:
        return []
    code = "UNKNOWN"
    raw = (detail.get("message") or {}).get("raw_message") or ""
    # MT text: find the :TAG: block that holds the value.
    wanted = re.sub(r"\s+", " ", value).upper()
    for match in re.finditer(r"(?ms)^:(\d{2}[A-Z]?):(.*?)(?=^:\d{2}[A-Z]?:|^-\}|\Z)", raw):
        if wanted in re.sub(r"\s+", " ", match.group(2)).upper():
            code = match.group(1)
            break
    return [(code, value)]


def build_field_rows(details: dict[str, Any] | list[dict[str, Any]], values: dict[str, Any]) -> list[dict[str, Any]]:
    """Rows for PIO_AML_CUST_NO_TRA_DET: one per screened field of the message (same field once)."""
    if not isinstance(details, dict):
        rows: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for detail in details:
            for row in build_field_rows(detail, values):
                key = (row["PARAMETER_CODE"], row["PARAMETER_VALUE"].upper())
                if key not in seen:
                    seen.add(key)
                    rows.append(row)
        return rows
    detail = details
    values = values_for(detail.get("message"), values)
    reference = cus_num(detail.get("message"), values)
    kind = (detail.get("message") or {}).get("message_type")
    screened_at = (detail.get("result") or {}).get("screened_at")
    try:
        tra_date = datetime.fromisoformat(str(screened_at)).date() if screened_at else date.today()
    except ValueError:
        tra_date = date.today()
    return [{"COUNTRY_CODE": values["country_code"], "INST_CODE": values["inst_code"], "TRA_DATE": tra_date,
             "CUS_NUM": reference, "AML_RULE_CODE": str(values["aml_rule_code"]) or None,
             "AML_SCENARIO_CODE": str(values["fields_scenario_code"]) or None,
             "PARAMETER_CODE": parameter_code(code, kind, values),
             "PARAMETER_VALUE": re.sub(r"\s+", " ", value).strip()[:PARAMETER_VALUE_MAX]}
            for code, value in _screened_fields(detail)]


def _table(config: dict[str, Any], key: str) -> str:
    name = config.get(key) or ""
    if not IDENTIFIER.match(name):
        raise ExportError(f"{key.replace('_', ' ').capitalize()} is not set.")
    schema = config.get("schema") or ""
    if schema and not IDENTIFIER.match(schema):
        raise ExportError("Schema is not a valid Oracle name.")
    return f"{schema.upper()}.{name.upper()}" if schema else name.upper()


def insert_sql(table: str, columns: tuple[str, ...]) -> str:
    values = [SQL_EXPRESSIONS.get(column, f":{column}") for column in columns]
    return f"INSERT INTO {table}\n    ({', '.join(columns)})\nVALUES\n    ({', '.join(values)})"


# The three editable statements: key -> (table setting, default columns, custom SQL setting, label)
STATEMENTS = {
    "customers": ("customers_table", CUSTOMER_COLUMNS, "customers_sql", "customer insert"),
    "watchlist": ("watchlist_table", WATCHLIST_COLUMNS, "watchlist_sql", "watchlist insert"),
    "fields": ("fields_table", FIELD_COLUMNS, "fields_sql", "screened field insert"),
}
MAX_SQL_LENGTH = 8000
_LITERAL = re.compile(r"('(?:[^']|'')*')")
_BIND = re.compile(r"(?<![:\w]):([A-Za-z_][A-Za-z0-9_]*)")


def available_binds(key: str) -> list[str]:
    """Values a statement can use as :NAME (every row value of that table)."""
    return [column for column in STATEMENTS[key][1] if column not in SQL_EXPRESSIONS]


def binds_in(sql: str) -> list[str]:
    """Bind names used in a statement (upper case, in order), ignoring text inside quotes."""
    found: list[str] = []
    for index, part in enumerate(_LITERAL.split(sql)):
        if index % 2 == 0:
            for name in _BIND.findall(part):
                if name.upper() not in found:
                    found.append(name.upper())
    return found


def default_statement(config: dict[str, Any], key: str) -> str:
    table_key, columns, _, _ = STATEMENTS[key]
    return insert_sql(_table(config, table_key), columns)


def statement_sql(config: dict[str, Any], key: str) -> str:
    """The statement that runs: the edited one, or the one built from the table settings."""
    custom = str(config.get(STATEMENTS[key][2]) or "").strip()
    return custom or default_statement(config, key)


def _squash(sql: str) -> str:
    return re.sub(r"\s+", " ", sql).strip().upper()


def clean_statement(config: dict[str, Any], key: str, raw: Any) -> str:
    """Validate an edited statement. Returns "" when it is the default (so table changes still apply)."""
    sql = str(raw or "").strip()
    while sql.endswith(";") or sql.endswith("/"):
        sql = sql[:-1].rstrip()
    if not sql:
        return ""
    label = STATEMENTS[key][3]
    if len(sql) > MAX_SQL_LENGTH:
        raise ExportError(f"The {label} is too long ({MAX_SQL_LENGTH} characters at most).")
    if not re.match(r"(?is)^\s*(insert|merge)\b", sql):
        raise ExportError(f"The {label} must be an INSERT (or MERGE) statement.")
    if ";" in _LITERAL.sub("''", sql):
        raise ExportError(f"The {label} must be one statement (no ';' in the middle).")
    allowed = available_binds(key)
    unknown = [name for name in binds_in(sql) if name not in allowed]
    if unknown:
        raise ExportError(f"The {label} uses unknown value(s): {', '.join(':' + n for n in unknown)}. "
                          f"You can use: {', '.join(':' + n for n in allowed)}.")
    try:
        if _squash(sql) == _squash(default_statement(config, key)):
            return ""
    except ExportError:
        pass
    return sql


def default_decision_sql(config: dict[str, Any]) -> str:
    return DEFAULT_DECISION_SQL.format(table=_table(config, "customers_table"))


def decision_sql(config: dict[str, Any]) -> str:
    """The query that reads a held message's decision from BankBI (first column of the first row)."""
    return str(config.get("decision_sql") or "").strip() or default_decision_sql(config)


def clean_decision_sql(config: dict[str, Any], raw: Any) -> str:
    """Validate the edited decision query. Returns "" when it is the default."""
    sql = str(raw or "").strip()
    while sql.endswith(";") or sql.endswith("/"):
        sql = sql[:-1].rstrip()
    if not sql:
        return ""
    if len(sql) > MAX_SQL_LENGTH:
        raise ExportError(f"The decision query is too long ({MAX_SQL_LENGTH} characters at most).")
    if not re.match(r"(?is)^\s*(select|with)\s", sql):
        raise ExportError("The decision query must be a SELECT statement.")
    if ";" in _LITERAL.sub("''", sql):
        raise ExportError("The decision query must be one statement (no ';' in the middle).")
    names = binds_in(sql)
    if "CUS_NUM" not in names:
        raise ExportError("The decision query must use :CUS_NUM.")
    unknown = [name for name in names if name not in DECISION_BINDS]
    if unknown:
        raise ExportError(f"The decision query uses unknown value(s): {', '.join(':' + n for n in unknown)}. "
                          f"You can use: {', '.join(':' + n for n in DECISION_BINDS)}.")
    try:
        if _squash(sql) == _squash(default_decision_sql(config)):
            return ""
    except ExportError:
        pass
    return sql


def read_final_statuses(config: dict[str, Any], lookups: list[dict[str, Any]]) -> list[Any]:
    """FINAL_STATUS from BankBI for each lookup ({CUS_NUM, SEQ, DAY_DATE}); None when no row.

    One connection for all lookups. Values are returned as text ("4", "2" ...).
    """
    if not lookups:
        return []
    sql = decision_sql(config)
    names = binds_in(sql)
    connection = _connect(config)
    out: list[Any] = []
    with connection:
        cursor = connection.cursor()
        for lookup in lookups:
            cursor.execute(sql, {name: lookup.get(name) for name in names})
            row = cursor.fetchone()
            value = row[0] if row else None
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            out.append(None if value is None else str(value).strip())
    return out


def _bind_rows(sql: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    names = binds_in(sql)
    return [{name: row.get(name) for name in names} for row in rows]


def _fill(sql: str, row: dict[str, Any]) -> str:
    """The statement with each :NAME replaced by the row's value as a SQL literal (preview only)."""
    parts = _LITERAL.split(sql)
    for index in range(0, len(parts), 2):
        parts[index] = _BIND.sub(lambda m: _literal(row.get(m.group(1).upper())), parts[index])
    return "".join(parts)


def _literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, date):
        return f"TO_DATE('{value.strftime('%d/%m/%Y')}','DD/MM/YYYY')"
    if isinstance(value, (int, float)):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def preview_sql(config: dict[str, Any], customers: list[dict[str, Any]], watchlist: list[dict[str, Any]],
                fields: list[dict[str, Any]] | None = None) -> str:
    """The statements as readable SQL with the values filled in (for checking, not for running)."""
    lines: list[str] = []
    for key, rows in (("customers", customers), ("watchlist", watchlist),
                      ("fields", fields if config.get("fields_enabled") else [])):
        if not rows:
            continue
        sql = statement_sql(config, key)
        for row in rows:
            lines.append(_fill(sql, row) + ";")
    block = after_insert_block(config)
    if block:
        lines.append("-- Run after the insert\n" + block)
    lines.append("COMMIT;")
    return "\n\n".join(lines)


# ---------------------------------------------------------------------------
# Oracle
# ---------------------------------------------------------------------------
def _connect(config: dict[str, Any]):
    try:
        import oracledb
    except ImportError:
        raise ExportError("The Oracle driver (python-oracledb) is not installed. Run: pip install oracledb") from None
    if not (config.get("dsn") and config.get("username") and config.get("password")):
        raise ExportError("Enter the connection string, user name and password.")
    connection = oracledb.connect(user=config["username"], password=config["password"], dsn=config["dsn"],
                                  tcp_connect_timeout=10)
    connection.call_timeout = CALL_TIMEOUT_SECONDS * 1000
    return connection


def _oracle_message(exc: Exception) -> str:
    if re.search(r"DPY-4024|ORA-03156|ORA-01013|call timeout", str(exc), re.I):
        return LOCK_HINT.format(s=CALL_TIMEOUT_SECONDS)
    lines = [line.strip() for line in str(exc).splitlines() if line.strip()]
    if not lines:
        return type(exc).__name__
    first = re.sub(r"\s*\(CONNECTION_ID=[^)]*\)", "", lines[0])
    return (first + (f" ({lines[1]})" if len(lines) > 1 else ""))[:500]


def test_connection(config: dict[str, Any]) -> dict[str, Any]:
    """Connect, then check that both tables and every needed column can be read."""
    started = time.monotonic()
    try:
        connection = _connect(config)
    except ExportError:
        raise
    except Exception as exc:
        return {"ok": False, "message": f"Could not connect: {_oracle_message(exc)}"}
    tables = []
    try:
        with connection:
            version = getattr(connection, "version", "")
            cursor = connection.cursor()
            keys = ["customers", "watchlist"] + (["fields"] if config.get("fields_enabled") else [])
            for key in keys:
                # Oracle parses the statement (tables, columns, rights) without running it.
                sql = statement_sql(config, key)
                name = STATEMENTS[key][3].capitalize()
                target = re.search(r"(?is)\binto\s+([\w$#.\"]+)", sql)
                label = f"{name}: {target.group(1)}" if target else name
                try:
                    cursor.parse(sql)
                    tables.append({"table": label, "ok": True, "message": "Ready"})
                except Exception as exc:
                    tables.append({"table": label, "ok": False, "message": _oracle_message(exc)})
    except Exception as exc:
        return {"ok": False, "message": f"Connected, but the check failed: {_oracle_message(exc)}"}
    ok = all(item["ok"] for item in tables)
    elapsed = int((time.monotonic() - started) * 1000)
    return {"ok": ok, "version": version, "elapsed_ms": elapsed, "tables": tables,
            "message": (f"Connected to Oracle {version} in {elapsed} ms; all tables are ready." if ok
                        else "Connected, but a table or column could not be read.")}


def after_insert_block(config: dict[str, Any]) -> str:
    return str(config.get("after_insert_sql") or "").strip() if config.get("after_insert_enabled") else ""


def statements(config: dict[str, Any]) -> dict[str, Any]:
    """The statements sent for every result, with bind names (shown on the page)."""
    out: dict[str, Any] = {"after_insert": after_insert_block(config), "fields_enabled": bool(config.get("fields_enabled")),
                           "binds": {key: available_binds(key) for key in STATEMENTS},
                           "custom": {key: bool(str(config.get(STATEMENTS[key][2]) or "").strip()) for key in STATEMENTS},
                           "defaults": {}}
    try:
        out["decision_default"] = default_decision_sql(config)
    except ExportError as exc:
        out["decision_default"] = f"-- {exc}"
    out["decision"] = str(config.get("decision_sql") or "").strip() or out["decision_default"]
    out["decision_binds"] = list(DECISION_BINDS)
    for key in STATEMENTS:
        try:
            out["defaults"][key] = default_statement(config, key)
        except ExportError as exc:
            out["defaults"][key] = f"-- {exc}"
        out[key] = str(config.get(STATEMENTS[key][2]) or "").strip() or out["defaults"][key]
    return out


class AfterInsertError(RuntimeError):
    pass


def insert_rows(config: dict[str, Any], customers: list[dict[str, Any]], watchlist: list[dict[str, Any]],
                fields: list[dict[str, Any]] | None = None) -> Any:
    """Insert the rows, run the after-insert block, then commit. Returns the block's :status (if any)."""
    connection = _connect(config)
    with connection:
        cursor = connection.cursor()
        try:
            for key, rows in (("customers", customers), ("watchlist", watchlist),
                              ("fields", fields if config.get("fields_enabled") else [])):
                if not rows:
                    continue
                sql = statement_sql(config, key)
                if binds_in(sql):
                    cursor.executemany(sql, _bind_rows(sql, rows))
                else:                      # a statement with no :values runs once per row
                    cursor.executemany(sql, len(rows))
            status = None
            block = after_insert_block(config)
            if block:
                try:
                    if STATUS_BIND.search(block):
                        out = cursor.var(str)
                        cursor.execute(block, status=out)
                        status = out.getvalue()
                    else:
                        cursor.execute(block)
                except Exception as exc:
                    raise AfterInsertError(f"The rows were not saved: the statement after the insert failed: "
                                           f"{_oracle_message(exc)}") from exc
            connection.commit()
            return status
        except Exception:
            try:
                connection.rollback()
            except Exception:              # e.g. the call timed out and the connection is closed
                pass
            raise


# ---------------------------------------------------------------------------
# Exporter: log table in PostgreSQL + background loop
# ---------------------------------------------------------------------------
class OracleExporter:
    def __init__(self, settings: ExportSettings, database: Callable[[], Any],
                 inserter: Callable[..., None] = insert_rows):
        self.settings = settings
        self._database = database
        self._insert = inserter
        self._log_ready_for: int | None = None
        self._run_lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._immediate: set[asyncio.Task] = set()
        self._task: asyncio.Task | None = None
        self._wake: asyncio.Event | None = None
        self.last_run: float | None = None
        self.last_error: str | None = None
        self.last_summary: dict[str, Any] | None = None

    # -- PostgreSQL log -------------------------------------------------
    def _engine(self):
        store = self._database()
        engine = store._ready()
        if self._log_ready_for != id(store):
            try:
                with engine.begin() as conn:
                    log = store._qualified("oracle_export_log")
                    conn.execute(text(LOG_DDL.format(log=log)))
                    conn.execute(text(f"ALTER TABLE {log} ADD COLUMN IF NOT EXISTS after_status VARCHAR(100)"))
                    conn.execute(text(f"ALTER TABLE {log} ADD COLUMN IF NOT EXISTS seq_last INTEGER"))
                    conn.execute(text(f"ALTER TABLE {log} ADD COLUMN IF NOT EXISTS removed_at TIMESTAMPTZ"))
                    conn.execute(text(f"ALTER TABLE {log} ADD COLUMN IF NOT EXISTS cus_num VARCHAR(200)"))
            except SQLAlchemyError as exc:
                from .database import DatabaseUnavailable
                raise DatabaseUnavailable(
                    f"Could not prepare the oracle_export_log table ({type(exc).__name__}). If the database role "
                    "cannot create tables, run sql/migrations/004_oracle_export.sql as a DBA.") from exc
            self._log_ready_for = id(store)
        return store, engine

    def pending(self, config: dict[str, Any], limit: int = BATCH_SIZE) -> list[int]:
        store, engine = self._engine()
        results, log = store._qualified("screening_results"), store._qualified("oracle_export_log")
        since = config.get("send_from") or date.today().isoformat()
        with engine.connect() as conn:
            rows = conn.execute(text(
                f"SELECT r.result_id FROM {results} r LEFT JOIN {log} l ON l.result_id = r.result_id "
                f"WHERE r.screening_status = 'HIT' AND r.screened_at >= CAST(:since AS date) "
                f"AND (l.result_id IS NULL OR (l.status = 'FAILED' AND l.removed_at IS NULL AND l.attempts < :max_attempts "
                f"AND l.last_attempt_at < now() - make_interval(secs => :retry))) "
                f"ORDER BY r.result_id LIMIT :limit"),
                {"since": since, "max_attempts": MAX_AUTO_ATTEMPTS, "retry": RETRY_AFTER_SECONDS,
                 "limit": limit}).scalars().all()
        return [int(row) for row in rows]

    def _record(self, result_id: int, reference: str | None, ok: bool, customers: int, matches: int,
                error: str | None, after_status: str | None = None, seq_last: int | None = None,
                number: str | None = None) -> None:
        store, engine = self._engine()
        log = store._qualified("oracle_export_log")
        with engine.begin() as conn:
            conn.execute(text(
                f"INSERT INTO {log} (result_id, message_reference, status, attempts, customers, matches, error, "
                f"last_attempt_at, sent_at, after_status, seq_last, cus_num) VALUES (:id, :ref, :status, 1, :customers, :matches, :error, "
                f"now(), CASE WHEN :ok THEN now() END, :after_status, :seq_last, :cus_num) "
                f"ON CONFLICT (result_id) DO UPDATE SET message_reference = EXCLUDED.message_reference, "
                f"status = EXCLUDED.status, attempts = {log}.attempts + 1, customers = EXCLUDED.customers, "
                f"matches = EXCLUDED.matches, error = EXCLUDED.error, last_attempt_at = now(), "
                f"sent_at = COALESCE(EXCLUDED.sent_at, {log}.sent_at), after_status = EXCLUDED.after_status, "
                f"seq_last = COALESCE(EXCLUDED.seq_last, {log}.seq_last), "
                f"cus_num = COALESCE(EXCLUDED.cus_num, {log}.cus_num), removed_at = NULL "
                # A result that was sent stays "Sent": a later failed attempt never overwrites it.
                f"WHERE {log}.status <> 'SENT' OR {log}.removed_at IS NOT NULL OR EXCLUDED.status = 'SENT'"),
                {"id": result_id, "ref": (reference or "")[:100] or None, "status": "SENT" if ok else "FAILED",
                 "customers": customers, "matches": matches, "error": (error or None) and error[:2000], "ok": ok,
                 "after_status": after_status, "seq_last": seq_last, "cus_num": (number or "")[:200] or None})

    def log(self, limit: int = 50, status: str | None = None) -> dict[str, Any]:
        store, engine = self._engine()
        log = store._qualified("oracle_export_log")
        results, messages = store._qualified("screening_results"), store._qualified("swift_messages")
        detections = store._qualified("screening_detections")
        config = self.settings.load()
        since = config.get("send_from") or date.today().isoformat()
        where = {"SENT": "l.status = 'SENT'", "FAILED": "l.status = 'FAILED'",
                 "WAITING": "l.result_id IS NULL"}.get((status or "").upper(), "TRUE")
        with engine.connect() as conn:
            rows = conn.execute(text(
                f"SELECT r.result_id, r.screened_at, m.message_reference, m.message_type, r.total_detections, "
                f"(SELECT string_agg(DISTINCT d.original_value, ', ') FROM {detections} d WHERE d.result_id = r.result_id) AS names, "
                f"COALESCE(l.status, 'WAITING') AS status, l.attempts, l.customers, l.matches, l.error, "
                f"l.last_attempt_at, l.sent_at, l.after_status "
                f"FROM {results} r JOIN {messages} m ON m.message_id = r.message_id "
                f"LEFT JOIN {log} l ON l.result_id = r.result_id "
                f"WHERE r.screening_status = 'HIT' AND (l.result_id IS NOT NULL OR r.screened_at >= CAST(:since AS date)) "
                f"AND l.removed_at IS NULL "
                f"AND {where} ORDER BY r.result_id DESC LIMIT :limit"),
                {"since": since, "limit": max(1, min(int(limit), 500))}).mappings().all()
            counts = conn.execute(text(
                f"SELECT count(*) FILTER (WHERE l.status = 'SENT') AS sent, "
                f"count(*) FILTER (WHERE l.status = 'SENT' AND l.sent_at >= date_trunc('day', now())) AS sent_today, "
                f"count(*) FILTER (WHERE l.status = 'FAILED') AS failed, "
                f"count(*) FILTER (WHERE l.result_id IS NULL AND r.screened_at >= CAST(:since AS date)) AS waiting "
                f"FROM {results} r LEFT JOIN {log} l ON l.result_id = r.result_id "
                f"WHERE r.screening_status = 'HIT' AND l.removed_at IS NULL"), {"since": since}).mappings().first()

        def safe(value: Any) -> Any:
            return value.isoformat() if isinstance(value, (datetime, date)) else value
        return {"items": [{key: safe(value) for key, value in row.items()} for row in rows],
                "counts": {key: int(value or 0) for key, value in (counts or {}).items()}}

    # -- deleting -------------------------------------------------------
    def delete_plan(self, result_ids: list[int], config: dict[str, Any] | None = None) -> dict[str, Any]:
        """What deleting these log entries does: the log rows removed and the Oracle DELETEs.

        A sent entry is widened to the whole message it was sent with (same CUS_NUM, SEQ and day),
        because those rows went into Oracle together.
        """
        config = config or self.settings.load()
        ids = sorted({int(rid) for rid in result_ids})
        if not ids:
            raise ExportError("Choose at least one entry to delete.")
        store, engine = self._engine()
        log = store._qualified("oracle_export_log")
        with engine.connect() as conn:
            chosen = conn.execute(text(
                f"SELECT result_id, COALESCE(cus_num, message_reference) AS cus_num, status, matches, "
                f"COALESCE(seq_last, 1) AS seq, sent_at "
                f"FROM {log} WHERE result_id = ANY(CAST(:ids AS bigint[])) AND removed_at IS NULL"),
                {"ids": ids}).mappings().all()
            keys = {(row["cus_num"], int(row["seq"]), row["sent_at"].astimezone().date())
                    for row in chosen if row["status"] == "SENT" and row["sent_at"] and row["matches"]}
            together: list[dict[str, Any]] = []
            for reference, seq, day in keys:
                together += conn.execute(text(
                    f"SELECT result_id, COALESCE(cus_num, message_reference) AS cus_num, COALESCE(seq_last, 1) AS seq, "
                    f"sent_at FROM {log} WHERE status = 'SENT' AND removed_at IS NULL "
                    f"AND COALESCE(cus_num, message_reference) = :ref "
                    f"AND COALESCE(seq_last, 1) = :seq AND sent_at >= CAST(:day AS date) "
                    f"AND sent_at < CAST(:day AS date) + 1 AND matches > 0"),
                    {"ref": reference, "seq": seq, "day": day.isoformat()}).mappings().all()
        remove = sorted(set(ids) | {int(row["result_id"]) for row in together})
        statements: list[tuple[str, dict[str, Any]]] = []
        seen: set[tuple] = set()

        def add(sql: str, binds: dict[str, Any]) -> None:
            key = (sql, tuple(sorted((k, str(v)) for k, v in binds.items())))
            if key not in seen:
                seen.add(key)
                statements.append((sql, binds))
        for reference, seq, day in sorted(keys, key=lambda k: (str(k[0]), k[1], k[2])):
            binds = {"CUS_NUM": reference, "SEQ": seq, "DAY_DATE": day}
            add(f"DELETE FROM {_table(config, 'watchlist_table')} WHERE CUS_NUM = :CUS_NUM AND SEQ = :SEQ "
                f"AND DAY_DATE = :DAY_DATE", binds)
            add(f"DELETE FROM {_table(config, 'customers_table')} WHERE CUS_NUM = :CUS_NUM AND SEQ = :SEQ "
                f"AND DAY_DATE = :DAY_DATE", binds)
        if config.get("fields_enabled"):
            # Every screened-field row of the message that day (CUS_NUM as it was sent), whatever
            # PARAMETER_CODE format was used then.
            for row in together:
                add(f"DELETE FROM {_table(config, 'fields_table')} WHERE CUS_NUM = :CUS_NUM "
                    f"AND DAY_DATE = :DAY_DATE",
                    {"CUS_NUM": row["cus_num"], "DAY_DATE": row["sent_at"].astimezone().date()})
        return {"result_ids": remove, "statements": statements,
                "sql": "\n\n".join(_fill(sql, binds) + ";" for sql, binds in statements) + ("\n\nCOMMIT;" if statements else "")}

    def delete(self, result_ids: list[int], from_oracle: bool) -> dict[str, Any]:
        """Remove entries from the send log (they are not sent again); optionally delete their Oracle rows."""
        config = self.settings.load()
        with self._busy():
            plan = self.delete_plan(result_ids, config)
            deleted = 0
            if from_oracle and plan["statements"]:
                connection = _connect(config)
                with connection:
                    cursor = connection.cursor()
                    try:
                        for sql, binds in plan["statements"]:
                            cursor.execute(sql, binds)
                            deleted += max(cursor.rowcount or 0, 0)
                        connection.commit()
                    except Exception:
                        connection.rollback()
                        raise
            store, engine = self._engine()
            log, results = store._qualified("oracle_export_log"), store._qualified("screening_results")
            with engine.begin() as conn:
                conn.execute(text(
                    f"INSERT INTO {log} (result_id, status, error, removed_at) "
                    f"SELECT r.result_id, 'FAILED', 'Removed from the send log', now() FROM {results} r "
                    f"WHERE r.result_id = ANY(CAST(:ids AS bigint[])) "
                    f"ON CONFLICT (result_id) DO UPDATE SET removed_at = now()"), {"ids": plan["result_ids"]})
        logger.info("oracle_export_deleted result_ids=%s oracle_rows=%s", plan["result_ids"], deleted)
        return {"removed": len(plan["result_ids"]), "result_ids": plan["result_ids"],
                "oracle_rows_deleted": deleted if from_oracle else None}

    # -- sending --------------------------------------------------------
    def message_group(self, result_id: int) -> dict[str, Any]:
        """Every result of the message that ``result_id`` belongs to (one result per screened field).

        A message goes to Oracle once: when any of its results is already Sent (and not deleted
        from the log), the message counts as sent and later results of it are not inserted.
        """
        store, engine = self._engine()
        results, log = store._qualified("screening_results"), store._qualified("oracle_export_log")
        with engine.connect() as conn:
            message_id = conn.execute(text(f"SELECT message_id FROM {results} WHERE result_id = :id"),
                                      {"id": int(result_id)}).scalar()
            if message_id is None:
                raise ExportError(f"Result {result_id} was not found.")
            rows = conn.execute(text(
                f"SELECT r.result_id, r.screening_status, r.screened_at, "
                f"(l.status = 'SENT' AND l.removed_at IS NULL) AS sent "
                f"FROM {results} r LEFT JOIN {log} l ON l.result_id = r.result_id "
                f"WHERE r.message_id = :mid ORDER BY r.result_id"), {"mid": message_id}).mappings().all()
        status = lambda row: str(row["screening_status"]).upper()
        return {"message_id": message_id,
                "result_ids": [int(r["result_id"]) for r in rows],
                "sent_ids": [int(r["result_id"]) for r in rows if r["sent"]],
                "hit_ids": [int(r["result_id"]) for r in rows if status(r) == "HIT" and not r["sent"]],
                "screened_ids": [int(r["result_id"]) for r in rows if status(r) != "ERROR" and not r["sent"]],
                "latest": max(r["screened_at"] for r in rows)}

    def message_rows(self, result_id: int, config: dict[str, Any] | None = None) -> dict[str, Any]:
        """The rows for the whole message: ONE customer row, every match, every screened field."""
        config = config or self.settings.load()
        group = self.message_group(result_id)
        empty = {"group": group, "detail": None, "reference": None, "customers": [], "watchlist": [], "fields": []}
        if group["sent_ids"]:
            return {**empty, "note": "Message already sent (results " + ", ".join(map(str, group["sent_ids"])) + ")"}
        if not group["hit_ids"]:
            raise ExportError("This message has no possible matches to send.")
        store = self._database()
        details = {rid: store.get_result(rid) for rid in group["screened_ids"]}
        hits = [details[rid] for rid in group["hit_ids"] if details.get(rid)]
        if not hits:
            raise ExportError(f"Result {result_id} was not found.")
        reference = str((hits[0].get("message") or {}).get("message_reference") or "").strip()
        values = config.get("values") or {}
        # SEQ: 1, unless another message with the same reference was already sent today.
        number = cus_num(hits[0].get("message"), values)
        customers, watchlist = build_rows(hits, values, self.next_seq(number) if number else 1)
        fields = build_field_rows([d for d in details.values() if d], values) if config.get("fields_enabled") else []
        return {"group": group, "detail": hits[0], "reference": reference, "cus_num": number, "note": None,
                "customers": customers, "watchlist": watchlist, "fields": fields}

    def rows_for(self, result_id: int, config: dict[str, Any] | None = None):
        rows = self.message_rows(result_id, config)
        return rows["detail"], rows["customers"], rows["watchlist"], rows["fields"]

    def next_seq(self, reference: str, exclude: list[int] | None = None) -> int:
        """1 + the highest SEQ already sent today for this CUS_NUM (older entries: the reference)."""
        store, engine = self._engine()
        log = store._qualified("oracle_export_log")
        with engine.connect() as conn:
            highest = conn.execute(text(
                f"SELECT MAX(COALESCE(seq_last, customers)) FROM {log} WHERE status = 'SENT' "
                f"AND COALESCE(cus_num, message_reference) = :ref AND sent_at >= date_trunc('day', now()) "
                f"AND NOT (result_id = ANY(CAST(:exclude AS bigint[])))"),
                {"ref": reference[:200], "exclude": list(exclude or [])}).scalar()
        return int(highest or 0) + 1

    def send_one(self, result_id: int, config: dict[str, Any] | None = None) -> dict[str, Any]:
        """Send the whole message that ``result_id`` belongs to."""
        with self._busy():             # one at a time, so SEQ numbers never collide
            return self._send_message(result_id, config)

    @contextlib.contextmanager
    def _busy(self):
        """The send lock, but give up instead of waiting forever behind a stuck send."""
        if not self._send_lock.acquire(timeout=SEND_LOCK_WAIT_SECONDS):
            raise ExportError("Another send to Oracle is still running. Try again in a minute.")
        try:
            yield
        finally:
            self._send_lock.release()

    def _send_message(self, result_id: int, config: dict[str, Any] | None = None) -> dict[str, Any]:
        config = config or self.settings.load()
        hit_ids = [int(result_id)]
        reference = number = None
        customers: list[dict[str, Any]] = []
        watchlist: list[dict[str, Any]] = []
        try:
            rows = self.message_rows(result_id, config)
            group = rows["group"]
            if rows["note"]:               # the message is already in Oracle: never insert it twice
                waiting = group["hit_ids"]
                for rid in waiting:
                    self._record(rid, None, True, 0, 0, None, rows["note"][:100])
                return {"result_id": result_id, "result_ids": waiting or group["sent_ids"], "ok": True,
                        "customers": 0, "matches": 0, "after_status": rows["note"]}
            hit_ids, reference, number = group["hit_ids"], rows["reference"], rows["cus_num"]
            customers, watchlist = rows["customers"], rows["watchlist"]
            after_status = self._insert(config, customers, watchlist, rows["fields"])
        except Exception as exc:
            message = str(exc) if isinstance(exc, (ExportError, AfterInsertError)) else _oracle_message(exc)
            logger.warning("oracle_export_failed result_ids=%s error=%s", hit_ids, message)
            for rid in hit_ids:            # never turns a Sent result back to Failed (see _record)
                self._record(rid, reference, False, len(customers), len(watchlist), message, number=number)
            return {"result_id": result_id, "result_ids": hit_ids, "ok": False, "error": message}
        after_status = None if after_status is None else str(after_status)[:100]
        seq_last = max((row["SEQ"] for row in customers), default=None)
        # Every result of the message (clear fields too) is now in Oracle: mark them all Sent.
        for rid in dict.fromkeys(hit_ids + group["screened_ids"]):
            self._record(rid, reference, True, len(customers), len(watchlist), None, after_status, seq_last, number)
        logger.info("oracle_export_sent message_id=%s result_ids=%s customers=%s matches=%s fields=%s",
                    group["message_id"], hit_ids, len(customers), len(watchlist), len(rows["fields"]))
        return {"result_id": result_id, "result_ids": hit_ids, "ok": True, "customers": len(customers),
                "matches": len(watchlist), "after_status": after_status}

    def run_once(self, force: bool = False) -> dict[str, Any]:
        """Send every waiting message (up to one batch). ``force`` runs even when switched off.

        A message is sent once its last screened field is SETTLE_SECONDS old, so all of its
        fields go together.
        """
        config = self.settings.load()
        if not config.get("enabled") and not force:
            return {"sent": 0, "failed": 0, "skipped": "Automatic sending is off."}
        if not self._run_lock.acquire(blocking=False):
            return {"sent": 0, "failed": 0, "skipped": "A send is already running."}
        try:
            sent = failed = 0
            errors: list[str] = []
            done: set[int] = set()
            for result_id in self.pending(config):
                if result_id in done:
                    continue
                try:
                    group = self.message_group(result_id)
                except ExportError:
                    continue
                done.update(group["result_ids"])
                age = (datetime.now(group["latest"].tzinfo) - group["latest"]).total_seconds()
                if age < SETTLE_SECONDS:
                    continue                  # still screening: send on the next round
                outcome = self.send_one(result_id, config)
                if outcome["ok"]:
                    sent += 1
                else:
                    failed += 1
                    errors.append(outcome["error"])
            self.last_run = time.time()
            self.last_error = errors[-1] if errors else None
            self.last_summary = {"sent": sent, "failed": failed}
            return {"sent": sent, "failed": failed, "errors": errors[:5]}
        except Exception as exc:
            self.last_run = time.time()
            self.last_error = str(exc)[:500]
            raise
        finally:
            self._run_lock.release()

    # -- background loop ------------------------------------------------
    @property
    def is_running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if self.is_running:
            return
        self._wake = asyncio.Event()
        self._task = asyncio.create_task(self._loop())

    def stop(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()

    def wake(self) -> None:
        if self._wake is not None:
            self._wake.set()

    # -- send as soon as a message is screened --------------------------
    def send_detected(self, message_id: int) -> dict[str, Any] | None:
        """Send a just-screened message straight away when it has a possible match.

        Runs only while automatic sending is on and for messages on or after ``send_from``.
        A message already in Oracle is never inserted twice (see ``message_rows``).
        """
        config = self.settings.load()
        if not config.get("enabled"):
            return None
        since = config.get("send_from")
        if since and date.today().isoformat() < since:
            return None
        store, engine = self._engine()
        results = store._qualified("screening_results")
        with engine.connect() as conn:
            result_id = conn.execute(text(
                f"SELECT result_id FROM {results} WHERE message_id = :mid AND screening_status = 'HIT' "
                f"ORDER BY result_id DESC LIMIT 1"), {"mid": message_id}).scalar()
        if result_id is None:
            return None
        outcome = self.send_one(int(result_id), config)
        if not outcome.get("ok"):           # the background loop retries it later
            logger.warning("oracle_export_immediate_failed message_id=%s error=%s", message_id, outcome.get("error"))
        return outcome

    def notify_detected(self, message_id: int | None) -> None:
        """Called by screening when a message has a detection: send it now, in the background,
        so a slow or locked Oracle never delays the screening response."""
        if message_id is None or not self.is_running:
            return

        async def run() -> None:
            try:
                await asyncio.to_thread(self.send_detected, int(message_id))
            except Exception as exc:       # database down etc.: the loop picks it up later
                logger.warning("oracle_export_immediate_failed message_id=%s error=%s", message_id, exc)
        task = asyncio.get_running_loop().create_task(run())
        self._immediate.add(task)
        task.add_done_callback(self._immediate.discard)

    async def _loop(self) -> None:
        while True:
            config = self.settings.load()
            if config.get("enabled"):
                try:
                    await asyncio.to_thread(self.run_once)
                except Exception as exc:  # database down etc.: try again next round
                    logger.warning("oracle_export_cycle_failed error=%s", exc)
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=int(config.get("interval_seconds") or 30))
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    def status(self) -> dict[str, Any]:
        config = self.settings.load()
        return {"enabled": bool(config.get("enabled")), "running": self.is_running,
                "driver": driver_available(), "last_run": self.last_run, "last_error": self.last_error,
                "last_summary": self.last_summary, "send_from": config.get("send_from"),
                "interval_seconds": config.get("interval_seconds")}
