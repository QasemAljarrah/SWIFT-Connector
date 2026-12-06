import asyncio
import io
import os
import tempfile
import re
from copy import deepcopy
from datetime import date, datetime, timezone
import json
from pathlib import Path
import secrets
import time
from typing import Any
import uuid
import zipfile
from dataclasses import dataclass, field
from urllib.parse import quote, urljoin

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError

from .aml_client import AMLClient, AMLClientError
from .config import (APP_CONFIG_PATH, CONNECTION_CONFIG_PATH as INTEGRATION_CONFIG_PATH, MT_CONFIG_PATH,
                     ROOT, Settings, normalize_postgres_url)
from . import db_engines
from .country_service import CountryDetectionService
from .user_preferences import UserPreferences
from . import case_filters
from . import oracle_export
from . import oracle_schema
from .bankbi_decisions import BankBIDecisions
from . import risk_country_sync
from . import activity as activity_periods
from .database import DatabaseStore, DatabaseUnavailable
from .diagnostics import configure_diagnostics
from .mt_catalog import catalog_payload, is_mx_type, message_catalog, resolve_configured_type
from .mx_parser import MXParseError, full_message_id, looks_like_mx, mx_metadata, parse_xml
from .mt_config_store import load_mt_config, save_mt_config as save_mt_config_file, with_summary
from .mt_screening import ALTERNATIVE_MT_REQUEST_TEMPLATE, build_alternative_mt_aml_request, build_mt_aml_request
from .schemas import effective_minimum_score
from .schemas import (AuthAPIConfigUpdate, AuthAPITestRequest, DatabaseConnectionConfigUpdate, DuplicateCheckRequest, DuplicateRulesUpdate,
                      IntegrationConfigUpdate, LoginRequest, MTConfigurationUpdate,
                      MTBICDetectRequest, MTScreeningSubmission, MessagePreviewRequest,
                      MessageScreeningSubmission, PasswordChangeRequest, RiskCountryCreate,
                      SFTPConfigUpdate, SFTPTestRequest,
                      UserCreateRequest, UserUpdateRequest)
from .duplicate_service import (
    analyze_duplicate, check_at_screening, load_duplicate_rules, save_duplicate_rules, duplicate_registry
)
from .permissions import (PERMISSIONS, DEFAULT_USER_PERMISSIONS, PUBLIC, ROLE_USER,
                          default_permissions_for, effective_permissions, is_allowed, landing_page,
                          message_family, message_formats, normalize_role, requirement_for)
from .reports import REPORTS, build_report
from .session_manager import InMemorySessionStore, SessionStore, UserSession
from .sftp_service import (
    check_sftp_connection, ensure_remote_directories, history_tracker,
    apply_screening_context, enrich_screening_fields_with_bics,
    detect_message_bics, load_sftp_config, mask_sftp_config, save_sftp_config, sync_sftp_inbox,
    run_archive_cleanup, sftp_health, route_held_record,
    SFTPBackgroundPoller, detect_message_type, extract_persisted_fields, extract_screening_fields,
    GatewayConnections, clean_swift_server, folder_server, gateway_folders, two_server_mode,
)
from .auth_api import (DEFAULT_AUTH_API, DYNAMIC_TAGS, AuthAPIError, AuthAPIGateway, apply_auth_api_update,
                       MissingServerAddress, base_context, build_call, field_context, join_url, matcher_url,
                       merge_auth_api, public_auth_api,
                       redact_call, screen_one_value, screening_mode, unknown_tags)
from .security_settings import SecuritySettings, SecuritySettingsError
from .user_store import (AccountLocked, InvalidCredentials, MemoryUserStore, PostgresSessionStore, ROLE_ADMIN,
                        ROLE_ANALYST, ROLE_VIEWER, UserStore, UserStoreError, UserStoreUnavailable)

DEFAULT_INTEGRATION_CONFIG: dict[str, Any] = {
    "alternative_base_url": "",
    "alternative_screening_url": "/match",
    "alternative_screening_method": "POST",
    "alternative_screening_body_template": dict(ALTERNATIVE_MT_REQUEST_TEMPLATE),
    "screening_api_mode": "alternative",
    "auth_api": deepcopy(DEFAULT_AUTH_API),
}


def load_saved_integration_config(settings: Settings) -> dict[str, Any] | None:
    """Load persisted endpoint settings and inject credentials from the environment."""
    saved: dict[str, Any] = {}
    try:
        if INTEGRATION_CONFIG_PATH.is_file():
            loaded = json.loads(INTEGRATION_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                saved = loaded
    except (OSError, ValueError):
        diagnostics_logger.exception("integration_config_load_failed")
    config = deepcopy(DEFAULT_INTEGRATION_CONFIG)
    config.update({key: value for key, value in saved.items() if key in DEFAULT_INTEGRATION_CONFIG})
    config["screening_api_mode"] = screening_mode(config)
    config["auth_api"] = merge_auth_api(config.get("auth_api"))
    if not saved:
        try:
            save_integration_config(config)
        except OSError:
            diagnostics_logger.exception("integration_config_default_save_failed")
    return config


def save_integration_config(config: dict[str, Any]) -> None:
    """Persist connection settings without storing credentials in the JSON file."""
    INTEGRATION_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    persisted = {key: value for key, value in config.items() if key in DEFAULT_INTEGRATION_CONFIG}
    INTEGRATION_CONFIG_PATH.write_text(json.dumps(persisted, indent=2, ensure_ascii=False), encoding="utf-8")


diagnostics_logger, diagnostics_path = configure_diagnostics(ROOT / "logs")

NO_STORE = {"Cache-Control": "no-store, no-cache, must-revalidate"}
USER_CACHE_SECONDS = 10.0
# Sign-in throttle per network address (on top of the 5-attempt lockout per account).
LOGIN_WINDOW_SECONDS = 15 * 60
LOGIN_MAX_FAILURES_PER_ADDRESS = 20
GENERIC_LOGIN_ERROR = ("The username or password is incorrect, or the account is locked or deactivated. "
                       "After 5 wrong attempts an account is locked for 5 minutes.")
# Browser protections sent with every response (the pages use small inline scripts and styles).
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                                "img-src 'self' data: blob:; font-src 'self'; connect-src 'self'; object-src 'none'; "
                                "base-uri 'self'; form-action 'self'; frame-ancestors 'none'"),
}


@dataclass
class Identity:
    """The signed-in user for one request, with live role and permissions."""
    session_id: str
    username: str
    display_name: str
    role: str
    permissions: list[str] = field(default_factory=list)
    user_id: int | None = None
    expires_at: float = 0.0

    def as_session(self) -> UserSession:
        return UserSession(username=self.username, access_token="", expires_at=self.expires_at,
                           user_id=self.user_id, role=self.role, display_name=self.display_name)

    def public(self) -> dict[str, Any]:
        return {"user_id": self.user_id, "username": self.username,
                "display_name": self.display_name or self.username, "role": self.role,
                "is_admin": self.role == ROLE_ADMIN, "permissions": self.permissions,
                "landing_page": landing_page(self.role, self.permissions),
                "expires_at": self.expires_at}

    def with_timeouts(self, security: Any) -> dict[str, Any]:
        return {**self.public(), "idle_timeout_seconds": security.idle_seconds,
                "idle_warning_seconds": security.warning_seconds}


def create_app(settings: Settings | None = None, aml_client: AMLClient | None = None, sessions: SessionStore | None = None, database: DatabaseStore | None = None, users: UserStore | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    app = FastAPI(title="SWIFT Screening Connector")
    app.state.settings = settings
    app.state.aml = aml_client or AMLClient(settings)
    app.state.auth_gateway = AuthAPIGateway(app.state.aml)
    app.state.database = database or DatabaseStore(settings)
    app.state.security = SecuritySettings(settings.security_settings_path, settings.session_idle_timeout_seconds,
                                          settings.session_idle_warning_seconds, settings.session_ttl_seconds)
    app.state.login_failures = {}           # peer address -> [failure times] (sign-in throttle)
    app.state.ended_sessions = {}           # session key -> (reason, forget after): why a browser was signed out
    app.state.users = users or (MemoryUserStore(settings) if settings.app_users_in_memory
                                else UserStore(settings))
    # Sessions live in PostgreSQL so sign-ins survive a restart. When the
    # database is unreachable the in-memory store keeps the app usable.
    if sessions is not None:
        app.state.sessions = sessions
    elif settings.app_users_in_memory:
        app.state.sessions = InMemorySessionStore(settings.session_secret_key)
    else:
        try:
            app.state.sessions = PostgresSessionStore(
                app.state.users.engine, settings.session_secret_key, settings.pg_schema)
        except Exception:  # pragma: no cover - defensive: fall back to memory
            app.state.sessions = InMemorySessionStore(settings.session_secret_key)
    app.state.integration_config = load_saved_integration_config(settings)
    app.state.mt_config_path = MT_CONFIG_PATH
    app.state.mt_config = load_mt_config(app.state.mt_config_path)
    app.state.sftp_poller = SFTPBackgroundPoller(app.state)
    app.state.country_detection = CountryDetectionService(lambda: app.state.database)
    app.state.user_preferences = UserPreferences(ROOT / "data" / "user_preferences.json")
    app.state.oracle_export = oracle_export.OracleExporter(
        oracle_export.ExportSettings(ROOT / "data" / "oracle_export.json"), lambda: app.state.database)
    app.state.bankbi_decisions = BankBIDecisions(app.state.oracle_export, lambda: app.state.database)
    app.state.risk_sync = risk_country_sync.RiskCountrySync(
        risk_country_sync.SyncSettings(ROOT / "data" / "risk_country_sync.json"), lambda: app.state.database,
        on_change=lambda: app.state.country_detection.invalidate())
    app.mount("/static", StaticFiles(directory=ROOT / "frontend"), name="static")
    diagnostics_logger.info("application initialized")

    # Prepare the user tables at startup so the first sign-in is not delayed
    # by a schema bootstrap.
    try:
        app.state.users.ensure_ready()
        if app.state.users.degraded and app.state.users.degraded_reason:
            diagnostics_logger.warning("user_store_degraded reason=%s", app.state.users.degraded_reason)
    except Exception as exc:  # pragma: no cover - defensive
        diagnostics_logger.warning("user_store_init_failed error_type=%s", type(exc).__name__)

    user_cache: dict[int, tuple[float, dict[str, Any]]] = {}

    def forget_user(user_id: int | None) -> None:
        if user_id is not None:
            user_cache.pop(user_id, None)

    def load_user(user_id: int) -> dict[str, Any] | None:
        """Fresh user record (role, permissions, active flag) with a short cache."""
        cached = user_cache.get(user_id)
        if cached and cached[0] > time.time():
            return cached[1]
        try:
            user = app.state.users.get_user_by_id(user_id)
        except UserStoreUnavailable:
            # Keep serving the last known record while the database is unreachable.
            return cached[1] if cached else None
        if user is None:
            user_cache.pop(user_id, None)
            return None
        user_cache[user_id] = (time.time() + USER_CACHE_SECONDS, user)
        return user

    def resolve_identity(request: Request) -> Identity | None:
        if hasattr(request.state, "identity"):
            return request.state.identity
        identity = None
        sid = request.cookies.get(settings.session_cookie_name)
        session = app.state.sessions.get(sid) if sid else None
        if sid and session is None:
            ended = ended_reason(sid)
            if ended:
                request.state.session_end_reason = ended
        idle_limit = app.state.security.idle_seconds
        if session and idle_limit and session.last_activity and time.time() - session.last_activity > idle_limit:
            # Signed out for inactivity.
            app.state.sessions.delete(sid)
            request.state.session_idle_expired = True
            diagnostics_logger.info("session_idle_timeout user=%s idle_seconds=%d", session.username,
                                    int(time.time() - session.last_activity))
            session = None
        if session:
            # Only real use resets the inactivity timer: opening a page, a change (POST, PUT...), or the
            # browser's activity ping. Automatic refreshes (e.g. the System monitor) do not keep a session alive.
            path = request.url.path
            active = request.method != "GET" or path == "/api/auth/ping" or not path.startswith("/api/")
            touch = getattr(app.state.sessions, "touch", None)
            if touch and active:
                touch(sid)
            if session.user_id is not None:
                user = load_user(session.user_id)
                if user is None or not user.get("is_active", True):
                    app.state.sessions.delete(sid)
                else:
                    identity = Identity(sid, user["username"], user.get("display_name") or user["username"],
                                        user["role"], list(user.get("permissions") or []),
                                        session.user_id, session.expires_at)
            else:
                # Sessions created directly by server code carry their role.
                role = normalize_role(session.role)
                identity = Identity(sid, session.username, session.display_name or session.username, role,
                                    effective_permissions(role, default_permissions_for(session.role)),
                                    None, session.expires_at)
        request.state.identity = identity
        return identity

    @app.middleware("http")
    async def access_control(request: Request, call_next):
        path = request.url.path
        requirement = requirement_for(request.method, path)
        if requirement == PUBLIC:
            return await call_next(request)
        is_api = path.startswith("/api/") or path in {"/docs", "/redoc", "/openapi.json"}
        identity = resolve_identity(request)
        if identity is None:
            idle = getattr(request.state, "session_idle_expired", False)
            why = "idle" if idle else getattr(request.state, "session_end_reason", None) or "signed_out"
            if is_api:
                detail = {"idle": "Your session ended because of inactivity. Please sign in again.",
                          "replaced": "You were signed out because your account signed in on another computer.",
                          "admin": "An administrator signed you out. Please sign in again."}.get(why, "Sign in required.")
                return JSONResponse({"detail": detail, "reason": why}, status_code=401)
            target = path + (f"?{request.url.query}" if request.url.query else "")
            reason = f"&reason={why}" if why != "signed_out" else ""
            return RedirectResponse(f"/login?next={quote(target, safe='')}{reason}", status_code=303)
        if not is_allowed(requirement, identity.role, identity.permissions):
            if is_api:
                return JSONResponse({"detail": "You do not have permission to perform this action."},
                                    status_code=403)
            return RedirectResponse(f"/?denied={quote(path, safe='')}", status_code=303)
        return await call_next(request)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        if not request.url.path.startswith("/static/"):
            response.headers.setdefault("Cache-Control", "no-store")     # no signed-in data in shared caches
        if settings.session_cookie_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    @app.middleware("http")
    async def request_diagnostics(request: Request, call_next):
        started = time.perf_counter()
        request_id = uuid.uuid4().hex[:12]
        request.state.request_id = request_id
        action = request.headers.get("X-UI-Action", "unspecified")
        if action not in {"restore-session", "prefill-request-url", "login", "logout", "send-request", "configuration", "connect", "case-result", "duplicate-detection", "sftp", "reports"}:
            action = "unspecified"
        try:
            response = await call_next(request)
        except Exception as exc:
            diagnostics_logger.error("request request_id=%s method=%s path=%s action=%s outcome=exception type=%s duration_ms=%d",
                                     request_id, request.method, request.url.path, action, type(exc).__name__,
                                     int((time.perf_counter() - started) * 1000))
            raise
        response.headers["X-Request-ID"] = request_id
        auth_payload_sizes = request.url.path in {"/api/auth/login", "/api/config"}
        diagnostics_logger.info("request request_id=%s method=%s path=%s action=%s status=%d duration_ms=%d request_bytes=%s response_bytes=%s",
                                request_id, request.method, request.url.path, action, response.status_code,
                                int((time.perf_counter() - started) * 1000),
                                "redacted" if auth_payload_sizes else request.headers.get("content-length", "0"),
                                "redacted" if auth_payload_sizes else response.headers.get("content-length", "unknown"))
        return response

    @app.on_event("startup")
    async def startup() -> None:
        try:
            status = app.state.database.connection_status()
            if status.get("connected"):
                diagnostics_logger.info("database_startup_connection_success host=%s port=%s db=%s schema=%s",
                                        status.get("host"), status.get("port"),
                                        status.get("database"), status.get("schema"))
            else:
                diagnostics_logger.warning("database_startup_connection_failed error=%s", status.get("error"))
        except Exception as exc:
            diagnostics_logger.warning("database_startup_check_error error=%s", exc)

        try:
            sftp_cfg = load_sftp_config()
            if sftp_cfg.get("enabled", True) and sftp_cfg.get("auto_poll", False):
                app.state.sftp_poller.start()
        except Exception as exc:
            diagnostics_logger.warning("sftp_poller_startup_failed error=%s", exc)
        # The Oracle export loop always runs; it only sends while switched on.
        if os.environ.get("APP_ORACLE_EXPORT_LOOP", "true").strip().lower() not in ("0", "false", "no"):
            app.state.oracle_export.start()
            # Held messages are released / blocked from the FINAL_STATUS set in BankBI.
            app.state.bankbi_decisions.start()
        # High-risk country updates run on their schedule (off until switched on in the page).
        if os.environ.get("APP_RISK_SYNC_LOOP", "true").strip().lower() not in ("0", "false", "no"):
            app.state.risk_sync.start()

    @app.on_event("shutdown")
    async def shutdown() -> None:
        if hasattr(app.state, "sftp_poller") and app.state.sftp_poller:
            app.state.sftp_poller.stop()
        app.state.oracle_export.stop()
        app.state.bankbi_decisions.stop()
        app.state.risk_sync.stop()
        await app.state.aml.close()
        app.state.database.close()

    def check_csrf(request: Request) -> None:
        cookie = request.cookies.get("swift_csrf")
        header = request.headers.get("X-CSRF-Token")
        if not cookie or not header or not secrets.compare_digest(cookie, header):
            raise HTTPException(403, "CSRF validation failed")

    def current_identity(request: Request) -> Identity:
        identity = resolve_identity(request)
        if identity is None:
            raise HTTPException(401, "Sign in required.")
        return identity

    def current_session(request: Request) -> UserSession:
        return current_identity(request).as_session()

    def current_admin(request: Request) -> UserSession:
        """Require an administrator session."""
        session = current_session(request)
        if session.role != ROLE_ADMIN:
            raise HTTPException(403, "This action requires an administrator account.")
        return session

    def client_ip(request: Request) -> str:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64]
        return (request.client.host if request.client else "")[:64]

    def end_sessions(user_id: int, reason: str, keep: str | None = None) -> int:
        """End a user's sessions (except ``keep``) and remember why, so the other browser can be told."""
        ender = getattr(app.state.sessions, "end_other_sessions", None)
        if ender is None:
            app.state.sessions.delete_for_user(user_id)
            return 0
        keys = ender(user_id, keep)
        forget_after = time.time() + 24 * 3600
        ended = app.state.ended_sessions
        for key in keys:
            ended[key] = (reason, forget_after)
        if len(ended) > 5000:                     # keep the memory small: drop notices older than a day
            now = time.time()
            for key in [k for k, (_, until) in ended.items() if until < now]:
                ended.pop(key, None)
        return len(keys)

    def ended_reason(session_id: str) -> str | None:
        key_for = getattr(app.state.sessions, "key_for", None)
        if key_for is None:
            return None
        entry = app.state.ended_sessions.get(key_for(session_id))
        return entry[0] if entry and entry[1] > time.time() else None

    def set_session_cookie(response: Response, session_id: str, expires_at: float) -> None:
        response.set_cookie(settings.session_cookie_name, session_id, httponly=True,
                            secure=settings.session_cookie_secure, samesite="strict",
                            max_age=max(1, int(expires_at - time.time())), path="/")

    def clear_session_cookie(response: Response) -> None:
        response.delete_cookie(settings.session_cookie_name, path="/", secure=settings.session_cookie_secure,
                               httponly=True, samesite="strict")

    @app.get("/")
    async def index(request: Request, denied: str | None = Query(default=None, max_length=200)):
        identity = current_identity(request)
        target = landing_page(identity.role, identity.permissions)
        if target is None:
            return RedirectResponse("/login?reason=no-access", status_code=303)
        if denied:
            target += f"?denied={quote(denied, safe='')}"
        return RedirectResponse(target, status_code=303)

    @app.get("/mt-screening")
    async def mt_screening_page():
        return FileResponse(ROOT / "frontend" / "mt-screening.html", headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

    @app.get("/mt-configuration")
    async def mt_configuration_page():
        # Message rules now live on the SWIFT Configuration page.
        return RedirectResponse("/swift-configuration#rules", status_code=307)

    @app.get("/api/mt-catalog")
    async def get_mt_catalog():
        return catalog_payload()

    def refresh_mt_config_from_database() -> tuple[str, str | None]:
        """Load settings from PostgreSQL; fall back to the JSON copy when unavailable."""
        loader = getattr(app.state.database, "load_mt_settings", None)
        if loader is None:
            return "file", None
        try:
            stored = loader()
        except DatabaseUnavailable as exc:
            return "file", str(exc)
        if stored is None:
            # First run against this database: seed it from the existing JSON settings.
            try:
                app.state.database.save_mt_settings(app.state.mt_config)
            except DatabaseUnavailable as exc:
                return "file", str(exc)
            return "database", None
        app.state.mt_config = MTConfigurationUpdate.model_validate(stored).model_dump()
        try:
            save_mt_config_file(app.state.mt_config_path, app.state.mt_config)
        except OSError:
            pass
        return "database", None

    @app.get("/api/mt-config")
    async def get_mt_config():
        storage, database_error = refresh_mt_config_from_database()
        return {**with_summary(app.state.mt_config), "storage": storage, "database_error": database_error}

    @app.post("/api/mt-config")
    async def save_mt_config(payload: MTConfigurationUpdate, request: Request):
        check_csrf(request)
        new_config = payload.model_dump()
        saver = getattr(app.state.database, "save_mt_settings", None)
        if saver is not None:
            try:
                saver(new_config)
            except DatabaseUnavailable as exc:
                raise HTTPException(503, str(exc)) from exc
        try:
            save_mt_config_file(app.state.mt_config_path, new_config)
        except OSError as exc:
            if saver is None:
                raise HTTPException(500, "Could not save MT settings to the local JSON configuration file") from exc
        app.state.mt_config = new_config
        return {"saved": True, "storage": "database" if saver is not None else "file", **with_summary(new_config)}

    @app.get("/login")
    async def login_page():
        return FileResponse(ROOT / "frontend" / "login.html", headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

    @app.get("/case-result")
    async def case_result_page():
        return FileResponse(ROOT / "frontend" / "case-result.html", headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

    @app.get("/users")
    async def users_page():
        return FileResponse(ROOT / "frontend" / "users.html", headers=NO_STORE)

    @app.get("/high-risk")
    async def high_risk_page():
        return FileResponse(ROOT / "frontend" / "high-risk.html", headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

    @app.get("/configuration")
    @app.get("/settings")
    async def configuration_page():
        return FileResponse(ROOT / "frontend" / "settings.html", headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

    @app.get("/system-configuration")
    async def system_configuration_page():
        return FileResponse(ROOT / "frontend" / "system-configuration.html", headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

    # Country settings live on one page (/high-risk); the old addresses open its tabs.
    @app.get("/risk-sync")
    async def risk_sync_page():
        return RedirectResponse("/high-risk#updates", status_code=307)

    @app.get("/risk-sync-log")
    async def risk_sync_log_page():
        return RedirectResponse("/high-risk#log", status_code=307)

    @app.get("/oracle-export")
    async def oracle_export_page():
        # Oracle Export is now a tab of System Configuration.
        return RedirectResponse("/system-configuration#oracle", status_code=307)

    @app.get("/swift-configuration")
    async def swift_configuration_page():
        return FileResponse(ROOT / "frontend" / "swift-configuration.html", headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

    @app.get("/sftp-configuration")
    async def sftp_configuration_page():
        # SFTP operations now live in System Configuration → Secure Transfer Gateway.
        return RedirectResponse("/system-configuration#sftp", status_code=307)

    @app.get("/reports")
    async def reports_page():
        return FileResponse(ROOT / "frontend" / "reports.html", headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

    @app.get("/bic-directory")
    async def bic_directory_page():
        return FileResponse(ROOT / "frontend" / "bic-directory.html", headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

    @app.get("/api/auth/csrf")
    async def csrf(response: Response):
        token = secrets.token_urlsafe(32)
        response.set_cookie("swift_csrf", token, httponly=False, secure=settings.session_cookie_secure, samesite="strict", max_age=3600, path="/")
        return {"csrf_token": token}

    @app.get("/api/auth/status")
    async def status(request: Request):
        identity = resolve_identity(request)
        return {"authenticated": bool(identity),
                "username": identity.username if identity else None,
                "display_name": identity.display_name if identity else None,
                "role": identity.role if identity else None,
                "user_id": identity.user_id if identity else None,
                "permissions": identity.permissions if identity else [],
                "landing_page": landing_page(identity.role, identity.permissions) if identity else None,
                "expires_at": identity.expires_at if identity else None,
                "store_degraded": app.state.users.degraded,
                "store_degraded_reason": app.state.users.degraded_reason,
                "csrf_token": request.cookies.get("swift_csrf", "")}

    @app.post("/api/auth/login")
    async def login(payload: LoginRequest, request: Request, response: Response):
        """Sign in with an application user stored in PostgreSQL."""
        check_csrf(request)
        # Throttle by network address: many failed sign-ins from one place (password guessing across
        # accounts) are refused for a while, on top of the per-account lockout.
        peer = (request.client.host if request.client else "") or "unknown"
        now = time.time()
        recent = [moment for moment in app.state.login_failures.get(peer, []) if now - moment < LOGIN_WINDOW_SECONDS]
        app.state.login_failures[peer] = recent
        if len(recent) >= LOGIN_MAX_FAILURES_PER_ADDRESS:
            wait = int(LOGIN_WINDOW_SECONDS - (now - recent[0])) // 60 + 1
            diagnostics_logger.warning("login_throttled address=%s failures=%d", peer, len(recent))
            raise HTTPException(429, f"Too many failed sign-ins from this computer. Try again in {wait} minute(s).")
        try:
            user = app.state.users.authenticate(payload.username, payload.password,
                                                ip_address=client_ip(request))
        except (InvalidCredentials, AccountLocked) as exc:
            # One message for a wrong name or password, a locked or a deactivated account, so the
            # answer never tells an attacker which accounts exist. The reason is in the audit log.
            app.state.login_failures.setdefault(peer, []).append(now)
            raise HTTPException(401, GENERIC_LOGIN_ERROR) from exc
        except UserStoreUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        app.state.login_failures.pop(peer, None)

        # A new session every time (never reuse one from before the sign-in).
        old = request.cookies.get(settings.session_cookie_name)
        if old:
            app.state.sessions.delete(old)
        expires_at = time.time() + app.state.security.session_seconds
        session_id = app.state.sessions.create(
            user["username"], "", expires_at, None,
            user_id=user["user_id"], role=user["role"], display_name=user["display_name"],
            ip_address=client_ip(request), user_agent=request.headers.get("user-agent"))
        # One session per user: signing in ends the user's other sessions (newest wins).
        ended = end_sessions(user["user_id"], "replaced", keep=session_id)
        if ended:
            diagnostics_logger.info("session_replaced user=%s ended=%d address=%s", user["username"], ended, client_ip(request))
            record = getattr(app.state.users, "_record_event", None)
            if record:
                record(user["username"], user["user_id"], "SESSION_REPLACED", True,
                       f"Signed in again; {ended} other session(s) ended.", client_ip(request))
        set_session_cookie(response, session_id, expires_at)
        forget_user(user["user_id"])
        return {"authenticated": True, "user": user, "expires_at": expires_at,
                "landing_page": landing_page(user["role"], user.get("permissions") or [])}

    def safe_matcher_url(config: dict | None) -> str:
        try:
            return matcher_url(config)
        except MissingServerAddress:
            return ""

    def public_config(config: dict | None) -> dict:
        if not config:
            config = DEFAULT_INTEGRATION_CONFIG
        # The Auth API settings (URLs, username) are only served to administrators, by /api/auth-api.
        safe = {key: value for key, value in config.items() if key != "auth_api"}
        return {**safe, "configured": True, "screening_api_mode": screening_mode(config),
                "default_minimum_score": effective_minimum_score(app.state.mt_config, None)}

    @app.get("/api/config")
    async def get_config():
        return public_config(app.state.integration_config)

    @app.post("/api/config")
    async def save_config(payload: IntegrationConfigUpdate, request: Request):
        check_csrf(request)
        config = payload.model_dump()
        current = app.state.integration_config or DEFAULT_INTEGRATION_CONFIG
        # The authenticated API is saved from its own tab; keep it as it is.
        config["screening_api_mode"] = screening_mode(current)
        config["auth_api"] = merge_auth_api(current.get("auth_api"))
        if not config.get("alternative_screening_body_template"):
            config["alternative_screening_body_template"] = dict(ALTERNATIVE_MT_REQUEST_TEMPLATE)
        try:
            save_integration_config(config)
        except OSError as exc:
            raise HTTPException(500, "Could not persist AML connection settings") from exc
        app.state.integration_config = config
        return {"saved": True, **public_config(config)}

    def configured_database_url(database_settings: Settings):
        if database_settings.pg_connection_string:
            norm = normalize_postgres_url(database_settings.pg_connection_string)
            return make_url(norm).set(drivername="postgresql+psycopg")
        return URL.create("postgresql+psycopg", username=database_settings.pg_user,
                          password=database_settings.pg_password or None, host=database_settings.pg_host,
                          port=database_settings.pg_port, database=database_settings.pg_database)

    def read_app_config() -> dict[str, Any]:
        try:
            current = json.loads(APP_CONFIG_PATH.read_text(encoding="utf-8")) if APP_CONFIG_PATH.exists() else {}
        except json.JSONDecodeError:
            current = {}
        return current if isinstance(current, dict) else {}

    def write_app_config(current: dict[str, Any]) -> None:
        APP_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        APP_CONFIG_PATH.write_text(json.dumps(current, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def stored_profiles() -> dict[str, dict[str, Any]]:
        """Every engine profile, with passwords. PostgreSQL is always the live connection."""
        settings_now = app.state.settings
        url = configured_database_url(settings_now)
        profiles = {"postgresql": db_engines.profile_from_url(url.render_as_string(hide_password=False),
                                                              getattr(settings_now, "pg_schema", "public"))}
        saved = (read_app_config().get("database") or {}).get("profiles") or {}
        for engine_key in ("oracle", "mssql"):
            if isinstance(saved.get(engine_key), dict):
                profiles[engine_key] = {**saved[engine_key], "engine": engine_key}
        return profiles

    @app.get("/api/database/config")
    async def get_database_config():
        url = configured_database_url(app.state.settings)
        masked = url.render_as_string(hide_password=True)
        profiles = stored_profiles()
        return {
            # The password is never sent to the browser; saving a string that
            # still contains "***" keeps the stored password.
            "connection_string": masked,
            "connection_string_masked": masked,
            "has_password": bool(url.password),
            "schema": getattr(app.state.settings, "pg_schema", "public"),
            "host": url.host,
            "port": url.port,
            "database": url.database,
            "user": url.username,
            "engine": "postgresql",
            "active_engine": "postgresql",
            "profiles": {key: db_engines.public_profile(value) for key, value in profiles.items()},
            "engines": db_engines.engines_payload(),
        }

    def restore_masked_password(connection_string: str) -> str:
        """Swap a masked password (***) for the one currently configured."""
        try:
            submitted = make_url(normalize_postgres_url(connection_string))
        except Exception:
            return connection_string
        if submitted.password != "***":
            return connection_string
        current = configured_database_url(app.state.settings)
        return submitted.set(password=current.password).render_as_string(hide_password=False)

    def profile_from_payload(payload: dict[str, Any]) -> dict[str, Any]:
        engine_key = str(payload.get("engine") or "").lower()
        try:
            return db_engines.clean_profile(payload, stored_profiles().get(engine_key))
        except db_engines.ProfileError as exc:
            raise HTTPException(422, str(exc)) from exc

    def legacy_payload(payload: dict[str, Any]) -> DatabaseConnectionConfigUpdate:
        try:
            return DatabaseConnectionConfigUpdate.model_validate(payload)
        except ValidationError as exc:
            raise HTTPException(422, "; ".join(error["msg"] for error in exc.errors())) from exc

    @app.post("/api/database/test-connection")
    async def test_database_connection(request: Request, payload: dict[str, Any] = Body(...)):
        check_csrf(request)
        if "engine" in payload:
            profile = profile_from_payload(payload)
            return await asyncio.to_thread(db_engines.test_profile, profile)
        legacy = legacy_payload(payload)
        conn_str = normalize_postgres_url(restore_masked_password(legacy.connection_string))
        engine = create_engine(conn_str, pool_pre_ping=True,
                               connect_args={"connect_timeout": 5}, hide_parameters=True)
        try:
            with engine.connect() as connection:
                connection.execute(text("SELECT 1"))
            return {"connected": True, "message": "PostgreSQL connection succeeded."}
        except SQLAlchemyError as exc:
            return {"connected": False,
                    "message": f"PostgreSQL connection failed ({type(exc).__name__})."}
        finally:
            engine.dispose()

    def activate_postgres(connection_string: str, schema: str) -> dict[str, Any]:
        normalized = normalize_postgres_url(connection_string)
        try:
            current = read_app_config()
            database_config = current.get("database")
            if not isinstance(database_config, dict):
                database_config = {}
            database_config["engine"] = "postgresql"
            database_config["connection_string"] = connection_string
            database_config["schema"] = schema
            current["database"] = database_config
            write_app_config(current)

            # Apply live re-configuration to running state
            new_settings = Settings.from_env(APP_CONFIG_PATH)
            app.state.settings = new_settings
            try:
                app.state.database.close()
            except Exception:
                pass
            app.state.database = DatabaseStore(new_settings)
            app.state.country_detection.invalidate()
            app.state.country_detection.settings(refresh=True)
            try:
                app.state.users = MemoryUserStore(new_settings) if new_settings.app_users_in_memory else UserStore(new_settings)
                app.state.users.ensure_ready()
            except Exception:
                pass
        except OSError as exc:
            raise HTTPException(500, "Could not save PostgreSQL settings to config/app_config.json") from exc
        return {
            "saved": True,
            "active": True,
            "engine": "postgresql",
            "restart_required": False,
            "connection_string": make_url(normalized).render_as_string(hide_password=True),
            "schema": schema,
        }

    @app.post("/api/database/config")
    async def save_database_config(request: Request, payload: dict[str, Any] = Body(...)):
        check_csrf(request)
        if "engine" not in payload:
            legacy = legacy_payload(payload)
            schema = legacy.schema_name or getattr(app.state.settings, "pg_schema", "public")
            return activate_postgres(restore_masked_password(legacy.connection_string), schema)
        profile = profile_from_payload(payload)
        if profile["engine"] == "postgresql":
            url = db_engines.build_url(profile)
            return activate_postgres(url.render_as_string(hide_password=False), profile["schema"])
        # Oracle / SQL Server: kept as a ready profile; the live data store stays on PostgreSQL.
        try:
            current = read_app_config()
            database_config = current.get("database") if isinstance(current.get("database"), dict) else {}
            profiles = database_config.get("profiles") if isinstance(database_config.get("profiles"), dict) else {}
            profiles[profile["engine"]] = {key: value for key, value in profile.items() if key != "engine"}
            database_config["profiles"] = profiles
            current["database"] = database_config
            write_app_config(current)
        except OSError as exc:
            raise HTTPException(500, "Could not save the database profile to config/app_config.json") from exc
        label = db_engines.ENGINES[profile["engine"]]["label"]
        return {"saved": True, "active": False, "engine": profile["engine"],
                "profile": db_engines.public_profile(profile),
                "message": (f"{label} profile saved. The screening data store keeps running on PostgreSQL "
                            f"until the {label} schema is deployed.")}

    # ── Authenticated API (3 requests) ─────────────────────────────────────────
    @app.get("/api/auth-api")
    async def get_auth_api():
        config = app.state.integration_config or DEFAULT_INTEGRATION_CONFIG
        return {"screening_api_mode": screening_mode(config),
                "auth_api": public_auth_api(config.get("auth_api") or {}),
                "tags": DYNAMIC_TAGS, "token": app.state.auth_gateway.token_status()}

    @app.post("/api/auth-api")
    async def save_auth_api(payload: AuthAPIConfigUpdate, request: Request):
        check_csrf(request)
        current = app.state.integration_config or deepcopy(DEFAULT_INTEGRATION_CONFIG)
        data = payload.model_dump()
        auth_cfg = apply_auth_api_update(current.get("auth_api") or {}, data["auth_api"])
        if data["screening_api_mode"] == "authenticated":
            base = str(auth_cfg.get("base_url") or "")
            if base and not re.match(r"^https?://[^/\s]+", base, re.IGNORECASE):
                raise HTTPException(422, "The API server address must start with http:// or https://, e.g. http://api-host")
            checks = [("authentication", "auth_request"), ("screening", "screening_request")]
            if auth_cfg["case_result_request"].get("enabled"):
                checks.append(("case result", "case_result_request"))
            for name, key in checks:
                try:
                    join_url(base, auth_cfg[key].get("url"), "Auth API")
                except MissingServerAddress:
                    raise HTTPException(422, f"Enter the API server address, or a full http:// URL for the {name} request.") from None
        config = {**current, "screening_api_mode": data["screening_api_mode"], "auth_api": auth_cfg}
        try:
            save_integration_config(config)
        except OSError as exc:
            raise HTTPException(500, "Could not save the authenticated API settings") from exc
        app.state.integration_config = config
        app.state.auth_gateway.forget_token()
        return {"saved": True, "screening_api_mode": config["screening_api_mode"],
                "auth_api": public_auth_api(auth_cfg), "unknown_tags": unknown_tags(auth_cfg),
                "token": app.state.auth_gateway.token_status()}

    @app.post("/api/auth-api/test")
    async def test_auth_api(payload: AuthAPITestRequest, request: Request):
        """Run the flow up to a step, using the settings on screen (not yet saved)."""
        check_csrf(request)
        current = (app.state.integration_config or DEFAULT_INTEGRATION_CONFIG).get("auth_api") or {}
        auth_cfg = apply_auth_api_update(current, payload.auth_api)
        gateway = AuthAPIGateway(app.state.aml)   # a fresh token, so the test proves authentication works
        steps: list[dict[str, Any]] = []
        try:
            token, info = await gateway.get_token(auth_cfg, request.state.request_id, force=True)
            steps.append({"step": "auth", "ok": True, "status_code": info.get("status_code"),
                          "request": info.get("request"),
                          "token_preview": f"{token[:6]}…({len(token)} characters)",
                          "expires_in_seconds": info.get("expires_in_seconds")})
            if payload.step == "auth":
                return {"ok": True, "steps": steps}
            item = {"value": payload.sample_value or "CONNECTIVITY TEST", "field_tag": "50K",
                    "field_name": "Ordering customer", "target": "party"}
            outcome = await gateway.screen(auth_cfg, item, minimum_score=payload.minimum_score,
                                           message_type="MT103", request_id=request.state.request_id)
            flow = outcome["flow"]
            screening_ok = 200 <= int(flow.get("screening_status") or 0) < 300
            screening_body = flow.get("screening_response") if "screening_response" in flow else outcome["details"].get("body")
            steps.append({"step": "screening", "ok": screening_ok, "status_code": flow.get("screening_status"),
                          "request": flow.get("screening_request"), "response": screening_body,
                          "case_id": flow.get("case_id"), "note": flow.get("note")})
            if "case_result_request" in flow:
                case_ok = 200 <= int(flow.get("case_result_status") or 0) < 300
                steps.append({"step": "case_result", "ok": case_ok, "status_code": flow.get("case_result_status"),
                              "request": flow.get("case_result_request"), "response": outcome["details"].get("body")})
            return {"ok": all(step["ok"] for step in steps), "steps": steps}
        except AuthAPIError as exc:
            steps.append({"step": exc.step, "ok": False, "status_code": exc.status_code, "error": str(exc),
                          **(exc.details or {})})
        except AMLClientError as exc:
            steps.append({"step": "auth" if not steps else "screening", "ok": False, "error": str(exc)})
        return {"ok": False, "steps": steps}

    @app.post("/api/auth-api/preview")
    async def preview_auth_api(payload: AuthAPITestRequest, request: Request):
        """Show the three requests with sample values filled in. Sends nothing."""
        check_csrf(request)
        current = (app.state.integration_config or DEFAULT_INTEGRATION_CONFIG).get("auth_api") or {}
        auth_cfg = apply_auth_api_update(current, payload.auth_api)
        item = {"value": payload.sample_value or "JOHN SMITH", "field_tag": "50K",
                "field_name": "Ordering customer", "target": "party", "bic_code": "BANKDEFFXXX"}
        context = {**base_context(auth_cfg), **field_context(item, minimum_score=payload.minimum_score,
                                                              message_type="MT103", message_id=1234),
                   "token": "<token from request 1>", "case_id": "<case ID from request 2>"}
        hide = [auth_cfg.get("password", "")]
        try:
            requests = {key: redact_call(build_call(auth_cfg[key], context), hide)
                        for key in ("auth_request", "screening_request", "case_result_request")}
        except MissingServerAddress as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"requests": requests,
                "unknown_tags": unknown_tags(auth_cfg)}

    @app.post("/api/aml/test-connection")
    async def test_matcher_connection(request: Request):
        config = app.state.integration_config or DEFAULT_INTEGRATION_CONFIG
        if screening_mode(config) == "authenticated":
            try:
                outcome = await screen_one_value(app.state, {"value": "CONNECTIVITY TEST"},
                                                 request_id=request.state.request_id)
            except (AMLClientError, AuthAPIError) as exc:
                raise HTTPException(502, str(exc)) from exc
            status_code = outcome["status_code"]
            return {"connected": 200 <= status_code < 300, "status_code": status_code,
                    "api_mode": "authenticated", "summary": outcome["details"].get("summary", {})}
        template = config.get("alternative_screening_body_template") or ALTERNATIVE_MT_REQUEST_TEMPLATE
        body = build_alternative_mt_aml_request("CONNECTIVITY TEST", template)
        try:
            status_code, details = await app.state.aml.request_without_token(
                matcher_url(config), config["alternative_screening_method"], body,
                request.state.request_id)
        except AMLClientError as exc:
            raise HTTPException(502, str(exc)) from exc
        return {"connected": 200 <= status_code < 300, "status_code": status_code,
                "summary": details.get("summary", {})}

    async def unauthenticated_alternative_call(request: Request, url: str, method: str, body: dict):
        try:
            status_code, response_details = await app.state.aml.request_without_token(
                url, method, body, request.state.request_id)
        except AMLClientError as exc:
            raise HTTPException(502, str(exc)) from exc
        return {"status_code": status_code, "success": 200 <= status_code < 300,
                "summary": response_details["summary"], "headers": response_details["headers"],
                "body": response_details["body"]}

    async def screen_value_call(request: Request, item: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        """Screen one value with the active API; returns the same shape as the matcher call."""
        try:
            outcome = await screen_one_value(app.state, item, request_id=request.state.request_id, **kwargs)
        except (AMLClientError, AuthAPIError) as exc:
            raise HTTPException(502, str(exc)) from exc
        details = outcome["details"]
        return {"status_code": outcome["status_code"], "success": 200 <= outcome["status_code"] < 300,
                "summary": details.get("summary", {}), "headers": details.get("headers", {}),
                "body": details.get("body"), "auth_flow": details.get("auth_flow"),
                "api_mode": outcome["api_mode"], "endpoint": outcome["url"], "method": outcome["method"],
                "request_body": outcome["request_body"], "_details": details}

    def classify_message(raw_message: str, declared_type: str | None) -> tuple[str, str]:
        """Return (detected type, configured type) and validate the declaration."""
        detected_type = detect_message_type(raw_message)
        if detected_type == "UNKNOWN":
            if looks_like_mx(raw_message):
                try:
                    parse_xml(raw_message)
                except MXParseError as exc:
                    raise HTTPException(422, str(exc)) from exc
                raise HTTPException(422, "Could not identify the ISO 20022 message definition")
            raise HTTPException(422, "Could not identify an MT message type from Block 2 or an MT type line")
        configured_type = resolve_configured_type(detected_type, app.state.mt_config)
        if declared_type:
            declared = declared_type.strip()
            accepted = {detected_type.upper(), configured_type.upper()}
            if declared.upper() not in accepted:
                raise HTTPException(422, f"Message type mismatch: content is {detected_type}, submitted as {declared}")
        return detected_type, configured_type

    async def run_screening(request: Request, raw_message: str, declared_type: str | None) -> dict[str, Any]:
        config = app.state.integration_config
        if not config:
            raise HTTPException(400, "Configure the AML API first")
        detected_type, message_type = classify_message(raw_message, declared_type)
        # Re-parse and apply server-side settings; never trust client-supplied field selections.
        parsed_fields = extract_persisted_fields(raw_message)
        screening_fields = extract_screening_fields(raw_message, message_type, app.state.mt_config)
        screening_fields, bic_details = enrich_screening_fields_with_bics(
            raw_message, message_type, app.state.mt_config,
            app.state.database, screening_fields)
        api_mode = screening_mode(config)
        # The minimum match score comes from message settings (per-type override or global).
        minimum_score = effective_minimum_score(app.state.mt_config, message_type)
        if api_mode == "authenticated":
            url = merge_auth_api(config.get("auth_api"))["screening_request"]["url"]
            method = merge_auth_api(config.get("auth_api"))["screening_request"]["method"]
        else:
            try:
                url = matcher_url(config)
            except MissingServerAddress as exc:
                raise HTTPException(400, str(exc)) from exc
            method = config["alternative_screening_method"]
        if api_mode == "authenticated":
            # What will be sent (the real token is added per call); used if a call fails early.
            auth_cfg = merge_auth_api(config.get("auth_api"))
            request_bodies = [redact_call(build_call(auth_cfg["screening_request"], {
                **base_context(auth_cfg), **field_context(item, minimum_score=minimum_score, message_type=message_type),
                "token": "[token]"}), [auth_cfg.get("password", "")])["body"] for item in screening_fields]
        else:
            request_bodies = [apply_screening_context(build_alternative_mt_aml_request(item["value"], config["alternative_screening_body_template"], minimum_score), item)
                              for item in screening_fields]
        family = "MX" if is_mx_type(message_type) or looks_like_mx(raw_message) else "MT"
        message_info = {"family": family, "detected_type": detected_type, "configured_type": message_type}
        try:
            stored = app.state.database.start_screening(raw_message, parsed_fields, detected_type)
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        duplicate_check, duplicate_brief = check_at_screening(raw_message, app.state.database, stored["message_id"])

        if not screening_fields:
            try:
                app.state.database.finish_batch(stored["message_id"], "CLEAR", 0)
            except DatabaseUnavailable as exc:
                raise HTTPException(503, str(exc)) from exc
            return {
                "success": True,
                "message": message_info,
                "summary": {"response_type": "multi", "request_count": 0, "minimum_score": minimum_score},
                "results": [],
                "bic_details": bic_details,
                "duplicate_check": duplicate_check,
                "persistence": {**stored, "screening_status": "CLEAR", "result_ids": []},
            }

        request_results: list[dict[str, Any]] = []

        for index, (screened_field, request_body) in enumerate(zip(screening_fields, request_bodies), 1):
            single_field = [screened_field]

            try:
                if api_mode == "authenticated":
                    call = await screen_value_call(request, screened_field, minimum_score=minimum_score,
                                                   message_type=message_type, message_id=stored["message_id"])
                    request_body, url, method = call["request_body"], call["endpoint"], call["method"]
                    response_details = {**call, "_details": None}
                    stored_details = call["_details"]
                else:
                    response_details = await unauthenticated_alternative_call(request, url, method, request_body)
                    stored_details = response_details
                persisted = app.state.database.finish_screening(
                    stored["message_id"], stored["message_hash"], response_details["status_code"],
                    stored_details, single_field, parsed_fields, request_body=request_body,
                    screening_profile=api_mode, duplicate_check=duplicate_brief)
                request_results.append({
                    "request_number": index, "api_mode": api_mode, "endpoint": url, "method": method,
                    "screened_field": screened_field,
                    "request_body": request_body, "status_code": response_details["status_code"],
                    "success": response_details["success"], "summary": response_details["summary"],
                    "headers": response_details["headers"], "body": response_details["body"],
                    "auth_flow": response_details.get("auth_flow"),
                    "persistence": persisted,
                })
            except HTTPException as exc:
                try:
                    persisted = app.state.database.finish_screening(
                        stored["message_id"], stored["message_hash"], 0, {}, single_field,
                        parsed_fields, str(exc.detail), request_body, api_mode, duplicate_check=duplicate_brief)
                except DatabaseUnavailable as db_exc:
                    raise HTTPException(503, str(db_exc)) from db_exc
                request_results.append({
                    "request_number": index, "screened_field": screened_field,
                    "api_mode": api_mode, "endpoint": url, "method": method,
                    "request_body": request_body, "status_code": exc.status_code,
                    "success": False, "error": str(exc.detail), "body": None,
                    "persistence": persisted,
                })
            except DatabaseUnavailable as exc:
                raise HTTPException(503, str(exc)) from exc
            except Exception as exc:
                try:
                    persisted = app.state.database.finish_screening(
                        stored["message_id"], stored["message_hash"], 0, {}, single_field,
                        parsed_fields, f"Screening request failed ({type(exc).__name__}).", request_body, api_mode,
                        duplicate_check=duplicate_brief)
                except DatabaseUnavailable as db_exc:
                    raise HTTPException(503, str(db_exc)) from db_exc
                request_results.append({
                    "request_number": index, "screened_field": screened_field,
                    "api_mode": api_mode, "endpoint": url, "method": method,
                    "request_body": request_body, "status_code": 502,
                    "success": False, "error": "AML screening request failed", "body": None,
                    "persistence": persisted,
                })

        statuses = [item["persistence"]["screening_status"] for item in request_results]
        overall_status = "HIT" if "HIT" in statuses else "ERROR" if "ERROR" in statuses else "CLEAR"
        try:
            app.state.database.finish_batch(stored["message_id"], overall_status, len(request_results))
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        if overall_status == "HIT":            # possible match: insert into Oracle now
            app.state.oracle_export.notify_detected(stored["message_id"])
        return {
            "success": all(item["success"] and item["persistence"]["screening_status"] != "ERROR" for item in request_results),
            "message": message_info,
            "summary": {"response_type": "multi", "request_count": len(request_results), "minimum_score": minimum_score},
            "results": request_results,
            "bic_details": bic_details,
            "duplicate_check": duplicate_check,
            "persistence": {**stored, "screening_status": overall_status,
                            "result_ids": [item["persistence"]["result_id"] for item in request_results]},
        }

    @app.post("/api/aml/screen-mt")
    async def screen_mt_message(payload: MTScreeningSubmission, request: Request):
        check_csrf(request)
        require_format(request, "MX" if looks_like_mx(payload.raw_message) else "MT")
        return await run_screening(request, payload.raw_message, payload.message_type)

    @app.post("/api/aml/screen-message")
    async def screen_any_message(payload: MessageScreeningSubmission, request: Request):
        """Screen an MT (FIN) or MX (ISO 20022 XML) message; the type is detected."""
        check_csrf(request)
        require_format(request, "MX" if looks_like_mx(payload.raw_message) else "MT")
        return await run_screening(request, payload.raw_message, payload.message_type)

    @app.post("/api/messages/preview")
    async def preview_message(payload: MessagePreviewRequest, request: Request):
        """Parse a message and show what would be screened, without calling the matcher."""
        check_csrf(request)
        detected_type, message_type = classify_message(payload.raw_message, payload.message_type)
        family = "MX" if looks_like_mx(payload.raw_message) else "MT"
        require_format(request, family)
        setting = (app.state.mt_config.get("types") or {}).get(message_type) or {}
        screening_fields = extract_screening_fields(payload.raw_message, message_type, app.state.mt_config)
        # Same list the screening run uses: party fields, then bank names and countries from BICs.
        screening_fields, _ = enrich_screening_fields_with_bics(
            payload.raw_message, message_type, app.state.mt_config, app.state.database, screening_fields)
        entry = message_catalog().get(message_type) or message_catalog().get(detected_type) or {}
        info: dict[str, Any] = mx_metadata(payload.raw_message) if family == "MX" else {}
        return {
            "family": family,
            "detected_type": detected_type,
            "configured_type": message_type,
            "title": entry.get("title"),
            "enabled": bool(setting.get("enabled")),
            "detect_bic": bool(setting.get("detect_bic")),
            "detect_country": bool(setting.get("detect_country")),
            "minimum_score": effective_minimum_score(app.state.mt_config, message_type),
            "metadata": info,
            "parsed_field_count": len(extract_persisted_fields(payload.raw_message)),
            "screening_fields": screening_fields,
        }

    @app.get("/api/system/overview")
    async def system_overview():
        """One call for the Control Center health tiles."""
        types = (app.state.mt_config.get("types") or {})
        catalog = message_catalog()

        def enabled_in(family: str) -> list[str]:
            return [name for name, setting in types.items()
                    if setting.get("enabled") and (catalog.get(name) or {}).get("family") == family
                    and (setting.get("fields") or setting.get("detect_bic") or setting.get("detect_country"))]

        sftp_cfg = load_sftp_config()
        patterns = [item.strip().lower() for item in str(sftp_cfg.get("file_pattern", "")).split(",") if item.strip()]
        accepts_xml = any(pattern.endswith(".xml") or pattern == "*" for pattern in patterns)
        mx_enabled = enabled_in("MX")
        warnings = []
        if mx_enabled and not accepts_xml:
            warnings.append("MX rules are enabled but the SFTP file pattern does not include *.xml, "
                            "so XML files in the inbox are not picked up.")
        return {
            "matcher": {"url": safe_matcher_url(app.state.integration_config),
                        "method": (app.state.integration_config or {}).get("alternative_screening_method")},
            "rules": {"minimum_score": app.state.mt_config.get("minimum_score", 85),
                      "mt_enabled": enabled_in("MT"), "mx_enabled": mx_enabled,
                      "catalog_mt": sum(1 for item in catalog.values() if item.get("family") == "MT"),
                      "catalog_mx": sum(1 for item in catalog.values() if item.get("family") == "MX")},
            "sftp": {"enabled": bool(sftp_cfg.get("enabled", True)), "host": sftp_cfg.get("host"),
                     "auto_poll": bool(sftp_cfg.get("auto_poll")),
                     "auto_poll_running": app.state.sftp_poller.is_running,
                     "poll_interval_seconds": sftp_cfg.get("poll_interval_seconds"),
                     "accepts_xml": accepts_xml,
                     "stats": history_tracker.stats()},
            "screening": {"mode": screening_mode(app.state.integration_config),
                          "token": app.state.auth_gateway.token_status()
                          if hasattr(app.state, "auth_gateway") else {"has_token": False}},
            "duplicates": duplicate_summary(),
            "warnings": warnings,
        }

    def pipeline_health() -> dict[str, Any]:
        """Look at the last 24 hours of processed files: errors and messages stuck on hold."""
        now = time.time()
        recent = [r for r in history_tracker.records if now - float(r.get("timestamp") or 0) <= 86400]
        errors = sum(1 for r in recent if r.get("status") == "ERROR")
        held = [r for r in history_tracker.records if r.get("review_state") == "PENDING"]
        stale = [r for r in held if now - float(r.get("timestamp") or now) > 4 * 3600]
        issues = []
        if recent and errors / len(recent) >= 0.2:
            issues.append(f"{errors} of {len(recent)} files in the last 24 h ended in error")
        if stale:
            issues.append(f"{len(stale)} message(s) on hold for more than 4 hours")
        last = max((float(r.get("timestamp") or 0) for r in history_tracker.records), default=None)
        state = "bad" if recent and errors == len(recent) and len(recent) >= 3 else ("warn" if issues else "ok")
        if not issues:
            detail = f"{len(recent)} file(s) in the last 24 h, no problems" if recent else "No files in the last 24 h"
        else:
            detail = issues[0]
        return {"state": state, "detail": detail, "issues": issues, "recent": len(recent), "recent_errors": errors,
                "on_hold": len(held), "on_hold_stale": len(stale), "last_file": last}

    app.state.started_at = time.time()

    def record_outcome(record: dict[str, Any]) -> str:
        """released | hold | rejected | error, from an SFTP history record."""
        if record.get("review_state") == "PENDING":
            return "hold"
        status = str(record.get("status") or "").upper()
        if status == "CLEAN":
            return "released"
        if status == "BLOCKED":
            return "rejected"
        if status == "ERROR":
            return "error"
        return "hold"

    @app.get("/api/system/monitor")
    async def system_monitor():
        """Read-only monitoring data for the Control Center."""
        now = time.time()
        records = list(history_tracker.records)
        hour_start = int(now // 3600) * 3600
        hours = [{"start": hour_start - 3600 * (23 - i), "released": 0, "hold": 0, "rejected": 0, "error": 0} for i in range(24)]
        first = hours[0]["start"]
        local = time.localtime(now)
        midnight = time.mktime((local.tm_year, local.tm_mon, local.tm_mday, 0, 0, 0, 0, 0, -1))
        today = {"received": 0, "released": 0, "hold": 0, "rejected": 0, "error": 0, "hits": 0}
        for record in records:
            stamp = float(record.get("timestamp") or 0)
            outcome = record_outcome(record)
            if stamp >= first:
                hours[min(23, int((stamp - first) // 3600))][outcome] += 1
            if stamp >= midnight:
                today["received"] += 1
                today[outcome] += 1
                today["hits"] += int(record.get("detections_count") or 0)
        waiting = sorted((r for r in records if r.get("review_state") == "PENDING"), key=lambda r: float(r.get("timestamp") or now))
        recent = [{"time": r.get("timestamp"), "file": r.get("filename"), "type": r.get("message_type"),
                   "io": r.get("message_io"), "outcome": record_outcome(r), "hits": int(r.get("detections_count") or 0),
                   "country": ((r.get("country_check") or {}).get("headline") if isinstance(r.get("country_check"), dict) else None)}
                  for r in records[:8]]
        country = None
        try:
            country = (await asyncio.to_thread(app.state.database.recent_country_detections, 1)).get("stats")
        except Exception:
            country = None
        types = app.state.mt_config.get("types") or {}
        return {
            "now": now,
            "server": {"started_at": app.state.started_at, "uptime_seconds": now - app.state.started_at},
            "hours": hours,
            "today": today,
            "review": {"waiting": len(waiting), "oldest": float(waiting[0].get("timestamp")) if waiting else None},
            "last_file": max((float(r.get("timestamp") or 0) for r in records), default=None),
            "recent": recent,
            "totals": history_tracker.stats(),
            "duplicates": (duplicate_summary().get("stats") or {}),
            "country": country,
            "screening": {"mode": screening_mode(app.state.integration_config),
                          "types_screened": sum(1 for s in types.values() if s.get("enabled")),
                          "minimum_score": app.state.mt_config.get("minimum_score", 85)},
        }

    @app.get("/api/system/activity")
    async def system_activity(period: str = Query("day"), start: str | None = Query(None), end: str | None = Query(None)):
        """Screened messages per hour or day for the Control Center chart (read-only)."""
        try:
            win = activity_periods.window(period, start, end)
        except activity_periods.PeriodError as exc:
            raise HTTPException(422, str(exc)) from exc
        try:
            rows = await asyncio.to_thread(app.state.database.activity_by_hour, win["since"], win["until"])
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        buckets = activity_periods.fold(rows, win)
        totals = {key: sum(bucket[key] for bucket in buckets) for key in activity_periods.OUTCOMES}
        return {"period": period, "bucket": win["bucket"], "since": win["since"].timestamp(),
                "until": win["until"].timestamp(), "buckets": buckets, "totals": totals}

    @app.get("/api/system/health")
    async def system_health():
        """Live checks that really touch the SFTP server, plus message-flow signals."""
        config = load_sftp_config()
        try:
            sftp = await asyncio.wait_for(asyncio.to_thread(sftp_health, config, app.state.sftp_poller), timeout=20)
        except asyncio.TimeoutError:
            sftp = {"state": "bad", "value": "Not connected", "connected": False,
                    "detail": f"No answer from {config.get('host')} within 20 s", "issues": []}
        return {"checked_at": time.time(), "sftp": sftp, "pipeline": pipeline_health()}

    DUPLICATE_SIGNALS = ("field_match_enabled", "pde_pdm_enabled")

    def duplicate_summary() -> dict[str, Any]:
        try:
            rules_now = dict(load_duplicate_rules())
        except Exception:
            rules_now = {}
        return {"policy": rules_now.get("policy_action"),
                "lookback_window_days": rules_now.get("lookback_window_days"),
                "signals_on": sum(1 for key in DUPLICATE_SIGNALS if rules_now.get(key, True) is not False),
                "signals_total": len(DUPLICATE_SIGNALS),
                "stats": duplicate_registry.stats()}

    @app.get("/api/database/status")
    async def get_database_status():
        return app.state.database.connection_status()

    @app.get("/api/risk-countries")
    async def list_risk_countries(category: str = Query(default="", pattern=r"^(|Black List|Grey List)$"),
                                   q: str = Query(default="", max_length=200)):
        try:
            return app.state.database.list_risk_countries(category=category, query=q)
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.post("/api/risk-countries")
    async def add_risk_country(payload: RiskCountryCreate, request: Request):
        check_csrf(request)
        try:
            added = app.state.database.add_risk_country(payload.model_dump())
            app.state.country_detection.invalidate()
            return added
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.delete("/api/risk-countries/{country_id}")
    async def delete_risk_country(country_id: int, request: Request,
                                  identity: Identity = Depends(current_identity)):
        check_csrf(request)
        try:
            deleted = await asyncio.to_thread(app.state.database.delete_risk_country, country_id)
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        if deleted is None:
            raise HTTPException(404, "The country is not on the risk list any more.")
        app.state.country_detection.invalidate()
        diagnostics_logger.info("risk_country_deleted country_id=%s iso2=%s category=%s by=%s",
                                deleted["country_id"], deleted["iso_alpha2"], deleted["risk_category"],
                                identity.username)
        return {"deleted": True, "country": deleted}

    # ── High-risk country automatic updates ────────────────────────────────────
    def sync_error(exc: Exception) -> HTTPException:
        if isinstance(exc, risk_country_sync.SyncError):
            return HTTPException(422, str(exc))
        if isinstance(exc, DatabaseUnavailable):
            return HTTPException(503, str(exc))
        if isinstance(exc, SQLAlchemyError):
            return HTTPException(503, f"The database could not be read ({type(exc).__name__}).")
        return HTTPException(500, f"{type(exc).__name__}: {exc}")

    def sync_meta() -> dict[str, Any]:
        return {"categories": list(risk_country_sync.CATEGORIES), "levels": list(risk_country_sync.LEVELS),
                "frequencies": list(risk_country_sync.FREQUENCIES), "default_source": risk_country_sync.DEFAULT_SOURCE}

    @app.get("/api/risk-sync")
    async def risk_sync_settings():
        sync = app.state.risk_sync
        status = await asyncio.to_thread(sync.status)
        return {"config": sync.settings.load(), "status": status, **sync_meta()}

    @app.post("/api/risk-sync/config")
    async def save_risk_sync(request: Request, payload: dict[str, Any] = Body(...)):
        check_csrf(request)
        sync = app.state.risk_sync
        try:
            saved = await asyncio.to_thread(sync.settings.save, payload)
        except risk_country_sync.SyncError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, f"Could not save the update settings: {exc}") from exc
        return {"saved": True, "config": saved, "status": await asyncio.to_thread(sync.status)}

    @app.post("/api/risk-sync/test")
    async def test_risk_sync_source(request: Request, payload: dict[str, Any] = Body(...)):
        """Download and read one source (as typed on the page, saved or not); changes nothing."""
        check_csrf(request)
        sync = app.state.risk_sync
        config = {**sync.settings.load(), **{k: payload[k] for k in ("timeout_seconds", "proxy", "verify_tls")
                                              if k in payload}}
        try:
            config = risk_country_sync.clean_config({}, config)
            return await asyncio.to_thread(sync.check_source, payload.get("source") or {}, config)
        except Exception as exc:
            raise sync_error(exc) from exc

    @app.post("/api/risk-sync/run")
    async def run_risk_sync(request: Request, payload: dict[str, Any] = Body(default={})):
        """Update now. ``preview`` shows the changes without saving; ``sources`` limits it to some sources."""
        check_csrf(request)
        sync = app.state.risk_sync
        preview = bool(payload.get("preview"))
        only = [str(item) for item in payload.get("sources") or []] or None
        try:
            user = current_identity(request).username
        except HTTPException:
            user = None
        try:
            return await asyncio.to_thread(sync.run, "preview" if preview else "manual", user, preview, only)
        except Exception as exc:
            raise sync_error(exc) from exc

    @app.post("/api/risk-sync/import")
    async def import_risk_list(request: Request, payload: dict[str, Any] = Body(...)):
        """Update from a list pasted or uploaded by hand (sites that block automated downloads)."""
        check_csrf(request)
        try:
            user = current_identity(request).username
        except HTTPException:
            user = None
        try:
            return await asyncio.to_thread(app.state.risk_sync.import_list, str(payload.get("source") or ""),
                                           str(payload.get("content") or ""), str(payload.get("filename") or ""),
                                           user, bool(payload.get("preview")))
        except Exception as exc:
            raise sync_error(exc) from exc

    @app.get("/api/risk-sync/status")
    async def risk_sync_status():
        return await asyncio.to_thread(app.state.risk_sync.status)

    @app.get("/api/risk-sync/runs")
    async def risk_sync_runs(limit: int = Query(50, ge=1, le=500),
                             status: str | None = Query(None, pattern=r"^(RUNNING|OK|PARTIAL|FAILED)$"),
                             trigger: str | None = Query(None, pattern=r"^(manual|scheduled|import)$")):
        try:
            return {"items": await asyncio.to_thread(app.state.risk_sync.runs, limit, status, trigger)}
        except Exception as exc:
            raise sync_error(exc) from exc

    @app.get("/api/risk-sync/runs/{run_id}")
    async def risk_sync_run(run_id: int):
        try:
            detail = await asyncio.to_thread(app.state.risk_sync.run_detail, run_id)
        except Exception as exc:
            raise sync_error(exc) from exc
        if not detail:
            raise HTTPException(404, "Update not found.")
        return detail

    @app.get("/api/risk-sync/changes")
    async def risk_sync_changes(limit: int = Query(200, ge=1, le=1000),
                                action: str | None = Query(None, pattern=r"^(ADDED|UPDATED|REACTIVATED|REMOVED|SKIPPED)$"),
                                q: str = Query("", max_length=100)):
        try:
            return {"items": await asyncio.to_thread(app.state.risk_sync.changes, limit, action, q)}
        except Exception as exc:
            raise sync_error(exc) from exc

    # ── Local Country Detection ────────────────────────────────────────────────
    @app.get("/api/country-detection")
    async def get_country_detection():
        service = app.state.country_detection
        config = await asyncio.to_thread(service.settings, True)
        try:
            overview = await asyncio.to_thread(service.overview)
            error = None
        except DatabaseUnavailable as exc:
            overview, error = None, str(exc)
        return {"config": config, "storage": service.storage, "overview": overview, "error": error}

    @app.post("/api/country-detection")
    async def save_country_detection(request: Request, payload: dict = Body(...),
                                     session: UserSession = Depends(current_session)):
        check_csrf(request)
        service = app.state.country_detection
        saved = await asyncio.to_thread(service.save_settings, payload, session.username)
        return {"saved": True, "config": saved, "storage": service.storage}

    @app.post("/api/country-detection/test")
    async def test_country_detection(request: Request, payload: dict = Body(...)):
        """Run detection on a pasted message with the saved, or the given unsaved, settings."""
        check_csrf(request)
        raw = str(payload.get("raw_message") or "")
        if not raw.strip():
            raise HTTPException(422, "Paste a SWIFT MT or MX message to test.")
        if len(raw) > 200_000:
            raise HTTPException(413, "The message is too large to test.")
        try:
            return await asyncio.to_thread(app.state.country_detection.detect, raw, payload.get("config"))
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.get("/api/country-detection/aliases")
    async def list_country_aliases():
        try:
            return {"items": await asyncio.to_thread(app.state.database.list_country_aliases)}
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.post("/api/country-detection/aliases")
    async def add_country_alias(request: Request, payload: dict = Body(...),
                                session: UserSession = Depends(current_session)):
        check_csrf(request)
        try:
            return await asyncio.to_thread(app.state.country_detection.add_alias, str(payload.get("iso2") or ""),
                                           str(payload.get("alias") or ""), str(payload.get("alias_type") or "NAME"),
                                           session.username)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.delete("/api/country-detection/aliases/{alias_id}")
    async def delete_country_alias(alias_id: int, request: Request):
        check_csrf(request)
        try:
            deleted = await asyncio.to_thread(app.state.country_detection.delete_alias, alias_id)
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        if not deleted:
            raise HTTPException(404, "Alias not found.")
        return {"deleted": True}

    @app.get("/api/country-detection/recent")
    async def recent_country_detections(limit: int = Query(default=25, ge=1, le=200)):
        try:
            return await asyncio.to_thread(app.state.database.recent_country_detections, limit)
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.get("/api/bic-directory")
    async def list_bic_directory(
        q: str = Query(default=""),
        query: str = Query(default=""),
        country: str = Query(default=""),
        branch_type: str = Query(default=""),
        limit: int = Query(default=50, ge=1, le=100),
        offset: int = Query(default=0, ge=0)
    ):
        search_term = q or query
        try:
            return app.state.database.list_bic_directory(
                query=search_term, country=country, branch_type=branch_type, limit=limit, offset=offset
            )
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc

    BIC_UPLOAD_LIMIT = 600 * 1024 * 1024        # the full SWIFTRef file is about 100-200 MB

    @app.post("/api/bic-directory/import")
    async def import_bic_directory_file(request: Request, filename: str = Query(default="", max_length=255)):
        """Load a SWIFTRef BIC directory TXT file sent as the raw request body; replaces the directory."""
        from . import import_bic_directory as bic_import
        check_csrf(request)
        if not filename.lower().endswith((".txt", ".tsv", ".dat")):
            raise HTTPException(422, "Choose the BIC directory TXT file from SWIFTRef (a .txt file).")
        declared = int(request.headers.get("content-length") or 0)
        if declared > BIC_UPLOAD_LIMIT:
            raise HTTPException(413, "The file is larger than 600 MB.")
        handle = tempfile.NamedTemporaryFile(prefix="bicdir-", suffix=".txt", delete=False)
        size = 0
        try:
            with handle:
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > BIC_UPLOAD_LIMIT:
                        raise HTTPException(413, "The file is larger than 600 MB.")
                    handle.write(chunk)
            if not size:
                raise HTTPException(422, "The file is empty.")
            identity = resolve_identity(request)
            try:
                stats = await asyncio.to_thread(bic_import.import_bic_file, handle.name, app.state.settings)
            except bic_import.BicFileError as exc:
                raise HTTPException(422, str(exc)) from exc
            except Exception as exc:                                    # database errors: no details to the browser
                diagnostics_logger.warning("bic_directory_import_failed file=%s error=%s", filename, type(exc).__name__)
                raise HTTPException(503, "The BIC directory could not be loaded into the database. "
                                         "The previous directory is unchanged.") from exc
            app.state.country_detection.invalidate()     # country checks use the new file straight away
            diagnostics_logger.info("bic_directory_import user=%s file=%s bytes=%d records=%d skipped=%d",
                                    identity.username if identity else "-", filename, size,
                                    stats["total_records"], stats["skipped_lines"])
            return {"file": filename, "bytes": size, **stats}
        finally:
            try:
                os.unlink(handle.name)
            except OSError:
                pass

    @app.get("/api/bic-directory/{bic_id}")
    async def get_bic_detail(bic_id: int):
        try:
            stored = app.state.database.get_bic_detail(bic_id)
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        if stored is None:
            raise HTTPException(404, "BIC Directory record not found")
        return stored

    @app.post("/api/mt-bic-detect")
    async def detect_mt_message_bics(payload: MTBICDetectRequest, request: Request):
        check_csrf(request)
        return {"items": detect_message_bics(payload.raw_message, app.state.database)}

    @app.get("/api/mt-messages")
    async def list_stored_mt_messages(limit: int = Query(default=50, ge=1, le=100),
                                      offset: int = Query(default=0, ge=0)):
        try:
            return app.state.database.list_messages(limit=limit, offset=offset)
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.get("/api/mt-messages/{message_id}")
    async def get_stored_mt_message(message_id: int, request: Request):
        try:
            stored = app.state.database.get_message(message_id)
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        if stored is None:
            raise HTTPException(404, "Stored SWIFT message not found")
        require_format(request, message_family((stored.get("message") or {}).get("message_type")))
        return stored

    @app.get("/api/mt-messages/{message_id}/duplicate-check")
    async def stored_message_duplicate_check(message_id: int, request: Request):
        """Live duplicate check of a stored message against the other stored messages."""
        try:
            stored = app.state.database.get_result_message(message_id)
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        if stored is None:
            raise HTTPException(404, "Stored SWIFT message not found")
        require_format(request, message_family(stored.get("message_type")))
        return analyze_duplicate(stored["raw_message"], app.state.database, message_id=message_id)

    # ── Message formats a user may work with (MT, MX or both) ─────────────────────
    def allowed_formats(request: Request) -> set[str]:
        identity = resolve_identity(request)
        if identity is None:                     # internal calls without a signed-in user
            return {"MT", "MX"}
        return message_formats(identity.role, identity.permissions)

    def require_format(request: Request, family: str) -> None:
        allowed = allowed_formats(request)
        if family not in allowed:
            only = " and ".join(sorted(allowed)) or "no"
            raise HTTPException(403, f"Your account may only work with {only} messages, not {family}. "
                                     "Ask an administrator to change your message formats.")

    def scope_filters(request: Request, filters: dict[str, Any]) -> dict[str, Any]:
        """Limit a case search to the user's formats: one format allowed -> only that format."""
        allowed = allowed_formats(request)
        if len(allowed) == 2:
            return filters
        family = next(iter(allowed))
        asked = filters.get("message_family")
        if asked and asked != family:
            raise HTTPException(403, f"Your account may only see {family} messages.")
        return {**filters, "message_family": family}

    def add_case_status(items: list[dict[str, Any]]) -> None:
        """One case status per row; held messages also say whether a person may release / block them."""
        held = {str(record["message_id"]): record for record in history_tracker.pending_reviews()
                if record.get("message_id") is not None}
        for item in items:
            record = held.get(str(item.get("message_id")))
            item["case_status"] = case_filters.case_status(item.get("screening_status"), item.get("decision_event"),
                                                           record is not None)
            if record is not None:
                item["hold_record_id"] = record.get("id")
                try:
                    item["manual_decision"] = bool(app.state.bankbi_decisions.manual_allowed(record))
                except Exception:
                    item["manual_decision"] = False

    @app.get("/api/cases")
    async def search_cases(request: Request,
                           q: str = Query(default="", max_length=256),
                           status: str = Query(default="", pattern=r"^(|HIT|CLEAR|ERROR|hit|clear|error)$"),
                           limit: int = Query(default=10, ge=1, le=100),
                           offset: int = Query(default=0, ge=0),
                           duplicates: bool = Query(default=False),
                           sort: str = Query(default="", max_length=30),
                           dir: str = Query(default="desc", pattern=r"^(asc|desc)$"),
                           waiting: bool = Query(default=False)):
        """One row per case (payment message); the same filters as the result search."""
        if sort and sort not in case_filters.CASE_SORT_COLUMNS:
            raise HTTPException(422, "This column cannot be sorted.")
        try:
            filters = scope_filters(request, case_filters.clean_filters(
                {key: value for key, value in request.query_params.items() if key in case_filters.FIELDS}))
            ids = None
            if waiting:
                ids = [int(record["message_id"]) for record in history_tracker.pending_reviews()
                       if str(record.get("message_id") or "").isdigit()]
            data = await asyncio.to_thread(app.state.database.search_cases, q, status, limit, offset, duplicates,
                                           filters, sort or None, dir, ids)
        except case_filters.FilterError as exc:
            raise HTTPException(422, str(exc)) from exc
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        add_case_status(data.get("items") or [])
        return data

    @app.get("/api/screening-results/filters")
    async def screening_result_filters(request: Request):
        """The filter fields the Case results page can offer (users choose which ones they show)."""
        fields = case_filters.catalog()
        if len(allowed_formats(request)) < 2:          # one format only: nothing to choose
            fields = [field for field in fields if field["id"] != "message_family"]
        return {"fields": fields, "default_fields": case_filters.DEFAULT_FIELDS,
                "groups": case_filters.GROUPS, "formats": sorted(allowed_formats(request))}

    @app.get("/api/screening-results")
    async def search_screening_results(request: Request,
                                       q: str = Query(default="", max_length=256),
                                       status: str = Query(default="", pattern=r"^(|HIT|CLEAR|ERROR|hit|clear|error)$"),
                                       limit: int = Query(default=25, ge=1, le=100),
                                       offset: int = Query(default=0, ge=0),
                                       duplicates: bool = Query(default=False),
                                       sort: str = Query(default="", max_length=30),
                                       dir: str = Query(default="desc", pattern=r"^(asc|desc)$"),
                                       waiting: bool = Query(default=False)):
        if sort and sort not in case_filters.SORT_COLUMNS:
            raise HTTPException(422, "This column cannot be sorted.")
        try:
            filters = case_filters.clean_filters(
                {key: value for key, value in request.query_params.items() if key in case_filters.FIELDS})
        except case_filters.FilterError as exc:
            raise HTTPException(422, str(exc)) from exc
        filters = scope_filters(request, filters)
        try:
            extra = {"filters": filters} if filters else {}     # stores without filter support still work
            if sort:
                extra.update(sort=sort, direction=dir)
            if waiting:                                         # only cases waiting for a decision (on hold)
                extra["message_ids"] = [int(record["message_id"]) for record in history_tracker.pending_reviews()
                                        if str(record.get("message_id") or "").isdigit()]
            data = app.state.database.search_results(query=q, status=status, limit=limit, offset=offset,
                                                     duplicates_only=duplicates, **extra)
        except case_filters.FilterError as exc:
            raise HTTPException(422, str(exc)) from exc
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        add_case_status(data.get("items") or [])
        return data

    @app.get("/api/screening-results/{result_id}")
    async def get_screening_result(result_id: int, request: Request):
        try:
            stored = app.state.database.get_result(result_id)
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        if stored is None:
            raise HTTPException(404, "Stored screening result not found")
        require_format(request, message_family((stored.get("message") or {}).get("message_type")))
        return stored

    @app.post("/api/auth/logout")
    async def logout(request: Request, response: Response):
        check_csrf(request)
        sid = request.cookies.get(settings.session_cookie_name)
        if sid: app.state.sessions.delete(sid)
        clear_session_cookie(response)
        return {"logged_out": True}

    # ── SFTP Integration Routes ────────────────────────────────────────────────
    @app.get("/api/sftp/config")
    async def get_sftp_config():
        config = load_sftp_config()
        return {
            "config": mask_sftp_config(config),
            "auto_poll_running": app.state.sftp_poller.is_running,
            "stats": history_tracker.stats(),
        }

    @app.post("/api/sftp/config")
    async def save_sftp_config_endpoint(payload: SFTPConfigUpdate, request: Request):
        check_csrf(request)
        data = payload.model_dump(exclude_unset=True)
        for key in ("password", "private_key"):
            if key in data and (data[key] is None or data[key] in ("••••••••", "***", "")):
                del data[key]
        saved = save_sftp_config(data)
        if saved.get("enabled") and saved.get("auto_poll"):
            if not app.state.sftp_poller.is_running:
                app.state.sftp_poller.start()
        else:
            if app.state.sftp_poller.is_running:
                app.state.sftp_poller.stop()
        return {
            "saved": True,
            "config": mask_sftp_config(saved),
            "auto_poll_running": app.state.sftp_poller.is_running,
            "stats": history_tracker.stats(),
        }

    @app.post("/api/sftp/test")
    async def test_sftp_endpoint(payload: SFTPTestRequest, request: Request):
        check_csrf(request)
        current = load_sftp_config()
        test_cfg = deepcopy(current)
        draft = payload.model_dump(exclude_unset=True)
        server = draft.pop("server", None)
        for key, val in draft.items():
            if key == "swift_server":
                test_cfg["swift_server"] = clean_swift_server(val, current.get("swift_server"))
            elif val is not None and not (key in ("password", "private_key", "private_key_passphrase")
                                          and val in ("••••••••", "***", "")):
                test_cfg[key] = val
        if server == "swift":
            if not clean_swift_server(test_cfg.get("swift_server"))["host"]:
                raise HTTPException(422, "Enter the SWIFT server host first.")
            return await asyncio.to_thread(check_sftp_connection, test_cfg, "swift")
        if two_server_mode(test_cfg):
            return await asyncio.to_thread(check_sftp_connection, test_cfg, "core")
        return await asyncio.to_thread(check_sftp_connection, test_cfg)

    @app.post("/api/sftp/archive/cleanup")
    async def cleanup_sftp_archive(request: Request, dry_run: bool = False,
                                   session: UserSession = Depends(current_admin)):
        """Apply the archive retention now. ?dry_run=true only counts the files."""
        check_csrf(request)
        result = await asyncio.to_thread(run_archive_cleanup, None, dry_run=dry_run, force=True)
        if not dry_run and result.get("success"):
            poller = app.state.sftp_poller
            poller.last_cleanup_time = result.get("ran_at")
            poller.last_cleanup_result = result
        return result

    @app.get("/api/sftp/archive/cleanup")
    async def last_sftp_archive_cleanup():
        poller = app.state.sftp_poller
        return {"last_run": poller.last_cleanup_time, "result": poller.last_cleanup_result}

    @app.post("/api/sftp/sync")
    async def sync_sftp(request: Request):
        check_csrf(request)
        result = await sync_sftp_inbox(app.state)
        app.state.sftp_poller.record_sync(result)
        return result

    @app.get("/api/sftp/files")
    def list_sftp_inbox_files():  # sync: FastAPI runs it in a worker thread
        config = load_sftp_config()
        if not config.get("enabled", True):
            return {"success": False, "files": [], "count": 0, "message": "SFTP is disabled"}
        # Both inboxes: Core to SWIFT (core banking server) and SWIFT to Core
        # (the SWIFT server in two-server mode, otherwise the same server).
        connections = GatewayConnections(config)
        try:
            connections.connect()
            folders = gateway_folders(config)
            patterns = [p.strip() for p in config.get("file_pattern", "*.txt,*.fin,*.swift,*.mt").split(",") if p.strip()]
            inboxes = dict.fromkeys((folders[role], folder_server(config, role)) for role in ("input_dir", "swift_to_core_dir"))
            files, found = [], False
            for source_dir, server in inboxes:
                wrapper = connections.on(server)
                if wrapper.dir_exists(source_dir):
                    found = True
                    files.extend({**item, "source_dir": source_dir, "server": server}
                                 for item in wrapper.list_files(source_dir, patterns))
            if not found:
                return {"success": False, "files": [], "count": 0,
                        "message": f"Neither SFTP input directory exists: '{folders['input_dir']}', '{folders['swift_to_core_dir']}'"}
            return {"success": True, "files": files, "count": len(files),
                    "two_server_mode": connections.two_servers}
        except Exception as exc:
            return {"success": False, "files": [], "count": 0, "message": str(exc)}
        finally:
            connections.close()

    @app.get("/api/sftp/history")
    async def get_sftp_history(limit: int = Query(default=50, ge=1, le=500),
                               offset: int = Query(default=0, ge=0)):
        return {
            "records": history_tracker.get_records(limit=limit, offset=offset),
            "total": history_tracker.total_count(),
            "stats": history_tracker.stats(),
        }

    @app.get("/api/sftp/review-queue")
    async def get_sftp_review_queue(decided_limit: int = Query(default=50, ge=0, le=500)):
        """Held messages and their BankBI state, plus the latest decisions (audit)."""
        strip = lambda record: {key: value for key, value in record.items() if key != "screening_report"}
        return {"records": [strip(record) for record in history_tracker.pending_reviews()],
                "decided": [strip(record) for record in history_tracker.decided_reviews(decided_limit)],
                "bankbi": app.state.bankbi_decisions.status()}

    @app.post("/api/sftp/review-queue/check")
    async def check_bankbi_decisions(request: Request):
        """Read the BankBI decisions now instead of waiting for the next round."""
        check_csrf(request)
        try:
            result = await asyncio.to_thread(app.state.bankbi_decisions.run_once, True)
        except Exception as exc:
            raise export_error(exc) from exc
        return {**result, "bankbi": app.state.bankbi_decisions.status()}

    @app.post("/api/sftp/review/{record_id}")
    async def decide_sftp_review(record_id: str, request: Request,
                                 identity: Identity = Depends(current_identity)):
        """Manual decision: only for held messages BankBI does not decide (no possible match)."""
        check_csrf(request)
        payload = await request.json()
        action = str(payload.get("action", "")).lower()
        if action not in {"release", "block"}:
            raise HTTPException(422, "Action must be 'release' or 'block'")
        record = history_tracker.get_record(record_id)
        if record is None or record.get("review_state") != "PENDING":
            raise HTTPException(404, "Pending SFTP review was not found")
        held_type = record.get("message_type")
        if not held_type and str(record.get("message_id") or "").isdigit():
            held = await asyncio.to_thread(app.state.database.get_result_message, int(record["message_id"]))
            held_type = (held or {}).get("message_type")
        if held_type:
            require_format(request, message_family(held_type))
        if not await asyncio.to_thread(app.state.bankbi_decisions.manual_allowed, record):
            raise HTTPException(409, "This message is decided in BankBI (PIO_AML_CUSTOMERS.FINAL_STATUS). "
                                     "Case Results is for viewing and audit only.")
        try:
            updated = await asyncio.to_thread(route_held_record, record_id, action, identity.username,
                                              {"decision_source": "MANUAL"})
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(502, f"Could not route reviewed message: {exc}") from exc
        if record.get("message_id") is not None:
            await asyncio.to_thread(app.state.database.record_event, int(record["message_id"]),
                                    "MANUAL_RELEASED" if action == "release" else "MANUAL_BLOCKED",
                                    f"{'Released' if action == 'release' else 'Blocked'} by {identity.username} "
                                    f"(no possible match, so not decided in BankBI).")
        return {"success": True, "record": updated}

    @app.post("/api/sftp/poll/toggle")
    async def toggle_sftp_poll(request: Request):
        check_csrf(request)
        config = load_sftp_config()
        new_state = not config.get("auto_poll", False)
        config["auto_poll"] = new_state
        save_sftp_config(config)
        if new_state:
            app.state.sftp_poller.start()
        else:
            app.state.sftp_poller.stop()
        return {
            "auto_poll": new_state,
            "auto_poll_running": app.state.sftp_poller.is_running
        }

    @app.post("/api/sftp/directories/create")
    async def create_sftp_directories(request: Request):
        check_csrf(request)
        config = load_sftp_config()
        return await asyncio.to_thread(ensure_remote_directories, config)

    # ── Duplicate Detection Routes ─────────────────────────────────────────────
    @app.post("/api/duplicate-check")
    async def check_duplicate(payload: DuplicateCheckRequest, request: Request):
        check_csrf(request)
        return analyze_duplicate(payload.raw_message, database_store=app.state.database, rules=payload.rules)

    @app.get("/api/duplicate-rules")
    async def get_duplicate_rules():
        return load_duplicate_rules()

    @app.put("/api/duplicate-rules")
    @app.post("/api/duplicate-rules")
    async def update_duplicate_rules(payload: DuplicateRulesUpdate, request: Request):
        check_csrf(request)
        saved = save_duplicate_rules(payload.model_dump())
        return {"saved": True, "rules": saved}

    @app.get("/api/duplicate-registry")
    async def get_duplicate_registry(limit: int = Query(default=50, ge=1, le=200),
                                     offset: int = Query(default=0, ge=0)):
        return {
            "records": duplicate_registry.get_records(limit=limit, offset=offset),
            "total": duplicate_registry.total_count(),
            "stats": duplicate_registry.stats(),
        }

    @app.get("/api/duplicate-registry/stats")
    async def get_duplicate_registry_stats():
        return duplicate_registry.stats()

    # ── Application user management ───────────────────────────────────────────
    @app.get("/api/users")
    async def list_users(session: UserSession = Depends(current_admin)):
        try:
            users = app.state.users.list_users()
        except UserStoreUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        return {"users": users, "degraded": app.state.users.degraded,
                "degraded_reason": app.state.users.degraded_reason,
                "current_user_id": session.user_id}

    @app.post("/api/users")
    async def create_user(payload: UserCreateRequest, request: Request,
                          session: UserSession = Depends(current_admin)):
        check_csrf(request)
        try:
            user = app.state.users.create_user(username=payload.username, password=payload.password,
                                               display_name=payload.display_name, email=payload.email,
                                               role=normalize_role(payload.role),
                                               permissions=payload.permissions)
        except UserStoreUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        except UserStoreError as exc:
            raise HTTPException(400, str(exc)) from exc
        return {"user": user, "created": True}

    @app.patch("/api/users/{user_id}")
    async def update_user(user_id: int, payload: UserUpdateRequest, request: Request,
                          session: UserSession = Depends(current_admin)):
        check_csrf(request)
        if payload.role is not None:
            payload.role = normalize_role(payload.role)
        # Never allow the last active administrator to be demoted or disabled.
        if user_id == session.user_id and (payload.role is not None and payload.role != ROLE_ADMIN
                                          or payload.is_active is False):
            raise HTTPException(400, "You cannot remove your own administrator access.")
        if (payload.role is not None and payload.role != ROLE_ADMIN) or payload.is_active is False:
            if app.state.users.get_user_by_id(user_id) and \
                    app.state.users.get_user_by_id(user_id)["role"] == ROLE_ADMIN and \
                    app.state.users.count_active_admins() <= 1:
                raise HTTPException(400, "At least one active administrator must remain.")
        try:
            user = app.state.users.update_user(
                user_id, display_name=payload.display_name, email=payload.email,
                role=payload.role, is_active=payload.is_active, password=payload.password,
                permissions=payload.permissions)
        except UserStoreUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        except UserStoreError as exc:
            raise HTTPException(400, str(exc)) from exc
        forget_user(user_id)
        if payload.is_active is False or payload.password:
            end_sessions(user_id, "admin")                    # deactivated or new password: sign out everywhere
        return {"user": user, "updated": True}

    @app.get("/api/users/sessions")
    async def list_active_sessions():
        """Who is signed in now (one session per user)."""
        reader = getattr(app.state.sessions, "active_sessions", None)
        return {"sessions": reader() if reader else []}

    @app.post("/api/users/{user_id}/sign-out")
    async def sign_user_out(user_id: int, request: Request, identity: Identity = Depends(current_identity)):
        check_csrf(request)
        if user_id == identity.user_id:
            raise HTTPException(400, "Use Log Out to end your own session.")
        ended = end_sessions(user_id, "admin")
        diagnostics_logger.info("session_ended_by_admin user_id=%s by=%s ended=%d", user_id, identity.username, ended)
        return {"ended": ended}

    # ── Install the connector's tables on Oracle (wizard, administrators only) ─────
    def oracle_target(payload: dict[str, Any]) -> dict[str, str]:
        """Connection for the wizard: typed in (never stored), or the saved Oracle Export connection."""
        if payload.get("use_export_connection"):
            saved = app.state.oracle_export.settings.load()
            return {"dsn": saved.get("dsn") or "", "username": saved.get("username") or "", "password": saved.get("password") or ""}
        return {"dsn": str(payload.get("dsn") or "").strip(), "username": str(payload.get("username") or "").strip(),
                "password": str(payload.get("password") or "")}

    def oracle_options(payload: dict[str, Any]) -> dict[str, Any]:
        return {"selected": [str(name) for name in payload.get("tables") or []],
                "prefix": str(payload.get("prefix") or ""), "tablespace": str(payload.get("tablespace") or "").strip(),
                "max_name_length": 30 if int(payload.get("max_name_length") or 128) <= 30 else 128,
                "include_indexes": bool(payload.get("include_indexes", True)),
                "include_foreign_keys": bool(payload.get("include_foreign_keys", True))}

    def oracle_structure() -> list[dict[str, Any]]:
        try:
            return oracle_schema.read_structure(app.state.database._ready(), app.state.database.schema)
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.get("/api/oracle-install/structure")
    async def oracle_install_structure():
        tables = await asyncio.to_thread(oracle_structure)
        saved = app.state.oracle_export.settings.load()
        return {"tables": oracle_schema.summary(tables), "source_schema": app.state.database.schema,
                "export_connection": {"dsn": saved.get("dsn") or "", "username": saved.get("username") or "",
                                      "has_password": bool(saved.get("password"))}}

    @app.post("/api/oracle-install/check")
    async def oracle_install_check(request: Request):
        check_csrf(request)
        target = oracle_target(await request.json())

        def run() -> dict[str, Any]:
            connection = oracle_export._connect(target)
            with connection:
                return oracle_schema.inspect_target(connection)
        try:
            return await asyncio.wait_for(asyncio.to_thread(run), timeout=40)
        except oracle_export.ExportError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(502, f"Could not connect to Oracle: {oracle_export._oracle_message(exc)}") from exc

    @app.post("/api/oracle-install/script")
    async def oracle_install_script(request: Request):
        check_csrf(request)
        options = oracle_options(await request.json())
        tables = await asyncio.to_thread(oracle_structure)
        try:
            result = oracle_schema.generate(tables, **options)
        except oracle_schema.OracleSchemaError as exc:
            raise HTTPException(422, str(exc)) from exc
        source = f"PostgreSQL schema {app.state.database.schema}"
        files = oracle_schema.script_files(result, source)
        return {**result, "script": files[0]["content"], "files": files}

    @app.post("/api/oracle-install/download")
    async def oracle_install_download(request: Request):
        """All the scripts in one .zip with a README; no Oracle connection needed."""
        check_csrf(request)
        options = oracle_options(await request.json())
        tables = await asyncio.to_thread(oracle_structure)
        try:
            result = oracle_schema.generate(tables, **options)
        except oracle_schema.OracleSchemaError as exc:
            raise HTTPException(422, str(exc)) from exc
        source = f"PostgreSQL schema {app.state.database.schema}"
        files = oracle_schema.script_files(result, source)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("README.txt", oracle_schema.readme_text(files, result["notes"], source))
            for item in files:
                archive.writestr(item["file"], item["content"])
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
        return Response(buffer.getvalue(), media_type="application/zip",
                        headers={"Content-Disposition": f'attachment; filename="swift_connector_oracle_{stamp}.zip"'})

    @app.post("/api/oracle-install/install")
    async def oracle_install_run(request: Request, identity: Identity = Depends(current_identity)):
        check_csrf(request)
        payload = await request.json()
        target, options = oracle_target(payload), oracle_options(payload)
        tables = await asyncio.to_thread(oracle_structure)
        try:
            result = oracle_schema.generate(tables, **options)
        except oracle_schema.OracleSchemaError as exc:
            raise HTTPException(422, str(exc)) from exc

        def run() -> dict[str, Any]:
            connection = oracle_export._connect(target)
            connection.call_timeout = 120_000
            with connection:
                results = oracle_schema.install(connection, result["statements"], bool(payload.get("skip_existing", True)))
                checks = oracle_schema.verify(connection, tables, options["selected"], options["prefix"], options["max_name_length"])
            return {"results": results, "verify": checks, "notes": result["notes"]}
        try:
            outcome = await asyncio.wait_for(asyncio.to_thread(run), timeout=600)
        except oracle_export.ExportError as exc:
            raise HTTPException(422, str(exc)) from exc
        except Exception as exc:
            raise HTTPException(502, f"Oracle installation stopped: {oracle_export._oracle_message(exc)}") from exc
        counts = {status: sum(1 for item in outcome["results"] if item["status"] == status) for status in ("CREATED", "EXISTS", "FAILED")}
        diagnostics_logger.info("oracle_install by=%s user=%s created=%d existing=%d failed=%d", identity.username,
                                target["username"], counts["CREATED"], counts["EXISTS"], counts["FAILED"])
        return {**outcome, "counts": counts}

    @app.get("/api/security-settings")
    async def get_security_settings():
        return app.state.security.values()

    @app.put("/api/security-settings")
    async def save_security_settings(request: Request, identity: Identity = Depends(current_identity)):
        check_csrf(request)
        try:
            saved = app.state.security.save(await request.json(), identity.username,
                                            datetime.now(timezone.utc).isoformat(timespec="seconds"))
        except SecuritySettingsError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, "The settings could not be saved.") from exc
        diagnostics_logger.info("security_settings_changed by=%s idle_minutes=%s warning_seconds=%s session_hours=%s",
                                identity.username, saved["idle_timeout_minutes"], saved["idle_warning_seconds"],
                                saved["session_max_hours"])
        return saved

    @app.delete("/api/users/{user_id}")
    async def delete_user(user_id: int, request: Request, session: UserSession = Depends(current_admin)):
        check_csrf(request)
        if user_id == session.user_id:
            raise HTTPException(400, "You cannot deactivate your own account.")
        if app.state.users.count_active_admins() <= 1:
            existing = app.state.users.get_user_by_id(user_id)
            if existing and existing["role"] == ROLE_ADMIN:
                raise HTTPException(400, "At least one active administrator must remain.")
        try:
            app.state.users.delete_user(user_id)
        except UserStoreUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        except UserStoreError as exc:
            raise HTTPException(400, str(exc)) from exc
        forget_user(user_id)
        app.state.sessions.delete_for_user(user_id)
        return {"deleted": True, "user_id": user_id}

    @app.post("/api/users/me/password")
    async def change_own_password(payload: PasswordChangeRequest, request: Request, response: Response,
                                  session: UserSession = Depends(current_session)):
        check_csrf(request)
        if session.user_id is None:
            raise HTTPException(400, "This session is not linked to an application account.")
        try:
            app.state.users.change_password(session.user_id, payload.current_password,
                                            payload.new_password)
        except InvalidCredentials as exc:
            raise HTTPException(400, str(exc)) from exc
        except UserStoreError as exc:
            raise HTTPException(400, str(exc)) from exc
        except UserStoreUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc
        # Sign out everywhere so the new password is used from now on.
        app.state.sessions.delete_for_user(session.user_id)
        sid = request.cookies.get(settings.session_cookie_name)
        if sid:
            app.state.sessions.delete(sid)
        clear_session_cookie(response)
        return {"changed": True, "reauthenticate": True}

    @app.get("/api/users/events")
    async def user_events(session: UserSession = Depends(current_admin)):
        return {"events": app.state.users.recent_events(limit=30)}

    @app.get("/api/reports")
    async def list_reports(identity: Identity = Depends(current_identity)):
        technical = identity.role == ROLE_ADMIN or "settings.manage" in identity.permissions
        return {"reports": [{"id": key, **meta} for key, meta in REPORTS.items()
                            if technical or key != "configuration"]}

    @app.get("/api/reports/{report_id}")
    async def get_report(report_id: str, request: Request,
                         date_from: date | None = Query(default=None),
                         date_to: date | None = Query(default=None)):
        if report_id not in REPORTS:
            raise HTTPException(404, "Unknown report")
        session = current_session(request)
        generated_by = session.display_name or session.username
        try:
            return build_report(report_id, app.state, date_from, date_to, generated_by=generated_by)
        except DatabaseUnavailable as exc:
            raise HTTPException(503, str(exc)) from exc

    @app.get("/api/me")
    async def current_profile(identity: Identity = Depends(current_identity)):
        return identity.with_timeouts(app.state.security)

    @app.get("/api/me/preferences/{key}")
    async def get_my_preferences(key: str, identity: Identity = Depends(current_identity)):
        """The signed-in user's own view preferences (for example Control Center sections)."""
        try:
            return {"key": key, "value": app.state.user_preferences.get(identity.username, key)}
        except KeyError:
            raise HTTPException(404, "Unknown preference.") from None

    @app.put("/api/me/preferences/{key}")
    async def save_my_preferences(key: str, request: Request, value: dict[str, Any] = Body(...),
                                  identity: Identity = Depends(current_identity)):
        check_csrf(request)
        try:
            saved = await asyncio.to_thread(app.state.user_preferences.set, identity.username, key, value)
        except KeyError:
            raise HTTPException(404, "Unknown preference.") from None
        except OSError as exc:
            raise HTTPException(500, f"Could not save your preferences: {exc}") from exc
        return {"key": key, "value": saved, "saved": True}

    # ---- Oracle export: possible matches -> BI_DWH.PIO_AML_CUSTOMERS(_WATCHLIST) ----
    def export_error(exc: Exception) -> HTTPException:
        if isinstance(exc, oracle_export.ExportError):
            return HTTPException(422, str(exc))
        if isinstance(exc, DatabaseUnavailable):
            return HTTPException(503, str(exc))
        if isinstance(exc, SQLAlchemyError):
            return HTTPException(503, f"The screening database could not be read ({type(exc).__name__}).")
        return HTTPException(500, str(exc))

    @app.get("/api/oracle-export")
    async def oracle_export_settings():
        exporter = app.state.oracle_export
        config = exporter.settings.load()
        return {"config": oracle_export.public_config(config), "status": exporter.status(),
                "statements": oracle_export.statements(config),
                "intervals": list(oracle_export.INTERVALS),
                "columns": {"customers": list(oracle_export.CUSTOMER_COLUMNS),
                            "watchlist": list(oracle_export.WATCHLIST_COLUMNS)}}

    @app.post("/api/oracle-export/config")
    async def save_oracle_export(request: Request, payload: dict[str, Any] = Body(...)):
        check_csrf(request)
        exporter = app.state.oracle_export
        try:
            saved = await asyncio.to_thread(exporter.settings.save, payload)
        except oracle_export.ExportError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, f"Could not save the Oracle export settings: {exc}") from exc
        if saved.get("enabled"):
            exporter.wake()
        return {"saved": True, "config": oracle_export.public_config(saved), "status": exporter.status(),
                "statements": oracle_export.statements(saved)}

    @app.post("/api/oracle-export/test")
    async def test_oracle_export(request: Request, payload: dict[str, Any] = Body(default={})):
        check_csrf(request)
        exporter = app.state.oracle_export
        try:
            config = oracle_export.clean_config({**payload, "enabled": False}, exporter.settings.load())
            return await asyncio.wait_for(asyncio.to_thread(oracle_export.test_connection, config), timeout=40)
        except asyncio.TimeoutError:
            return {"ok": False, "message": "Oracle did not answer within 40 seconds."}
        except oracle_export.ExportError as exc:
            raise HTTPException(422, str(exc)) from exc

    @app.get("/api/oracle-export/log")
    async def oracle_export_log(limit: int = Query(50, ge=1, le=500), status: str | None = Query(None)):
        try:
            data = await asyncio.to_thread(app.state.oracle_export.log, limit, status)
        except Exception as exc:
            raise export_error(exc) from exc
        return {**data, "status": app.state.oracle_export.status()}

    @app.post("/api/oracle-export/run")
    async def run_oracle_export(request: Request):
        check_csrf(request)
        try:
            return await asyncio.to_thread(app.state.oracle_export.run_once, True)
        except Exception as exc:
            raise export_error(exc) from exc

    @app.post("/api/oracle-export/send/{result_id}")
    async def send_oracle_export(result_id: int, request: Request):
        check_csrf(request)
        try:
            return await asyncio.to_thread(app.state.oracle_export.send_one, result_id)
        except Exception as exc:
            raise export_error(exc) from exc

    def jsonable_fields(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{key: (value.isoformat() if isinstance(value, date) else value) for key, value in row.items()} for row in rows]

    @app.post("/api/oracle-export/delete")
    async def delete_oracle_export(request: Request, payload: dict[str, Any] = Body(...)):
        """Remove send-log entries. ``preview`` only returns what would happen; ``oracle`` also
        deletes the rows those entries inserted into Oracle."""
        check_csrf(request)
        exporter = app.state.oracle_export
        ids = payload.get("result_ids") or []
        try:
            ids = [int(value) for value in ids][:500]
        except (TypeError, ValueError):
            raise HTTPException(422, "result_ids must be numbers.") from None
        try:
            if payload.get("preview"):
                plan = await asyncio.to_thread(exporter.delete_plan, ids)
                return {"result_ids": plan["result_ids"], "oracle_statements": len(plan["statements"]), "sql": plan["sql"]}
            return await asyncio.to_thread(exporter.delete, ids, bool(payload.get("oracle")))
        except Exception as exc:
            if not isinstance(exc, (oracle_export.ExportError, DatabaseUnavailable, SQLAlchemyError)):
                raise HTTPException(502, f"Oracle refused the delete: {oracle_export._oracle_message(exc)}") from exc
            raise export_error(exc) from exc

    @app.get("/api/oracle-export/preview/{result_id}")
    async def preview_oracle_export(result_id: int):
        exporter = app.state.oracle_export
        try:
            config = exporter.settings.load()
            rows = await asyncio.to_thread(exporter.message_rows, result_id, config)
            customers, watchlist, fields = rows["customers"], rows["watchlist"], rows["fields"]
            sql = (oracle_export.preview_sql(config, customers, watchlist, fields) if watchlist else
                   f"-- Nothing to insert: {rows.get('note') or 'no matches'}. A message is sent to Oracle once.")
            return {"result_id": result_id, "result_ids": rows["group"]["hit_ids"],
                    "reference": rows["reference"], "customers": customers, "matches": watchlist,
                    "fields": jsonable_fields(fields), "sql": sql}
        except Exception as exc:
            raise export_error(exc) from exc

    @app.get("/api/auth/ping")
    async def activity_ping(identity: Identity = Depends(current_identity)):
        """Sent by the browser while the user is active; resets the inactivity timer."""
        return {"active": True, "idle_timeout_seconds": app.state.security.idle_seconds,
                "expires_at": identity.expires_at}

    @app.get("/api/permissions")
    async def permission_catalog():
        from .permissions import ACCESS_AREAS, PERMISSION_PRESETS, PERMISSION_REQUIRES
        return {"permissions": PERMISSIONS, "default_user_permissions": list(DEFAULT_USER_PERMISSIONS),
                "areas": ACCESS_AREAS, "presets": PERMISSION_PRESETS, "requires": PERMISSION_REQUIRES,
                "roles": [{"key": ROLE_ADMIN, "label": "Administrator",
                           "description": "Full access to every page, setting and user management."},
                          {"key": ROLE_USER, "label": "Standard user",
                           "description": "Only the permissions granted below."}]}

    return app


app = create_app()
