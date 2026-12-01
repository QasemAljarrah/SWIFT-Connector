import re
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, field_validator, model_validator

from .mt_catalog import migrate_legacy_config, normalize_type, valid_field_keys
from .mt_screening import ALTERNATIVE_MT_REQUEST_TEMPLATE

HTTPMethod = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]


def validate_http_url(value: str) -> str:
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError("Enter a complete HTTP or HTTPS URL without embedded credentials")
    return value


class IntegrationConfigUpdate(BaseModel):
    # Matcher server address (e.g. http://host:5001) and the path on it (e.g. /match).
    # A full URL in alternative_screening_url is still accepted and wins over the address.
    alternative_base_url: str = Field(default="", max_length=2048)
    alternative_screening_url: str = Field(default="/match", min_length=1, max_length=2048)
    alternative_screening_method: HTTPMethod = "POST"
    alternative_screening_body_template: dict[str, Any] = Field(default_factory=lambda: dict(ALTERNATIVE_MT_REQUEST_TEMPLATE))

    @model_validator(mode="after")
    def validate_matcher_address(self):
        self.alternative_base_url = self.alternative_base_url.strip().rstrip("/")
        self.alternative_screening_url = self.alternative_screening_url.strip()
        if re.match(r"^https?://", self.alternative_screening_url, re.IGNORECASE):
            validate_http_url(self.alternative_screening_url)
            return self
        if not self.alternative_base_url:
            raise ValueError("Enter the matcher server address, e.g. http://matcher-host:5001")
        validate_http_url(self.alternative_base_url)
        if not self.alternative_screening_url.startswith("/"):
            self.alternative_screening_url = "/" + self.alternative_screening_url
        return self


class AuthAPIConfigUpdate(BaseModel):
    """Settings of the authenticated screening API (token, screening, case result)."""
    screening_api_mode: Literal["alternative", "authenticated"] = "alternative"
    auth_api: dict[str, Any]

    @field_validator("auth_api")
    @classmethod
    def validate_requests(cls, value: dict[str, Any]) -> dict[str, Any]:
        for key in ("auth_request", "screening_request", "case_result_request"):
            request = value.get(key)
            if request is None:
                continue
            if not isinstance(request, dict):
                raise ValueError(f"{key} must be an object")
            method = str(request.get("method") or "POST").upper()
            if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
                raise ValueError(f"{key}: unsupported method {method}")
            request["method"] = method
            if request.get("body_format", "json") not in {"json", "form", "none"}:
                raise ValueError(f"{key}: body format must be json, form or none")
            headers = request.get("headers") or {}
            if not isinstance(headers, dict) or not all(isinstance(v, (str, int, float)) for v in headers.values()):
                raise ValueError(f"{key}: headers must be a JSON object of text values")
            if len(str(request.get("url") or "")) > 2048:
                raise ValueError(f"{key}: URL is too long")
        lifetime = (value.get("auth_request") or {}).get("token_lifetime_seconds")
        if lifetime is not None:
            try:
                lifetime = int(lifetime)
            except (TypeError, ValueError):
                raise ValueError("Token lifetime must be a whole number of seconds") from None
            value["auth_request"]["token_lifetime_seconds"] = max(30, min(86400, lifetime))
        return value


class AuthAPITestRequest(BaseModel):
    auth_api: dict[str, Any]
    step: Literal["auth", "screening", "case_result"] = "case_result"
    sample_value: str | None = Field(default=None, max_length=256)
    minimum_score: int | None = Field(default=85, ge=0, le=100)


class DatabaseConnectionConfigUpdate(BaseModel):
    connection_string: str = Field(min_length=16, max_length=2048)
    schema_name: str | None = Field(default="public", alias="schema", max_length=64)

    model_config = {"populate_by_name": True}

    @field_validator("connection_string")
    @classmethod
    def validate_postgres_url(cls, value: str) -> str:
        from sqlalchemy.engine import make_url
        from .config import normalize_postgres_url
        try:
            norm = normalize_postgres_url(value.strip())
            parsed = make_url(norm)
        except Exception as exc:
            raise ValueError("Enter a valid PostgreSQL connection string") from exc
        if parsed.get_backend_name() != "postgresql" or not parsed.host or not parsed.database:
            raise ValueError("Use a PostgreSQL URL with a host and database name")
        return parsed.set(drivername="postgresql+psycopg").render_as_string(hide_password=False)

    @field_validator("schema_name")
    @classmethod
    def validate_schema(cls, value: str | None) -> str:
        if not value:
            return "public"
        v = value.strip()
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", v):
            raise ValueError("Schema must be a valid PostgreSQL identifier")
        return v


class ParsedMTField(BaseModel):
    sequence: int = Field(ge=1, le=5000)
    tag: str = Field(pattern=r"^\d{2}$", min_length=2, max_length=2)
    option: str | None = Field(default=None, pattern=r"^[A-Z0-9]$", max_length=1)
    original_value: str = Field(max_length=20000)


class ScreenedMTField(BaseModel):
    field_tag: str = Field(min_length=2, max_length=20)
    option: str | None = Field(default=None, max_length=5)
    target: str = Field(min_length=1, max_length=128)
    value: str = Field(max_length=20000)
    bic_code: str | None = Field(default=None, max_length=11)
    bank_name: str | None = Field(default=None, max_length=300)
    country: str | None = Field(default=None, max_length=150)


class MTScreeningSubmission(BaseModel):
    raw_message: str = Field(min_length=1, max_length=500000)
    message_type: str = Field(min_length=2, max_length=20)
    parsed_fields: list[ParsedMTField] = Field(default_factory=list, max_length=1000)
    screening_fields: list[ScreenedMTField] = Field(default_factory=list, max_length=50)

    @field_validator("parsed_fields")
    @classmethod
    def check_field_order(cls, values: list[ParsedMTField]) -> list[ParsedMTField]:
        sequences = [item.sequence for item in values]
        if sequences != list(range(1, len(sequences) + 1)):
            raise ValueError("Parsed MT fields must have contiguous sequence numbers starting at 1")
        return values


class MTBICDetectRequest(BaseModel):
    raw_message: str = Field(min_length=1, max_length=500000)


class MessageScreeningSubmission(BaseModel):
    """MT or MX message; the type is detected on the server when omitted."""
    raw_message: str = Field(min_length=1, max_length=500000)
    message_type: str | None = Field(default=None, max_length=20)


class MessagePreviewRequest(BaseModel):
    raw_message: str = Field(min_length=1, max_length=500000)
    message_type: str | None = Field(default=None, max_length=20)


# ── Application users (stored in PostgreSQL) ──────────────────────────────────
class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class UserCreateRequest(BaseModel):
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    password: str = Field(min_length=8, max_length=256)
    display_name: str = Field(default="", max_length=150)
    email: str | None = Field(default=None, max_length=254)
    # "analyst"/"viewer" are accepted for older clients and mean a standard user.
    role: Literal["admin", "user", "analyst", "viewer"] = "user"
    permissions: list[str] | None = Field(default=None, max_length=50)


class UserUpdateRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=150)
    email: str | None = Field(default=None, max_length=254)
    role: Literal["admin", "user", "analyst", "viewer"] | None = None
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=256)
    permissions: list[str] | None = Field(default=None, max_length=50)


class PasswordChangeRequest(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)


class RiskCountryCreate(BaseModel):
    country_name: str = Field(min_length=1, max_length=150)
    risk_category: str = Field(min_length=1, max_length=50)
    iso_alpha2: str | None = Field(default=None, max_length=10)
    iso_alpha3: str | None = Field(default=None, max_length=10)
    country_code_numeric: str | None = Field(default=None, max_length=10)
    risk_level: str | None = Field(default=None, max_length=20)
    fatf_status: str | None = Field(default=None, max_length=150)
    action_required: str | None = Field(default=None, max_length=255)
    sanctions_regime: str | None = Field(default=None, max_length=255)
    source_url: str | None = Field(default=None, max_length=2048)

    @field_validator("country_code_numeric")
    @classmethod
    def clean_numeric(cls, v: str | None) -> str | None:
        if not v:
            return None
        cleaned = re.sub(r"[^\d]", "", v.strip().lstrip("+"))
        if cleaned:
            return cleaned[:3]
        return v.strip().lstrip("+")[:3] or None

    @field_validator("iso_alpha2")
    @classmethod
    def clean_alpha2(cls, v: str | None) -> str | None:
        if not v:
            return None
        cleaned = re.sub(r"[^A-Za-z]", "", v.strip().upper())
        return cleaned[:2] if cleaned else None

    @field_validator("iso_alpha3")
    @classmethod
    def clean_alpha3(cls, v: str | None) -> str | None:
        if not v:
            return None
        cleaned = re.sub(r"[^A-Za-z]", "", v.strip().upper())
        return cleaned[:3] if cleaned else None

    @field_validator("risk_level")
    @classmethod
    def clean_level(cls, v: str | None) -> str | None:
        if not v:
            return None
        return v.strip().upper()[:20] or None


DEFAULT_MINIMUM_SCORE = 85


class MTTypeSetting(BaseModel):
    enabled: bool = True
    fields: list[str] = Field(default_factory=list, max_length=200)
    detect_bic: bool = False
    detect_country: bool = False
    # Optional per-type override of the global minimum match score (None = use global).
    minimum_score: int | None = Field(default=None, ge=0, le=100)


class MTConfigurationUpdate(BaseModel):
    """Per-message-type screening selections.

    {"minimum_score": 85, "types": {"MT103": {"enabled": true, "fields": ["59a:name"], "minimum_score": 90}}}
    """
    minimum_score: int = Field(default=DEFAULT_MINIMUM_SCORE, ge=0, le=100)
    types: dict[str, MTTypeSetting] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def accept_legacy_format(cls, data: Any) -> Any:
        if isinstance(data, dict) and "types" not in data and ("message_types" in data or "selected_fields" in data):
            return migrate_legacy_config(data)
        return data

    @field_validator("types")
    @classmethod
    def validate_types(cls, values: dict[str, MTTypeSetting]) -> dict[str, MTTypeSetting]:
        if len(values) > 400:
            raise ValueError("Too many message types")
        cleaned: dict[str, MTTypeSetting] = {}
        unsupported = []
        for raw_type, setting in values.items():
            mt = normalize_type(raw_type)
            if not mt:
                unsupported.append(raw_type)
                continue
            allowed = valid_field_keys(mt)
            invalid = [key for key in setting.fields if key not in allowed]
            if invalid:
                raise ValueError(f"{mt} does not support field selection(s): {', '.join(invalid[:10])}")
            cleaned[mt] = MTTypeSetting(enabled=setting.enabled, fields=list(dict.fromkeys(setting.fields)),
                                        minimum_score=setting.minimum_score,
                                        detect_bic=setting.detect_bic,
                                        detect_country=setting.detect_country)
        if unsupported:
            raise ValueError(f"Unsupported MT message type(s): {', '.join(unsupported[:10])}")
        return cleaned


def effective_minimum_score(config: dict, message_type: str | None) -> int:
    """Score for a message type: its own override if set, otherwise the global score."""
    setting = (config.get("types") or {}).get(message_type or "") or {}
    override = setting.get("minimum_score")
    return int(override) if override is not None else int(config.get("minimum_score", DEFAULT_MINIMUM_SCORE))


class SwiftServerSettings(BaseModel):
    """Second SFTP server (SWIFT side) for a two-server gateway."""
    enabled: bool = False
    host: str = Field(default="", max_length=256)
    port: int = Field(ge=1, le=65535, default=22)
    auth_mode: Literal["password", "key"] = "password"
    username: str = Field(default="", max_length=128)
    password: str | None = Field(default=None, max_length=1024)
    private_key: str | None = Field(default=None, max_length=16384)
    private_key_passphrase: str | None = Field(default=None, max_length=512)
    strict_host_key: bool = False
    timeout: int = Field(ge=1, le=300, default=30)
    hold_dir: str = Field(default="/var/swift/4_ON_HOLD", min_length=1, max_length=1024)

    @model_validator(mode="after")
    def require_connection_when_enabled(self):
        if self.enabled and (not self.host.strip() or not self.username.strip()):
            raise ValueError("Enter the SWIFT server host and username, or switch the SWIFT server off.")
        return self


class SFTPConfigUpdate(BaseModel):
    enabled: bool = True
    host: str = Field(min_length=1, max_length=256)
    port: int = Field(ge=1, le=65535, default=22)
    auth_mode: Literal["password", "key"] = "password"
    username: str = Field(max_length=128)
    password: str | None = Field(default=None, max_length=1024)
    private_key: str | None = Field(default=None, max_length=16384)
    private_key_passphrase: str | None = Field(default=None, max_length=512)
    strict_host_key: bool = False
    timeout: int = Field(ge=1, le=300, default=30)
    swift_root_dir: str = Field(default="/var/swift", max_length=1024)
    swift_to_core_dir: str = Field(default="/var/swift/2_SWIFT_TO_CORE", max_length=1024)
    clean_to_swift_dir: str = Field(default="/var/swift/3_CLEARED_TO_SWIFT", max_length=1024)
    clean_to_core_dir: str = Field(default="/var/swift/3_CLEARED_TO_CORE", max_length=1024)
    input_dir: str = Field(min_length=1, max_length=1024)
    blocked_dir: str = Field(min_length=1, max_length=1024)
    error_dir: str | None = Field(default="/var/swift/6_ERRORS", max_length=1024)
    archive_dir: str | None = Field(default="/var/swift/7_ARCHIVE", max_length=1024)
    file_pattern: str = Field(default="*.txt,*.fin,*.swift,*.mt,*.xml", max_length=256)
    delete_after_processing: bool = True
    auto_poll: bool = False
    poll_interval_seconds: int = Field(ge=5, le=86400, default=60)
    archive_retention_enabled: bool = False
    archive_retention_days: int = Field(ge=1, le=3650, default=90)
    transfer_copy_dir: str | None = Field(default=None, max_length=1024)
    swift_server: SwiftServerSettings | None = None


class SFTPTestRequest(BaseModel):
    server: Literal["core", "swift"] | None = None
    swift_server: dict[str, Any] | None = None
    host: str | None = None
    port: int | None = 22
    auth_mode: Literal["password", "key"] | None = "password"
    username: str | None = None
    password: str | None = None
    private_key: str | None = None
    private_key_passphrase: str | None = None
    strict_host_key: bool | None = False
    timeout: int | None = 30
    input_dir: str | None = None
    blocked_dir: str | None = None
    error_dir: str | None = None
    archive_dir: str | None = None
    swift_to_core_dir: str | None = None
    clean_to_swift_dir: str | None = None
    clean_to_core_dir: str | None = None


class DuplicateCheckRequest(BaseModel):
    raw_message: str = Field(min_length=1, max_length=500000)
    rules: dict[str, Any] | None = None


DUPLICATE_MATCH_FIELD = Literal["sender_bic", "receiver_bic", "message_reference", "uetr", "ordering_customer",
                                "beneficiary", "amount", "currency", "value_date"]


class DuplicateRulesUpdate(BaseModel):
    exact_hash_enabled: bool = True
    field_match_enabled: bool = True
    match_fields: list[DUPLICATE_MATCH_FIELD] = Field(
        default_factory=lambda: ["sender_bic", "receiver_bic", "beneficiary", "amount", "currency", "value_date"])
    pde_pdm_enabled: bool = True
    trn_reference_enabled: bool = True
    uetr_enabled: bool = True
    financial_attributes_enabled: bool = True
    lookback_window_days: int = Field(ge=1, le=365, default=30)
    policy_action: Literal["FLAG_AND_WARN", "HOLD", "LOG_ONLY"] = "FLAG_AND_WARN"

    @model_validator(mode="after")
    def need_a_field_to_match_on(self):
        if self.field_match_enabled and not self.match_fields:
            raise ValueError("Choose at least one field to match on, or switch \"All selected fields match\" off.")
        return self


