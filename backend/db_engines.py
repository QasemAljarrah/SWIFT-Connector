"""Database engine profiles: PostgreSQL, Oracle and Microsoft SQL Server.

Builds SQLAlchemy URLs from structured fields, reads them back for the
Control Center, and tests a connection with a short timeout. The screening
data store itself (``database.DatabaseStore``) uses PostgreSQL SQL; Oracle and
SQL Server profiles can be tested and stored, ready for a data-layer port.
"""
from __future__ import annotations

import importlib.util
import re
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import SQLAlchemyError

from .config import normalize_postgres_url

ENGINES: dict[str, dict[str, Any]] = {
    "postgresql": {
        "label": "PostgreSQL", "default_port": 5432, "default_schema": "public",
        "drivers": {"psycopg": ("postgresql+psycopg", "psycopg", "psycopg[binary]")},
        "default_driver": "psycopg", "probe": "SELECT 1",
        "data_store": True,
    },
    "oracle": {
        "label": "Oracle Database", "default_port": 1521, "default_schema": "",
        "drivers": {"oracledb": ("oracle+oracledb", "oracledb", "oracledb")},
        "default_driver": "oracledb", "probe": "SELECT 1 FROM DUAL",
        "data_store": False,
    },
    "mssql": {
        "label": "Microsoft SQL Server", "default_port": 1433, "default_schema": "dbo",
        "drivers": {"pymssql": ("mssql+pymssql", "pymssql", "pymssql"),
                    "pyodbc": ("mssql+pyodbc", "pyodbc", "pyodbc")},
        "default_driver": "pymssql", "probe": "SELECT 1",
        "data_store": False,
    },
}

IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_$#]{0,127}$")
MASK = "***"


class ProfileError(ValueError):
    """A profile is incomplete or invalid."""


def engine_of(url: URL) -> str:
    backend = url.get_backend_name()
    return "postgresql" if backend == "postgresql" else backend if backend in ENGINES else backend


def clean_profile(raw: dict[str, Any], stored: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate a profile submitted by the UI. A blank or masked password keeps the stored one."""
    engine = str(raw.get("engine") or "").lower()
    if engine not in ENGINES:
        raise ProfileError("Choose PostgreSQL, Oracle or Microsoft SQL Server.")
    spec = ENGINES[engine]
    stored = stored or {}
    host = str(raw.get("host") or "").strip()
    if not host or len(host) > 255 or re.search(r"[\s/@]", host):
        raise ProfileError("Enter the database host name or IP address.")
    try:
        port = int(raw.get("port") or spec["default_port"])
    except (TypeError, ValueError):
        raise ProfileError("The port must be a number.") from None
    if not 1 <= port <= 65535:
        raise ProfileError("The port must be between 1 and 65535.")
    database = str(raw.get("database") or "").strip()
    if not database or len(database) > 128 or re.search(r"[\s/?#]", database):
        raise ProfileError("Enter the database name" + (" (service name or SID)." if engine == "oracle" else "."))
    user = str(raw.get("user") or "").strip()
    if not user or len(user) > 128:
        raise ProfileError("Enter the database user.")
    password = raw.get("password")
    if password in (None, "", MASK):
        password = stored.get("password") or ""
    schema = str(raw.get("schema") or "").strip() or spec["default_schema"] or user.upper()
    if not IDENTIFIER.match(schema):
        raise ProfileError("The schema must be a plain identifier (letters, digits, _).")
    options = raw.get("options") if isinstance(raw.get("options"), dict) else {}
    driver = str(options.get("driver") or spec["default_driver"])
    if driver not in spec["drivers"]:
        raise ProfileError(f"Unknown driver for {spec['label']}: {driver}.")
    clean_options: dict[str, Any] = {"driver": driver}
    if engine == "oracle":
        clean_options["connect_mode"] = "sid" if options.get("connect_mode") == "sid" else "service_name"
    if engine == "mssql":
        clean_options["encrypt"] = bool(options.get("encrypt", True))
        clean_options["trust_server_certificate"] = bool(options.get("trust_server_certificate", False))
        odbc = str(options.get("odbc_driver") or "ODBC Driver 18 for SQL Server").strip()
        if not re.fullmatch(r"[A-Za-z0-9 ._-]{3,80}", odbc):
            raise ProfileError("Enter a valid ODBC driver name.")
        clean_options["odbc_driver"] = odbc
    if engine == "postgresql":
        clean_options["sslmode"] = options.get("sslmode") if options.get("sslmode") in {
            "disable", "prefer", "require", "verify-full"} else "prefer"
    return {"engine": engine, "host": host, "port": port, "database": database, "user": user,
            "password": password, "schema": schema, "options": clean_options}


def build_url(profile: dict[str, Any]) -> URL:
    spec = ENGINES[profile["engine"]]
    options = profile.get("options") or {}
    drivername = spec["drivers"][options.get("driver") or spec["default_driver"]][0]
    query: dict[str, str] = {}
    database: str | None = profile["database"]
    if profile["engine"] == "oracle" and options.get("connect_mode", "service_name") == "service_name":
        query["service_name"] = profile["database"]
        database = None
    if profile["engine"] == "mssql" and options.get("driver") == "pyodbc":
        query["driver"] = options.get("odbc_driver") or "ODBC Driver 18 for SQL Server"
        query["Encrypt"] = "yes" if options.get("encrypt", True) else "no"
        if options.get("trust_server_certificate"):
            query["TrustServerCertificate"] = "yes"
    if profile["engine"] == "postgresql" and options.get("sslmode") not in (None, "", "prefer"):
        query["sslmode"] = options["sslmode"]
    return URL.create(drivername, username=profile["user"], password=profile.get("password") or None,
                      host=profile["host"], port=profile["port"], database=database, query=query)


def profile_from_url(connection_string: str, schema: str = "public") -> dict[str, Any]:
    """Read the active PostgreSQL connection string back into profile fields."""
    url = make_url(normalize_postgres_url(connection_string))
    options: dict[str, Any] = {"driver": "psycopg", "sslmode": url.query.get("sslmode") or "prefer"}
    return {"engine": "postgresql", "host": url.host or "", "port": url.port or 5432,
            "database": url.database or "", "user": url.username or "", "password": url.password or "",
            "schema": schema or "public", "options": options}


def public_profile(profile: dict[str, Any]) -> dict[str, Any]:
    """Profile for the browser: the password is never sent."""
    safe = {key: value for key, value in profile.items() if key != "password"}
    safe["has_password"] = bool(profile.get("password"))
    try:
        safe["connection_string"] = build_url(profile).render_as_string(hide_password=True)
    except Exception:
        safe["connection_string"] = ""
    return safe


def driver_status(engine: str, driver: str | None = None) -> dict[str, Any]:
    spec = ENGINES[engine]
    name = driver or spec["default_driver"]
    _, module, package = spec["drivers"][name]
    installed = importlib.util.find_spec(module) is not None
    return {"driver": name, "module": module, "package": package, "installed": installed}


def engines_payload() -> list[dict[str, Any]]:
    out = []
    for key, spec in ENGINES.items():
        out.append({"engine": key, "label": spec["label"], "default_port": spec["default_port"],
                    "default_schema": spec["default_schema"], "data_store": spec["data_store"],
                    "drivers": [driver_status(key, name) for name in spec["drivers"]]})
    return out


def _connect_args(profile: dict[str, Any], timeout: int) -> dict[str, Any]:
    driver = (profile.get("options") or {}).get("driver")
    if profile["engine"] == "postgresql":
        return {"connect_timeout": timeout}
    if profile["engine"] == "oracle":
        return {"tcp_connect_timeout": timeout}
    if driver == "pymssql":
        return {"login_timeout": timeout, "timeout": timeout}
    return {"timeout": timeout}


def test_profile(profile: dict[str, Any], timeout: int = 5) -> dict[str, Any]:
    """Open one connection and run a trivial query. Never raises."""
    spec = ENGINES[profile["engine"]]
    status = driver_status(profile["engine"], (profile.get("options") or {}).get("driver"))
    if not status["installed"]:
        return {"connected": False, "driver_missing": True, **status,
                "message": (f"The {spec['label']} driver is not installed on the server. "
                            f"Run: pip install {status['package']}")}
    engine = create_engine(build_url(profile), pool_pre_ping=True, hide_parameters=True,
                           connect_args=_connect_args(profile, timeout))
    try:
        with engine.connect() as connection:
            connection.execute(text(spec["probe"]))
            version = None
            try:
                query = {"postgresql": "SELECT version()",
                         "oracle": "SELECT banner FROM v$version WHERE ROWNUM = 1",
                         "mssql": "SELECT @@VERSION"}[profile["engine"]]
                version = str(connection.execute(text(query)).scalar() or "").splitlines()[0][:160]
            except SQLAlchemyError:
                pass
        return {"connected": True, **status, "server_version": version,
                "message": f"{spec['label']} connection succeeded."}
    except SQLAlchemyError as exc:
        reason = str(getattr(exc, "orig", exc)).strip().splitlines()[0][:220] if str(getattr(exc, "orig", "")) else type(exc).__name__
        if profile.get("password"):
            reason = reason.replace(profile["password"], MASK)
        return {"connected": False, **status, "message": f"{spec['label']} connection failed: {reason}"}
    finally:
        engine.dispose()
