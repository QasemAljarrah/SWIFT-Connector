"""Application settings.

All configuration lives in the project's ``config/`` folder:

    config/app_config.json         hosting, PostgreSQL, session, AML timeout
    config/connection_config.json  screening (matcher) API endpoint
    config/sftp_config.json        SFTP connection and directory routing
    config/duplicate_rules.json    duplicate-detection rules
    config/mt_configuration.json   MT/MX screening selections (backup of DB copy)

Runtime state (history, registries) lives in ``data/``. Environment variables
are still honoured as optional overrides/fallbacks, but no .env file is used.
"""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import secrets
import urllib.parse
from sqlalchemy.engine import URL, make_url

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DATA_DIR = ROOT / "data"

APP_CONFIG_PATH = CONFIG_DIR / "app_config.json"
CONNECTION_CONFIG_PATH = CONFIG_DIR / "connection_config.json"
SFTP_CONFIG_PATH = CONFIG_DIR / "sftp_config.json"
DUPLICATE_RULES_PATH = CONFIG_DIR / "duplicate_rules.json"
MT_CONFIG_PATH = CONFIG_DIR / "mt_configuration.json"


def normalize_postgres_url(raw_url: str) -> str:
    """Ensure passwords containing '@' or special characters are safely encoded for make_url."""
    raw = (raw_url or "").strip()
    if not raw:
        return raw
    m = re.match(r"^([^:]+://)([^:]+):(.*)@([^@/]+)(/.*)?$", raw)
    if m:
        scheme, user, pwd, hostport, path = m.groups()
        encoded_pwd = urllib.parse.quote(urllib.parse.unquote(pwd), safe="")
        p = path if path else ""
        return f"{scheme}{user}:{encoded_pwd}@{hostport}{p}"
    return raw


def load_json_config(file_path: Path | str | None = None) -> dict:
    """Load config/app_config.json (or the given file) if it exists."""
    target = Path(file_path) if file_path else APP_CONFIG_PATH
    if not target.is_absolute() and not target.is_file():
        target = ROOT / target

    if target.is_file():
        try:
            with open(target, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
        except Exception:
            return {}
    return {}


@dataclass(frozen=True)
class Settings:
    aml_request_timeout: float
    session_secret_key: str
    session_cookie_secure: bool
    session_cookie_name: str = "swift_session"
    session_ttl_seconds: int = 3600
    # Sign a user out after this much inactivity (0 disables) and warn them first.
    session_idle_timeout_seconds: int = 1800
    session_idle_warning_seconds: int = 60
    # Where administrators' session settings are kept (Users & permissions page); None keeps them in memory.
    security_settings_path: str | None = None
    pg_host: str = "localhost"
    pg_port: int = 5432
    pg_database: str = "swift_screening"
    pg_user: str = "swift_app"
    pg_password: str = ""
    pg_schema: str = "public"
    pg_connection_string: str | None = None
    # Bootstrap administrator for the PostgreSQL-backed user store. It is only
    # used to create the very first account; afterwards users are managed in
    # the application. Change it before the first production start.
    app_admin_username: str = "admin"
    app_admin_password: str = "Admin@123"
    # Keep users in memory instead of PostgreSQL (offline demos and tests).
    app_users_in_memory: bool = False
    # Server / hosting settings
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    app_reload: bool = True
    app_workers: int = 1
    app_log_level: str = "info"

    @classmethod
    def from_env(cls, config_path: Path | str | None = None) -> "Settings":
        cfg = load_json_config(config_path)
        hosting_cfg = cfg.get("hosting") or cfg.get("server") or {}
        db_cfg = cfg.get("database") or {}
        session_cfg = cfg.get("session") or {}
        aml_cfg = cfg.get("aml") or {}
        admin_cfg = cfg.get("bootstrap_admin") or {}

        # Resolve hosting settings (priority: app_config.json > environment > default)
        host = cfg.get("host") or hosting_cfg.get("host") or os.getenv("APP_HOST", "127.0.0.1")
        port_raw = cfg.get("port") or hosting_cfg.get("port") or os.getenv("APP_PORT", "8000")
        try:
            port = int(port_raw)
        except (ValueError, TypeError):
            port = 8000

        reload_val = cfg.get("reload") if "reload" in cfg else hosting_cfg.get("reload")
        if reload_val is None:
            reload_bool = os.getenv("APP_RELOAD", "true").lower() in {"1", "true", "yes"}
        else:
            reload_bool = bool(reload_val)

        workers_raw = cfg.get("workers") or hosting_cfg.get("workers") or os.getenv("APP_WORKERS", "1")
        try:
            workers = int(workers_raw)
        except (ValueError, TypeError):
            workers = 1

        log_level = (
            cfg.get("log_level")
            or hosting_cfg.get("log_level")
            or os.getenv("APP_LOG_LEVEL", "info")
        ).lower()

        # Database settings. A full URL in app_config.json takes precedence over
        # the individual PG* values so the UI can edit one canonical setting.
        pg_connection_string = db_cfg.get("connection_string") or os.getenv("DATABASE_URL") or None
        parsed_db_url = None
        if pg_connection_string:
            norm_conn_str = normalize_postgres_url(str(pg_connection_string))
            try:
                parsed_db_url = make_url(norm_conn_str)
            except Exception as exc:
                raise ValueError("database.connection_string is not a valid SQLAlchemy URL") from exc
            if parsed_db_url.get_backend_name() != "postgresql":
                raise ValueError("database.connection_string must use PostgreSQL")
            parsed_db_url = parsed_db_url.set(drivername="postgresql+psycopg")

        pg_host = db_cfg.get("host") or os.getenv("PGHOST", "localhost")
        pg_port_raw = db_cfg.get("port") or os.getenv("PGPORT", "5432")
        try:
            pg_port = int(pg_port_raw)
        except (ValueError, TypeError):
            pg_port = 5432
        pg_database = db_cfg.get("database") or os.getenv("PGDATABASE", "swift_screening")
        pg_user = db_cfg.get("user") or os.getenv("PGUSER", "swift_app")
        pg_password = db_cfg.get("password") or os.getenv("PGPASSWORD", "")
        pg_schema = db_cfg.get("schema") or os.getenv("PGSCHEMA", "public")
        if parsed_db_url is not None:
            pg_host = parsed_db_url.host or pg_host
            pg_port = parsed_db_url.port or pg_port
            pg_database = parsed_db_url.database or pg_database
            pg_user = parsed_db_url.username or pg_user
            pg_password = parsed_db_url.password or ""

        canonical_conn_str = (
            parsed_db_url.render_as_string(hide_password=False)
            if parsed_db_url is not None
            else URL.create(
                "postgresql+psycopg",
                username=pg_user,
                password=pg_password or None,
                host=pg_host,
                port=pg_port,
                database=pg_database,
            ).render_as_string(hide_password=False)
        )

        # Matcher request timeout
        aml_timeout_raw = aml_cfg.get("request_timeout") or os.getenv("MATCHER_REQUEST_TIMEOUT", "30")
        try:
            aml_request_timeout = float(aml_timeout_raw)
        except (ValueError, TypeError):
            aml_request_timeout = 30.0

        try:
            session_ttl = int(session_cfg.get("ttl_seconds") or 3600)
        except (ValueError, TypeError):
            session_ttl = 3600

        # Inactivity timeout. 0 disables it; otherwise at least 2 minutes so the
        # browser's once-a-minute activity ping can keep active users signed in.
        idle_raw = session_cfg.get("idle_timeout_minutes", os.getenv("SESSION_IDLE_TIMEOUT_MINUTES", 30))
        try:
            idle_minutes = float(idle_raw)
        except (ValueError, TypeError):
            idle_minutes = 30.0
        idle_timeout = 0 if idle_minutes <= 0 else max(120, int(idle_minutes * 60))
        try:
            idle_warning = int(session_cfg.get("idle_warning_seconds", 60))
        except (ValueError, TypeError):
            idle_warning = 60
        idle_warning = max(0, min(idle_warning, idle_timeout // 2)) if idle_timeout else 0

        # Session security
        secret_key = (
            session_cfg.get("secret_key")
            or os.getenv("SESSION_SECRET_KEY")
            or secrets.token_urlsafe(48)
        )
        cookie_secure_raw = session_cfg.get("cookie_secure")
        if cookie_secure_raw is None:
            cookie_secure = os.getenv("SESSION_COOKIE_SECURE", "false").lower() in {"1", "true", "yes"}
        else:
            cookie_secure = bool(cookie_secure_raw)

        return cls(
            aml_request_timeout=aml_request_timeout,
            session_secret_key=secret_key,
            session_cookie_secure=cookie_secure,
            session_ttl_seconds=session_ttl,
            session_idle_timeout_seconds=idle_timeout,
            session_idle_warning_seconds=idle_warning,
            security_settings_path=str(DATA_DIR / "security_settings.json"),
            pg_host=pg_host,
            pg_port=pg_port,
            pg_database=pg_database,
            pg_user=pg_user,
            pg_password=pg_password,
            pg_schema=pg_schema,
            pg_connection_string=canonical_conn_str,
            app_admin_username=admin_cfg.get("username") or os.getenv("APP_ADMIN_USERNAME", "admin"),
            app_admin_password=admin_cfg.get("password") or os.getenv("APP_ADMIN_PASSWORD", "Admin@123"),
            app_users_in_memory=os.getenv("APP_USERS_IN_MEMORY", "false").lower() in {"1", "true", "yes"},
            app_host=str(host),
            app_port=port,
            app_reload=reload_bool,
            app_workers=workers,
            app_log_level=log_level,
        )
