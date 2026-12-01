"""Authenticated screening API: three configurable requests.

1. Authentication request  -> returns an access token (cached until it expires).
2. Screening request       -> one call per screened value, sent with the token.
3. Case result request     -> optional; fetches the case created by request 2.

Every URL, header and body value can contain dynamic tags such as ``{name}``
or ``{token}``. They are filled in for each call by :func:`render_template`.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import re
import time
from typing import Any
from uuid import uuid4

from .aml_client import AMLClientError
from .mt_screening import MT_AML_REQUEST_TEMPLATE

MASK = "••••••••"

# Tag catalog shown in the Control Center. "requests" says where a tag has a value.
DYNAMIC_TAGS: list[dict[str, Any]] = [
    {"tag": "name", "label": "Screened value", "group": "Screening",
     "help": "The name, bank name or country being screened in this request.", "requests": ["screening"]},
    {"tag": "min_score", "label": "Minimum match score", "group": "Screening",
     "help": "From Message rules (per type, or the global value).", "requests": ["screening"]},
    {"tag": "field_tag", "label": "Field tag", "group": "Screening",
     "help": "MT tag or MX element the value came from, e.g. 50K or Dbtr.", "requests": ["screening", "case_result"]},
    {"tag": "field_name", "label": "Field name", "group": "Screening",
     "help": "Readable name of the field, e.g. Ordering customer.", "requests": ["screening", "case_result"]},
    {"tag": "target", "label": "Value kind", "group": "Screening",
     "help": "party, bank_name or country.", "requests": ["screening", "case_result"]},
    {"tag": "bic", "label": "BIC", "group": "Screening",
     "help": "BIC code, for bank names resolved from the BIC directory.", "requests": ["screening", "case_result"]},
    {"tag": "message_type", "label": "Message type", "group": "Message",
     "help": "e.g. MT103 or pacs.008.", "requests": ["screening", "case_result"]},
    {"tag": "message_id", "label": "Message ID", "group": "Message",
     "help": "Database ID of the stored message.", "requests": ["screening", "case_result"]},
    {"tag": "username", "label": "API username", "group": "Credentials",
     "help": "The username saved on this tab.", "requests": ["auth", "screening", "case_result"]},
    {"tag": "password", "label": "API password", "group": "Credentials",
     "help": "The password saved on this tab. Never shown or logged.", "requests": ["auth", "screening", "case_result"]},
    {"tag": "token", "label": "Access token", "group": "Credentials",
     "help": "Token returned by the authentication request.", "requests": ["screening", "case_result"]},
    {"tag": "case_id", "label": "Case ID", "group": "Response",
     "help": "Read from the screening response with the case ID path.", "requests": ["case_result"]},
    {"tag": "request_id", "label": "Unique request ID", "group": "System",
     "help": "A new UUID for every call.", "requests": ["auth", "screening", "case_result"]},
    {"tag": "date", "label": "Today's date", "group": "System",
     "help": "YYYY-MM-DD (UTC).", "requests": ["auth", "screening", "case_result"]},
    {"tag": "datetime", "label": "Date and time", "group": "System",
     "help": "ISO 8601 timestamp (UTC).", "requests": ["auth", "screening", "case_result"]},
    {"tag": "timestamp", "label": "Unix timestamp", "group": "System",
     "help": "Seconds since 1970.", "requests": ["auth", "screening", "case_result"]},
]
KNOWN_TAGS = {item["tag"] for item in DYNAMIC_TAGS}

_SCREENING_BODY = deepcopy(MT_AML_REQUEST_TEMPLATE)
_SCREENING_BODY["name"] = "{name}"
_SCREENING_BODY["minimumNameScore"] = "{min_score}"

DEFAULT_AUTH_API: dict[str, Any] = {
    # Server address (scheme, host and optional port); request URLs below are paths on it.
    "base_url": "",
    "username": "",
    "password": "",
    "auth_request": {
        "method": "POST",
        "url": "/api/token",
        "body_format": "json",
        "headers": {"Content-Type": "application/json"},
        "body": {"Username": "{username}", "Password": "{password}"},
        "token_path": "result.token",
        "expires_in_path": "",
        "token_lifetime_seconds": 1800,
    },
    "screening_request": {
        "method": "POST",
        "url": "/api/screen",
        "body_format": "json",
        "headers": {"Content-Type": "application/json", "Authorization": "Bearer {token}"},
        "body": _SCREENING_BODY,
        "case_id_path": "result.caseId",
    },
    "case_result_request": {
        "enabled": False,
        "method": "GET",
        "url": "/api/GetScreeningResult?CASEID={case_id}",
        "body_format": "none",
        "headers": {"Authorization": "Bearer {token}"},
        "body": {},
    },
}

REQUEST_KEYS = ("auth_request", "screening_request", "case_result_request")
_TAG = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(?::(number|text))?\}")


class MissingServerAddress(AMLClientError):
    """A request path was given but no server address is configured."""


def join_url(base: str | None, url: str | None, what: str = "API") -> str:
    """Full URL from a server address and a path. A full http(s) URL is used as it is."""
    url = (url or "").strip()
    if re.match(r"^https?://", url, re.IGNORECASE):
        return url
    base = (base or "").strip().rstrip("/")
    if not base:
        raise MissingServerAddress(f"Set the {what} server address in Control Center before screening.")
    return f"{base}/{url.lstrip('/')}" if url else base


def matcher_url(config: dict[str, Any] | None) -> str:
    """Full URL of the no-auth matcher, from its server address and path."""
    config = config or {}
    return join_url(config.get("alternative_base_url"), config.get("alternative_screening_url"), "matcher")


class AuthAPIError(Exception):
    def __init__(self, message: str, step: str, status_code: int | None = None, details: Any = None):
        super().__init__(message)
        self.step = step
        self.status_code = status_code
        self.details = details


# ── Configuration ─────────────────────────────────────────────────────────────

def merge_auth_api(saved: Any) -> dict[str, Any]:
    """Defaults overlaid with saved values, so new keys always exist."""
    config = deepcopy(DEFAULT_AUTH_API)
    if not isinstance(saved, dict):
        return config
    for key in ("base_url", "username", "password"):
        if isinstance(saved.get(key), str):
            config[key] = saved[key].strip() if key == "base_url" else saved[key]
    for key in REQUEST_KEYS:
        if isinstance(saved.get(key), dict):
            for inner, value in saved[key].items():
                if inner in config[key]:
                    config[key][inner] = value
    return config


def public_auth_api(config: dict[str, Any]) -> dict[str, Any]:
    """Copy safe to send to the browser: the password is never returned."""
    safe = deepcopy(merge_auth_api(config))
    safe["has_password"] = bool(safe.get("password"))
    safe["password"] = MASK if safe["has_password"] else ""
    return safe


def apply_auth_api_update(current: dict[str, Any], update: dict[str, Any]) -> dict[str, Any]:
    """Merge an update from the browser, keeping the saved password when it is masked or blank."""
    merged = merge_auth_api(deepcopy(update))
    password = update.get("password")
    if password in (None, "", MASK, "***"):
        merged["password"] = merge_auth_api(current).get("password", "")
    return merged


def fingerprint(config: dict[str, Any]) -> str:
    material = {"username": config.get("username"), "password": config.get("password"),
                "auth": config.get("auth_request")}
    return hashlib.sha256(json.dumps(material, sort_keys=True, default=str).encode()).hexdigest()


def unknown_tags(config: dict[str, Any]) -> list[str]:
    """Tags used in the templates that the connector does not know."""
    found: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, str):
            found.update(match.group(1) for match in _TAG.finditer(value))
        elif isinstance(value, dict):
            for nested in value.values():
                walk(nested)
        elif isinstance(value, list):
            for nested in value:
                walk(nested)

    for key in REQUEST_KEYS:
        request = config.get(key) or {}
        walk(request.get("url"))
        walk(request.get("headers"))
        walk(request.get("body"))
    return sorted(found - KNOWN_TAGS)


# ── Templates and paths ───────────────────────────────────────────────────────

def _as_number(text: str) -> Any:
    try:
        number = float(text)
    except (TypeError, ValueError):
        return text
    return int(number) if number.is_integer() else number


def render_template(value: Any, context: dict[str, Any]) -> Any:
    """Fill ``{tag}`` placeholders in strings, recursively through dicts and lists.

    A string that is exactly ``{tag:number}`` becomes a JSON number. Unknown tags
    are left untouched so a typo is visible in the request preview.
    """
    if isinstance(value, dict):
        return {key: render_template(nested, context) for key, nested in value.items()}
    if isinstance(value, list):
        return [render_template(item, context) for item in value]
    if not isinstance(value, str):
        return value
    whole = _TAG.fullmatch(value)
    if whole and whole.group(1) in context and whole.group(2) == "number":
        return _as_number(str(context[whole.group(1)]))

    def substitute(match: re.Match) -> str:
        key = match.group(1)
        if key not in context or context[key] is None:
            return match.group(0)
        return str(context[key])

    return _TAG.sub(substitute, value)


def get_path(data: Any, path: str) -> Any:
    """Read ``a.b.0.c`` from nested dicts and lists. An empty path returns the data itself."""
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            return data if not path else None
    if not path:
        return data
    current = data
    for part in str(path).strip().split("."):
        if part == "":
            continue
        if isinstance(current, dict):
            if part in current:
                current = current[part]
                continue
            lowered = {str(key).lower(): key for key in current}
            if part.lower() in lowered:
                current = current[lowered[part.lower()]]
                continue
            return None
        if isinstance(current, list) and part.lstrip("-").isdigit():
            index = int(part)
            if -len(current) <= index < len(current):
                current = current[index]
                continue
        return None
    return current


def base_context(config: dict[str, Any]) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    return {"base_url": config.get("base_url", ""), "username": config.get("username", ""), "password": config.get("password", ""),
            "request_id": str(uuid4()), "date": now.strftime("%Y-%m-%d"),
            "datetime": now.isoformat(timespec="seconds"), "timestamp": str(int(now.timestamp()))}


def field_context(item: dict[str, Any] | None, *, minimum_score: Any = None, message_type: str = "",
                  message_id: Any = None) -> dict[str, Any]:
    item = item or {}
    return {"name": item.get("value", ""), "min_score": "" if minimum_score is None else str(minimum_score),
            "field_tag": item.get("field_tag") or item.get("tag") or "",
            "field_name": item.get("field_name") or item.get("label") or "",
            "target": item.get("target") or "party", "bic": item.get("bic_code") or "",
            "message_type": message_type or "", "message_id": "" if message_id is None else str(message_id)}


def build_call(request_cfg: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """Render one request: URL, headers and body with every tag filled in."""
    body_format = request_cfg.get("body_format") or "json"
    body = render_template(deepcopy(request_cfg.get("body")), context) if body_format != "none" else None
    headers = render_template(deepcopy(request_cfg.get("headers") or {}), context)
    return {"method": str(request_cfg.get("method") or "POST").upper(),
            "url": join_url(context.get("base_url"), render_template(str(request_cfg.get("url") or ""), context), "Auth API"),
            "headers": {str(key): str(value) for key, value in (headers or {}).items()},
            "body": body,
            "body_format": body_format}


def redact_call(call: dict[str, Any], secrets: list[str]) -> dict[str, Any]:
    """Copy of a rendered call that is safe to show or store."""
    secrets = [value for value in secrets if value]

    def clean(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: clean(nested) for key, nested in value.items()}
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, str):
            for secret in sorted(secrets, key=len, reverse=True):
                value = value.replace(secret, "[REDACTED]")
        return value

    return clean(deepcopy(call))


# ── Token cache and flow ──────────────────────────────────────────────────────

@dataclass
class CachedToken:
    token: str
    expires_at: float
    fingerprint: str


class AuthAPIGateway:
    """Runs the three-request flow and caches the token between calls."""

    REFRESH_MARGIN_SECONDS = 30

    def __init__(self, client: Any):
        self.client = client
        self._token: CachedToken | None = None
        self._lock = asyncio.Lock()

    def forget_token(self) -> None:
        self._token = None

    def token_status(self) -> dict[str, Any]:
        if not self._token:
            return {"has_token": False}
        return {"has_token": True, "expires_in_seconds": max(0, int(self._token.expires_at - time.time()))}

    async def get_token(self, config: dict[str, Any], request_id: str = "-", force: bool = False) -> tuple[str, dict[str, Any]]:
        """Return a valid token, calling the authentication request only when needed."""
        stamp = fingerprint(config)
        async with self._lock:
            cached = self._token
            if (not force and cached and cached.fingerprint == stamp
                    and cached.expires_at - self.REFRESH_MARGIN_SECONDS > time.time()):
                return cached.token, {"cached": True, "expires_in_seconds": int(cached.expires_at - time.time())}
            auth_cfg = config["auth_request"]
            call = build_call(auth_cfg, base_context(config))
            status, body, headers = await self.client.send_raw(call, request_id=request_id, kind="auth")
            info = {"cached": False, "status_code": status,
                    "request": redact_call(call, [config.get("password", "")])}
            if not 200 <= status < 300:
                raise AuthAPIError(f"Authentication request returned HTTP {status}", "auth", status,
                                   {**info, "response": _mask_body(body)})
            token = get_path(body, auth_cfg.get("token_path") or "")
            if not isinstance(token, (str, int)) or not str(token).strip():
                raise AuthAPIError(
                    f"No token found at '{auth_cfg.get('token_path') or '(whole response)'}' in the authentication response",
                    "auth", status, {**info, "response": _mask_body(body), "response_fields": _paths(body)})
            token = str(token).strip()
            lifetime = None
            if auth_cfg.get("expires_in_path"):
                lifetime = _as_number(str(get_path(body, auth_cfg["expires_in_path"]) or ""))
            if not isinstance(lifetime, (int, float)) or lifetime <= 0:
                lifetime = float(auth_cfg.get("token_lifetime_seconds") or 1800)
            self._token = CachedToken(token, time.time() + float(lifetime), stamp)
            info["expires_in_seconds"] = int(lifetime)
            return token, info

    async def _send_with_token(self, config: dict[str, Any], key: str, context: dict[str, Any],
                               request_id: str) -> tuple[dict[str, Any], int, dict[str, Any]]:
        """Send request ``key`` with a token; on 401 get a fresh token and retry once."""
        for attempt in (1, 2):
            token, _ = await self.get_token(config, request_id, force=attempt == 2)
            call = build_call(config[key], {**context, "token": token})
            status, details = await self.client.send(call, request_id=request_id,
                                                     kind="screening" if key == "screening_request" else "case_result",
                                                     secrets=[token, config.get("password", "")])
            if status == 401 and attempt == 1:
                self.forget_token()
                continue
            return redact_call(call, [token, config.get("password", "")]), status, details
        raise AssertionError("unreachable")

    async def screen(self, config: dict[str, Any], item: dict[str, Any], *, minimum_score: Any = None,
                     message_type: str = "", message_id: Any = None,
                     request_id: str = "-") -> dict[str, Any]:
        """Screen one value. Returns the call that was sent and the response details.

        When the case result request is on and a case ID is found, the case
        result response is the one used for the verdict; the screening
        response is kept beside it.
        """
        context = {**base_context(config),
                   **field_context(item, minimum_score=minimum_score, message_type=message_type,
                                   message_id=message_id)}
        sent, status, details = await self._send_with_token(config, "screening_request", context, request_id)
        flow: dict[str, Any] = {"screening_request": sent, "screening_status": status}
        result = {"status_code": status, "details": details, "request": sent, "flow": flow}
        case_cfg = config.get("case_result_request") or {}
        if not (200 <= status < 300) or not case_cfg.get("enabled"):
            return result
        case_id = get_path(details.get("body"), config["screening_request"].get("case_id_path") or "")
        if isinstance(case_id, (dict, list)) or case_id in (None, ""):
            flow["case_id"] = None
            flow["note"] = "No case ID in the screening response; the screening response was used."
            return result
        flow["case_id"] = str(case_id)
        case_sent, case_status, case_details = await self._send_with_token(
            config, "case_result_request", {**context, "case_id": str(case_id)}, request_id)
        flow["case_result_request"] = case_sent
        flow["case_result_status"] = case_status
        flow["screening_response"] = details.get("body")
        return {"status_code": case_status, "details": case_details, "request": sent, "flow": flow}


def _mask_body(body: Any) -> Any:
    """Hide token-like values in an authentication response before showing it."""
    if isinstance(body, dict):
        return {key: ("[REDACTED]" if isinstance(value, str) and len(value) > 12
                      and any(mark in str(key).lower() for mark in ("token", "jwt", "secret", "key", "password"))
                      else _mask_body(value)) for key, value in body.items()}
    if isinstance(body, list):
        return [_mask_body(item) for item in body]
    if isinstance(body, str) and len(body) > 40 and " " not in body:
        return body[:6] + "…[REDACTED]"
    return body


def _paths(body: Any, prefix: str = "", depth: int = 0) -> list[str]:
    """List the dotted paths in a response, to help pick the token path."""
    if isinstance(body, str):
        try:
            body = json.loads(body)
        except ValueError:
            return []
    paths: list[str] = []
    if isinstance(body, dict) and depth < 4:
        for key, value in body.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            paths.append(path)
            paths.extend(_paths(value, path, depth + 1))
    return paths[:60]


# ── One entry point for both screening modes ──────────────────────────────────

def screening_mode(integration_config: dict[str, Any] | None) -> str:
    mode = (integration_config or {}).get("screening_api_mode")
    return "authenticated" if mode == "authenticated" else "alternative"


def get_gateway(app_state: Any) -> AuthAPIGateway:
    gateway = getattr(app_state, "auth_gateway", None)
    if gateway is None:
        gateway = AuthAPIGateway(app_state.aml)
        app_state.auth_gateway = gateway
    return gateway


async def screen_one_value(app_state: Any, item: dict[str, Any], *, minimum_score: Any = None,
                           message_type: str = "", message_id: Any = None,
                           request_id: str = "-") -> dict[str, Any]:
    """Screen one value with whichever API is active.

    Returns ``api_mode``, ``url``, ``method``, ``request_body``, ``status_code``
    and ``details`` (summary, headers, body). Raises on connection failures.
    """
    from .mt_screening import ALTERNATIVE_MT_REQUEST_TEMPLATE, build_alternative_mt_aml_request

    config = getattr(app_state, "integration_config", None) or {}
    if screening_mode(config) == "authenticated":
        auth_cfg = merge_auth_api(config.get("auth_api"))
        outcome = await get_gateway(app_state).screen(
            auth_cfg, item, minimum_score=minimum_score, message_type=message_type,
            message_id=message_id, request_id=request_id)
        details = dict(outcome["details"])
        details["auth_flow"] = outcome["flow"]
        return {"api_mode": "authenticated", "url": outcome["request"]["url"],
                "method": outcome["request"]["method"], "request_body": outcome["request"]["body"],
                "request_headers": outcome["request"]["headers"],
                "status_code": outcome["status_code"], "details": details}
    url = matcher_url(config)
    method = config.get("alternative_screening_method", "POST")
    template = config.get("alternative_screening_body_template") or ALTERNATIVE_MT_REQUEST_TEMPLATE
    body = build_alternative_mt_aml_request(str(item.get("value", "")), template, minimum_score)
    status, details = await app_state.aml.request_without_token(url, method, body, request_id)
    return {"api_mode": "alternative", "url": url, "method": method, "request_body": body,
            "status_code": status, "details": details}
