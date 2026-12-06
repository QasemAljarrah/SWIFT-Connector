"""PostgreSQL-backed application users and durable sessions.

The connector's own operators (administrators, analysts, viewers) live in
PostgreSQL alongside the screening data, so access survives a restart and is
auditable in one place.

Passwords are hashed with PBKDF2-HMAC-SHA256 from the Python standard library.
No compiled crypto dependency is required, which keeps installation identical
on every machine and keeps the offline ``wheels/`` folder small.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.exc import SQLAlchemyError

from .config import Settings, normalize_postgres_url
from .permissions import (ROLE_USER, clean_permissions, default_permissions_for, effective_permissions,
                          normalize_role)
from .session_manager import UserSession

# â”€â”€ Password hashing â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
PBKDF2_ALGORITHM = "pbkdf2_sha256"
PBKDF2_ITERATIONS = 600_000            # OWASP 2023 figure for PBKDF2-HMAC-SHA256
SALT_BYTES = 16

# â”€â”€ Roles â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
# The API exposes two roles: "admin" and "user". In PostgreSQL a standard user
# is stored as "analyst" so databases created by earlier versions (whose CHECK
# constraint allows admin/analyst/viewer) keep working without DDL changes.
ROLE_ADMIN = "admin"
ROLE_ANALYST = "analyst"
ROLE_VIEWER = "viewer"
VALID_ROLES = (ROLE_ADMIN, ROLE_USER)
STORED_USER_ROLE = ROLE_ANALYST


def _stored_role(role: str) -> str:
    return ROLE_ADMIN if role == ROLE_ADMIN else STORED_USER_ROLE


def _encode_permissions(permissions) -> str:
    return json.dumps(clean_permissions(permissions))


def _decode_permissions(raw: Any, stored_role: str | None) -> list[str]:
    """NULL means "never customised": fall back to the defaults for the role."""
    if raw is None or raw == "":
        return default_permissions_for(stored_role)
    if isinstance(raw, (list, tuple)):
        return clean_permissions(raw)
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return default_permissions_for(stored_role)
    return clean_permissions(value if isinstance(value, list) else [])

# â”€â”€ Brute-force protection â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_SECONDS = 300


class UserStoreError(RuntimeError):
    """Base class for user-management failures."""


class UserStoreUnavailable(UserStoreError):
    """The PostgreSQL user store could not be reached."""


class InvalidCredentials(UserStoreError):
    """The supplied username/password pair is not valid."""


class AccountLocked(UserStoreError):
    """The account is temporarily locked after repeated failed sign-ins."""


def hash_password(password: str, *, salt: bytes | None = None,
                  iterations: int = PBKDF2_ITERATIONS) -> str:
    """Return a self-describing password hash: algorithm$iterations$salt$digest."""
    salt = salt or secrets.token_bytes(SALT_BYTES)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"{PBKDF2_ALGORITHM}${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, encoded: str) -> bool:
    """Constant-time verification of a password against a stored hash."""
    if not isinstance(encoded, str):
        return False
    parts = encoded.split("$")
    if len(parts) != 4:
        return False
    algorithm, iterations_text, salt_hex, digest_hex = parts
    if algorithm != PBKDF2_ALGORITHM:
        return False
    try:
        iterations = int(iterations_text)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(digest_hex)
    except ValueError:
        return False
    if iterations < 1:
        return False
    candidate = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return hmac.compare_digest(candidate, expected)


def needs_rehash(encoded: str) -> bool:
    """True for a hash made with fewer rounds than today's setting (upgraded at the next sign-in)."""
    try:
        algorithm, iterations, _salt, _digest = encoded.split("$")
        return algorithm != PBKDF2_ALGORITHM or int(iterations) < PBKDF2_ITERATIONS
    except (AttributeError, ValueError):
        return False


_DUMMY_HASH: str | None = None


def dummy_hash() -> str:
    """A real hash to check unknown usernames against, so they take as long as real ones."""
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password(secrets.token_urlsafe(16))
    return _DUMMY_HASH


def password_problem(password: str) -> str | None:
    """Return a human-readable reason the password is unacceptable, or None."""
    if len(password) < 8:
        return "The password must be at least 8 characters long."
    if len(password) > 256:
        return "The password must be 256 characters or fewer."
    if not any(character.isupper() for character in password) or not any(character.islower() for character in password):
        return "The password must contain upper-case and lower-case letters."
    if not any(character.isdigit() for character in password):
        return "The password must contain at least one number."
    return None


APP_USERS_DDL = [
    """CREATE TABLE IF NOT EXISTS {users} (
        user_id          BIGSERIAL PRIMARY KEY,
        username         VARCHAR(64) NOT NULL UNIQUE,
        password_hash    TEXT NOT NULL,
        display_name     VARCHAR(150) NOT NULL DEFAULT '',
        email            VARCHAR(254),
        role             VARCHAR(20) NOT NULL DEFAULT 'analyst',
        is_active        BOOLEAN NOT NULL DEFAULT TRUE,
        failed_attempts  SMALLINT NOT NULL DEFAULT 0,
        locked_until     TIMESTAMPTZ,
        last_login_at    TIMESTAMPTZ,
        password_changed_at TIMESTAMPTZ,
        permissions      TEXT,
        created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
        updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
        CONSTRAINT ck_app_users_role CHECK (role IN ('admin','analyst','viewer')))""",
    """CREATE TABLE IF NOT EXISTS {sessions} (
        session_key   CHAR(64) PRIMARY KEY,
        user_id       BIGINT REFERENCES {users}(user_id) ON DELETE CASCADE,
        username      VARCHAR(64) NOT NULL,
        display_name  VARCHAR(150) NOT NULL DEFAULT '',
        role          VARCHAR(20) NOT NULL DEFAULT 'analyst',
        access_token  TEXT NOT NULL DEFAULT '',
        auth_url      TEXT,
        expires_at    TIMESTAMPTZ NOT NULL,
        created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
        last_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
        ip_address    VARCHAR(64),
        user_agent    VARCHAR(300))""",
    """CREATE TABLE IF NOT EXISTS {events} (
        event_id    BIGSERIAL PRIMARY KEY,
        username    VARCHAR(64) NOT NULL,
        user_id     BIGINT,
        event_type  VARCHAR(40) NOT NULL,
        success     BOOLEAN NOT NULL DEFAULT TRUE,
        detail      VARCHAR(400),
        ip_address  VARCHAR(64),
        created_at  TIMESTAMPTZ NOT NULL DEFAULT now())""",
    "CREATE INDEX IF NOT EXISTS idx_app_sessions_expires ON {sessions} (expires_at)",
    "CREATE INDEX IF NOT EXISTS idx_app_sessions_user ON {sessions} (user_id)",
    "CREATE INDEX IF NOT EXISTS idx_app_events_username ON {events} (username, created_at DESC)",
]

USER_COLUMNS = """user_id, username, display_name, email, role, is_active, permissions,
       failed_attempts, locked_until, last_login_at, password_changed_at, created_at, updated_at"""

# Columns added after the first release; applied on startup when missing.
APP_USERS_MIGRATIONS = [
    "ALTER TABLE {users} ADD COLUMN IF NOT EXISTS permissions TEXT",
]


def _public_user(row: dict[str, Any]) -> dict[str, Any]:
    """Strip the password hash and normalise types for the API."""
    stored_role = row.get("role") or ROLE_ANALYST
    role = normalize_role(stored_role)
    return {
        "user_id": int(row["user_id"]),
        "username": row["username"],
        "display_name": row.get("display_name") or "",
        "email": row.get("email"),
        "role": role,
        "permissions": effective_permissions(role, _decode_permissions(row.get("permissions"), stored_role)),
        "is_active": bool(row.get("is_active", True)),
        "failed_attempts": int(row.get("failed_attempts") or 0),
        "locked_until": row["locked_until"].isoformat() if row.get("locked_until") else None,
        "last_login_at": row["last_login_at"].isoformat() if row.get("last_login_at") else None,
        "password_changed_at": (row["password_changed_at"].isoformat()
                                if row.get("password_changed_at") else None),
        "created_at": row["created_at"].isoformat() if row.get("created_at") else None,
    }


class UserStore:
    """Application users stored in PostgreSQL.

    When PostgreSQL cannot be reached the store degrades gracefully: a single
    in-memory administrator defined by the environment keeps the application
    usable and ``degraded`` is set so the interface can warn the operator.
    """

    def __init__(self, settings: Settings, engine: Engine | None = None):
        self.settings = settings
        self.schema = settings.pg_schema
        self.engine = engine
        self.degraded = False
        self.degraded_reason: str | None = None
        self._ready_checked = False
        self._lock = threading.RLock()
        self._fallback_users: dict[str, dict[str, Any]] = {}
        if self.engine is None:
            if settings.pg_connection_string:
                url = make_url(normalize_postgres_url(settings.pg_connection_string))
            else:
                url = URL.create(
                    "postgresql+psycopg",
                    username=settings.pg_user,
                    password=settings.pg_password or None,
                    host=settings.pg_host,
                    port=settings.pg_port,
                    database=settings.pg_database,
                )
            self.engine = create_engine(url, pool_pre_ping=True, pool_size=3,
                                       max_overflow=3, pool_recycle=1800,
                                       hide_parameters=True)

    # â”€â”€ Schema â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    def _qualified(self, table: str) -> str:
        import re
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", self.schema):
            raise UserStoreUnavailable("PGSCHEMA must be a valid PostgreSQL schema identifier.")
        return f'"{self.schema}"."{table}"'

    def ensure_ready(self) -> bool:
        """Create the user tables and seed the bootstrap administrator.

        Returns True when PostgreSQL is available, False when the store had to
        fall back to its in-memory administrator.
        """
        with self._lock:
            if self._ready_checked:
                return not self.degraded
            try:
                inspector = inspect(self.engine)
                users = self._qualified("app_users")
                sessions = self._qualified("app_user_sessions")
                events = self._qualified("app_login_events")
                missing = [name for name in ("app_users", "app_user_sessions", "app_login_events")
                           if not inspector.has_table(name, schema=self.schema)]
                if missing:
                    with self.engine.begin() as conn:
                        for statement in APP_USERS_DDL:
                            conn.execute(text(statement.format(users=users, sessions=sessions,
                                                               events=events)))
                columns = {column["name"] for column in inspect(self.engine).get_columns(
                    "app_users", schema=self.schema)}
                if "permissions" not in columns:
                    with self.engine.begin() as conn:
                        for statement in APP_USERS_MIGRATIONS:
                            conn.execute(text(statement.format(users=users)))
                self._ready_checked = True
                self.degraded = False
                self.degraded_reason = None
            except Exception as exc:
                self.degraded = True
                self.degraded_reason = (
                    "The user store could not reach PostgreSQL "
                    f"({type(exc).__name__}). Using the local emergency administrator account."
                )
                self._ready_checked = True
                self._seed_fallback_admin()
                return False
            self._ensure_bootstrap_admin()
            return True

    def _seed_fallback_admin(self) -> None:
        username = self.settings.app_admin_username
        self._fallback_users[username] = {
            "user_id": 0,
            "username": username,
            "password_hash": hash_password(self.settings.app_admin_password),
            "display_name": "Emergency Administrator",
            "email": None,
            "role": ROLE_ADMIN,
            "permissions": None,
            "is_active": True,
            "failed_attempts": 0,
            "locked_until": None,
            "last_login_at": None,
            "created_at": datetime.now(timezone.utc),
            "updated_at": datetime.now(timezone.utc),
        }

    def _ensure_bootstrap_admin(self) -> None:
        """Guarantee that at least one active administrator exists."""
        try:
            with self.engine.begin() as conn:
                count = conn.execute(text(
                    f"SELECT COUNT(*) FROM {self._qualified('app_users')} WHERE is_active = TRUE"
                )).scalar_one()
                if count:
                    return
                username = self.settings.app_admin_username
                password = self.settings.app_admin_password
                conn.execute(text(
                    f"INSERT INTO {self._qualified('app_users')} "
                    "(username, password_hash, display_name, role, is_active, password_changed_at) "
                    "VALUES (:username, :hash, 'System Administrator', 'admin', TRUE, now()) "
                    "ON CONFLICT (username) DO NOTHING"),
                    {"username": username, "hash": hash_password(password)})
                self._record_event(username, None, "ADMIN_SEEDED", True,
                                   "Bootstrap administrator created.")
        except Exception as exc:
            self.degraded = True
            self.degraded_reason = (
                f"Could not seed the administrator account ({type(exc).__name__})."
            )

    # â”€â”€ Lookups â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    def _fetch(self, username: str) -> dict[str, Any] | None:
        self.ensure_ready()
        if self.degraded:
            return self._fallback_users.get(username.lower())
        try:
            with self.engine.connect() as conn:
                row = conn.execute(text(
                    f"SELECT {USER_COLUMNS}, password_hash FROM {self._qualified('app_users')} "
                    "WHERE lower(username) = lower(:username)"), {"username": username}).mappings().first()
                return dict(row) if row else None
        except Exception as exc:
            raise UserStoreUnavailable(f"Could not read the user record ({type(exc).__name__}).") from exc

    def get_user(self, username: str) -> dict[str, Any] | None:
        record = self._fetch(username)
        return _public_user(record) if record else None

    def get_user_by_id(self, user_id: int) -> dict[str, Any] | None:
        self.ensure_ready()
        if self.degraded:
            for record in self._fallback_users.values():
                if record["user_id"] == user_id:
                    return _public_user(record)
            return None
        try:
            with self.engine.connect() as conn:
                row = conn.execute(text(
                    f"SELECT {USER_COLUMNS} FROM {self._qualified('app_users')} "
                    "WHERE user_id = :user_id"), {"user_id": user_id}).mappings().first()
                return _public_user(dict(row)) if row else None
        except Exception as exc:
            raise UserStoreUnavailable(f"Could not read the user record ({type(exc).__name__}).") from exc

    # â”€â”€ Authentication â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    def authenticate(self, username: str, password: str, *, ip_address: str | None = None) -> dict[str, Any]:
        """Verify credentials and return the public user record.

        Raises InvalidCredentials, AccountLocked or UserStoreUnavailable.
        """
        username = (username or "").strip()
        self.ensure_ready()

        if self.degraded:
            record = self._fallback_users.get(username.lower())
            if not record or not verify_password(password, record["password_hash"]):
                self._record_event(username, None, "LOGIN_FAILED", False,
                                   "Invalid credentials (degraded mode).", ip_address)
                raise InvalidCredentials("The username or password is incorrect.")
            record["last_login_at"] = datetime.now(timezone.utc)
            return _public_user(record)

        record = self._fetch(username)
        if not record:
            # Spend comparable time so absent users are not distinguishable by timing.
            verify_password(password, dummy_hash())
            self._record_event(username, None, "LOGIN_FAILED", False,
                               "Unknown username.", ip_address)
            raise InvalidCredentials("The username or password is incorrect.")

        locked_until = record.get("locked_until")
        if locked_until is not None:
            lock_moment = locked_until if locked_until.tzinfo else locked_until.replace(tzinfo=timezone.utc)
            if lock_moment > datetime.now(timezone.utc):
                remaining = int((lock_moment - datetime.now(timezone.utc)).total_seconds())
                raise AccountLocked(
                    f"This account is temporarily locked after repeated failed sign-ins. "
                    f"Try again in {max(1, remaining // 60) + 1} minute(s).")

        if not record.get("is_active", True):
            self._record_event(username, record["user_id"], "LOGIN_BLOCKED", False,
                               "Account is deactivated.", ip_address)
            raise InvalidCredentials("This account has been deactivated. Contact an administrator.")

        if not verify_password(password, record["password_hash"]):
            failures = int(record.get("failed_attempts") or 0) + 1
            lock_until = None
            if failures >= MAX_FAILED_ATTEMPTS:
                lock_until = datetime.now(timezone.utc) + timedelta(seconds=LOCKOUT_SECONDS)
                failures = 0
            try:
                with self.engine.begin() as conn:
                    conn.execute(text(
                        f"UPDATE {self._qualified('app_users')} "
                        "SET failed_attempts = :failures, locked_until = :locked, updated_at = now() "
                        "WHERE user_id = :user_id"),
                        {"failures": failures, "locked": lock_until,
                         "user_id": record["user_id"]})
            except SQLAlchemyError:
                pass
            self._record_event(username, record["user_id"], "LOGIN_FAILED", False,
                               f"Invalid password (attempt {failures}).", ip_address)
            if lock_until:
                raise AccountLocked(
                    "Too many failed sign-in attempts. This account is locked for "
                    f"{LOCKOUT_SECONDS // 60} minutes.")
            raise InvalidCredentials("The username or password is incorrect.")

        try:
            with self.engine.begin() as conn:
                conn.execute(text(
                    f"UPDATE {self._qualified('app_users')} "
                    "SET failed_attempts = 0, locked_until = NULL, last_login_at = now(), "
                    "updated_at = now() WHERE user_id = :user_id"),
                    {"user_id": record["user_id"]})
                if needs_rehash(record["password_hash"]):
                    # Upgrade an older, weaker hash now that the plain password is known.
                    conn.execute(text(
                        f"UPDATE {self._qualified('app_users')} SET password_hash = :hash WHERE user_id = :user_id"),
                        {"hash": hash_password(password), "user_id": record["user_id"]})
        except SQLAlchemyError:
            pass
        self._record_event(username, record["user_id"], "LOGIN_SUCCESS", True,
                           "Signed in.", ip_address)
        return _public_user(record)

    def change_password(self, user_id: int, current_password: str, new_password: str) -> None:
        """Change a user's own password after verifying the current one."""
        problem = password_problem(new_password)
        if problem:
            raise UserStoreError(problem)
        self.ensure_ready()
        if self.degraded:
            for record in self._fallback_users.values():
                if record["user_id"] == user_id:
                    if not verify_password(current_password, record["password_hash"]):
                        raise InvalidCredentials("The current password is incorrect.")
                    record["password_hash"] = hash_password(new_password)
                    return
            raise InvalidCredentials("The current password is incorrect.")
        try:
            with self.engine.connect() as conn:
                row = conn.execute(text(
                    f"SELECT password_hash FROM {self._qualified('app_users')} WHERE user_id = :user_id"),
                    {"user_id": user_id}).mappings().first()
        except Exception as exc:
            raise UserStoreUnavailable(f"Could not read the user record ({type(exc).__name__}).") from exc
        if not row:
            raise InvalidCredentials("The current password is incorrect.")
        if not verify_password(current_password, row["password_hash"]):
            raise InvalidCredentials("The current password is incorrect.")
        try:
            with self.engine.begin() as conn:
                conn.execute(text(
                    f"UPDATE {self._qualified('app_users')} "
                    "SET password_hash = :hash, password_changed_at = now(), updated_at = now() "
                    "WHERE user_id = :user_id"),
                    {"hash": hash_password(new_password), "user_id": user_id})
        except Exception as exc:
            raise UserStoreUnavailable(f"Could not save the new password ({type(exc).__name__}).") from exc
        self._record_event("", user_id, "PASSWORD_CHANGED", True, "Password changed by the owner.")

    # â”€â”€ Administration â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€
    def list_users(self) -> list[dict[str, Any]]:
        self.ensure_ready()
        if self.degraded:
            return [_public_user(record) for record in self._fallback_users.values()]
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(text(
                    f"SELECT {USER_COLUMNS} FROM {self._qualified('app_users')} "
                    "ORDER BY role, username")).mappings().all()
                return [_public_user(dict(row)) for row in rows]
        except Exception as exc:
            raise UserStoreUnavailable(f"Could not list users ({type(exc).__name__}).") from exc

    def create_user(self, *, username: str, password: str, display_name: str = "",
                    email: str | None = None, role: str = ROLE_USER,
                    permissions: list[str] | None = None) -> dict[str, Any]:
        problem = password_problem(password)
        if problem:
            raise UserStoreError(problem)
        if role not in VALID_ROLES:
            raise UserStoreError(f"Role must be one of: {', '.join(VALID_ROLES)}.")
        self.ensure_ready()
        if self.degraded:
            raise UserStoreUnavailable("User management requires a working PostgreSQL connection.")
        try:
            with self.engine.begin() as conn:
                row = conn.execute(text(
                    f"INSERT INTO {self._qualified('app_users')} "
                    "(username, password_hash, display_name, email, role, permissions, password_changed_at) "
                    "VALUES (:username, :hash, :display_name, :email, :role, :permissions, now()) "
                    f"RETURNING {USER_COLUMNS}"),
                    {"username": username.strip(), "hash": hash_password(password),
                     "display_name": (display_name or "").strip() or username.strip(),
                     "email": (email or "").strip() or None, "role": _stored_role(role),
                     "permissions": _encode_permissions(
                         permissions if permissions is not None else default_permissions_for(None))
                     }).mappings().one()
        except Exception as exc:
            if "unique" in str(exc).lower() or "duplicate" in str(exc).lower():
                raise UserStoreError(f"The username '{username}' is already taken.") from exc
            raise UserStoreUnavailable(f"Could not create the user ({type(exc).__name__}).") from exc
        self._record_event(username.strip(), int(row["user_id"]), "USER_CREATED", True,
                           f"Created with role {role}.")
        return _public_user(dict(row))

    def update_user(self, user_id: int, *, display_name: str | None = None,
                    email: str | None = None, role: str | None = None,
                    is_active: bool | None = None,
                    password: str | None = None,
                    permissions: list[str] | None = None) -> dict[str, Any]:
        if role is not None and role not in VALID_ROLES:
            raise UserStoreError(f"Role must be one of: {', '.join(VALID_ROLES)}.")
        if password is not None:
            problem = password_problem(password)
            if problem:
                raise UserStoreError(problem)
        self.ensure_ready()
        if self.degraded:
            raise UserStoreUnavailable("User management requires a working PostgreSQL connection.")
        try:
            with self.engine.begin() as conn:
                assignments: list[str] = []
                params: dict[str, Any] = {"user_id": user_id}
                if display_name is not None:
                    assignments.append("display_name = :display_name")
                    params["display_name"] = display_name.strip()
                if email is not None:
                    assignments.append("email = :email")
                    params["email"] = email.strip() or None
                if role is not None:
                    assignments.append("role = :role")
                    params["role"] = _stored_role(role)
                if permissions is not None:
                    assignments.append("permissions = :permissions")
                    params["permissions"] = _encode_permissions(permissions)
                if is_active is not None:
                    assignments.append("is_active = :is_active")
                    params["is_active"] = is_active
                if password is not None:
                    assignments.append("password_hash = :hash")
                    assignments.append("password_changed_at = now()")
                    assignments.append("failed_attempts = 0")
                    assignments.append("locked_until = NULL")
                    params["hash"] = hash_password(password)
                if not assignments:
                    return self.get_user_by_id(user_id) or {}
                assignments.append("updated_at = now()")
                row = conn.execute(text(
                    f"UPDATE {self._qualified('app_users')} SET {', '.join(assignments)} "
                    f"WHERE user_id = :user_id RETURNING {USER_COLUMNS}"),
                    params).mappings().first()
        except Exception as exc:
            raise UserStoreUnavailable(f"Could not update the user ({type(exc).__name__}).") from exc
        if not row:
            raise UserStoreError("That user no longer exists.")
        self._record_event("", user_id, "USER_UPDATED", True, "User details updated.")
        return _public_user(dict(row))

    def delete_user(self, user_id: int) -> None:
        """Deactivate a user and drop their sessions."""
        self.ensure_ready()
        if self.degraded:
            raise UserStoreUnavailable("User management requires a working PostgreSQL connection.")
        try:
            with self.engine.begin() as conn:
                conn.execute(text(
                    f"UPDATE {self._qualified('app_users')} SET is_active = FALSE, updated_at = now() "
                    "WHERE user_id = :user_id"), {"user_id": user_id})
                conn.execute(text(
                    f"DELETE FROM {self._qualified('app_user_sessions')} WHERE user_id = :user_id"),
                    {"user_id": user_id})
        except Exception as exc:
            raise UserStoreUnavailable(f"Could not deactivate the user ({type(exc).__name__}).") from exc
        self._record_event("", user_id, "USER_DEACTIVATED", True, "User deactivated.")

    def count_active_admins(self) -> int:
        self.ensure_ready()
        if self.degraded:
            return sum(1 for record in self._fallback_users.values()
                       if record.get("role") == ROLE_ADMIN and record.get("is_active"))
        try:
            with self.engine.connect() as conn:
                return int(conn.execute(text(
                    f"SELECT COUNT(*) FROM {self._qualified('app_users')} "
                    "WHERE role = 'admin' AND is_active = TRUE")).scalar_one())
        except SQLAlchemyError:
            return 0

    def recent_events(self, limit: int = 25) -> list[dict[str, Any]]:
        self.ensure_ready()
        if self.degraded:
            return []
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(text(
                    f"SELECT event_id, username, user_id, event_type, success, detail, ip_address, created_at "
                    f"FROM {self._qualified('app_login_events')} ORDER BY event_id DESC LIMIT :limit"),
                    {"limit": limit}).mappings().all()
                return [{key: (value.isoformat() if isinstance(value, datetime) else value)
                         for key, value in row.items()} for row in rows]
        except SQLAlchemyError:
            return []

    def _record_event(self, username: str, user_id: int | None, event_type: str,
                      success: bool, detail: str = "", ip_address: str | None = None) -> None:
        if self.degraded:
            return
        try:
            with self.engine.begin() as conn:
                conn.execute(text(
                    f"INSERT INTO {self._qualified('app_login_events')} "
                    "(username, user_id, event_type, success, detail, ip_address) "
                    "VALUES (:username, :user_id, :event_type, :success, :detail, :ip_address)"),
                    {"username": (username or "")[:64], "user_id": user_id,
                     "event_type": event_type, "success": success,
                     "detail": (detail or "")[:400], "ip_address": (ip_address or "")[:64] or None})
        except SQLAlchemyError:
            pass


class MemoryUserStore:
    """In-memory user store used by tests and by ``APP_USERS_IN_MEMORY=true``.

    It implements the same surface as :class:`UserStore` so the application
    code never has to know which one is active.
    """

    def __init__(self, settings: Settings):
        self.settings = settings
        self.schema = settings.pg_schema
        self.degraded = False
        self.degraded_reason = None
        self._users: dict[str, dict[str, Any]] = {}
        self._events: list[dict[str, Any]] = []
        self._next_id = 1
        self._seed_admin()

    def _seed_admin(self) -> None:
        username = self.settings.app_admin_username
        self._users[username.lower()] = {
            "user_id": self._next_id, "username": username,
            "password_hash": hash_password(self.settings.app_admin_password),
            "display_name": "System Administrator", "email": None, "role": ROLE_ADMIN,
            "permissions": None, "is_active": True, "failed_attempts": 0, "locked_until": None,
            "last_login_at": None, "password_changed_at": datetime.now(timezone.utc),
            "created_at": datetime.now(timezone.utc), "updated_at": datetime.now(timezone.utc),
        }
        self._next_id += 1

    def ensure_ready(self) -> bool:
        return True

    def _find(self, username: str) -> dict[str, Any] | None:
        return self._users.get((username or "").strip().lower())

    def get_user(self, username: str) -> dict[str, Any] | None:
        record = self._find(username)
        return _public_user(record) if record else None

    def get_user_by_id(self, user_id: int) -> dict[str, Any] | None:
        for record in self._users.values():
            if record["user_id"] == user_id:
                return _public_user(record)
        return None

    def authenticate(self, username: str, password: str, *, ip_address: str | None = None) -> dict[str, Any]:
        record = self._find(username)
        if not record or not verify_password(password, record["password_hash"]):
            self._record_event(username, None, "LOGIN_FAILED", False,
                               "Invalid credentials.", ip_address)
            raise InvalidCredentials("The username or password is incorrect.")
        if not record.get("is_active", True):
            raise InvalidCredentials("This account has been deactivated. Contact an administrator.")
        record["last_login_at"] = datetime.now(timezone.utc)
        return _public_user(record)

    def change_password(self, user_id: int, current_password: str, new_password: str) -> None:
        problem = password_problem(new_password)
        if problem:
            raise UserStoreError(problem)
        for record in self._users.values():
            if record["user_id"] == user_id:
                if not verify_password(current_password, record["password_hash"]):
                    raise InvalidCredentials("The current password is incorrect.")
                record["password_hash"] = hash_password(new_password)
                record["password_changed_at"] = datetime.now(timezone.utc)
                return
        raise InvalidCredentials("The current password is incorrect.")

    def list_users(self) -> list[dict[str, Any]]:
        return [_public_user(record) for record in
                sorted(self._users.values(), key=lambda item: (item["role"], item["username"]))]

    def create_user(self, *, username: str, password: str, display_name: str = "",
                    email: str | None = None, role: str = ROLE_USER,
                    permissions: list[str] | None = None) -> dict[str, Any]:
        problem = password_problem(password)
        if problem:
            raise UserStoreError(problem)
        if role not in VALID_ROLES:
            raise UserStoreError(f"Role must be one of: {', '.join(VALID_ROLES)}.")
        if self._find(username):
            raise UserStoreError(f"The username '{username}' is already taken.")
        record = {
            "user_id": self._next_id, "username": username.strip(),
            "password_hash": hash_password(password),
            "display_name": (display_name or "").strip() or username.strip(),
            "email": (email or "").strip() or None, "role": _stored_role(role), "is_active": True,
            "permissions": _encode_permissions(
                permissions if permissions is not None else default_permissions_for(None)),
            "failed_attempts": 0, "locked_until": None, "last_login_at": None,
            "password_changed_at": datetime.now(timezone.utc),
            "created_at": datetime.now(timezone.utc), "updated_at": datetime.now(timezone.utc),
        }
        self._next_id += 1
        self._users[username.strip().lower()] = record
        self._record_event(username.strip(), record["user_id"], "USER_CREATED", True,
                           f"Created with role {role}.")
        return _public_user(record)

    def update_user(self, user_id: int, *, display_name: str | None = None,
                    email: str | None = None, role: str | None = None,
                    is_active: bool | None = None,
                    password: str | None = None,
                    permissions: list[str] | None = None) -> dict[str, Any]:
        if role is not None and role not in VALID_ROLES:
            raise UserStoreError(f"Role must be one of: {', '.join(VALID_ROLES)}.")
        if password is not None:
            problem = password_problem(password)
            if problem:
                raise UserStoreError(problem)
        record = next((item for item in self._users.values() if item["user_id"] == user_id), None)
        if not record:
            raise UserStoreError("That user no longer exists.")
        if display_name is not None:
            record["display_name"] = display_name.strip()
        if email is not None:
            record["email"] = email.strip() or None
        if role is not None:
            record["role"] = _stored_role(role)
        if permissions is not None:
            record["permissions"] = _encode_permissions(permissions)
        if is_active is not None:
            record["is_active"] = is_active
        if password is not None:
            record["password_hash"] = hash_password(password)
            record["password_changed_at"] = datetime.now(timezone.utc)
            record["failed_attempts"] = 0
            record["locked_until"] = None
        record["updated_at"] = datetime.now(timezone.utc)
        self._record_event("", user_id, "USER_UPDATED", True, "User details updated.")
        return _public_user(record)

    def delete_user(self, user_id: int) -> None:
        record = next((item for item in self._users.values() if item["user_id"] == user_id), None)
        if not record:
            raise UserStoreError("That user no longer exists.")
        record["is_active"] = False
        record["updated_at"] = datetime.now(timezone.utc)
        self._record_event("", user_id, "USER_DEACTIVATED", True, "User deactivated.")

    def count_active_admins(self) -> int:
        return sum(1 for record in self._users.values()
                   if record["role"] == ROLE_ADMIN and record["is_active"])

    def recent_events(self, limit: int = 25) -> list[dict[str, Any]]:
        return list(reversed(self._events[-limit:]))

    def _record_event(self, username: str, user_id: int | None, event_type: str,
                      success: bool, detail: str = "", ip_address: str | None = None) -> None:
        self._events.append({
            "event_id": len(self._events) + 1, "username": (username or "")[:64],
            "user_id": user_id, "event_type": event_type, "success": success,
            "detail": (detail or "")[:400], "ip_address": (ip_address or "")[:64] or None,
            "created_at": datetime.now(timezone.utc).isoformat(),
        })


class PostgresSessionStore:
    """Session store backed by PostgreSQL with an in-memory safety net.

    Sessions survive an application restart. If PostgreSQL becomes unreachable
    the store keeps serving the sessions it already knows about in memory, so a
    database outage does not sign every operator out.
    """

    def __init__(self, engine: Engine, secret_key: str, schema: str = "public"):
        self.engine = engine
        self.schema = schema
        self._secret_key = secret_key.encode("utf-8")
        self._memory: dict[str, UserSession] = {}
        self._persisted_activity: dict[str, float] = {}
        self._lock = threading.RLock()

    # Activity is kept in memory on every request but written to PostgreSQL at
    # most this often, so busy pages do not cause a database write per request.
    ACTIVITY_WRITE_INTERVAL = 30.0

    def _qualified(self, table: str) -> str:
        import re
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", self.schema):
            raise UserStoreUnavailable("PGSCHEMA must be a valid PostgreSQL schema identifier.")
        return f'"{self.schema}"."{table}"'

    def touch(self, session_id: str) -> None:
        key = self._key(session_id)
        now = time.time()
        with self._lock:
            session = self._memory.get(key)
            if session:
                session.last_activity = now
            if now - self._persisted_activity.get(key, 0.0) < self.ACTIVITY_WRITE_INTERVAL:
                return
            self._persisted_activity[key] = now
        try:
            with self.engine.begin() as conn:
                conn.execute(text(
                    f"UPDATE {self._qualified('app_user_sessions')} SET last_seen_at = to_timestamp(:now) "
                    "WHERE session_key = :key"), {"now": now, "key": key})
        except SQLAlchemyError:
            pass

    def _key(self, session_id: str) -> str:
        if self._secret_key:
            return hmac.new(self._secret_key, session_id.encode("utf-8"), hashlib.sha256).hexdigest()
        return hashlib.sha256(session_id.encode("utf-8")).hexdigest()

    def create(self, username: str, access_token: str, expires_at: float, auth_url: str | None = None,
               *, user_id: int | None = None, role: str = ROLE_ANALYST, display_name: str = "",
               ip_address: str | None = None, user_agent: str | None = None) -> str:
        session_id = secrets.token_urlsafe(32)
        key = self._key(session_id)
        session = UserSession(username=username, access_token=access_token, expires_at=expires_at,
                              auth_url=auth_url, user_id=user_id, role=role, display_name=display_name,
                              last_activity=time.time())
        with self._lock:
            self._memory[key] = session
            self._persisted_activity[key] = session.last_activity
            # Housekeeping: drop expired sessions (memory now, the table at most once an hour).
            now = time.time()
            for old_key, old in list(self._memory.items()):
                if old.expires_at <= now:
                    self._memory.pop(old_key, None)
                    self._persisted_activity.pop(old_key, None)
            purge = now - getattr(self, "_last_purge", 0.0) > 3600
            if purge:
                self._last_purge = now
        if purge:
            try:
                with self.engine.begin() as conn:
                    conn.execute(text(f"DELETE FROM {self._qualified('app_user_sessions')} WHERE expires_at < now()"))
            except SQLAlchemyError:
                pass
        try:
            with self.engine.begin() as conn:
                conn.execute(text(
                    f"INSERT INTO {self._qualified('app_user_sessions')} "
                    "(session_key, user_id, username, display_name, role, access_token, auth_url, "
                    " expires_at, ip_address, user_agent) "
                    "VALUES (:key, :user_id, :username, :display_name, :role, :access_token, "
                    ":auth_url, to_timestamp(:expires_at), :ip, :agent)"),
                    {"key": key, "user_id": user_id, "username": username[:64],
                     "display_name": (display_name or "")[:150], "role": role,
                     "access_token": access_token or "", "auth_url": auth_url,
                     "expires_at": float(expires_at), "ip": (ip_address or "")[:64] or None,
                     "agent": (user_agent or "")[:300] or None})
        except SQLAlchemyError:
            # The session lives on in memory; the application stays usable.
            pass
        return session_id

    def get(self, session_id: str) -> UserSession | None:
        key = self._key(session_id)
        with self._lock:
            cached = self._memory.get(key)
        if cached:
            if cached.expires_at <= time.time():
                self.delete(session_id)
                return None
            return cached
        try:
            with self.engine.connect() as conn:
                row = conn.execute(text(
                    f"SELECT user_id, username, display_name, role, access_token, auth_url, "
                    f"EXTRACT(EPOCH FROM expires_at) AS expires_at, "
                    f"EXTRACT(EPOCH FROM last_seen_at) AS last_seen_at "
                    f"FROM {self._qualified('app_user_sessions')} WHERE session_key = :key"),
                    {"key": key}).mappings().first()
        except SQLAlchemyError:
            return None
        if not row:
            return None
        expires_at = float(row["expires_at"] or 0)
        if expires_at <= time.time():
            self.delete(session_id)
            return None
        session = UserSession(username=row["username"], access_token=row["access_token"] or "",
                              expires_at=expires_at, auth_url=row["auth_url"],
                              user_id=int(row["user_id"]) if row["user_id"] is not None else None,
                              role=row["role"] or ROLE_ANALYST,
                              display_name=row["display_name"] or "",
                              last_activity=float(row["last_seen_at"] or 0) or time.time())
        with self._lock:
            self._memory[key] = session
            self._persisted_activity[key] = session.last_activity
        return session

    def delete(self, session_id: str) -> None:
        key = self._key(session_id)
        with self._lock:
            self._memory.pop(key, None)
            self._persisted_activity.pop(key, None)
        try:
            with self.engine.begin() as conn:
                conn.execute(text(
                    f"DELETE FROM {self._qualified('app_user_sessions')} WHERE session_key = :key"),
                    {"key": key})
        except SQLAlchemyError:
            pass

    def refresh_token(self, session_id: str, access_token: str, expires_at: float,
                      auth_url: str | None = None) -> None:
        """Update the upstream AML token of an existing session in place."""
        key = self._key(session_id)
        with self._lock:
            session = self._memory.get(key)
            if session:
                session.access_token = access_token
                session.expires_at = expires_at
                if auth_url:
                    session.auth_url = auth_url
        try:
            with self.engine.begin() as conn:
                conn.execute(text(
                    f"UPDATE {self._qualified('app_user_sessions')} "
                    "SET access_token = :token, expires_at = to_timestamp(:expires_at), "
                    "last_seen_at = now() WHERE session_key = :key"),
                    {"token": access_token, "expires_at": float(expires_at), "key": key})
        except SQLAlchemyError:
            pass

    def delete_for_user(self, user_id: int) -> None:
        """Sign a user out everywhere (used when their account is deactivated)."""
        try:
            with self.engine.begin() as conn:
                conn.execute(text(
                    f"DELETE FROM {self._qualified('app_user_sessions')} WHERE user_id = :user_id"),
                    {"user_id": user_id})
        except SQLAlchemyError:
            pass
        with self._lock:
            for key, session in list(self._memory.items()):
                if session.user_id == user_id:
                    self._memory.pop(key, None)

    def key_for(self, session_id: str) -> str:
        return self._key(session_id)

    def end_other_sessions(self, user_id: int, keep_session_id: str | None = None) -> list[str]:
        """One session per user: end every other session of this user; returns the keys ended."""
        keep = self._key(keep_session_id) if keep_session_id else ""
        ended: list[str] = []
        try:
            with self.engine.begin() as conn:
                ended = [row[0] for row in conn.execute(text(
                    f"DELETE FROM {self._qualified('app_user_sessions')} WHERE user_id = :user_id "
                    "AND session_key <> :keep RETURNING session_key"), {"user_id": user_id, "keep": keep}).all()]
        except SQLAlchemyError:
            pass
        with self._lock:
            for key, session in list(self._memory.items()):
                if session.user_id == user_id and key != keep:
                    self._memory.pop(key, None)
                    self._persisted_activity.pop(key, None)
                    if key not in ended:
                        ended.append(key)
        return ended

    def active_sessions(self) -> list[dict[str, Any]]:
        """Who is signed in now (for the Users page)."""
        try:
            with self.engine.connect() as conn:
                rows = conn.execute(text(
                    f"SELECT user_id, ip_address, EXTRACT(EPOCH FROM created_at) AS created_at, "
                    f"EXTRACT(EPOCH FROM last_seen_at) AS last_activity FROM {self._qualified('app_user_sessions')} "
                    f"WHERE expires_at > now() AND user_id IS NOT NULL")).mappings().all()
            return [{key: (float(value) if key in ("created_at", "last_activity") and value is not None else value)
                     for key, value in row.items()} for row in rows]
        except SQLAlchemyError:
            now = time.time()
            with self._lock:
                return [{"user_id": s.user_id, "ip_address": None, "created_at": None, "last_activity": s.last_activity}
                        for s in self._memory.values() if s.user_id is not None and s.expires_at > now]
