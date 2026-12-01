"""HTTP client for AML requests configured through the UI."""
import logging
import json
import re
from typing import Any
from urllib.parse import urlsplit

import httpx

from .config import Settings

logger = logging.getLogger("swift_connector.diagnostics")


def _safe_target(url: str) -> str:
    parsed = urlsplit(url)
    host = parsed.hostname or "invalid-host"
    if ":" in host:
        host = f"[{host}]"
    if parsed.port:
        host = f"{host}:{parsed.port}"
    safe_segments = []
    for segment in parsed.path.split("/"):
        lowered = segment.lower()
        if any(marker in lowered for marker in ("token", "password", "secret", "key")) and lowered not in {"token"}:
            safe_segments.append("[redacted]")
        elif (segment.isdigit() and len(segment) > 4) or len(segment) > 80:
            safe_segments.append("[redacted]")
        else:
            safe_segments.append(segment)
    # Deliberately omit query and fragment, which commonly contain credentials.
    safe_path = "/" + "/".join(safe_segments).strip("/") if parsed.path else "/"
    return f"{parsed.scheme}://{host}{safe_path}"


def _field_names(body: Any) -> str:
    if not isinstance(body, dict):
        return "[]"
    names: list[str] = []

    def collect(value: dict[str, Any], prefix: str = "", depth: int = 0) -> None:
        for key, nested in value.items():
            path = f"{prefix}.{str(key)[:64]}" if prefix else str(key)[:64]
            names.append(path)
            if depth < 2 and isinstance(nested, dict):
                collect(nested, path, depth + 1)

    collect(body)
    names = sorted(names[:40])
    return json.dumps(names, ensure_ascii=True)


def _body_size(body: Any) -> int:
    try:
        return len(json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    except (TypeError, ValueError):
        return 0


SENSITIVE_MARKERS = ("token", "jwt", "bearer", "password", "authorization", "secret", "apikey", "credential")


def _sensitive_values(value: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(value, dict):
        for key, nested in value.items():
            normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
            if any(marker in normalized for marker in SENSITIVE_MARKERS) and isinstance(nested, str) and nested:
                found.add(nested)
            found.update(_sensitive_values(nested))
    elif isinstance(value, list):
        for item in value:
            found.update(_sensitive_values(item))
    return found


def _sanitize_response(value: Any, sensitive_values: set[str]) -> Any:
    if isinstance(value, dict):
        cleaned = {}
        for key, nested in value.items():
            normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
            if any(marker in normalized for marker in SENSITIVE_MARKERS):
                cleaned[key] = "[REDACTED]"
            else:
                cleaned[key] = _sanitize_response(nested, sensitive_values)
        return cleaned
    if isinstance(value, list):
        return [_sanitize_response(item, sensitive_values) for item in value]
    if isinstance(value, str):
        safe = value
        for sensitive_value in sorted(sensitive_values, key=len, reverse=True):
            safe = safe.replace(sensitive_value, "[REDACTED]")
        return re.sub(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b", "[REDACTED JWT]", safe)
    return value


class AMLClientError(Exception):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class AMLClient:
    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None):
        self.settings = settings
        self.client = client or httpx.AsyncClient(timeout=settings.aml_request_timeout)

    async def request_without_token(self, url: str, method: str, body: dict[str, Any] | None,
                                    request_id: str = "-") -> tuple[int, dict[str, Any]]:
        return await self._request(url, method, body, request_id)

    async def _request(self, url: str, method: str, body: dict[str, Any] | None,
                       request_id: str) -> tuple[int, dict[str, Any]]:
        logger.info("upstream_request request_id=%s kind=matcher method=%s target=%s content_type=%s body_bytes=%d fields=%s",
                    request_id, method, _safe_target(url),
                    "application/json" if body is not None else "none",
                    _body_size(body) if body is not None else 0, _field_names(body))
        try:
            response = await self.client.request(method, url, json=body)
        except httpx.TimeoutException as exc:
            logger.warning("upstream_error request_id=%s kind=matcher error=timeout target=%s", request_id, _safe_target(url))
            raise AMLClientError("Matcher connection timed out") from exc
        except httpx.HTTPError as exc:
            logger.warning("upstream_error request_id=%s kind=matcher error=connection type=%s target=%s",
                           request_id, type(exc).__name__, _safe_target(url))
            raise AMLClientError("Could not reach the matcher URL") from exc
        try:
            response_body = response.json()
            response_type = "json"
        except ValueError:
            response_body = response.text
            response_type = "text"
        logger.info("upstream_response request_id=%s kind=matcher status=%d content_type=%s body_bytes=%d fields=%s",
                    request_id, response.status_code, response.headers.get("content-type", "unknown").split(";")[0],
                    len(response.content), _field_names(response_body))
        sensitive_values = _sensitive_values(body or {})
        safe_body = _sanitize_response(response_body, sensitive_values)
        summary = {"response_type": response_type,
                   "fields": sorted(str(k)[:64] for k in safe_body.keys())[:20] if isinstance(safe_body, dict) else []}
        safe_headers = {key: response.headers[key] for key in ("content-type", "date", "x-request-id", "content-length") if key in response.headers}
        return response.status_code, {"summary": summary, "headers": safe_headers, "body": safe_body}

    # ── Authenticated API (configurable method, headers and body) ──────────────

    async def _http(self, call: dict[str, Any], request_id: str, kind: str) -> httpx.Response:
        body_format = call.get("body_format") or "json"
        body = call.get("body")
        kwargs: dict[str, Any] = {"headers": call.get("headers") or {}}
        if body_format == "json" and body is not None:
            kwargs["json"] = body
        elif body_format == "form" and isinstance(body, dict):
            kwargs["data"] = {str(k): "" if v is None else str(v) for k, v in body.items()}
        logger.info("upstream_request request_id=%s kind=%s method=%s target=%s body_format=%s body_bytes=%d fields=%s",
                    request_id, kind, call["method"], _safe_target(call["url"]), body_format,
                    _body_size(body) if body is not None else 0, _field_names(body))
        try:
            response = await self.client.request(call["method"], call["url"], **kwargs)
        except httpx.TimeoutException as exc:
            logger.warning("upstream_error request_id=%s kind=%s error=timeout target=%s", request_id, kind, _safe_target(call["url"]))
            raise AMLClientError(f"The {kind.replace('_', ' ')} request timed out") from exc
        except httpx.HTTPError as exc:
            logger.warning("upstream_error request_id=%s kind=%s error=connection type=%s target=%s",
                           request_id, kind, type(exc).__name__, _safe_target(call["url"]))
            raise AMLClientError(f"Could not reach the {kind.replace('_', ' ')} URL") from exc
        logger.info("upstream_response request_id=%s kind=%s status=%d content_type=%s body_bytes=%d",
                    request_id, kind, response.status_code,
                    response.headers.get("content-type", "unknown").split(";")[0], len(response.content))
        return response

    @staticmethod
    def _decode(response: httpx.Response) -> tuple[Any, str]:
        try:
            return response.json(), "json"
        except ValueError:
            return response.text, "text"

    async def send_raw(self, call: dict[str, Any], request_id: str = "-", kind: str = "auth") -> tuple[int, Any, dict[str, str]]:
        """Send a call and return the unmasked body. Used only to read the token; never stored."""
        response = await self._http(call, request_id, kind)
        body, _ = self._decode(response)
        return response.status_code, body, dict(response.headers)

    async def send(self, call: dict[str, Any], request_id: str = "-", kind: str = "screening",
                   secrets: list[str] | None = None) -> tuple[int, dict[str, Any]]:
        """Send a call and return masked response details, like request_without_token."""
        response = await self._http(call, request_id, kind)
        body, response_type = self._decode(response)
        sensitive = _sensitive_values(call.get("body") or {}) | {value for value in (secrets or []) if value}
        safe_body = _sanitize_response(body, sensitive)
        summary = {"response_type": response_type,
                   "fields": sorted(str(k)[:64] for k in safe_body.keys())[:20] if isinstance(safe_body, dict) else []}
        safe_headers = {key: response.headers[key] for key in ("content-type", "date", "x-request-id", "content-length") if key in response.headers}
        return response.status_code, {"summary": summary, "headers": safe_headers, "body": safe_body}

    async def close(self) -> None:
        await self.client.aclose()
