"""SQLAlchemy persistence for the existing PostgreSQL SWIFT screening schema.

The SWIFT message/result tables are only reflected and written; they are never
created, altered, or dropped. The two MT screening settings tables
(mt_screening_message_types, mt_screening_fields) are created on first use
with CREATE TABLE IF NOT EXISTS; see sql/mt_screening_settings.sql.
"""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import logging
import re
import threading
import time
from typing import Any
from uuid import uuid4
from xml.etree import ElementTree

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.exc import SQLAlchemyError

from .config import Settings, normalize_postgres_url
from .mt_catalog import field_label, message_catalog
from .mx_parser import MXParseError, looks_like_mx, mx_details, mx_metadata

logger = logging.getLogger("swift_connector.diagnostics")

REQUIRED_COLUMNS = {
    "swift_messages": {"message_id", "message_type", "direction", "raw_message", "message_hash", "message_status"},
    "swift_message_fields": {"field_id", "message_id", "field_tag", "field_option", "field_value", "normalized_value", "field_sequence"},
    "screening_results": {"result_id", "message_id", "screening_reference", "screening_status", "maximum_score", "total_fields", "total_detections", "screening_profile", "screening_details"},
    "screening_detections": {"detection_id", "result_id", "field_id", "field_tag", "original_value", "normalized_value", "matched_entity", "watchlist_id", "watchlist_name", "match_score", "match_type", "matching_evidence"},
    "swift_message_history": {"history_id", "message_id", "event_type", "description", "old_status", "new_status"},
}

CONTAINER_KEYS = {"detection", "detections", "match", "matches", "hit", "hits", "screeningresult", "screeningresults", "watchlistresult", "watchlistresults", "records", "results", "data", "checkblacklistcustomers"}
ENTITY_KEYS = {"matchedentity", "matchedname", "matchedfullname", "entityname", "fullname", "watchlistname", "name", "customername"}
WATCHLIST_ID_KEYS = {"watchlistid", "listid", "recordid", "entityid", "watchlistrecordid"}
SCORE_KEYS = {"score", "matchscore", "similarity", "similarityscore", "confidence", "confidencescore", "matchrate"}
EVIDENCE_KEYS = {"evidence", "matchingevidence", "matchdetails", "matchedfields", "matchingdetails"}
FIELD_TAG_KEYS = {"fieldtag", "tag", "sourcefield", "swiftfield"}
ORIGINAL_VALUE_KEYS = {"originalvalue", "screenedvalue", "queryvalue", "inputvalue", "searchedvalue", "searchedname", "sourcename", "matchedvalue"}


class DatabaseUnavailable(RuntimeError):
    pass


MT_SETTINGS_DDL = [
    """CREATE TABLE IF NOT EXISTS {types} (
        message_type VARCHAR(20) PRIMARY KEY,
        category SMALLINT NOT NULL,
        enabled BOOLEAN NOT NULL DEFAULT TRUE,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS {fields} (
        setting_id BIGSERIAL PRIMARY KEY,
        message_type VARCHAR(20) NOT NULL REFERENCES {types}(message_type) ON DELETE CASCADE,
        field_key VARCHAR(40) NOT NULL,
        field_tag VARCHAR(10) NOT NULL,
        field_part VARCHAR(20) NOT NULL,
        field_label VARCHAR(300),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT uq_mt_screening_fields UNIQUE (message_type, field_key))""",
    """CREATE TABLE IF NOT EXISTS {options} (
        option_key VARCHAR(60) PRIMARY KEY,
        option_value VARCHAR(500) NOT NULL,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now())""",
    "ALTER TABLE {types} ADD COLUMN IF NOT EXISTS minimum_score SMALLINT",
    "ALTER TABLE {types} ADD COLUMN IF NOT EXISTS message_family VARCHAR(2) NOT NULL DEFAULT 'MT'",
]

# Local Country Detection (see sql/migrations/003_local_country_detection.sql).
COUNTRY_TABLES = ("country_detection_settings", "country_detection_aliases", "country_detection_results")
COUNTRY_DDL = [
    """CREATE TABLE IF NOT EXISTS {settings} (
        setting_key VARCHAR(60) PRIMARY KEY,
        setting_value TEXT NOT NULL,
        updated_by VARCHAR(100),
        updated_at TIMESTAMPTZ NOT NULL DEFAULT now())""",
    """CREATE TABLE IF NOT EXISTS {aliases} (
        alias_id BIGSERIAL PRIMARY KEY,
        iso_alpha2 CHAR(2) NOT NULL CHECK (iso_alpha2 ~ '^[A-Z]{{2}}$'),
        alias VARCHAR(150) NOT NULL,
        alias_normalized VARCHAR(150) NOT NULL,
        alias_type VARCHAR(20) NOT NULL DEFAULT 'NAME' CHECK (alias_type IN ('NAME','CITY','DEMONYM','CODE')),
        is_active BOOLEAN NOT NULL DEFAULT TRUE,
        created_by VARCHAR(100),
        created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT uq_country_detection_alias UNIQUE (alias_normalized, iso_alpha2))""",
    """CREATE TABLE IF NOT EXISTS {results} (
        detection_id BIGSERIAL PRIMARY KEY,
        message_id BIGINT,
        message_type VARCHAR(40),
        message_reference VARCHAR(100),
        iso_alpha2 CHAR(2) NOT NULL,
        country_name VARCHAR(150),
        risk_category VARCHAR(50),
        risk_level VARCHAR(20),
        confidence SMALLINT NOT NULL CHECK (confidence BETWEEN 0 AND 100),
        action VARCHAR(10) NOT NULL CHECK (action IN ('HOLD','FLAG','LOG')),
        sources VARCHAR(200),
        evidence JSONB NOT NULL DEFAULT '[]'::jsonb,
        created_at TIMESTAMPTZ NOT NULL DEFAULT now())""",
    "CREATE INDEX IF NOT EXISTS ix_country_detection_results_message ON {results} (message_id)",
    "CREATE INDEX IF NOT EXISTS ix_country_detection_results_created ON {results} (created_at DESC)",
    "CREATE INDEX IF NOT EXISTS ix_country_detection_results_country ON {results} (iso_alpha2, created_at DESC)",
]


def _key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def _xml_value(element):
    children = list(element)
    attributes = {f"@{key}": value for key, value in element.attrib.items()}
    if not children:
        value = (element.text or "").strip()
        return attributes | ({"_text": value} if attributes and value else {}) if attributes else value
    result: dict[str, Any] = dict(attributes)
    for child in children:
        name = child.tag.rsplit("}", 1)[-1]
        value = _xml_value(child)
        if name in result:
            result[name] = result[name] if isinstance(result[name], list) else [result[name]]
            result[name].append(value)
        else:
            result[name] = value
    text_value = (element.text or "").strip()
    if text_value:
        result["_text"] = text_value
    return result


def _decode_structured_string(value: str) -> Any:
    try:
        return json.loads(value)
    except (ValueError, TypeError):
        if value.lstrip().startswith("<"):
            try:
                root = ElementTree.fromstring(value)
                return {root.tag.rsplit("}", 1)[-1]: _xml_value(root)}
            except ElementTree.ParseError:
                return value
        return value


def _json_value(value: Any) -> Any:
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if hasattr(value, "as_tuple") and value.__class__.__name__ == "Decimal":
        return float(value)
    return value


def _risk_country_item(row: Any) -> dict[str, Any]:
    """A risk-list row for the page: the stored columns plus where the data came from."""
    item = {key: _json_safe(value) for key, value in row.items() if key != "metadata"}
    metadata = row.get("metadata") if isinstance(row.get("metadata"), dict) else {}
    sanctions = metadata.get("sanctions") if isinstance(metadata.get("sanctions"), dict) else {}
    item["sanctions_programs"] = sanctions.get("programs") or {}
    item["sanctions_checked_at"] = sanctions.get("checked_at")
    item["list_source"] = metadata.get("sync_source_name")
    item["last_seen"] = metadata.get("last_seen")
    return item


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    return _json_value(value)


def _walk_records(value: Any, depth: int = 0) -> list[dict[str, Any]]:
    if depth > 8 or value is None:
        return []
    if isinstance(value, str):
        value = _decode_structured_string(value)
        if isinstance(value, str):
            return []
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if not isinstance(value, dict):
        return []
    normalized = {_key(k): v for k, v in value.items()}
    # This AML response includes the searched name beside the actual match
    # collection. The echoed name is request metadata, not a detection.
    if "checkblacklistcustomers" in normalized:
        matches = normalized["checkblacklistcustomers"]
        if matches is None or matches is False or matches == "" or matches == [] or matches == {}:
            return []
        extracted = _walk_records(matches, depth + 1)
        return extracted if extracted else ([{"CheckBlackListCustomers": matches}] if isinstance(matches, str) else [])
    looks_like_detection = bool(set(normalized) & (ENTITY_KEYS | WATCHLIST_ID_KEYS | SCORE_KEYS | EVIDENCE_KEYS))
    for key, nested in value.items():
        if _key(key) in CONTAINER_KEYS:
            found = _walk_records(nested, depth + 1)
            if found or isinstance(nested, list):
                return found
    if looks_like_detection:
        return [value]
    for nested in value.values():
        found = _walk_records(nested, depth + 1)
        if found:
            return found
    return []


def extract_detections(response_body: Any) -> list[dict[str, Any]]:
    """Extract candidate records from common AML response envelopes.

    The complete response is also retained in screening_details. This adapter
    only normalizes persistence fields; it does not decide screening matches.
    """
    return _walk_records(response_body)


def classify_result(http_status: int, response_body: Any, detections: list[dict[str, Any]]) -> str:
    if not 200 <= http_status < 300:
        return "ERROR"
    if detections:
        return "HIT"
    response_body = _decode_structured_string(response_body) if isinstance(response_body, str) else response_body
    states: list[str] = []
    application_codes: list[int] = []
    def collect_states(value: Any, depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(value, dict):
            for key, nested in value.items():
                normalized_key = _key(key)
                if normalized_key in {"status", "screeningstatus", "resultstatus", "statusdescription"} and isinstance(nested, (str, int)):
                    states.append(str(nested).strip().upper())
                elif normalized_key in {"statuscode", "responsecode"}:
                    try:
                        application_codes.append(int(nested))
                    except (TypeError, ValueError):
                        pass
                else:
                    collect_states(nested, depth + 1)
        elif isinstance(value, list):
            for nested in value:
                collect_states(nested, depth + 1)
    collect_states(response_body)
    if any(code >= 400 for code in application_codes) or any(state in {"ERROR", "FAILED", "FAILURE"} for state in states):
        return "ERROR"
    if any(state in {"HIT", "MATCH", "MATCHED"} for state in states):
        return "HIT"
    return "CLEAR"


def _get_alias(record: dict[str, Any], aliases: set[str]) -> Any:
    for key, value in record.items():
        if _key(key) in aliases and value is not None and value != "":
            return value
    return None


def _message_metadata(raw_message: str) -> dict[str, Any]:
    if looks_like_mx(raw_message):
        return _mx_message_metadata(raw_message)
    type_match = re.search(r"\{2:([IO])(\d{3})", raw_message, re.I)
    block1 = re.search(r"\{1:[A-Z]\d{2}([A-Z0-9]{8,12})", raw_message, re.I)
    block2 = re.search(r"\{2:[IO]\d{3}([A-Z0-9]{8,12})", raw_message, re.I)
    field20 = re.search(r"(?m)^:20:([^\r\n]+)", raw_message)
    field121 = re.search(r"\{121:([0-9a-fA-F-]{36})\}", raw_message) or re.search(r"(?m)^:121:([^\r\n]+)", raw_message)
    field21 = re.search(r"(?m)^:21:([^\r\n]+)", raw_message)
    value_date, currency, amount = _mt_amount(raw_message)
    return {
        "message_family": "MT",
        "related_reference": field21.group(1).strip()[:64] if field21 else None,
        "value_date": value_date,
        "currency": currency,
        "amount": amount,
        "message_type": f"MT{type_match.group(2)}" if type_match else "MTUNKNOWN",
        "direction": ("INBOUND" if type_match.group(1).upper() == "I" else "OUTBOUND") if type_match else "UNKNOWN",
        "sender_bic": block1.group(1) if block1 else None,
        "receiver_bic": block2.group(1) if block2 else None,
        "message_reference": field20.group(1).strip() if field20 else None,
        "uetr": field121.group(1).strip() if field121 else None,
    }


def _mt_amount(raw_message: str) -> tuple[Any, str | None, Any]:
    """Value date, currency and amount from :32A: (or :32B: / :33B: without a date)."""
    from datetime import date
    from decimal import Decimal, InvalidOperation
    match = re.search(r"(?m)^:32A:(\d{6})([A-Z]{3})([\d,]+)", raw_message)
    value_date = None
    if match:
        yymmdd, currency, raw_amount = match.groups()
        try:
            value_date = date(2000 + int(yymmdd[:2]), int(yymmdd[2:4]), int(yymmdd[4:6]))
        except ValueError:
            value_date = None
    else:
        match = re.search(r"(?m)^:3[23]B:([A-Z]{3})([\d,]+)", raw_message)
        if not match:
            return None, None, None
        currency, raw_amount = match.groups()
    try:
        amount = Decimal(raw_amount.replace(",", ".").rstrip("."))
    except InvalidOperation:
        amount = None
    return value_date, currency, amount


def _mx_message_metadata(raw_message: str) -> dict[str, Any]:
    metadata = mx_metadata(raw_message)
    metadata["message_family"] = "MX"
    metadata["related_reference"] = None
    try:
        details = mx_details(raw_message)
    except MXParseError:
        details = {}
    metadata["mx_details"] = details or None
    metadata["value_date"] = details.get("settlement_date")
    metadata["currency"] = details.get("settlement_currency")
    metadata["amount"] = details.get("settlement_amount")
    return metadata


MX_DETAIL_COLUMNS = (
    "message_definition", "business_area", "business_service", "biz_msg_idr", "msg_id",
    "creation_date_time", "number_of_txs", "from_bic", "to_bic", "instructing_agent",
    "instructed_agent", "end_to_end_id", "uetr", "debtor_name", "debtor_account",
    "debtor_country", "debtor_agent", "creditor_name", "creditor_account", "creditor_country",
    "creditor_agent", "settlement_amount", "settlement_currency", "settlement_date",
)
# Columns added by sql/migrations/001_mx_messages.sql (or already present but optional).
OPTIONAL_COLUMNS = {
    "swift_messages": ("message_family", "related_reference", "value_date", "currency", "amount"),
    "swift_message_fields": ("field_path",),
}


class DatabaseStore:
    def __init__(self, settings: Settings, engine: Engine | None = None):
        self.settings = settings
        self.schema = settings.pg_schema
        self.engine = engine
        self._schema_checked = False
        self._settings_checked = False
        self._country_checked = False
        self._message_type_width = 10
        self._optional_columns: set[str] = set()
        self._has_mx_table = False
        self._optional_checked_at = 0.0
        self._schema_lock = threading.Lock()
        if self.engine is None:
            url = (make_url(normalize_postgres_url(settings.pg_connection_string)).set(drivername="postgresql+psycopg")
                   if settings.pg_connection_string else URL.create(
                       "postgresql+psycopg", username=settings.pg_user,
                       password=settings.pg_password or None, host=settings.pg_host,
                       port=settings.pg_port, database=settings.pg_database))
            self.engine = create_engine(url, pool_pre_ping=True, pool_size=5, max_overflow=5, pool_recycle=1800, hide_parameters=True)

    def close(self) -> None:
        if self.engine is not None:
            self.engine.dispose()

    def connection_status(self) -> dict[str, Any]:
        """Check the configured PostgreSQL connection without exposing its password."""
        url = (make_url(normalize_postgres_url(self.settings.pg_connection_string)).set(drivername="postgresql+psycopg")
               if self.settings.pg_connection_string else URL.create(
                   "postgresql+psycopg", username=self.settings.pg_user,
                   password=self.settings.pg_password or None, host=self.settings.pg_host,
                   port=self.settings.pg_port, database=self.settings.pg_database))
        info = {
            "connection_string": url.render_as_string(hide_password=True),
            "host": self.settings.pg_host, "port": self.settings.pg_port,
            "database": self.settings.pg_database, "user": self.settings.pg_user,
            "schema": self.schema,
        }
        try:
            with self._ready().connect() as conn:
                conn.execute(text("SELECT 1"))
            return {"connected": True, **info}
        except DatabaseUnavailable as exc:
            return {"connected": False, **info, "error": str(exc)}
        except SQLAlchemyError as exc:
            return {"connected": False, **info,
                    "error": f"PostgreSQL connection failed ({type(exc).__name__})."}

    def list_messages(self, limit: int = 50, offset: int = 0) -> dict[str, Any]:
        """Return recent message summaries and latest result metadata."""
        engine = self._ready()
        messages = self._qualified("swift_messages")
        results = self._qualified("screening_results")
        fields = self._qualified("swift_message_fields")
        try:
            with engine.connect() as conn:
                total = conn.execute(text(f"SELECT COUNT(*) FROM {messages}")).scalar_one()
                rows = conn.execute(text(
                    f"SELECT m.message_id,m.message_reference,m.message_type,m.direction,m.message_status,"
                    f"length(m.raw_message) AS raw_message_length,"
                    f"COALESCE(fc.field_count,0) AS field_count,COALESCE(rc.result_count,0) AS result_count,"
                    f"latest.result_id,latest.screening_status,latest.screening_profile,latest.total_detections "
                    f"FROM {messages} m "
                    f"LEFT JOIN (SELECT message_id,COUNT(*) AS field_count FROM {fields} GROUP BY message_id) fc ON fc.message_id=m.message_id "
                    f"LEFT JOIN (SELECT message_id,COUNT(*) AS result_count FROM {results} GROUP BY message_id) rc ON rc.message_id=m.message_id "
                    f"LEFT JOIN LATERAL (SELECT result_id,screening_status,screening_profile,total_detections FROM {results} sr "
                    f"WHERE sr.message_id=m.message_id ORDER BY result_id DESC LIMIT 1) latest ON TRUE "
                    f"ORDER BY m.message_id DESC LIMIT :limit OFFSET :offset"),
                    {"limit": limit, "offset": offset}).mappings().all()
                return {"items": [{key: _json_safe(value) for key, value in row.items()} for row in rows],
                        "total": int(total), "limit": limit, "offset": offset}
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not list stored SWIFT messages ({type(exc).__name__}).") from exc

    def _ready(self) -> Engine:
        if not self._schema_checked:
            with self._schema_lock:
                if not self._schema_checked:
                    try:
                        inspector = inspect(self.engine)
                        for table, required in REQUIRED_COLUMNS.items():
                            if not inspector.has_table(table, schema=self.schema):
                                raise DatabaseUnavailable(f"Required existing table {self.schema}.{table} was not found; no table was created.")
                            available = {column["name"] for column in inspector.get_columns(table, schema=self.schema)}
                            missing = required - available
                            if missing:
                                raise DatabaseUnavailable(f"Existing table {self.schema}.{table} is missing required columns: {', '.join(sorted(missing))}.")
                            if table == "swift_messages":
                                for column in inspector.get_columns(table, schema=self.schema):
                                    length = getattr(column["type"], "length", None)
                                    if column["name"] == "message_type" and length:
                                        self._message_type_width = int(length)
                        self._schema_checked = True
                        self._detect_optional_schema(inspector)
                    except DatabaseUnavailable:
                        raise
                    except SQLAlchemyError as exc:
                        raise DatabaseUnavailable(f"Could not connect to PostgreSQL or inspect its existing schema ({type(exc).__name__}).") from exc
        if time.monotonic() - self._optional_checked_at > 60:
            try:
                self._detect_optional_schema(inspect(self.engine))
            except SQLAlchemyError:
                pass
        return self.engine

    def _detect_optional_schema(self, inspector) -> None:
        """Find the columns/tables from the MX migration; the app works with or without them."""
        found: set[str] = set()
        for table, columns in OPTIONAL_COLUMNS.items():
            available = {column["name"]: column for column in inspector.get_columns(table, schema=self.schema)}
            found.update(f"{table}.{name}" for name in columns if name in available)
            if table == "swift_messages" and "message_type" in available:
                length = getattr(available["message_type"]["type"], "length", None)
                if length:
                    self._message_type_width = int(length)
        self._optional_columns = found
        self._has_mx_table = inspector.has_table("mx_messages", schema=self.schema)
        self._optional_checked_at = time.monotonic()

    def _tag_width(self) -> int:
        """Legacy trigger columns (tag, matched_field_tag) are VARCHAR(10) until migration 001."""
        return 20 if self._has("swift_message_fields", "field_path") else 10

    def _has(self, table: str, column: str) -> bool:
        return f"{table}.{column}" in self._optional_columns

    def _settings_ready(self) -> Engine:
        """Ensure the MT screening settings tables exist (created on first use)."""
        if not self._settings_checked:
            with self._schema_lock:
                if not self._settings_checked:
                    types = self._qualified("mt_screening_message_types")
                    fields = self._qualified("mt_screening_fields")
                    options = self._qualified("mt_screening_options")
                    try:
                        inspector = inspect(self.engine)
                        missing = [name for name in ("mt_screening_message_types", "mt_screening_fields", "mt_screening_options")
                                   if not inspector.has_table(name, schema=self.schema)]
                        if not missing:
                            columns = {column["name"] for column in inspector.get_columns("mt_screening_message_types", schema=self.schema)}
                            missing = [name for name in ("minimum_score", "message_family") if name not in columns]
                        if missing:
                            with self.engine.begin() as conn:
                                for statement in MT_SETTINGS_DDL:
                                    conn.execute(text(statement.format(types=types, fields=fields, options=options)))
                        self._settings_checked = True
                    except SQLAlchemyError as exc:
                        raise DatabaseUnavailable(
                            "Could not prepare the MT screening settings tables in PostgreSQL "
                            f"({type(exc).__name__}). If the database role cannot create tables, run "
                            "sql/mt_screening_settings.sql as a DBA.") from exc
        return self.engine

    def load_mt_settings(self) -> dict[str, Any] | None:
        """Return {"types": {...}} from PostgreSQL, or None when nothing is saved yet."""
        engine = self._settings_ready()
        types_table = self._qualified("mt_screening_message_types")
        fields_table = self._qualified("mt_screening_fields")
        options_table = self._qualified("mt_screening_options")
        try:
            with engine.connect() as conn:
                type_rows = conn.execute(text(f"SELECT message_type,enabled,minimum_score FROM {types_table} ORDER BY message_type")).mappings().all()
                if not type_rows:
                    return None
                field_rows = conn.execute(text(
                    f"SELECT message_type,field_key FROM {fields_table} ORDER BY message_type,setting_id")).mappings().all()
                option_rows = conn.execute(text(
                    f"SELECT option_key,option_value FROM {options_table} WHERE option_key='minimum_score' "
                    "OR option_key LIKE 'detect_bic:%' OR option_key LIKE 'detect_country:%'"
                )).mappings().all()
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not read MT screening settings from PostgreSQL ({type(exc).__name__}).") from exc
        types: dict[str, dict[str, Any]] = {
            row["message_type"]: {"enabled": bool(row["enabled"]), "fields": [],
                                  "minimum_score": int(row["minimum_score"]) if row["minimum_score"] is not None else None}
            for row in type_rows}
        for row in field_rows:
            if row["message_type"] in types:
                types[row["message_type"]]["fields"].append(row["field_key"])
        result: dict[str, Any] = {"types": types}
        for row in option_rows:
            key = str(row["option_key"])
            if key == "minimum_score":
                result["minimum_score"] = int(row["option_value"])
                continue
            setting_name, _, message_type = key.partition(":")
            if setting_name in {"detect_bic", "detect_country"} and message_type in types:
                types[message_type][setting_name] = str(row["option_value"]).lower() in {"1", "true", "yes"}
        return result

    def save_mt_settings(self, config: dict[str, Any]) -> dict[str, Any]:
        """Replace all MT screening settings in one transaction."""
        engine = self._settings_ready()
        types_table = self._qualified("mt_screening_message_types")
        fields_table = self._qualified("mt_screening_fields")
        options_table = self._qualified("mt_screening_options")
        catalog = message_catalog()
        field_count = 0
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    f"INSERT INTO {options_table} (option_key,option_value,updated_at) VALUES ('minimum_score',:value,now()) "
                    "ON CONFLICT (option_key) DO UPDATE SET option_value=EXCLUDED.option_value, updated_at=now()"),
                    {"value": str(int(config.get("minimum_score", 85)))})
                conn.execute(text(
                    f"DELETE FROM {options_table} WHERE option_key LIKE 'detect_bic:%' "
                    "OR option_key LIKE 'detect_country:%'"))
                for message_type, setting in config.get("types", {}).items():
                    for option_name in ("detect_bic", "detect_country"):
                        if setting.get(option_name):
                            conn.execute(text(
                                f"INSERT INTO {options_table} (option_key,option_value,updated_at) "
                                "VALUES (:key,'true',now()) ON CONFLICT (option_key) DO UPDATE "
                                "SET option_value=EXCLUDED.option_value, updated_at=now()"),
                                {"key": f"{option_name}:{message_type}"})
                conn.execute(text(f"DELETE FROM {fields_table}"))
                conn.execute(text(f"DELETE FROM {types_table}"))
                for message_type, setting in config.get("types", {}).items():
                    conn.execute(text(
                        f"INSERT INTO {types_table} (message_type,category,enabled,minimum_score,message_family,updated_at) VALUES (:mt,:category,:enabled,:score,:family,now())"),
                        {"mt": message_type, "category": catalog.get(message_type, {}).get("category", 0),
                         "family": catalog.get(message_type, {}).get("family", "MT"),
                         "enabled": bool(setting.get("enabled", True)), "score": setting.get("minimum_score")})
                    for key in setting.get("fields", []):
                        tag, _, part = key.partition(":")
                        conn.execute(text(
                            f"INSERT INTO {fields_table} (message_type,field_key,field_tag,field_part,field_label,updated_at) "
                            "VALUES (:mt,:key,:tag,:part,:label,now())"),
                            {"mt": message_type, "key": key, "tag": tag[:10], "part": part,
                             "label": field_label(message_type, key)[:300]})
                        field_count += 1
        except SQLAlchemyError as exc:
            logger.exception("database_write_failed step=save_mt_settings error_type=%s", type(exc).__name__)
            raise DatabaseUnavailable(f"Could not save MT screening settings to PostgreSQL ({type(exc).__name__}).") from exc
        return {"message_types": len(config.get("types", {})), "fields": field_count}

    def _fit_message_type(self, message_type: str) -> str:
        """Fit a type into swift_messages.message_type (VARCHAR(10) by default).

        MX variants such as pacs.009COV are stored as their base id (pacs.009);
        run sql/migrations/001_mx_messages.sql to widen the column and keep the full name.
        """
        width = self._message_type_width or 10
        value = str(message_type or "")
        if len(value) <= width:
            return value
        if "." in value:
            return value[:8]
        return value[:width]

    def _qualified(self, table: str) -> str:
        # Schema is environment-configured; only permit a conventional SQL identifier.
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", self.schema):
            raise DatabaseUnavailable("PGSCHEMA must be a valid PostgreSQL schema identifier.")
        return f'"{self.schema}"."{table}"'

    def start_screening(self, raw_message: str, parsed_fields: list[dict[str, Any]], message_type: str) -> dict[str, Any]:
        engine = self._ready()
        digest = hashlib.sha256(raw_message.encode("utf-8")).hexdigest()
        lock_key = int.from_bytes(bytes.fromhex(digest[:16]), byteorder="big", signed=True)
        metadata = _message_metadata(raw_message)
        metadata["message_type"] = self._fit_message_type(message_type or metadata["message_type"])
        messages = self._qualified("swift_messages")
        fields_table = self._qualified("swift_message_fields")
        history = self._qualified("swift_message_history")
        try:
            with engine.begin() as conn:
                # Serializes inserts for identical message hashes without adding
                # a unique constraint or changing the existing table structure.
                conn.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": lock_key})
                row = conn.execute(text(f"SELECT message_id, message_status FROM {messages} WHERE message_hash=:hash ORDER BY message_id LIMIT 1 FOR UPDATE"), {"hash": digest}).mappings().first()
                is_duplicate = row is not None
                if is_duplicate:
                    message_id = row["message_id"]
                    old_status = row["message_status"]
                else:
                    values = {"message_reference": metadata["message_reference"], "message_type": metadata["message_type"],
                              "direction": metadata["direction"], "sender_bic": metadata["sender_bic"],
                              "receiver_bic": metadata["receiver_bic"], "uetr": metadata["uetr"],
                              "raw_message": raw_message, "message_hash": digest, "message_status": "RECEIVED"}
                    for column in OPTIONAL_COLUMNS["swift_messages"]:
                        if self._has("swift_messages", column) and metadata.get(column) is not None:
                            values[column] = metadata[column]
                    names = ",".join(values)
                    params = ",".join(f":{name}" for name in values)
                    message_id = conn.execute(text(
                        f"INSERT INTO {messages} ({names}) VALUES ({params}) RETURNING message_id"), values).scalar_one()
                    details = metadata.get("mx_details")
                    if details and self._has_mx_table:
                        self._insert_mx_details(conn, message_id, details)
                    old_status = "RECEIVED"
                    conn.execute(text(f"INSERT INTO {history} (message_id,event_type,description,old_status,new_status) VALUES (:id,'MESSAGE_RECEIVED','Original SWIFT message stored.',NULL,'RECEIVED')"), {"id": message_id})
                    with_path = self._has("swift_message_fields", "field_path")
                    for sequence, item in enumerate(parsed_fields, 1):
                        tag = str(item["tag"])
                        option = item.get("option")
                        value = str(item.get("original_value", ""))
                        row = {"message_id": message_id, "tag": tag[:self._tag_width()], "option": option, "value": value,
                               "normalized": re.sub(r"\s+", " ", value).strip(), "sequence": sequence}
                        if with_path:
                            row["path"] = (str(item["path"])[:500] if item.get("path") else None)
                        conn.execute(text(
                            f"INSERT INTO {fields_table} (message_id,field_tag,field_option,field_value,normalized_value,field_sequence"
                            f"{',field_path' if with_path else ''}) "
                            f"VALUES (:message_id,:tag,:option,:value,:normalized,:sequence{',:path' if with_path else ''})"), row)
                    family = metadata.get("message_family", "MT")
                    description = (f"Stored {len(parsed_fields)} ISO 20022 element values." if family == "MX"
                                   else f"Stored {len(parsed_fields)} ordered MT fields.")
                    conn.execute(text(f"INSERT INTO {history} (message_id,event_type,description,old_status,new_status) VALUES (:id,'MESSAGE_PARSED',:description,'RECEIVED','RECEIVED')"),
                                 {"id": message_id, "description": description})
                conn.execute(text(f"INSERT INTO {history} (message_id,event_type,description,old_status,new_status) VALUES (:id,'SCREENING_STARTED',:description,:status,:status)"),
                             {"id": message_id, "description": "Screening execution started.", "status": old_status or "RECEIVED"})
            return {"message_id": int(message_id), "message_hash": digest, "duplicate_message": is_duplicate}
        except DatabaseUnavailable:
            raise
        except SQLAlchemyError as exc:
            logger.exception("database_write_failed step=start_screening error_type=%s", type(exc).__name__)
            raise DatabaseUnavailable(f"Could not store the SWIFT message before screening ({type(exc).__name__}).") from exc

    def _insert_mx_details(self, conn, message_id: int, details: dict[str, Any]) -> None:
        table = self._qualified("mx_messages")
        row = {name: details.get(name) for name in MX_DETAIL_COLUMNS}
        row["message_id"] = message_id
        row["transactions"] = json.dumps(_json_safe(details.get("transactions") or []), default=str)
        names = ",".join(["message_id", *MX_DETAIL_COLUMNS, "transactions"])
        params = ",".join([":message_id", *(f":{name}" for name in MX_DETAIL_COLUMNS), "CAST(:transactions AS jsonb)"])
        conn.execute(text(f"INSERT INTO {table} ({names}) VALUES ({params}) ON CONFLICT (message_id) DO NOTHING"), row)

    def finish_screening(self, message_id: int, message_hash: str, response_status: int, response: dict[str, Any],
                         screening_fields: list[dict[str, Any]], parsed_fields: list[dict[str, Any]],
                         error_description: str | None = None,
                         request_body: dict[str, Any] | None = None,
                         screening_profile: str | None = None,
                         duplicate_check: dict[str, Any] | None = None) -> dict[str, Any]:
        engine = self._ready()
        response_body = response.get("body")
        detections = extract_detections(response_body) if response_status else []
        screening_status = "ERROR" if error_description else classify_result(response_status, response_body, detections)
        messages = self._qualified("swift_messages")
        fields_table = self._qualified("swift_message_fields")
        results = self._qualified("screening_results")
        detections_table = self._qualified("screening_detections")
        history = self._qualified("swift_message_history")
        reference = str(uuid4())
        values = [self._numeric_score(_get_alias(record, SCORE_KEYS)) for record in detections]
        scores = [value for value in values if value is not None]
        # For an error before an HTTP response, preserve a useful error summary.
        safe_details = {"http_status": response_status or None, "screening_profile": screening_profile,
                        "request_body": request_body,
                        "response": response or None, "error": error_description}
        # The field(s) screened in this request (tag + value), used by the Oracle export.
        safe_details["screened_fields"] = [
            {"tag": f'{item.get("field_tag") or ""}{item.get("option") or ""}'[:100] or None,
             "value": str(item.get("value") or "")[:4000]}
            for item in (screening_fields or []) if isinstance(item, dict) and item.get("value")]
        if duplicate_check is not None:
            safe_details["duplicate_check"] = duplicate_check
        field_count = len(screening_fields)
        field_index_by_tag: dict[str, dict[str, Any]] = {}
        try:
            with engine.begin() as conn:
                old_status = conn.execute(text(f"SELECT message_status FROM {messages} WHERE message_id=:id FOR UPDATE"), {"id": message_id}).scalar_one()
                path_column = ",field_path" if self._has("swift_message_fields", "field_path") else ""
                stored_fields = conn.execute(text(f"SELECT field_id,field_tag,field_option,field_value,field_sequence{path_column} FROM {fields_table} WHERE message_id=:id ORDER BY field_sequence"), {"id": message_id}).mappings().all()
                for field in stored_fields:
                    field_index_by_tag[f'{field["field_tag"]}{field["field_option"] or ""}'.upper()] = field
                result_id = conn.execute(text(
                    f"INSERT INTO {results} (message_id,screening_reference,screening_status,maximum_score,total_fields,total_detections,screening_profile,screening_details) "
                    "VALUES (:message_id,:reference,:status,:score,:fields,:detections,:profile,CAST(:details AS jsonb)) RETURNING result_id"),
                    {"message_id": message_id, "reference": reference, "status": screening_status,
                     "score": max(scores) if scores else None, "fields": field_count,
                     "detections": len(detections), "profile": screening_profile,
                     "details": json.dumps(_json_safe(safe_details), ensure_ascii=False, default=str)}).scalar_one()
                for index, record in enumerate(detections):
                    tag_value = _get_alias(record, FIELD_TAG_KEYS)
                    tag_key = str(tag_value).upper() if tag_value is not None else ""
                    field = field_index_by_tag.get(tag_key)
                    original = _get_alias(record, ORIGINAL_VALUE_KEYS)
                    if field is None and original is not None:
                        field = next((candidate for candidate in stored_fields if candidate["field_value"] == str(original)), None)
                    if field is None and screening_fields:
                        source = screening_fields[min(index, len(screening_fields) - 1)]
                        source_tag = str(source.get("field_tag", "")).upper()
                        field = field_index_by_tag.get(source_tag)
                        if field is None and source.get("path"):
                            under = [candidate for candidate in stored_fields
                                     if str(candidate.get("field_path") or "").startswith(str(source["path"]))]
                            field = next((candidate for candidate in under if candidate["field_value"] == source.get("value")),
                                         under[0] if under else None)
                        if original is None:
                            original = source.get("value")
                    field_tag = (f'{field["field_tag"]}{field["field_option"] or ""}' if field else (tag_key or "UNMAPPED"))
                    evidence = _get_alias(record, EVIDENCE_KEYS)
                    score = self._numeric_score(_get_alias(record, SCORE_KEYS))
                    entity = _get_alias(record, ENTITY_KEYS)
                    watchlist_id = _get_alias(record, WATCHLIST_ID_KEYS)
                    match_type = _get_alias(record, {"matchtype", "detectiontype", "type"})
                    conn.execute(text(
                        f"INSERT INTO {detections_table} (result_id,field_id,field_tag,original_value,normalized_value,matched_entity,watchlist_id,watchlist_name,match_score,match_type,matching_evidence) "
                        "VALUES (:result_id,:field_id,:field_tag,:original,:normalized,:entity,:watchlist_id,:watchlist_name,:score,:match_type,CAST(:evidence AS jsonb))"),
                        {"result_id": result_id, "field_id": field["field_id"] if field else None,
                         "field_tag": field_tag[:self._tag_width()], "original": str(original) if original is not None else (field["field_value"] if field else None),
                         "normalized": re.sub(r"\s+", " ", str(original if original is not None else field["field_value"] if field else "")).strip() or None,
                         "entity": str(entity)[:500] if entity is not None else None,
                         "watchlist_id": str(watchlist_id)[:100] if watchlist_id is not None else None,
                         "watchlist_name": str(_get_alias(record, {"watchlistname", "listname"}) or "")[:200] or None,
                         "score": score, "match_type": str(match_type)[:30] if match_type is not None else None,
                         "evidence": json.dumps(_json_safe(evidence if evidence is not None else record), ensure_ascii=False, default=str)})
                conn.execute(text(f"UPDATE {messages} SET message_status=:status WHERE message_id=:id"), {"status": screening_status, "id": message_id})
                event = "SCREENING_ERROR" if screening_status == "ERROR" else "SCREENING_COMPLETED"
                description = error_description or f"Screening completed with {screening_status}; {len(detections)} detections."
                conn.execute(text(f"INSERT INTO {history} (message_id,event_type,description,old_status,new_status) VALUES (:id,:event,:description,:old,:new)"),
                             {"id": message_id, "event": event, "description": description[:4000], "old": old_status, "new": screening_status})
            return {"message_id": int(message_id), "result_id": int(result_id), "screening_reference": reference,
                    "screening_status": screening_status, "screening_profile": screening_profile,
                    "total_detections": len(detections)}
        except DatabaseUnavailable:
            raise
        except SQLAlchemyError as exc:
            logger.exception("database_write_failed step=finish_screening message_id=%s error_type=%s", message_id, type(exc).__name__)
            raise DatabaseUnavailable(f"AML screening ran, but its result could not be saved ({type(exc).__name__}).") from exc

    @staticmethod
    def _numeric_score(value: Any) -> float | None:
        try:
            number = float(value)
            return number if number == number and abs(number) != float("inf") else None
        except (TypeError, ValueError, OverflowError):
            return None

    def get_message(self, message_id: int) -> dict[str, Any] | None:
        engine = self._ready()
        m = self._qualified("swift_messages")
        f = self._qualified("swift_message_fields")
        r = self._qualified("screening_results")
        d = self._qualified("screening_detections")
        h = self._qualified("swift_message_history")
        try:
            with engine.connect() as conn:
                message = conn.execute(text(f"SELECT * FROM {m} WHERE message_id=:id"), {"id": message_id}).mappings().first()
                if not message:
                    return None
                fields = conn.execute(text(f"SELECT * FROM {f} WHERE message_id=:id ORDER BY field_sequence"), {"id": message_id}).mappings().all()
                result_rows = conn.execute(text(f"SELECT * FROM {r} WHERE message_id=:id ORDER BY screened_at DESC,result_id DESC"), {"id": message_id}).mappings().all()
                results = []
                for result in result_rows:
                    result_dict = {key: _json_safe(value) for key, value in result.items()}
                    result_dict["detections"] = [{key: _json_safe(value) for key, value in row.items()} for row in conn.execute(
                        text(f"SELECT * FROM {d} WHERE result_id=:id ORDER BY detection_id"), {"id": result["result_id"]}).mappings().all()]
                    results.append(result_dict)
                history_rows = conn.execute(text(f"SELECT * FROM {h} WHERE message_id=:id ORDER BY event_at,history_id"), {"id": message_id}).mappings().all()
                mx_row = None
                if self._has_mx_table:
                    mx_row = conn.execute(text(f"SELECT * FROM {self._qualified('mx_messages')} WHERE message_id=:id"),
                                          {"id": message_id}).mappings().first()
                return {"message": {key: _json_safe(value) for key, value in message.items()},
                        "mx": {key: _json_safe(value) for key, value in mx_row.items()} if mx_row else None,
                        "fields": [{key: _json_safe(value) for key, value in row.items()} for row in fields],
                        "screening_results": results,
                        "history": [{key: _json_safe(value) for key, value in row.items()} for row in history_rows]}
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not retrieve the stored SWIFT screening result ({type(exc).__name__}).") from exc

    def get_result_message(self, message_id: int) -> dict[str, Any] | None:
        """The stored raw message and its identifiers (no fields, results or history)."""
        engine = self._ready()
        messages = self._qualified("swift_messages")
        try:
            with engine.connect() as conn:
                row = conn.execute(text(
                    f"SELECT message_id,message_reference,message_type,sender_bic,receiver_bic,uetr,raw_message "
                    f"FROM {messages} WHERE message_id=:id"), {"id": message_id}).mappings().first()
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not read the stored SWIFT message ({type(exc).__name__}).") from exc
        return dict(row) if row else None

    def record_duplicate_check(self, message_id: int, summary: dict[str, Any]) -> None:
        """Add the duplicate-payment verdict to the message history (audit trail)."""
        engine = self._ready()
        messages = self._qualified("swift_messages")
        history = self._qualified("swift_message_history")
        description = (f"Duplicate check: {summary.get('headline')} ({summary.get('status')}; "
                       f"signals {', '.join(summary.get('match_levels') or []) or 'none'}).")
        try:
            with engine.begin() as conn:
                status = conn.execute(text(f"SELECT message_status FROM {messages} WHERE message_id=:id"),
                                      {"id": message_id}).scalar_one_or_none()
                conn.execute(text(
                    f"INSERT INTO {history} (message_id,event_type,description,old_status,new_status) "
                    "VALUES (:id,:event,:description,:status,:status)"),
                    {"id": message_id, "event": "DUPLICATE_DETECTED" if summary.get("is_duplicate") else "DUPLICATE_CHECK_PASSED",
                     "description": description[:4000], "status": status})
        except SQLAlchemyError as exc:
            logger.warning("database_write_failed step=record_duplicate_check message_id=%s error_type=%s",
                           message_id, type(exc).__name__)

    def record_event(self, message_id: int, event_type: str, description: str) -> None:
        """Add an event to the message history (audit trail); the message status is not changed."""
        engine = self._ready()
        messages = self._qualified("swift_messages")
        history = self._qualified("swift_message_history")
        try:
            with engine.begin() as conn:
                status = conn.execute(text(f"SELECT message_status FROM {messages} WHERE message_id=:id"),
                                      {"id": message_id}).scalar_one_or_none()
                conn.execute(text(
                    f"INSERT INTO {history} (message_id,event_type,description,old_status,new_status) "
                    "VALUES (:id,:event,:description,:status,:status)"),
                    {"id": message_id, "event": event_type[:100], "description": description[:4000], "status": status})
        except SQLAlchemyError as exc:
            logger.warning("database_write_failed step=record_event message_id=%s event=%s error_type=%s",
                           message_id, event_type, type(exc).__name__)

    def search_results(self, query: str = "", status: str = "", limit: int = 25, offset: int = 0,
                       duplicates_only: bool = False, filters: dict[str, Any] | None = None,
                       sort: str | None = None, direction: str | None = None,
                       message_ids: list[int] | None = None) -> dict[str, Any]:
        """Search stored screening results by case/reference/UETR/IDs or any text in the stored request/response."""
        engine = self._ready()
        m = self._qualified("swift_messages")
        r = self._qualified("screening_results")
        query = (query or "").strip()
        status = (status or "").strip().upper()
        where = ["(:q = '' OR m.message_reference ILIKE :like OR m.uetr ILIKE :like OR r.screening_reference ILIKE :like "
                 "OR CAST(r.result_id AS TEXT) = :q OR CAST(r.message_id AS TEXT) = :q OR (r.screening_details->'request_body'->>'name') ILIKE :like)"]
        params: dict[str, Any] = {"q": query, "like": f"%{query}%", "limit": limit, "offset": offset}
        from .case_filters import order_by
        if message_ids is not None:       # "waiting for action": only these messages
            if message_ids:
                where.append("r.message_id = ANY(:message_ids)")
                params["message_ids"] = [int(i) for i in message_ids]
            else:
                where.append("FALSE")
        if filters:                       # already cleaned by case_filters.clean_filters
            from .case_filters import FilterError, OPTIONAL_COLUMNS, sql_conditions
            filters = self._format_fallback(filters, where)
            for key in filters:
                column = OPTIONAL_COLUMNS.get(key)
                if column and not self._has("swift_messages", column):
                    raise FilterError(f"This database has no {column} column yet, so this filter cannot be used. "
                                      "Run the database update (sql/migrations) first.")
            conditions, filter_params = sql_conditions(filters, self._qualified("screening_detections"))
            where.extend(conditions)
            params.update(filter_params)
        base_where = " AND ".join(where)
        duplicate_flag = "COALESCE(r.screening_details->'duplicate_check'->>'is_duplicate','false') = 'true'"
        status_where = (base_where + (" AND r.screening_status = :status" if status else "")
                        + (f" AND {duplicate_flag}" if duplicates_only else ""))
        if status:
            params["status"] = status
        try:
            with engine.connect() as conn:
                totals = {row["screening_status"]: int(row["count"]) for row in conn.execute(text(
                    f"SELECT r.screening_status, COUNT(*) AS count FROM {r} r JOIN {m} m ON m.message_id=r.message_id "
                    f"WHERE {base_where} GROUP BY r.screening_status"), params).mappings().all()}
                duplicate_total = conn.execute(text(
                    f"SELECT COUNT(*) FROM {r} r JOIN {m} m ON m.message_id=r.message_id "
                    f"WHERE {base_where} AND {duplicate_flag}"), params).scalar_one()
                total = conn.execute(text(f"SELECT COUNT(*) FROM {r} r JOIN {m} m ON m.message_id=r.message_id WHERE {status_where}"), params).scalar_one()
                rows = conn.execute(text(
                    f"SELECT r.result_id,r.message_id,r.screening_reference,r.screening_status,r.maximum_score,r.total_fields,"
                    f"r.total_detections,r.screening_profile,r.screened_at,m.message_type,m.message_reference,m.sender_bic,"
                    f"m.receiver_bic,m.uetr,m.direction,m.message_status,"
                    f"r.screening_details->'request_body'->>'name' AS screened_value,"
                    f"r.screening_details->'request_body'->>'minimumNameScore' AS minimum_score,"
                    f"r.screening_details->>'http_status' AS http_status,"
                    f"r.screening_details->'duplicate_check' AS duplicate_check, "
                    f"(SELECT h.event_type FROM {self._qualified('swift_message_history')} h WHERE h.message_id = m.message_id "
                    f"AND h.event_type IN ('BANKBI_RELEASED','BANKBI_BLOCKED','MANUAL_RELEASED','MANUAL_BLOCKED') "
                    f"ORDER BY h.event_at DESC, h.history_id DESC LIMIT 1) AS decision_event "
                    f"FROM {r} r JOIN {m} m ON m.message_id=r.message_id WHERE {status_where} "
                    f"ORDER BY {order_by(sort, direction)} LIMIT :limit OFFSET :offset"), params).mappings().all()
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not search stored screening results ({type(exc).__name__}).") from exc
        return {"items": [{key: _json_safe(value) for key, value in row.items()} for row in rows],
                "total": int(total), "totals": totals, "duplicate_total": int(duplicate_total),
                "limit": limit, "offset": offset}

    def _format_fallback(self, filters: dict[str, Any], where: list[str]) -> dict[str, Any]:
        """Format MT / MX without the message_family column: MX types have a dot (pacs.008), MT types do not."""
        if "message_family" not in filters or self._has("swift_messages", "message_family"):
            return filters
        rest = {key: value for key, value in filters.items() if key != "message_family"}
        where.append("m.message_type LIKE '%.%'" if filters["message_family"] == "MX" else "m.message_type NOT LIKE '%.%'")
        return rest

    def search_cases(self, query: str = "", status: str = "", limit: int = 25, offset: int = 0,
                     duplicates_only: bool = False, filters: dict[str, Any] | None = None,
                     sort: str | None = None, direction: str | None = None,
                     message_ids: list[int] | None = None) -> dict[str, Any]:
        """One row per case (payment message): the filters choose which cases have a matching
        screening result; each row then sums up all of that message's results."""
        from .case_filters import FilterError, OPTIONAL_COLUMNS, case_order_by, sql_conditions
        engine = self._ready()
        m = self._qualified("swift_messages")
        r = self._qualified("screening_results")
        hist = self._qualified("swift_message_history")
        query = (query or "").strip()
        status = (status or "").strip().upper()
        where = ["(:q = '' OR m.message_reference ILIKE :like OR m.uetr ILIKE :like OR r.screening_reference ILIKE :like "
                 "OR CAST(r.result_id AS TEXT) = :q OR CAST(r.message_id AS TEXT) = :q OR (r.screening_details->'request_body'->>'name') ILIKE :like)"]
        params: dict[str, Any] = {"q": query, "like": f"%{query}%", "limit": limit, "offset": offset}
        if message_ids is not None:
            if message_ids:
                where.append("r.message_id = ANY(:message_ids)")
                params["message_ids"] = [int(i) for i in message_ids]
            else:
                where.append("FALSE")
        if filters:
            filters = self._format_fallback(filters, where)
            for key in filters:
                column = OPTIONAL_COLUMNS.get(key)
                if column and not self._has("swift_messages", column):
                    raise FilterError(f"This database has no {column} column yet, so this filter cannot be used. "
                                      "Run the database update (sql/migrations) first.")
            conditions, filter_params = sql_conditions(filters, self._qualified("screening_detections"))
            where.extend(conditions)
            params.update(filter_params)
        optional = [c for c in ("message_family", "currency", "amount", "value_date") if self._has("swift_messages", c)]
        extra_columns = "".join(f", m.{c}" for c in optional)
        cases = (f"WITH hits AS (SELECT DISTINCT r.message_id FROM {r} r JOIN {m} m ON m.message_id = r.message_id "
                 f"WHERE {' AND '.join(where)}), "
                 f"cases AS (SELECT m.message_id, agg.* FROM {m} m JOIN hits ON hits.message_id = m.message_id "
                 f"JOIN LATERAL (SELECT count(*) AS values_screened, COALESCE(sum(total_detections), 0) AS alerts, "
                 f"max(maximum_score) AS max_score, max(screened_at) AS last_screened, "
                 f"bool_or(screening_status = 'HIT') AS any_hit, bool_or(screening_status = 'ERROR') AS any_error, "
                 f"bool_or(COALESCE(screening_details->'duplicate_check'->>'is_duplicate','false') = 'true') AS any_dup "
                 f"FROM {r} WHERE message_id = m.message_id) agg ON TRUE)")
        state = "CASE WHEN c.any_hit THEN 'HIT' WHEN c.any_error THEN 'ERROR' ELSE 'CLEAR' END"
        status_clause = {"HIT": "c.any_hit", "ERROR": "c.any_error AND NOT c.any_hit",
                         "CLEAR": "NOT c.any_hit AND NOT c.any_error"}.get(status, "TRUE")
        dup_clause = "c.any_dup" if duplicates_only else "TRUE"
        try:
            with engine.connect() as conn:
                totals = {row["state"]: int(row["count"]) for row in conn.execute(text(
                    f"{cases} SELECT {state} AS state, count(*) AS count FROM cases c GROUP BY 1"), params).mappings().all()}
                duplicate_total = conn.execute(text(f"{cases} SELECT count(*) FROM cases c WHERE c.any_dup"), params).scalar_one()
                total = conn.execute(text(f"{cases} SELECT count(*) FROM cases c WHERE {status_clause} AND {dup_clause}"),
                                     params).scalar_one()
                order = case_order_by(sort, direction).replace("agg.", "c.")
                rows = conn.execute(text(
                    f"{cases} SELECT m.message_id, m.message_reference, m.message_type, m.direction, m.sender_bic, "
                    f"m.receiver_bic, m.uetr, m.message_status{extra_columns}, c.values_screened, c.alerts, c.max_score, "
                    f"c.last_screened, c.any_dup, {state} AS screening_status, "
                    f"(SELECT h.event_type FROM {hist} h WHERE h.message_id = m.message_id "
                    f"AND h.event_type IN ('BANKBI_RELEASED','BANKBI_BLOCKED','MANUAL_RELEASED','MANUAL_BLOCKED') "
                    f"ORDER BY h.event_at DESC, h.history_id DESC LIMIT 1) AS decision_event "
                    f"FROM cases c JOIN {m} m ON m.message_id = c.message_id WHERE {status_clause} AND {dup_clause} "
                    f"ORDER BY {order} LIMIT :limit OFFSET :offset"), params).mappings().all()
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not search the stored cases ({type(exc).__name__}).") from exc
        return {"items": [{key: _json_safe(value) for key, value in row.items()} for row in rows],
                "total": int(total), "totals": totals, "duplicate_total": int(duplicate_total),
                "limit": limit, "offset": offset}

    def get_result(self, result_id: int) -> dict[str, Any] | None:
        """Return one screening result with its detections, message summary and message history."""
        engine = self._ready()
        m = self._qualified("swift_messages")
        r = self._qualified("screening_results")
        d = self._qualified("screening_detections")
        h = self._qualified("swift_message_history")
        try:
            with engine.connect() as conn:
                result = conn.execute(text(f"SELECT * FROM {r} WHERE result_id=:id"), {"id": result_id}).mappings().first()
                if not result:
                    return None
                message = conn.execute(text(
                    f"SELECT message_id,message_reference,message_type,direction,sender_bic,receiver_bic,uetr,message_status,raw_message "
                    f"FROM {m} WHERE message_id=:id"), {"id": result["message_id"]}).mappings().first()
                detections = conn.execute(text(f"SELECT * FROM {d} WHERE result_id=:id ORDER BY match_score DESC NULLS LAST,detection_id"),
                                          {"id": result_id}).mappings().all()
                history = conn.execute(text(f"SELECT * FROM {h} WHERE message_id=:id ORDER BY event_at,history_id"),
                                       {"id": result["message_id"]}).mappings().all()
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not retrieve the stored screening result ({type(exc).__name__}).") from exc
        safe = lambda row: {key: _json_safe(value) for key, value in row.items()}
        return {"result": safe(result), "message": safe(message) if message else None,
                "detections": [safe(row) for row in detections], "history": [safe(row) for row in history]}

    def finish_batch(self, message_id: int, status: str, request_count: int) -> None:
        engine = self._ready()
        messages = self._qualified("swift_messages")
        history = self._qualified("swift_message_history")
        try:
            with engine.begin() as conn:
                old_status = conn.execute(text(f"SELECT message_status FROM {messages} WHERE message_id=:id FOR UPDATE"), {"id": message_id}).scalar_one()
                conn.execute(text(f"UPDATE {messages} SET message_status=:status WHERE message_id=:id"), {"status": status, "id": message_id})
                conn.execute(text(f"INSERT INTO {history} (message_id,event_type,description,old_status,new_status) VALUES (:id,'SCREENING_BATCH_COMPLETED',:description,:old,:new)"),
                             {"id": message_id, "description": f"Completed {request_count} field-specific AML request(s); overall status {status}.",
                              "old": old_status, "new": status})
        except SQLAlchemyError as exc:
            logger.exception("database_write_failed step=finish_batch message_id=%s error_type=%s", message_id, type(exc).__name__)
            raise DatabaseUnavailable(f"Screening completed, but the overall message status could not be saved ({type(exc).__name__}).") from exc

    def add_risk_country(self, data: dict[str, Any]) -> dict[str, Any]:
        """Insert a new country into the risk_countries reference table.

        Returns the newly inserted row's country_id on success.
        Raises DatabaseUnavailable when the table is missing or the insert fails.
        """
        try:
            inspector = inspect(self.engine)
            if not inspector.has_table("risk_countries", schema=self.schema):
                raise DatabaseUnavailable(
                    "risk_countries table not found — run the swift_screening_db deployment script first.")
        except DatabaseUnavailable:
            raise
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not inspect the database schema ({type(exc).__name__}).") from exc

        # Sanitize and guard field lengths against PostgreSQL column constraints
        country_name = str(data.get("country_name") or "").strip()[:150]
        risk_category = str(data.get("risk_category") or "").strip()[:50]

        # ISO Alpha-2 (CHAR(2) NOT NULL)
        a2 = re.sub(r"[^A-Za-z]", "", str(data.get("iso_alpha2") or "").strip().upper())
        if len(a2) < 2:
            letters = re.sub(r"[^A-Za-z]", "", country_name).upper()
            a2 = (a2 + letters + "XX")[:2]
        iso_alpha2 = a2[:2]

        # ISO Alpha-3 (CHAR(3) NOT NULL)
        a3 = re.sub(r"[^A-Za-z]", "", str(data.get("iso_alpha3") or "").strip().upper())
        if len(a3) < 3:
            letters = re.sub(r"[^A-Za-z]", "", country_name).upper()
            a3 = (a3 + letters + "XXX")[:3]
        iso_alpha3 = a3[:3]

        # Numeric code (CHAR(3) nullable)
        raw_num = str(data.get("country_code_numeric") or "").strip().lstrip("+")
        digits = re.sub(r"[^\d]", "", raw_num)
        country_code_numeric = digits[:3] if digits else (raw_num[:3] if raw_num else None)

        # Risk Level (VARCHAR(20) NOT NULL)
        risk_level = str(data.get("risk_level") or "").strip().upper()
        if not risk_level:
            risk_level = "CRITICAL" if "black" in risk_category.lower() else "HIGH"
        risk_level = risk_level[:20]

        fatf_status = (str(data["fatf_status"]).strip()[:150]) if data.get("fatf_status") else None
        action_required = (str(data["action_required"]).strip()[:255]) if data.get("action_required") else None
        sanctions_regime = (str(data["sanctions_regime"]).strip()[:255]) if data.get("sanctions_regime") else None
        source_url = (str(data["source_url"]).strip()[:2048]) if data.get("source_url") else None

        table = self._qualified("risk_countries")
        try:
            with self.engine.begin() as conn:
                row = conn.execute(text(
                    f"INSERT INTO {table} "
                    "(country_name, risk_category, iso_alpha2, iso_alpha3, country_code_numeric, "
                    "risk_level, fatf_status, action_required, sanctions_regime, source_url, is_active) "
                    "VALUES (:country_name, :risk_category, :iso_alpha2, :iso_alpha3, :country_code_numeric, "
                    ":risk_level, :fatf_status, :action_required, :sanctions_regime, :source_url, TRUE) "
                    "RETURNING country_id"),
                    {
                        "country_name":        country_name,
                        "risk_category":       risk_category,
                        "iso_alpha2":          iso_alpha2,
                        "iso_alpha3":          iso_alpha3,
                        "country_code_numeric": country_code_numeric,
                        "risk_level":          risk_level,
                        "fatf_status":         fatf_status,
                        "action_required":     action_required,
                        "sanctions_regime":    sanctions_regime,
                        "source_url":          source_url,
                    }).scalar_one()
            return {"country_id": int(row), "added": True}
        except SQLAlchemyError as exc:
            logger.exception("database_write_failed step=add_risk_country error_type=%s", type(exc).__name__)
            # Extract clean, friendly error message for user
            orig = getattr(exc, "orig", None)
            diag = getattr(orig, "diag", None)
            detail = diag.message_primary if (diag and diag.message_primary) else (str(orig) if orig else str(exc))
            err_str = str(detail)
            if "risk_countries_iso_alpha2_key" in err_str:
                detail = f"A country with ISO Alpha-2 code '{iso_alpha2}' is already registered."
            elif "risk_countries_iso_alpha3_key" in err_str:
                detail = f"A country with ISO Alpha-3 code '{iso_alpha3}' is already registered."
            raise DatabaseUnavailable(f"Could not add risk country: {detail}") from exc

    def report_activity(self, date_from: date, date_to: date, top: int = 10) -> dict[str, Any]:
        """Aggregates of screening results between two dates (inclusive) for the reports page."""
        engine = self._ready()
        m = self._qualified("swift_messages")
        r = self._qualified("screening_results")
        d = self._qualified("screening_detections")
        period = "r.screened_at >= CAST(:date_from AS date) AND r.screened_at < CAST(:date_to AS date) + 1"
        params = {"date_from": date_from.isoformat(), "date_to": date_to.isoformat(), "top": top}
        dup = "COALESCE(r.screening_details->'duplicate_check'->>'is_duplicate','false') = 'true'"

        def rows(conn, sql: str) -> list[dict[str, Any]]:
            return [{key: _json_safe(value) for key, value in row.items()}
                    for row in conn.execute(text(sql), params).mappings().all()]

        try:
            with engine.connect() as conn:
                totals = rows(conn, f"SELECT r.screening_status AS status, COUNT(*) AS results, "
                                    f"COUNT(DISTINCT r.message_id) AS messages FROM {r} r WHERE {period} "
                                    f"GROUP BY r.screening_status ORDER BY 1")
                messages = conn.execute(text(f"SELECT COUNT(DISTINCT r.message_id) FROM {r} r WHERE {period}"),
                                        params).scalar_one()
                by_type = rows(conn, f"SELECT m.message_type, COUNT(DISTINCT r.message_id) AS messages, COUNT(*) AS results, "
                                     f"COUNT(*) FILTER (WHERE r.screening_status='HIT') AS hits, "
                                     f"COUNT(*) FILTER (WHERE r.screening_status='ERROR') AS errors, "
                                     f"MAX(r.maximum_score) AS top_score "
                                     f"FROM {r} r JOIN {m} m ON m.message_id=r.message_id WHERE {period} "
                                     f"GROUP BY m.message_type ORDER BY messages DESC, m.message_type")
                by_day = rows(conn, f"SELECT CAST(date_trunc('day', r.screened_at) AS date) AS day, COUNT(*) AS results, "
                                    f"COUNT(*) FILTER (WHERE r.screening_status='HIT') AS hits, "
                                    f"COUNT(*) FILTER (WHERE r.screening_status='CLEAR') AS clear, "
                                    f"COUNT(*) FILTER (WHERE r.screening_status='ERROR') AS errors "
                                    f"FROM {r} r WHERE {period} GROUP BY 1 ORDER BY 1")
                entities = rows(conn, f"SELECT d.matched_entity, COALESCE(d.watchlist_name,'') AS watchlist, "
                                      f"COUNT(*) AS detections, MAX(d.match_score) AS top_score "
                                      f"FROM {d} d JOIN {r} r ON r.result_id=d.result_id "
                                      f"WHERE {period} AND d.matched_entity IS NOT NULL "
                                      f"GROUP BY 1,2 ORDER BY detections DESC, top_score DESC NULLS LAST LIMIT :top")
                errors = rows(conn, f"SELECT COALESCE(r.screening_details->>'error', 'HTTP ' || "
                                    f"COALESCE(r.screening_details->>'http_status','?')) AS reason, COUNT(*) AS results "
                                    f"FROM {r} r WHERE {period} AND r.screening_status='ERROR' "
                                    f"GROUP BY 1 ORDER BY results DESC LIMIT :top")
                duplicates = rows(conn, f"SELECT DISTINCT ON (r.message_id) r.message_id, r.result_id, r.screened_at, "
                                        f"m.message_type, m.message_reference, m.sender_bic, m.receiver_bic, m.uetr, "
                                        f"r.screening_status, r.screening_details->'duplicate_check' AS duplicate_check "
                                        f"FROM {r} r JOIN {m} m ON m.message_id=r.message_id "
                                        f"WHERE {period} AND {dup} ORDER BY r.message_id, r.result_id DESC")
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not build the screening report ({type(exc).__name__}).") from exc
        return {"totals": totals, "messages": int(messages or 0), "by_type": by_type, "by_day": by_day,
                "top_entities": entities, "errors": errors,
                "duplicates": sorted(duplicates, key=lambda item: item["screened_at"] or "", reverse=True)}

    def activity_by_hour(self, since: datetime, until: datetime) -> list[dict[str, Any]]:
        """Screened messages per hour and result (CLEAR / HIT / ERROR) between two instants.

        Grouped by hour in the database, so even a year is at most ~8,800 rows; the
        caller folds hours into days in the server's local time.
        """
        engine = self._ready()
        m = self._qualified("swift_messages")
        sql = (f"SELECT EXTRACT(EPOCH FROM date_trunc('hour', COALESCE(received_at, created_at))) AS hour, "
               f"UPPER(COALESCE(message_status, current_status, 'RECEIVED')) AS status, COUNT(*) AS messages "
               f"FROM {m} WHERE COALESCE(received_at, created_at) >= :since AND COALESCE(received_at, created_at) < :until "
               f"GROUP BY 1, 2 ORDER BY 1")
        try:
            with engine.connect() as conn:
                return [{"hour": float(row["hour"]), "status": row["status"], "messages": int(row["messages"])}
                        for row in conn.execute(text(sql), {"since": since, "until": until}).mappings().all()]
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not read message activity ({type(exc).__name__}).") from exc

    def list_risk_countries(self, category: str = "", query: str = "") -> dict[str, Any]:
        """Return FATF risk countries from the risk_countries reference table.

        Returns an empty list (not an error) when the table does not exist so the
        app starts cleanly before the deployment script has been run.
        """
        try:
            inspector = inspect(self.engine)
            if not inspector.has_table("risk_countries", schema=self.schema):
                return {"items": [], "total": 0, "totals": {},
                        "error": "risk_countries table not found — run the swift_screening_db deployment script first."}
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not inspect the database schema ({type(exc).__name__}).") from exc

        table = self._qualified("risk_countries")
        conditions: list[str] = ["is_active = TRUE"]
        params: dict[str, Any] = {}
        if category:
            conditions.append("risk_category = :category")
            params["category"] = category
        if query:
            conditions.append(
                "(country_name ILIKE :like OR iso_alpha2 ILIKE :like "
                "OR iso_alpha3 ILIKE :like OR sanctions_regime ILIKE :like "
                "OR fatf_status ILIKE :like)")
            params["like"] = f"%{query}%"
        where = " AND ".join(conditions)
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(text(
                    f"SELECT country_id, country_name, country_code_numeric, iso_alpha2, iso_alpha3, "
                    f"risk_category, risk_level, fatf_status, action_required, sanctions_regime, "
                    f"source_url, updated_at, metadata "
                    f"FROM {table} WHERE {where} ORDER BY risk_category, country_name"),
                    params).mappings().all()
                totals_rows = conn.execute(text(
                    f"SELECT risk_category, COUNT(*) AS count FROM {table} "
                    f"WHERE is_active = TRUE GROUP BY risk_category")).mappings().all()
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not load risk countries ({type(exc).__name__}).") from exc
        return {
            "items": [_risk_country_item(row) for row in rows],
            "total": len(rows),
            "totals": {row["risk_category"]: int(row["count"]) for row in totals_rows},
        }

    def delete_risk_country(self, country_id: int) -> dict[str, Any] | None:
        """Delete one country from the risk list. Returns the deleted row, or None if not found."""
        table = self._qualified("risk_countries")
        try:
            with self.engine.begin() as conn:
                row = conn.execute(text(
                    f"DELETE FROM {table} WHERE country_id = :id "
                    f"RETURNING country_id, country_name, iso_alpha2, risk_category, metadata"),
                    {"id": int(country_id)}).mappings().first()
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not delete the country ({type(exc).__name__}).") from exc
        if row is None:
            return None
        metadata = row["metadata"] if isinstance(row["metadata"], dict) else {}
        return {"country_id": row["country_id"], "country_name": row["country_name"],
                "iso_alpha2": str(row["iso_alpha2"] or "").strip(), "risk_category": row["risk_category"],
                "list_source": metadata.get("sync_source_name")}

    def list_bic_directory(self, query: str = "", country: str = "", branch_type: str = "", limit: int = 50, offset: int = 0) -> dict[str, Any]:
        """Return paginated BIC Directory records with filtering and KPI counts."""
        try:
            inspector = inspect(self.engine)
            if not inspector.has_table("swift_bic_directory", schema=self.schema):
                return {"items": [], "total": 0, "kpis": {"total": 0, "countries": 0, "head_offices": 0, "branches": 0},
                        "error": "swift_bic_directory table not found."}
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not inspect the database schema ({type(exc).__name__}).") from exc

        table = self._qualified("swift_bic_directory")
        conditions: list[str] = []
        params: dict[str, Any] = {"limit": limit, "offset": offset}

        if query:
            q = query.strip()
            if re.fullmatch(r"[A-Za-z]{6}[A-Za-z0-9]{2}(?:[A-Za-z0-9]{3})?", q):
                # A BIC: a prefix lookup on the indexed code instead of scanning every text column.
                conditions.append("full_bic LIKE :prefix")
                params["prefix"] = q.upper() + "%"
            else:
                conditions.append(
                    "(full_bic ILIKE :like "
                    "OR institution_name ILIKE :like OR city ILIKE :like "
                    "OR country_name ILIKE :like OR location ILIKE :like)"
                )
                params["like"] = f"%{q}%"

        if country:
            c = country.strip()
            if len(c) == 2 and c.isalpha():
                conditions.append("iso_country = :iso")
                params["iso"] = c.upper()
            else:
                conditions.append("country_name ILIKE :country")
                params["country"] = f"%{c}%"

        if branch_type == "head":
            conditions.append("branch_code = 'XXX'")
        elif branch_type == "branch":
            conditions.append("branch_code != 'XXX'")

        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""

        try:
            with self.engine.connect() as conn:
                # Total matching current filters
                total_query = text(f"SELECT COUNT(1) FROM {table} {where}")
                total = conn.execute(total_query, params).scalar_one()

                # Paginated items
                items_query = text(f"""
                    SELECT bic_id, bic8, branch_code, full_bic, iso_country,
                           institution_name, branch_info, city, country_name,
                           physical_address, location, pob_number, pob_location,
                           subtype, services, extra_info
                    FROM {table}
                    {where}
                    ORDER BY country_name ASC, institution_name ASC, full_bic ASC
                    LIMIT :limit OFFSET :offset
                """)
                rows = conn.execute(items_query, params).mappings().all()

                # Global KPIs and the country list: recounted only when the BIC file changes.
                version = conn.execute(text(f"SELECT count(*), max(created_at) FROM {table}")).one()
                cached = getattr(self, "_bic_summary", None)
                if cached and cached[0] == tuple(version):
                    kpis, countries, top_countries = cached[1]
                    return {"items": [{key: _json_safe(value) for key, value in row.items()} for row in rows],
                            "total": int(total), "limit": limit, "offset": offset, "kpis": kpis,
                            "top_countries": top_countries, "countries": countries}
                kpi_row = conn.execute(text(f"""
                    SELECT COUNT(1) as total,
                           COUNT(DISTINCT country_name) as countries,
                           COUNT(1) FILTER (WHERE branch_code = 'XXX') as head_offices,
                           COUNT(1) FILTER (WHERE branch_code != 'XXX') as branches
                    FROM {table}
                """)).mappings().first()

                kpis = {
                    "total": int(kpi_row["total"] if kpi_row else 0),
                    "countries": int(kpi_row["countries"] if kpi_row else 0),
                    "head_offices": int(kpi_row["head_offices"] if kpi_row else 0),
                    "branches": int(kpi_row["branches"] if kpi_row else 0)
                }

                # Top countries list for dropdown filter
                # Every country in the BIC file (for the country filter), by name, with its code and size.
                countries = [
                    {"iso": row["iso_country"], "name": row["name"], "count": int(row["cnt"])}
                    for row in conn.execute(text(f"""
                        SELECT iso_country, max(country_name) AS name, COUNT(1) AS cnt
                        FROM {table}
                        WHERE coalesce(iso_country, '') <> ''
                        GROUP BY iso_country
                        ORDER BY max(country_name), iso_country
                    """)).mappings().all()
                ]
                top_countries = [item["name"] for item in sorted(countries, key=lambda item: -item["count"])[:35]]
                self._bic_summary = (tuple(version), (kpis, countries, top_countries))

        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not load BIC directory records ({type(exc).__name__}).") from exc

        return {
            "items": [{k: _json_safe(v) for k, v in row.items()} for row in rows],
            "total": int(total),
            "limit": limit,
            "offset": offset,
            "kpis": kpis,
            "top_countries": top_countries,
            "countries": countries
        }

    def get_bic_detail(self, bic_id: int) -> dict[str, Any] | None:
        table = self._qualified("swift_bic_directory")
        try:
            with self.engine.connect() as conn:
                row = conn.execute(text(f"SELECT * FROM {table} WHERE bic_id = :id"), {"id": bic_id}).mappings().first()
                if not row:
                    return None
                return {k: _json_safe(v) for k, v in row.items()}
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not load BIC details ({type(exc).__name__}).") from exc

    def lookup_bic(self, bic: str) -> dict[str, Any] | None:
        """Resolve an 8 or 11 character message BIC from the loaded SWIFT directory."""
        normalized = re.sub(r"[^A-Z0-9]", "", (bic or "").upper())
        if len(normalized) not in (8, 11):
            return None
        try:
            if not getattr(self, "_bic_table_seen", False):
                if not inspect(self.engine).has_table("swift_bic_directory", schema=self.schema):
                    return None
                self._bic_table_seen = True             # checked once; the table is not dropped at runtime
            table = self._qualified("swift_bic_directory")
            with self.engine.connect() as conn:
                # Codes are stored in upper case by the importer, so the plain indexes (full_bic, bic8) are used.
                row = conn.execute(text(f"""
                    SELECT bic_id, full_bic, bic8, branch_code, iso_country,
                           institution_name, city, country_name
                    FROM {table}
                    WHERE full_bic = :bic
                       OR (:bic_length = 8 AND bic8 = :bic)
                       OR (:bic_length = 11 AND bic8 = :bic8)
                    ORDER BY CASE WHEN upper(full_bic) = :bic THEN 0
                                  WHEN branch_code = 'XXX' THEN 1 ELSE 2 END,
                             full_bic
                    LIMIT 1
                """), {"bic": normalized, "bic8": normalized[:8],
                       "bic_length": len(normalized)}).mappings().first()
            return {key: _json_safe(value) for key, value in row.items()} if row else None
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not resolve message BIC from the directory ({type(exc).__name__}).") from exc

    def bic_directory_version(self) -> tuple[int, str | None]:
        """Row count and last load time of the BIC file: changes whenever the file is loaded again."""
        try:
            if not inspect(self.engine).has_table("swift_bic_directory", schema=self.schema):
                return (0, None)
            with self.engine.connect() as conn:
                count, loaded = conn.execute(text(
                    f"SELECT count(*), max(created_at) FROM {self._qualified('swift_bic_directory')}")).one()
            return (int(count), str(loaded) if loaded else None)
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not read the BIC directory ({type(exc).__name__}).") from exc

    def bic_directory_rows(self) -> list[dict[str, Any]]:
        """Every BIC with its institution, city and country name (one read, for the in-memory index)."""
        try:
            if not inspect(self.engine).has_table("swift_bic_directory", schema=self.schema):
                return []
            with self.engine.connect() as conn:
                return [dict(row) for row in conn.execute(text(
                    f"SELECT full_bic, iso_country, institution_name, city, country_name "
                    f"FROM {self._qualified('swift_bic_directory')}")).mappings()]
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not read the BIC directory ({type(exc).__name__}).") from exc

    # ── Local Country Detection ──────────────────────────────────────────────
    def _country_ready(self) -> Engine:
        """Create the Local Country Detection tables on first use."""
        if not self._country_checked:
            with self._schema_lock:
                if not self._country_checked:
                    names = {"settings": self._qualified("country_detection_settings"),
                             "aliases": self._qualified("country_detection_aliases"),
                             "results": self._qualified("country_detection_results")}
                    try:
                        inspector = inspect(self.engine)
                        if any(not inspector.has_table(name, schema=self.schema) for name in COUNTRY_TABLES):
                            with self.engine.begin() as conn:
                                for statement in COUNTRY_DDL:
                                    conn.execute(text(statement.format(**names)))
                        self._country_checked = True
                    except SQLAlchemyError as exc:
                        raise DatabaseUnavailable(
                            "Could not prepare the Local Country Detection tables "
                            f"({type(exc).__name__}). If the database role cannot create tables, run "
                            "sql/migrations/003_local_country_detection.sql as a DBA.") from exc
        return self.engine

    def load_country_settings(self) -> dict[str, Any] | None:
        engine = self._country_ready()
        try:
            with engine.connect() as conn:
                value = conn.execute(text(
                    f"SELECT setting_value FROM {self._qualified('country_detection_settings')} WHERE setting_key='config'")).scalar()
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not load country detection settings ({type(exc).__name__}).") from exc
        return json.loads(value) if value else None

    def save_country_settings(self, config: dict[str, Any], user: str | None = None) -> None:
        engine = self._country_ready()
        try:
            with engine.begin() as conn:
                conn.execute(text(
                    f"INSERT INTO {self._qualified('country_detection_settings')} (setting_key, setting_value, updated_by, updated_at) "
                    "VALUES ('config', :value, :user, now()) ON CONFLICT (setting_key) DO UPDATE "
                    "SET setting_value=EXCLUDED.setting_value, updated_by=EXCLUDED.updated_by, updated_at=now()"),
                    {"value": json.dumps(config), "user": (user or "")[:100] or None})
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not save country detection settings ({type(exc).__name__}).") from exc

    def list_country_aliases(self) -> list[dict[str, Any]]:
        engine = self._country_ready()
        try:
            with engine.connect() as conn:
                rows = conn.execute(text(
                    f"SELECT alias_id, iso_alpha2, alias, alias_type, is_active, created_by, created_at "
                    f"FROM {self._qualified('country_detection_aliases')} ORDER BY iso_alpha2, alias")).mappings().all()
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not load country aliases ({type(exc).__name__}).") from exc
        return [{key: _json_safe(value) for key, value in row.items()} for row in rows]

    def add_country_alias(self, iso2: str, alias: str, alias_type: str, normalized: str, user: str | None = None) -> dict[str, Any]:
        engine = self._country_ready()
        try:
            with engine.begin() as conn:
                row = conn.execute(text(
                    f"INSERT INTO {self._qualified('country_detection_aliases')} "
                    "(iso_alpha2, alias, alias_normalized, alias_type, created_by) VALUES (:iso2, :alias, :norm, :type, :user) "
                    "ON CONFLICT (alias_normalized, iso_alpha2) DO UPDATE SET is_active=TRUE, alias_type=EXCLUDED.alias_type "
                    "RETURNING alias_id"),
                    {"iso2": iso2, "alias": alias[:150], "norm": normalized[:150], "type": alias_type,
                     "user": (user or "")[:100] or None}).scalar_one()
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not save the country alias ({type(exc).__name__}).") from exc
        return {"alias_id": int(row)}

    def delete_country_alias(self, alias_id: int) -> bool:
        engine = self._country_ready()
        try:
            with engine.begin() as conn:
                result = conn.execute(text(
                    f"DELETE FROM {self._qualified('country_detection_aliases')} WHERE alias_id=:id"), {"id": alias_id})
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not delete the country alias ({type(exc).__name__}).") from exc
        return bool(result.rowcount)

    def country_reference(self) -> dict[str, Any]:
        """Risk list, known country names and unambiguous cities for the detection index."""
        try:
            inspector = inspect(self.engine)
            has_risk = inspector.has_table("risk_countries", schema=self.schema)
            has_bic = inspector.has_table("swift_bic_directory", schema=self.schema)
            risk: list[dict[str, Any]] = []
            known: dict[str, str] = {}
            cities: dict[str, str] = {}
            with self.engine.connect() as conn:
                if has_risk:
                    risk = [dict(row) for row in conn.execute(text(
                        f"SELECT country_id, country_name, iso_alpha2, iso_alpha3, risk_category, risk_level, "
                        f"fatf_status, action_required FROM {self._qualified('risk_countries')} WHERE is_active = TRUE")).mappings()]
                if has_bic:
                    bic = self._qualified("swift_bic_directory")
                    known = {row[0]: row[1] for row in conn.execute(text(
                        f"SELECT iso_country, max(country_name) FROM {bic} WHERE iso_country ~ '^[A-Z]{{2}}$' "
                        f"GROUP BY iso_country")).all()}
                    risk_codes = [str(row["iso_alpha2"]).strip().upper() for row in risk]
                    if risk_codes:
                        cities = {row[0]: row[1] for row in conn.execute(text(
                            f"SELECT upper(trim(city)) AS city, min(iso_country) FROM {bic} "
                            f"WHERE coalesce(trim(city), '') <> '' GROUP BY upper(trim(city)) "
                            f"HAVING count(DISTINCT iso_country) = 1 AND min(iso_country) = ANY(:codes)"),
                            {"codes": risk_codes}).all()}
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not load country reference data ({type(exc).__name__}).") from exc
        return {"risk": [{key: _json_safe(value) for key, value in row.items()} for row in risk],
                "known": known, "cities": cities, "has_risk_table": has_risk, "has_bic_table": has_bic}

    def report_decisions(self, date_from: date, date_to: date) -> dict[str, Any]:
        """Release / block decisions recorded in the message history between two dates (inclusive)."""
        engine = self._ready()
        m = self._qualified("swift_messages")
        h = self._qualified("swift_message_history")
        params = {"date_from": date_from.isoformat(), "date_to": date_to.isoformat()}
        try:
            with engine.connect() as conn:
                rows = conn.execute(text(
                    f"SELECT h.event_at, h.event_type, h.actor, h.description, m.message_id, m.message_reference, "
                    f"m.message_type, m.sender_bic, m.receiver_bic, "
                    f"(SELECT min(x.event_at) FROM {h} x WHERE x.message_id = h.message_id "
                    f" AND x.event_type IN ('SCREENING_COMPLETED','SCREENING_BATCH_COMPLETED')) AS screened_at "
                    f"FROM {h} h JOIN {m} m ON m.message_id = h.message_id "
                    f"WHERE h.event_type IN ('BANKBI_RELEASED','BANKBI_BLOCKED','MANUAL_RELEASED','MANUAL_BLOCKED') "
                    f"AND h.event_at >= CAST(:date_from AS date) AND h.event_at < CAST(:date_to AS date) + 1 "
                    f"ORDER BY h.event_at DESC, h.history_id DESC"), params).mappings().all()
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not read the decisions ({type(exc).__name__}).") from exc
        return {"decisions": [{key: _json_safe(value) for key, value in row.items()} for row in rows]}

    def report_country_exposure(self, date_from: date, date_to: date) -> dict[str, Any]:
        """High-risk country detections between two dates (inclusive), by country and by action."""
        engine = self._country_ready()
        table = self._qualified("country_detection_results")
        params = {"date_from": date_from.isoformat(), "date_to": date_to.isoformat()}
        period = "created_at >= CAST(:date_from AS date) AND created_at < CAST(:date_to AS date) + 1"

        def rows(conn, sql: str) -> list[dict[str, Any]]:
            return [{key: _json_safe(value) for key, value in row.items()}
                    for row in conn.execute(text(sql), params).mappings().all()]
        try:
            with engine.connect() as conn:
                totals = conn.execute(text(
                    f"SELECT count(*) AS detections, count(DISTINCT message_id) AS messages, "
                    f"count(DISTINCT iso_alpha2) AS countries, count(*) FILTER (WHERE action = 'HOLD') AS held "
                    f"FROM {table} WHERE {period}"), params).mappings().first()
                by_country = rows(conn,
                    f"SELECT iso_alpha2, max(country_name) AS country_name, max(risk_category) AS risk_category, "
                    f"max(risk_level) AS risk_level, count(*) AS detections, count(DISTINCT message_id) AS messages, "
                    f"count(*) FILTER (WHERE action = 'HOLD') AS held, round(avg(confidence)) AS confidence "
                    f"FROM {table} WHERE {period} GROUP BY iso_alpha2 ORDER BY detections DESC, iso_alpha2")
                by_category = rows(conn,
                    f"SELECT COALESCE(risk_category, 'Other') AS risk_category, count(*) AS detections, "
                    f"count(DISTINCT message_id) AS messages FROM {table} WHERE {period} GROUP BY 1 ORDER BY 2 DESC")
                by_action = rows(conn,
                    f"SELECT action, count(*) AS detections FROM {table} WHERE {period} GROUP BY 1 ORDER BY 2 DESC")
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not read the country detections ({type(exc).__name__}).") from exc
        return {"totals": {key: int(value or 0) for key, value in (totals or {}).items()},
                "by_country": by_country, "by_category": by_category, "by_action": by_action}

    def record_country_detections(self, message_id: int | None, message_type: str | None, reference: str | None,
                                  hits: list[dict[str, Any]]) -> int:
        if not hits:
            return 0
        engine = self._country_ready()
        try:
            with engine.begin() as conn:
                for hit in hits:
                    conn.execute(text(
                        f"INSERT INTO {self._qualified('country_detection_results')} "
                        "(message_id, message_type, message_reference, iso_alpha2, country_name, risk_category, risk_level, "
                        "confidence, action, sources, evidence) VALUES (:message_id, :message_type, :reference, :iso2, :country, "
                        ":category, :level, :confidence, :action, :sources, CAST(:evidence AS jsonb))"),
                        {"message_id": message_id, "message_type": (message_type or "")[:40] or None,
                         "reference": (reference or "")[:100] or None, "iso2": hit["iso2"],
                         "country": str(hit.get("country") or "")[:150], "category": (hit.get("risk_category") or "")[:50] or None,
                         "level": (hit.get("risk_level") or "")[:20] or None, "confidence": int(hit["confidence"]),
                         "action": hit["action"], "sources": ",".join(hit.get("sources") or [])[:200],
                         "evidence": json.dumps(hit.get("signals") or [])})
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not save country detection results ({type(exc).__name__}).") from exc
        return len(hits)

    def recent_country_detections(self, limit: int = 25) -> dict[str, Any]:
        engine = self._country_ready()
        table = self._qualified("country_detection_results")
        try:
            with engine.connect() as conn:
                rows = conn.execute(text(
                    f"SELECT detection_id, message_id, message_type, message_reference, iso_alpha2, country_name, "
                    f"risk_category, confidence, action, sources, created_at FROM {table} "
                    f"ORDER BY created_at DESC, detection_id DESC LIMIT :limit"), {"limit": limit}).mappings().all()
                stats = conn.execute(text(
                    f"SELECT count(*) AS total, count(*) FILTER (WHERE action='HOLD') AS held, "
                    f"count(DISTINCT message_id) AS messages, count(DISTINCT iso_alpha2) AS countries "
                    f"FROM {table} WHERE created_at > now() - interval '30 days'")).mappings().first()
                top = conn.execute(text(
                    f"SELECT iso_alpha2, max(country_name) AS country_name, count(*) AS count FROM {table} "
                    f"WHERE created_at > now() - interval '30 days' GROUP BY iso_alpha2 ORDER BY count DESC LIMIT 5")).mappings().all()
        except SQLAlchemyError as exc:
            raise DatabaseUnavailable(f"Could not load country detections ({type(exc).__name__}).") from exc
        return {"items": [{key: _json_safe(value) for key, value in row.items()} for row in rows],
                "stats": {key: int(value or 0) for key, value in (stats or {}).items()},
                "top": [{key: _json_safe(value) for key, value in row.items()} for row in top]}
